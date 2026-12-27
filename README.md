# VoxDesk (`v0.3.0`)

VoxDesk is a local-first and production-ready AI customer support voice-agent operations platform. It includes FastAPI REST + WebSocket PSTN media bridges (Exotel/Plivo), JWT/RBAC user authentication, per-origin CORS allowlisting, sliding-window rate limiting, hybrid/vector knowledge retrieval (SQLite, ChromaDB, Postgres/pgvector), server-side Faster-Whisper STT upload, multi-turn ticket workflows, WhatsApp dry-run auditing, and analytics in a containerized web console.

## Implemented features

- **Live PSTN Audio Bridge (Exotel & Plivo)**:
  - Bidirectional WebSocket media streaming endpoints: `WS /ws/telephony/exotel` and `WS /ws/telephony/plivo` (`connected`, `start`, `media`, `dtmf`, `transcript`, `flush`, `stop`).
  - Pure-stdlib G.711 mu-law ↔ linear PCM16 audio codec, WAV wrapping, and energy-based silence detection.
  - Webhook HMAC-SHA256 signature verification (`verify_exotel_signature`, Plivo V2/V3 `verify_plivo_signature`) + XML `<Stream>` responses (`?format=xml` on `GET`/`POST /webhooks/exotel/inbound` and `/webhooks/plivo/inbound`).
- **Real User Auth, RBAC, CORS Allowlist & Rate Limiting**:
  - Salted PBKDF2-HMAC-SHA256 password hashing + pure-stdlib HS256 JWT tokens (`POST /auth/register`, `POST /auth/login`, `GET /auth/me`, `GET /auth/users`, `PATCH /auth/users/{id}`).
  - First registered user bootstraps as `admin` (or configure `ADMIN_EMAIL` / `ADMIN_PASSWORD` in `.env`).
  - RBAC roles: `admin`, `agent`, `viewer` (backward-compatible `X-Voice-Agent-Token` maps to service admin).
  - Explicit per-origin CORS allowlist (`CORS_ALLOWED_ORIGINS`, `Vary: Origin`).
  - Sliding-window rate limiter (`RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS`; tighter limit on `/auth/*`) returning `429 Too Many Requests` + `Retry-After`.
- **Postgres + pgvector / ChromaDB Vector Retrieval**:
  - Pluggable storage (`DB_BACKEND=sqlite|postgres`) via `SQLiteStore` (WAL, auto-migration) and `PostgresStore` (`psycopg` + `pgvector` cosine distance `<=>`).
  - Pluggable embeddings (`EMBEDDING_PROVIDER=hash|ollama`) and vector backends (`VECTOR_BACKEND=sqlite|chroma|pgvector`).
  - Default `sqlite` runs **hybrid Unicode lexical + vector cosine similarity** (`GET /knowledge/search`) with zero external dependencies.
  - Optional `chromadb` REST client (`CHROMA_URL`) and Docker `infra` profile services (`pgvector/pgvector:pg18`, `redis:8-alpine`, `chromadb/chroma:latest`).
- **Server-Side STT (`faster-whisper`) & TTS**:
  - `POST /stt/transcribe` (JSON base64), `POST /stt/transcribe/upload` (`multipart/form-data`), `POST /calls/voice-turn`, and `POST /calls/voice-turn/upload`.
  - Gracefully returns HTTP `503` with install hint (`pip install -e '.[audio]'`) if `faster-whisper` isn't installed.
  - TTS providers: `fish`, `fish_local`, `chatterbox`, `macos` (macOS only), and `silent` (safe default on Linux/Windows/Docker) with browser voice fallback in the UI.
- **Multi-Turn Voice Console (`frontend/`)**:
  - 6 tabs: Voice Console (call timer, mic `AnalyserNode` waveform, quick scenarios, **Upload Audio (STT)**, post-call summary, Decision Radar), Tickets (CRUD + filters), Knowledge Base (CRUD + sample seed + **Vector Search**), Transcripts, WhatsApp Outbox, and Analytics.
  - JWT Sign In / Register / Role badge inside header & Settings modal, dark/light/system themes, toasts, and Swagger UI at `/docs`.

> External deployment prerequisites (outside local code): paid Exotel/Plivo phone number provisioning & WSS TLS termination, live WhatsApp Cloud API credentials, managed secret rotation, and optional `faster-whisper` / `psycopg` installs (`pip install -e '.[audio,postgres]'`).

## Architecture and stack

```mermaid
flowchart LR
  Browser[Web Console / Browser] -->|HTTP + WS /api/| Nginx[Nginx Frontend :3001]
  PSTN[Exotel / Plivo PSTN] -->|Webhook + WSS| API[FastAPI + Uvicorn :8088]
  Nginx --> API
  API --> Sec[JWT / RBAC / CORS / Rate Limit]
  API --> Service[PlatformService]
  Service --> KB[Hybrid / Chroma / pgvector KB]
  Service --> LLM[Ollama or Knowledge-Grounded Fallback]
  Service --> DB[(SQLite WAL or Postgres/pgvector)]
  API --> STT[Faster-Whisper STT]
  API --> TTS[Fish / Local / Silent TTS]
```

