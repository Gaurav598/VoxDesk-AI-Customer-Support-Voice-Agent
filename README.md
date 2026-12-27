# VoxDesk (`v0.2.0`)

VoxDesk is a local-first AI customer support voice-agent operations platform. It combines a multilingual support brain, SQLite-backed multi-turn call sessions, knowledge grounding, ticket workflows, WhatsApp dry-run auditing, and analytics in a containerized web console.

## Implemented features

- **Multi-turn Voice Console (`frontend/`)**:
  - Stateful `call_id` sessions with call timer, quick scenario chips, and auto-generated **Post-Call Summary** on `End Call`.
  - Live microphone `AnalyserNode` waveform (with smooth state-aware sine fallback).
  - Echo-guarded speech recognition + server TTS playback with toggleable **browser voice fallback** when server TTS is `silent`.
  - **AI Decision Radar**: intent, confidence meter, sentiment (`positive`/`neutral`/`frustrated`/`urgent`), priority, actions executed, extracted entities (`order_id`, `payment_ref`, `amount_inr`, `email`, `phone`), and KB citations.
  - Dark / light / system theme with no-flash persistence, toast notifications, and visible 401/auth alert banner.
- **Knowledge Base & Multilingual Search**:
  - Unicode-safe tokenizer covering English, Hinglish, Hindi (Devanagari), and Telugu with stopword filtering, cross-lingual synonym normalization, and exact-match ranking tie-breaker.
  - Full CRUD (`POST`/`GET`/`PATCH`/`DELETE`), search, categories, titles, and one-click sample policy seeding (`POST /demo/seed`).
- **Support Tickets & Multi-Turn Enrichment**:
  - Org-scoped filtering (`organization_id`, `status`, `priority`, `q`), inline status/priority updates, and delete.
  - Follow-up details (e.g., `ORD-45821`, `UTR...`) shared on the same call update the existing ticket instead of creating duplicates.
- **WhatsApp Outbox & Analytics**:
  - Persists dry-run outbound WhatsApp summaries (`whatsapp_messages` table) linked to `call_id` and `ticket_id`.
  - Live KPI cards and breakdowns (total/active calls, open/in-progress/resolved tickets, resolution rate, avg turns/call, intents, sentiments, runtime overview).
- **Hardened API & SQLite Storage**:
  - WAL mode, foreign keys, indexes, and automatic `ALTER TABLE` migration for legacy v0.1 SQLite databases.
  - Constant-time `X-Voice-Agent-Token` authentication (`hmac.compare_digest`), 2 MiB body limit, trailing-slash normalization, clean `400`/`404`/`413`/`500` JSON errors, and `X-VoxDesk-TTS-Provider` header.
  - Synced optional FastAPI app factory (`backend/src/voice_agent/api.py`) backed by `PlatformService` + `SQLiteStore`.
- **Speech & Integration Adapters**:
  - Configurable Ollama runtime (`VOICE_AGENT_LLM=ollama`) or knowledge-grounded fallback (`fallback`).
  - TTS providers: `fish`, `fish_local`, `chatterbox`, `macos` (macOS only), and `silent` (safe default on Linux/Windows/Docker).
  - Faster-Whisper STT adapter, Exotel-style inbound webhook (`GET`/`POST /webhooks/exotel/inbound`, PII-free logs), and WhatsApp dry-run boundary.

> Real PSTN telephony audio streaming, live WhatsApp Cloud API delivery, multi-user auth/RBAC, vector embeddings, and server-side STT upload endpoints are **not** yet implemented.

## Architecture and stack

```mermaid
flowchart LR
  Browser[Web Console / Browser] --> Nginx[Nginx Frontend :3001]
  Nginx -->|/api/| Server[VoxDesk HTTP Server :8088]
  Server --> Service[PlatformService]
  Service --> KB[Unicode KB Lookup / SQLite WAL]
  Service --> LLM[Ollama or Knowledge-Grounded Fallback]
  Service --> Store[Calls, Tickets, WhatsApp Outbox]
  Server --> TTS[Fish / Local / Silent TTS]
  Telephony[Exotel-style webhook] --> Server
```

