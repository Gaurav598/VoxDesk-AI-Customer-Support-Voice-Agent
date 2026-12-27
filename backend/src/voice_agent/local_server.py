import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from voice_agent.platform import PlatformService
from voice_agent.storage import SQLiteStore
from voice_agent.tts_engine import TTSEngine, active_tts_provider_name, create_tts_engine

MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB


class JsonRouter:
    def __init__(
        self,
        service: PlatformService,
        api_token: str | None = None,
        tts_engine: TTSEngine | None = None,
    ) -> None:
        self.service = service
        self.api_token = api_token
        self.tts_engine = tts_engine or create_tts_engine()

    def handle_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict, str | bytes]:
        payload = payload or {}
        headers = headers or {}
        parsed_path = urlparse(path)
        route_path = parsed_path.path.rstrip("/") or "/"
        query = parse_qs(parsed_path.query)

        def qparam(name: str) -> str | None:
            values = query.get(name)
            return values[-1].strip() if values and values[-1].strip() else None

        if method == "GET" and route_path == "/health":
            return self._json(200, {"status": "ok"})
        if method == "GET" and route_path == "/browser-call":
            return (
                200,
                {"Content-Type": "text/html; charset=utf-8"},
                browser_call_test_page(),
            )
        if method in ("GET", "POST") and route_path == "/webhooks/exotel/inbound":
            params = {key: values[-1] for key, values in query.items()}
            if method == "POST" and isinstance(payload, dict):
                params.update(payload)
            print("Exotel inbound webhook received")
            return self._json(
                200,
                {
                    "status": "exotel_inbound_received",
                    "call_sid": params.get("CallSid") or params.get("call_sid"),
                    "from": params.get("CallFrom") or params.get("From") or params.get("from"),
                    "to": params.get("CallTo") or params.get("To") or params.get("to"),
                },
            )
        if not self._authorized(headers):
            return self._json(401, {"error": "unauthorized"})

        try:
            if method == "GET" and route_path == "/runtime/info":
                provider_name = active_tts_provider_name(self.tts_engine)
                return self._json(200, self.service.runtime_info(tts_provider=provider_name))

            if method == "GET" and route_path == "/analytics":
                return self._json(200, self.service.get_analytics(qparam("organization_id")))

            if method == "POST" and route_path == "/demo/seed":
                org_id = str(payload.get("organization_id") or "demo-org").strip() or "demo-org"
                return self._json(200, self.service.seed_demo_knowledge(org_id))

            # ── Knowledge CRUD ──
            if method == "POST" and route_path == "/knowledge":
                org_id = self._required_str(payload, "organization_id")
                text = self._required_str(payload, "text")
                title = str(payload["title"]).strip() if payload.get("title") else None
                category = str(payload.get("category") or "general").strip() or "general"
                return self._json(200, self.service.add_knowledge(org_id, text, title=title, category=category))

            if method == "GET" and route_path == "/knowledge":
                return self._json(
                    200,
                    {"knowledge": self.service.list_knowledge(qparam("organization_id"), query=qparam("q"))},
                )

            if route_path.startswith("/knowledge/"):
                doc_id = route_path.split("/", 2)[2]
                if method == "PATCH":
                    updated = self.service.update_knowledge(
                        doc_id,
                        text=payload["text"] if "text" in payload and payload["text"] is not None else None,
                        title=payload["title"] if "title" in payload else None,
                        category=payload["category"] if "category" in payload and payload["category"] is not None else None,
                    )
                    if not updated:
                        return self._json(404, {"error": "knowledge_not_found"})
                    return self._json(200, updated)
                if method == "DELETE":
                    if not self.service.delete_knowledge(doc_id):
                        return self._json(404, {"error": "knowledge_not_found"})
                    return self._json(200, {"status": "deleted", "id": doc_id})

            # ── Calls ──
            if method == "POST" and route_path == "/calls/turn":
                org_id = self._required_str(payload, "organization_id")
                caller_phone = self._required_str(payload, "caller_phone")
                text = self._required_str(payload, "text")
                language = str(payload.get("language") or "unknown").strip() or "unknown"
                call_id = str(payload["call_id"]).strip() if payload.get("call_id") else None
                return self._json(
                    200,
                    self.service.handle_support_turn(
                        organization_id=org_id,
                        caller_phone=caller_phone,
                        text=text,
                        language=language,
                        call_id=call_id,
                    ),
                )

            if method == "GET" and route_path == "/calls":
                return self._json(200, {"calls": self.service.list_calls(qparam("organization_id"))})

            if route_path.startswith("/calls/"):
                parts = route_path.split("/")
                call_id = parts[2] if len(parts) > 2 else ""
                if method == "POST" and len(parts) == 4 and parts[3] == "end":
                    ended = self.service.end_call(call_id)
                    if not ended:
                        return self._json(404, {"error": "call_not_found"})
                    return self._json(200, ended)
                if method == "GET" and len(parts) == 3 and call_id:
                    call = self.service.get_call(call_id)
                    if not call:
                        return self._json(404, {"error": "call_not_found"})
                    return self._json(200, call)

            # ── Tickets CRUD ──
            if method == "GET" and route_path == "/tickets":
                return self._json(
                    200,
                    {
                        "tickets": self.service.list_tickets(
                            organization_id=qparam("organization_id"),
                            status=qparam("status"),
                            priority=qparam("priority"),
                            query=qparam("q"),
                        )
                    },
                )

            if route_path.startswith("/tickets/"):
                ticket_id = route_path.split("/", 2)[2]
                if method == "PATCH":
                    updated = self.service.update_ticket(
                        ticket_id,
                        status=payload.get("status"),
                        priority=payload.get("priority"),
                        title=payload.get("title"),
                        description=payload.get("description"),
                    )
                    if not updated:
                        return self._json(404, {"error": "ticket_not_found"})
                    return self._json(200, updated)
                if method == "DELETE":
                    if not self.service.delete_ticket(ticket_id):
                        return self._json(404, {"error": "ticket_not_found"})
                    return self._json(200, {"status": "deleted", "id": ticket_id})

            # ── WhatsApp audit log ──
            if method == "GET" and route_path == "/whatsapp/logs":
                return self._json(200, {"messages": self.service.list_whatsapp_messages(qparam("organization_id"))})

            # ── TTS ──
            if method == "POST" and route_path == "/tts/synthesize":
                text = self._required_str(payload, "text")
                language = str(payload.get("language") or "en-IN").strip() or "en-IN"
                audio = self.tts_engine.synthesize(text=text, language=language)
                provider_name = active_tts_provider_name(self.tts_engine)
                return (
                    200,
                    {
                        "Content-Type": audio.content_type,
                        "X-VoxDesk-TTS-Provider": provider_name,
                    },
                    audio.data,
                )

        except ValueError as error:
            return self._json(400, {"error": str(error)})
        except Exception as error:
            print(f"Unhandled error on {method} {route_path}: {type(error).__name__}: {error}")
            return self._json(500, {"error": "internal_server_error", "detail": str(error)})

        return self._json(404, {"error": "not_found", "path": path})

    def _required_str(self, payload: dict[str, Any], key: str) -> str:
        value = payload.get(key)
        if value is None or not str(value).strip():
            raise ValueError(f"Field '{key}' is required.")
        return str(value).strip()

    def _authorized(self, headers: dict[str, str]) -> bool:
        if not self.api_token:
            return True
        provided = ""
        for name, value in headers.items():
            if name.lower() == "x-voice-agent-token":
                provided = value
                break
        return hmac.compare_digest(provided, self.api_token)

    def _json(self, status: int, body: dict) -> tuple[int, dict, str]:
        return status, {"Content-Type": "application/json"}, json.dumps(body)