- **Backend**: Python 3.11+ (Docker runs `python:3.12-slim`), FastAPI + Uvicorn (WebSockets + Swagger `/docs` + multipart uploads), optional zero-dep stdlib `scripts/run_local_server.py`.
- **Frontend**: Vanilla HTML/CSS/JS on `nginx:alpine` with WebSocket upgrade proxy, gzip, and security headers.
- **Optional Infra Profile**: `pgvector/pgvector:pg18` (volume `/var/lib/postgresql`), `redis:8-alpine`, `chromadb/chroma:latest`.
- **CI**: GitHub Actions (`actions/checkout@v7.0.1`, `actions/setup-python@v7.1.0`) testing Python `3.11` and `3.12`.

## Quick start (Docker)

```powershell
Copy-Item .env.example .env
```

Set in `.env`:
- `VOICE_AGENT_API_TOKEN=voxdesk_secret_token_2026` (or change in Settings)
- `TTS_PROVIDER=silent` (for local testing without `FISH_API_KEY`)
- Optionally set `AUTH_JWT_SECRET`, `AUTH_REQUIRED=true`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `EXOTEL_WEBHOOK_SECRET`, `PLIVO_AUTH_TOKEN`.

Start app containers (`backend` + `frontend`):

```powershell
docker compose up -d --build --wait
```

Start optional Postgres+pgvector / Redis / ChromaDB infrastructure:

```powershell
docker compose --profile infra up -d
```

Open:
- Web Console: `http://localhost:3001`
- FastAPI Swagger Docs: `http://localhost:8088/docs`
- Legacy Browser Call Test: `http://localhost:8088/browser-call`
- Health Check: `http://localhost:8088/health`

## Local Python setup

```bash
cd backend
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
# Optional extras:
# python -m pip install -e '.[audio,postgres]'
cd ..
cp .env.example .env
uvicorn voice_agent.api:app --host 0.0.0.0 --port 8088
```

## API endpoints

| Method | Path | Auth / Role | Description |
|---|---|---|---|
| `GET` | `/health`, `/docs`, `/browser-call` | Public | Liveness, Swagger UI, standalone test page |
| `GET`, `POST` | `/webhooks/exotel/inbound` | HMAC sig (when secret set) | Exotel webhook (`?format=xml` for stream XML) |
| `GET`, `POST` | `/webhooks/plivo/inbound` | V2/V3 HMAC sig | Plivo webhook (`?format=xml` for stream XML) |
| `WS` | `/ws/telephony/exotel`, `/ws/telephony/plivo` | Stream protocol | Bidirectional PSTN media bridge |
| `POST` | `/auth/register`, `/auth/login` | Bootstrap / Admin / Public | JWT auth & initial admin bootstrap |
| `GET` | `/auth/me`, `/auth/users` | Authenticated / `admin` | Current principal & user listing |
| `PATCH` | `/auth/users/{id}` | `admin` | Update user role / active status |
| `GET` | `/runtime/info`, `/analytics` | `viewer`+ | Runtime metadata & live KPIs |
| `POST` | `/demo/seed` | `admin` | Idempotent sample policy seeding |
| `GET` | `/knowledge`, `/knowledge/search` | `viewer`+ | List/filter or semantic/vector KB search |
| `POST`, `PATCH` | `/knowledge`, `/knowledge/{id}` | `agent`+ | Add or update KB document |
| `DELETE` | `/knowledge/{id}` | `admin` | Delete KB document |
| `POST` | `/calls/turn`, `/calls/{id}/end` | `agent`+ | Multi-turn call handling & summary |
| `GET` | `/calls`, `/calls/{id}` | `viewer`+ | Call history & transcripts |
| `GET`, `PATCH` | `/tickets`, `/tickets/{id}` | `viewer`+ / `agent`+ | Filter & update tickets |
| `DELETE` | `/tickets/{id}` | `admin` | Delete ticket |
| `GET` | `/whatsapp/logs` | `viewer`+ | Dry-run / outbound WhatsApp outbox |
| `POST` | `/stt/transcribe`, `/stt/transcribe/upload` | `agent`+ | Base64 or multipart Faster-Whisper STT |
| `POST` | `/calls/voice-turn`, `/calls/voice-turn/upload` | `agent`+ | Audio → STT → Agent Turn pipeline |
| `POST` | `/tts/synthesize` | `agent`+ | Server-side TTS (`X-VoxDesk-TTS-Provider`) |

## Tests

```bash
cd backend
python -m pip install -e .
python -m unittest discover -s tests -v
```

38 unit tests cover auth/JWT/RBAC, CORS allowlist, rate limiting, Exotel/Plivo webhook signatures & XML, PSTN G.711 mu-law media bridge streaming, hybrid/Chroma/pgvector retrieval, Faster-Whisper STT endpoints (and graceful `503`), multi-turn ticket enrichment, legacy SQLite migrations, CRUD routes, analytics, WhatsApp outbox, TTS, and Ollama payload shape.

## Attribution and licensing

The maintainer confirmed publication rights for this application's source code. No root license file is currently present; no exclusive license is asserted over third-party adapters or assets.

Repository: [Gaurav598/VoxDesk-AI-Customer-Support-Voice-Agent](https://github.com/Gaurav598/VoxDesk-AI-Customer-Support-Voice-Agent)
