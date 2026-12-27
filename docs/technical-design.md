# Technical Design (`v0.3.0`)

## Goal

Provide a modular, production-ready AI customer support voice-agent platform covering live PSTN WebSocket audio streaming, webhook signature verification, JWT/RBAC authentication, CORS allowlisting, rate limiting, hybrid/vector knowledge retrieval (SQLite, ChromaDB, Postgres/pgvector), server-side Faster-Whisper STT, multi-turn ticket workflows, WhatsApp dry-run auditing, and analytics.

## Core modules (`backend/src/voice_agent/`)

- `api.py`: Production FastAPI/Uvicorn ASGI application hosting REST endpoints (delegating to `JsonRouter`), Swagger `/docs`, explicit `CORSMiddleware` allowlist, multipart STT uploads (`/stt/transcribe/upload`, `/calls/voice-turn/upload`), and bidirectional PSTN WebSockets (`/ws/telephony/exotel`, `/ws/telephony/plivo`).
- `local_server.py`: `JsonRouter` + optional zero-dependency `ThreadingHTTPServer` implementing RBAC permission checks, rate limiting, webhook verification, REST CRUD, semantic search, base64 STT, TTS synthesis, and `/browser-call`.
- `security.py`: Salted PBKDF2-HMAC-SHA256 password hashing, pure-stdlib HS256 JWT creation/verification, `Principal` & RBAC matrix (`admin`, `agent`, `viewer`), `X-Voice-Agent-Token` backward compatibility, `cors_origin_header()`, and thread-safe sliding-window `RateLimiter`.
- `telephony.py`: `ExotelAdapter` and `PlivoAdapter` parsers, `verify_exotel_signature()`, `verify_plivo_signature()` (V2 & V3 HMAC-SHA256), and `build_stream_xml()`.
- `pstn_bridge.py`: Pure-stdlib G.711 mu-law ↔ PCM16 codec, WAV framing, RMS energy silence detection, and `PSTNMediaBridge` handling `connected`, `start`, `media`, `dtmf`, `transcript`, `flush`, and `stop` frames.
- `vector_store.py`: `HashEmbeddingProvider` (offline multilingual 64-dim L2-normalized n-gram + canonical token vector), `OllamaEmbeddingProvider` (`/api/embeddings`), cosine similarity, `ChromaVectorStore` HTTP REST client, and `format_pgvector_literal()`.
- `storage.py`: `SQLiteStore` (WAL, foreign keys, indexes, legacy `ALTER TABLE` auto-migration, `users`, `knowledge_embeddings`, hybrid lexical+vector ranking).
- `postgres_store.py`: `PostgresStore` (`psycopg` optional extra) matching `SQLiteStore` API with native `pgvector` cosine distance `<=>` queries (`build_pgvector_query()`).
- `stt.py`: `FasterWhisperTranscriber` supporting `transcribe_file()` and `transcribe_bytes()` with availability detection (`is_faster_whisper_installed()`).
- `platform.py`, `llm.py`, `knowledge.py`, `domain.py`, `tts_engine.py`: Core multi-turn orchestration, knowledge-grounded multilingual fallback + Ollama client, entity/sentiment/priority extraction, and pluggable TTS (`fish`, `fish_local`, `chatterbox`, `macos`, `silent`).

## Storage backends

- **SQLite (default)**: `knowledge_documents`, `knowledge_embeddings`, `calls`, `call_turns`, `tickets`, `whatsapp_messages`, `users`.
- **Postgres (`DB_BACKEND=postgres`)**: Equivalent relational tables plus `knowledge_vectors (embedding vector(dim))` when `pgvector` extension is enabled.
- **ChromaDB (`VECTOR_BACKEND=chroma`)**: Mirrors KB upserts/deletes/queries over REST with graceful fallback to SQLite hybrid retrieval if unreachable.

## Security model

- Passwords stored using PBKDF2-HMAC-SHA256 (`200,000` iterations, random 16-byte salt).
- JWT signed with HS256 using `AUTH_JWT_SECRET` (ephemeral random secret generated per process when unset for local dev; always set `AUTH_JWT_SECRET` in production).
- First registered user bootstraps as `admin`; subsequent registrations require an `admin` principal.
- `X-Voice-Agent-Token` remains supported as a service-admin token for automation and backward compatibility.
- CORS uses explicit allowlist (`CORS_ALLOWED_ORIGINS`); `Vary: Origin` added on dynamic origin responses.
- Sliding-window rate limiting enforces separate `api` and tighter `auth` (`20 req/window`) buckets.

## External deployment prerequisites

- Provision carrier numbers and configure WSS TLS termination pointing to `/ws/telephony/exotel` or `/ws/telephony/plivo`.
- Set `EXOTEL_WEBHOOK_SECRET` / `PLIVO_AUTH_TOKEN`, `EXOTEL_DRY_RUN=false` / `PLIVO_DRY_RUN=false`.
- Set `AUTH_REQUIRED=true`, strong `AUTH_JWT_SECRET`, and `CORS_ALLOWED_ORIGINS` for public deployments.
- Install optional packages (`pip install -e '.[audio,postgres]'`) when enabling Faster-Whisper STT or Postgres/pgvector.