def create_handler(
    service: PlatformService,
    api_token: str | None = None,
    tts_engine: TTSEngine | None = None,
) -> JsonRouter:
    return JsonRouter(service, api_token=api_token, tts_engine=tts_engine)


def browser_call_test_page() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>VoxDesk Browser Call Test</title>
  <style>
    :root { color-scheme: dark; font-family: Inter, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    body { margin: 0; background: #070707; color: #f4f4f5; }
    main { max-width: 880px; margin: 0 auto; padding: 40px 20px; }
    .card { background: #151515; border: 1px solid #2b2b2b; border-radius: 18px; padding: 24px; box-shadow: 0 20px 50px rgba(0,0,0,.35); }
    h1 { margin: 0 0 10px; font-size: 30px; }
    p { color: #b9b9c0; line-height: 1.55; }
    label { display: block; margin-top: 18px; color: #d4d4d8; font-size: 14px; }
    input, textarea { width: 100%; box-sizing: border-box; margin-top: 8px; padding: 12px 14px; border: 1px solid #3f3f46; border-radius: 12px; background: #0b0b0b; color: white; font-size: 15px; }
    textarea { min-height: 96px; resize: vertical; }
    .row { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 18px; }
    .inline { display: flex; align-items: center; gap: 10px; margin-top: 18px; color: #d4d4d8; }
    button { border: 0; border-radius: 999px; padding: 12px 18px; background: #fafafa; color: #050505; font-weight: 800; cursor: pointer; }
    button.secondary { background: #27272a; color: #fff; }
    button:disabled { opacity: .45; cursor: not-allowed; }
    select { width: 100%; box-sizing: border-box; margin-top: 8px; padding: 12px 14px; border: 1px solid #3f3f46; border-radius: 12px; background: #0b0b0b; color: white; font-size: 15px; }
    .status { margin-top: 18px; padding: 12px 14px; border-radius: 12px; background: #202020; color: #d4d4d8; }
    .turns { margin-top: 20px; display: grid; gap: 12px; }
    .bubble { padding: 14px 16px; border-radius: 14px; background: #222; }
    .bubble.user { background: #17365d; }
    .bubble.agent { background: #1d3b2a; }
    .meta { font-size: 12px; color: #a1a1aa; margin-bottom: 6px; text-transform: uppercase; letter-spacing: .08em; }
  </style>
</head>
<body>
  <main>
    <section class="card">
      <h1>VoxDesk Browser Call Test</h1>
      <p>This is the local browser version of the phone-call loop: speak → browser STT → backend agent → browser TTS. Use Chrome/Safari with microphone permission.</p>

      <label>API token from .env / VOICE_AGENT_API_TOKEN</label>
      <input id="token" type="password" autocomplete="off" placeholder="Paste token once for local protected endpoints" />

      <label>Organization ID</label>
      <input id="organizationId" value="demo-org" />

      <label>Your phone / caller label</label>
      <input id="callerPhone" value="browser-user" />

      <label>Call language</label>
      <select id="languageSelect">
        <option value="en-IN">English India</option>
        <option value="hi-IN">Hindi India</option>
        <option value="te-IN">Telugu India</option>
      </select>

      <label>Transcript</label>
      <textarea id="transcript" placeholder="Click Start talking, or type here and Send."></textarea>

      <p><strong>Voice:</strong> server-side neural TTS. Browser TTS is disabled.</p>

      <label class="inline">
        <input id="liveMode" type="checkbox" checked style="width:auto; margin:0;" />
        Live conversation mode
      </label>

      <div class="row">
        <button id="startBtn">Start live call</button>
        <button id="stopBtn" class="secondary" disabled>Stop</button>
        <button id="sendBtn" class="secondary">Send typed text</button>
        <button id="clearBtn" class="secondary">Clear</button>
      </div>

      <div id="status" class="status">Ready.</div>
      <div id="turns" class="turns"></div>
    </section>
  </main>

  <script>
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    const startBtn = document.getElementById("startBtn");
    const stopBtn = document.getElementById("stopBtn");
    const sendBtn = document.getElementById("sendBtn");
    const clearBtn = document.getElementById("clearBtn");
    const transcript = document.getElementById("transcript");
    const token = document.getElementById("token");
    const organizationId = document.getElementById("organizationId");
    const callerPhone = document.getElementById("callerPhone");
    const languageSelect = document.getElementById("languageSelect");
    const liveMode = document.getElementById("liveMode");
    const statusBox = document.getElementById("status");
    const turns = document.getElementById("turns");
    let recognition = null;
    let callActive = false;
    let agentSpeaking = false;
    let sending = false;
    let lastFinalTranscript = "";
    let currentAudio = null;

    function setStatus(text) { statusBox.textContent = text; }
    function addTurn(who, text) {
      const node = document.createElement("div");
      node.className = "bubble " + who;
      node.innerHTML = `<div class="meta">${who}</div><div></div>`;
      node.querySelector("div:last-child").textContent = text;
      turns.prepend(node);
    }
    function selectedLanguage() {
      return languageSelect.value || "en-IN";
    }
    async function speak(text) {
      if (currentAudio) {
        currentAudio.pause();
        currentAudio = null;
      }
      agentSpeaking = true;
      stopListeningOnly();
      setStatus("Generating human-like voice...");
      try {
        const response = await fetch("/tts/synthesize", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Voice-Agent-Token": token.value.trim()
          },
          body: JSON.stringify({
            text,
            language: selectedLanguage()
          })
        });
        if (!response.ok) {
          const error = await response.text();
          throw new Error(error || `TTS failed with ${response.status}`);
        }
        const audioBlob = await response.blob();
        const audioUrl = URL.createObjectURL(audioBlob);
        const audio = new Audio(audioUrl);
        currentAudio = audio;
        audio.onended = () => {
          URL.revokeObjectURL(audioUrl);
          agentSpeaking = false;
          currentAudio = null;
          restartListeningAfterAgent();
        };
        audio.onerror = () => {
          URL.revokeObjectURL(audioUrl);
          agentSpeaking = false;
          currentAudio = null;
          setStatus("Audio playback failed.");
          restartListeningAfterAgent();
        };
        await audio.play();
      } catch (error) {
        console.error(error);
        setStatus("TTS error: " + error.message);
        agentSpeaking = false;
        restartListeningAfterAgent();
      }
    }
    function restartListeningAfterAgent() {
      if (callActive && liveMode.checked && recognition && !sending) {
        scheduleListeningRestart(350);
      }
    }
    function scheduleListeningRestart(delayMs = 250) {
      if (!callActive || !liveMode.checked || !recognition) return;
      setTimeout(() => {
        if (callActive && liveMode.checked && !agentSpeaking && !sending) {
          startListeningOnly();
        }
      }, delayMs);
    }
    function startListeningOnly() {
      if (!recognition || agentSpeaking || sending) return;
      recognition.lang = selectedLanguage();
      try {
        recognition.start();
      } catch (_error) {
        // Browser throws if recognition is already running. That is safe.
      }
    }
    function stopListeningOnly() {
      if (!recognition) return;
      try {
        recognition.stop();
      } catch (_error) {
        // Stop is best-effort; browser APIs vary.
      }
    }
    async function sendText(text) {
      const clean = text.trim();
      if (!clean || sending) return;
      if (!token.value.trim()) {
        setStatus("Paste VOICE_AGENT_API_TOKEN first.");
        return;
      }
      sending = true;
      addTurn("user", clean);
      setStatus("Thinking...");
      try {
        const response = await fetch("/calls/turn", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Voice-Agent-Token": token.value.trim()
          },
          body: JSON.stringify({
            organization_id: organizationId.value.trim() || "demo-org",
            caller_phone: callerPhone.value.trim() || "browser-user",
            text: clean,
            language: selectedLanguage()
          })
        });
        const data = await response.json();
        if (!response.ok) {
          setStatus(`Backend error ${response.status}: ${data.error || "unknown"}`);
          return;
        }
        addTurn("agent", data.reply);
        setStatus(`Agent replied. Intent: ${data.intent}; Status: ${data.status}; Ticket: ${data.ticket_id || "none"}`);
        speak(data.reply);
      } finally {
        sending = false;
        if (callActive && liveMode.checked && !agentSpeaking) {
          scheduleListeningRestart(300);
        }
      }
    }

    if (!SpeechRecognition) {
      startBtn.disabled = true;
      setStatus("Speech recognition is not available in this browser. Type text and click Send typed text.");
    } else {
      recognition = new SpeechRecognition();
      recognition.lang = selectedLanguage();
      recognition.interimResults = true;
      recognition.continuous = true;
      recognition.onstart = () => {
        startBtn.disabled = true;
        stopBtn.disabled = false;
        setStatus(agentSpeaking ? "Agent speaking..." : "Listening...");
      };
      recognition.onend = () => {
        if (callActive && liveMode.checked && !agentSpeaking && !sending) {
          setStatus("Listening paused; restarting...");
          scheduleListeningRestart(250);
          return;
        }
        startBtn.disabled = callActive;
        stopBtn.disabled = !callActive;
        if (!callActive) setStatus("Stopped.");
      };
      recognition.onerror = (event) => setStatus("Mic/STT error: " + event.error);
      recognition.onresult = (event) => {
        const text = Array.from(event.results)
          .slice(event.resultIndex)
          .map(result => result[0].transcript)
          .join(" ");
        transcript.value = text;
        const latest = event.results[event.results.length - 1];
        if (latest.isFinal) {
          const finalText = latest[0].transcript.trim();
          if (finalText && finalText !== lastFinalTranscript) {
            lastFinalTranscript = finalText;
            stopListeningOnly();
            sendText(finalText);
          }
        }
      };
    }

    startBtn.onclick = () => {
      callActive = true;
      lastFinalTranscript = "";
      setStatus("Starting live conversation...");
      startListeningOnly();
    };
    stopBtn.onclick = () => {
      callActive = false;
      if (currentAudio) {
        currentAudio.pause();
        currentAudio = null;
      }
      agentSpeaking = false;
      stopListeningOnly();
    };
    sendBtn.onclick = () => sendText(transcript.value);
    clearBtn.onclick = () => {
      transcript.value = "";
      turns.innerHTML = "";
      lastFinalTranscript = "";
      setStatus("Ready.");
    };
  </script>
</body>
</html>"""


def make_request_handler(router: JsonRouter):
    class RequestHandler(BaseHTTPRequestHandler):
        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._send_cors_headers()
            self.end_headers()

        def do_GET(self) -> None:
            self._handle({})

        def do_POST(self) -> None:
            self._handle_with_body()

        def do_PATCH(self) -> None:
            self._handle_with_body()

        def do_DELETE(self) -> None:
            self._handle({})

        def _send_cors_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Voice-Agent-Token, Authorization")
            self.send_header("Access-Control-Expose-Headers", "X-VoxDesk-TTS-Provider")

        def _handle_with_body(self) -> None:
            raw_length = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_length)
            except ValueError:
                self._write_raw(400, {"Content-Type": "application/json"}, json.dumps({"error": "invalid_content_length"}))
                return
            if length < 0 or length > MAX_BODY_BYTES:
                self._write_raw(413, {"Content-Type": "application/json"}, json.dumps({"error": "payload_too_large"}))
                return
            if length == 0:
                self._handle({})
                return
            raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw_body)
            except json.JSONDecodeError:
                self._write_raw(400, {"Content-Type": "application/json"}, json.dumps({"error": "invalid_json"}))
                return
            if not isinstance(payload, dict):
                self._write_raw(400, {"Content-Type": "application/json"}, json.dumps({"error": "json_object_required"}))
                return
            self._handle(payload)

        def _handle(self, payload: dict) -> None:
            request_headers = {name: value for name, value in self.headers.items()}
            status, headers, body = router.handle_json(self.command, self.path, payload, request_headers)
            self._write_raw(status, headers, body)

        def _write_raw(self, status: int, headers: dict, body: str | bytes) -> None:
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(status)
            self._send_cors_headers()
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:
            return

    return RequestHandler


def run(
    host: str | None = None,
    port: int | None = None,
    db_path: str | None = None,
) -> None:
    host = host or os.getenv("HOST", "0.0.0.0")
    port = port or int(os.getenv("PORT", "8088"))
    db_path = db_path or os.getenv("DATABASE_PATH") or os.getenv("VOICE_AGENT_DB_PATH") or "data/voice_agent.db"
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    service = PlatformService.local(store=SQLiteStore(Path(db_path)))
    router = create_handler(service, api_token=os.getenv("VOICE_AGENT_API_TOKEN"))
    server = ThreadingHTTPServer((host, port), make_request_handler(router))
    print(f"VoxDesk local API running on http://{host}:{port}")
    serve_until_stopped(server)


def serve_until_stopped(server: ThreadingHTTPServer, announce: bool = True) -> None:
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if announce:
            print("\nVoxDesk local API stopped")
    finally:
        server.server_close()
