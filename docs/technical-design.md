# Technical Design (`v0.2.0`)

## Goal

Build a local-first AI customer support voice-agent operations platform. It handles multi-turn support conversations, searches multilingual organization knowledge, generates structured agent decisions, creates and enriches support tickets, persists dry-run WhatsApp summaries, exposes analytics, and provides an operational web console.

## Architecture

Core services and storage are isolated from external LLM, speech, telephony, and messaging providers so the full loop runs locally and deterministically without telecom credentials.

## Core components

- `domain.py`: immutable/typed domain models (`CallSession`, `KnowledgeHit`, `AgentDecision`, `Ticket`, `ActionType`, `CallMode`).
- `knowledge.py`: Unicode-aware tokenizer (Latin, digits, Devanagari, Telugu), stopword filtering, cross-lingual synonym map, `rank_document()` (display score capped to `[0, 1]`, uncapped tie-breaker favoring exact token matches), and `InMemoryKnowledgeBase`.
- `storage.py`: `SQLiteStore` with WAL mode, foreign keys, indexes, legacy `ALTER TABLE` auto-migration, CRUD for `knowledge_documents`, `calls`, `call_turns`, `tickets`, `whatsapp_messages`, and analytics aggregation.
- `llm.py`: `LLMClient` protocol with `OllamaLLMClient` (`/api/generate` JSON mode), `RuleBasedFallbackLLM` (knowledge-grounded replies, Hindi/Hinglish/Telugu responses, multi-turn follow-up handling, broad intents), `extract_entities()`, `detect_sentiment()`, and `sanitize_decision()`.
- `platform.py`: `PlatformService` coordinating stateful multi-turn sessions (`call_id`), single-ticket-per-call enrichment, WhatsApp dry-run persistence, call closure summaries, idempotent demo policy seeding (`POST /demo/seed`), CRUD operations, and runtime metadata.
- `local_server.py`: `JsonRouter` + `ThreadingHTTPServer` providing dependency-free routing, constant-time token auth (`hmac.compare_digest`), 2 MiB payload limit, structured JSON errors, CORS (`GET`/`POST`/`PATCH`/`DELETE`/`OPTIONS`), `X-VoxDesk-TTS-Provider` header, and `/browser-call`.
- `api.py`: FastAPI app factory synced to `PlatformService` and `SQLiteStore`.
- `tts_engine.py`: `fish`, `fish_local`, `chatterbox`, `macos` (macOS only), and `silent` (default on Linux/Windows/Docker) engines.
- `stt.py`, `tts.py`, `telephony.py`, `whatsapp.py`: provider adapter boundaries (`FasterWhisperTranscriber`, `PiperSynthesizer`, `ExotelAdapter`, `DryRunWhatsAppClient`).
- `frontend/`: static dashboard served by `nginx:alpine` with `/api/` reverse proxy, security headers, gzip, Voice Console (real mic `AnalyserNode` waveform + browser voice fallback), Tickets, Knowledge Base, Transcripts, WhatsApp Outbox, and Analytics tabs.

## Storage schema (`SQLiteStore`)

- `knowledge_documents`: `id`, `organization_id`, `title`, `category`, `text`, `created_at`
- `calls`: `id`, `organization_id`, `caller_phone`, `mode`, `language`, `status`, `intent`, `sentiment`, `confidence`, `summary`, `metadata_json`, `created_at`, `ended_at`
- `call_turns`: `id`, `call_id`, `speaker`, `text`, `created_at`
- `tickets`: `id`, `organization_id`, `caller_phone`, `title`, `description`, `call_id`, `status`, `priority`, `created_at`, `updated_at`
- `whatsapp_messages`: `id`, `organization_id`, `call_id`, `ticket_id`, `to_phone`, `body`, `dry_run`, `created_at`

Indexes exist on `organization_id` and `call_id` columns for fast org-scoped lookups.

## Multi-turn flow

1. Client calls `POST /calls/turn` with optional `call_id`.
2. `PlatformService` loads prior transcript, entities, citations, and any linked ticket for that `call_id`.
3. `SQLiteStore.search_knowledge()` retrieves top matching org documents using Unicode/synonym ranking.
4. `LLMClient.decide()` produces an `AgentDecision` (reply, intent, topic, sentiment, priority, confidence, entities, citations, actions).
5. Existing ticket is updated on follow-ups rather than duplicated; new issues create a ticket and record a dry-run WhatsApp notification.
6. `POST /calls/{id}/end` marks the session `completed` and stores a structured call summary.

## External / production roadmap

- Live telephony audio bridge (Exotel/Plivo WebSocket streaming + webhook signature verification).
- Live WhatsApp Cloud API or Exotel WhatsApp delivery.
- User authentication/RBAC, per-origin CORS allowlist, and rate limiting.
- Server-side STT upload/streaming (`faster-whisper`) and neural TTS hosting.
- Postgres + pgvector/Chroma migration when scaling beyond single-node SQLite (`docker-compose.yml` already provides `postgres:18-alpine` and `redis:8-alpine` under the `infra` profile).