- **Backend**: Python 3.11+ (Docker runs `python:3.12-slim`), SQLite (WAL), stdlib `ThreadingHTTPServer` (`JsonRouter`), synced FastAPI/Uvicorn module.
- **Frontend**: Vanilla HTML/CSS/JS served by `nginx:alpine` with gzip, security headers, and `/api/` reverse proxy.
- **Optional Infrastructure Profile**: `postgres:18-alpine` (volume mounted at `/var/lib/postgresql`) and `redis:8-alpine` under Compose profile `infra`.
- **CI**: GitHub Actions (`actions/checkout@v7.0.1`, `actions/setup-python@v7.1.0`) testing Python `3.11` and `3.12`.

## Quick start (Docker)

```powershell
Copy-Item .env.example .env
```

Update `.env`:
- Set `VOICE_AGENT_API_TOKEN` (default frontend setting is `voxdesk_secret_token_2026`; or change it in the UI **Settings** modal).
- Set `TTS_PROVIDER=silent` for local testing without `FISH_API_KEY` (the UI automatically uses browser voice fallback when enabled), or configure `TTS_PROVIDER=fish` and `FISH_API_KEY`.
- Set `VOICE_AGENT_LLM=fallback` (zero external deps) or `ollama` with `OLLAMA_BASE_URL` and `OLLAMA_MODEL`.

Start the stack (runs `backend` + `frontend` only):

```powershell
docker compose up -d --build --wait
```

To also start optional Postgres/Redis containers:

```powershell
docker compose --profile infra up -d
```

Open:
- Web Console: `http://localhost:3001`
- Legacy Browser Call Page: `http://localhost:8088/browser-call`
- Health Check: `http://localhost:8088/health`

## Local Python setup (without Docker)

```bash
cd backend
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
cd ..
cp .env.example .env
```

```bash
cd backend
set -a; . ../.env; set +a
python scripts/run_local_server.py
```

`run_local_server.py` reads `DATABASE_PATH` (or falls back to `VOICE_AGENT_DB_PATH`, then `data/voice_agent.db`).

## API endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/health` | Public | Liveness check |
| `GET` | `/browser-call` | Public | Standalone browser call test page |
| `GET`, `POST` | `/webhooks/exotel/inbound` | Public | Exotel-style inbound webhook (PII-free logs) |
| `GET` | `/runtime/info` | Token | Version, LLM runtime, TTS provider, dry-run flags |
| `GET` | `/analytics` | Token | Org KPIs, intent/sentiment/ticket breakdowns |
| `POST` | `/demo/seed` | Token | Idempotently seeds sample support policies |
| `GET`, `POST` | `/knowledge` | Token | Search/list or add KB documents |
| `PATCH`, `DELETE` | `/knowledge/{id}` | Token | Update or delete a KB document |
| `POST` | `/calls/turn` | Token | Process a single or multi-turn (`call_id`) message |
| `GET` | `/calls` | Token | List call sessions and transcripts |
| `GET` | `/calls/{id}` | Token | Fetch single call session details |
| `POST` | `/calls/{id}/end` | Token | Close call and generate structured summary |
| `GET` | `/tickets` | Token | Filter tickets (`organization_id`, `status`, `priority`, `q`) |
| `PATCH`, `DELETE` | `/tickets/{id}` | Token | Update status/priority/details or delete ticket |
| `GET` | `/whatsapp/logs` | Token | List dry-run/outbound WhatsApp notifications |
| `POST` | `/tts/synthesize` | Token | Synthesize reply audio (`X-VoxDesk-TTS-Provider` header) |

Protected routes expect `X-Voice-Agent-Token: <VOICE_AGENT_API_TOKEN>`.

## Tests

```bash
cd backend
python -m pip install -e .
python -m unittest discover -s tests -v
```

31 unit tests cover knowledge search (including Unicode/synonyms), entity and sentiment extraction, multi-turn ticket enrichment, call summaries, legacy SQLite migrations, CRUD routes, analytics, WhatsApp logging, auth, TTS adapters, Ollama payload shape, and webhook safety.

## Deployment notes

Never expose this server publicly without replacing default tokens, adding user auth/RBAC, restricting CORS origins, verifying telephony webhook signatures, enabling TLS, provisioning durable managed storage, and obtaining caller recording consent.

## Attribution and licensing

The maintainer confirmed publication rights for this application's source code. No root license file is currently present; no exclusive license is asserted over third-party adapters or assets. Add external audio assets only after verifying their redistribution terms.

Repository: [Gaurav598/VoxDesk-AI-Customer-Support-Voice-Agent](https://github.com/Gaurav598/VoxDesk-AI-Customer-Support-Voice-Agent)
