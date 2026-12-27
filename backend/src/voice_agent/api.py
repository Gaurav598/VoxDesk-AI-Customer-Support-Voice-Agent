import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response

from voice_agent.local_server import JsonRouter, browser_call_test_page, create_handler
from voice_agent.platform import PlatformService
from voice_agent.pstn_bridge import PSTNMediaBridge, PSTNStreamState
from voice_agent.security import RateLimiter, get_allowed_origins, resolve_principal
from voice_agent.storage import SQLiteStore
from voice_agent.stt import TranscriberProtocol, create_transcriber
from voice_agent.tts_engine import TTSEngine, create_tts_engine


def create_app(
    db_path: str | None = None,
    *,
    service: PlatformService | None = None,
    api_token: str | None = None,
    tts_engine: TTSEngine | None = None,
    transcriber: TranscriberProtocol | None = None,
    rate_limiter: RateLimiter | None = None,
    allowed_origins: list[str] | None = None,
) -> FastAPI:
    app = FastAPI(
        title="VoxDesk API",
        version="0.3.0",
        description="Production-ready AI customer support voice agent platform (REST + PSTN WebSockets + RBAC + Vector KB + STT).",
    )

    if service is None:
        if db_path:
            service = PlatformService.local(store=SQLiteStore(Path(db_path)))
        else:
            service = PlatformService.local()

    resolved_token = api_token if api_token is not None else os.getenv("VOICE_AGENT_API_TOKEN")
    resolved_tts = tts_engine or create_tts_engine()
    resolved_stt = transcriber or create_transcriber()
    resolved_rl = rate_limiter or RateLimiter.from_env()
    origins = allowed_origins if allowed_origins is not None else get_allowed_origins()

    router: JsonRouter = create_handler(
        service,
        api_token=resolved_token,
        tts_engine=resolved_tts,
        transcriber=resolved_stt,
        rate_limiter=resolved_rl,
        allowed_origins=origins,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials="*" not in origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Voice-Agent-Token", "Authorization"],
        expose_headers=["X-VoxDesk-TTS-Provider", "X-RateLimit-Limit", "X-RateLimit-Remaining", "Retry-After"],
    )

    # Multipart upload routes (before catch-all delegate)
    @app.post("/stt/transcribe/upload")
    async def stt_upload(
        request: Request,
        file: UploadFile = File(...),
        language: str = Form("unknown"),
    ) -> Response:
        auth_required = os.getenv("AUTH_REQUIRED", "false").lower() == "true"
        principal = resolve_principal(dict(request.headers), api_token=resolved_token, auth_required=auth_required)
        if not principal:
            return JSONResponse(status_code=401, content={"error": "unauthorized"})
        if not principal.has_permission("use:stt"):
            return JSONResponse(status_code=403, content={"error": "forbidden", "role": principal.role})
        audio_bytes = await file.read()
        suffix = Path(file.filename or "audio.wav").suffix or ".wav"
        try:
            text = resolved_stt.transcribe_bytes(audio_bytes, suffix=suffix, language=language)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except RuntimeError as error:
            return JSONResponse(status_code=503, content={"error": "stt_unavailable", "detail": str(error)})
        return JSONResponse(
            status_code=200,
            content={"text": text, "language": language, "provider": os.getenv("STT_PROVIDER", "faster_whisper")},
        )

    @app.post("/calls/voice-turn/upload")
    async def voice_turn_upload(
        request: Request,
        file: UploadFile = File(...),
        organization_id: str = Form("demo-org"),
        caller_phone: str = Form("browser-user"),
        language: str = Form("en-IN"),
        call_id: str | None = Form(None),
    ) -> Response:
        auth_required = os.getenv("AUTH_REQUIRED", "false").lower() == "true"
        principal = resolve_principal(dict(request.headers), api_token=resolved_token, auth_required=auth_required)
        if not principal:
            return JSONResponse(status_code=401, content={"error": "unauthorized"})
        if not principal.has_permission("use:stt"):
            return JSONResponse(status_code=403, content={"error": "forbidden", "role": principal.role})
        audio_bytes = await file.read()
        suffix = Path(file.filename or "audio.wav").suffix or ".wav"
        try:
            transcript = resolved_stt.transcribe_bytes(audio_bytes, suffix=suffix, language=language)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except RuntimeError as error:
            return JSONResponse(status_code=503, content={"error": "stt_unavailable", "detail": str(error)})
        if not transcript.strip():
            return JSONResponse(status_code=422, content={"error": "empty_transcript"})
        result = service.handle_support_turn(
            organization_id=organization_id,
            caller_phone=caller_phone,
            text=transcript,
            language=language,
            call_id=call_id or None,
        )
        result["transcript"] = transcript
        return JSONResponse(status_code=200, content=result)

    # Bidirectional PSTN Media Stream WebSockets (Exotel / Plivo)
    async def _serve_pstn_ws(websocket: WebSocket, provider: str) -> None:
        await websocket.accept()
        bridge = PSTNMediaBridge(
            service=service,
            transcriber=resolved_stt,
            tts_engine=resolved_tts,
            provider=provider,
        )
        state = PSTNStreamState(
            provider=provider,
            call_id=websocket.query_params.get("call_id", ""),
            organization_id=websocket.query_params.get("organization_id", "demo-org"),
            caller_phone=websocket.query_params.get("caller_phone", f"{provider}-caller"),
            language=websocket.query_params.get("language", "en-IN"),
        )
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    await websocket.send_json({"event": "error", "error": "invalid_json"})
                    continue
                if not isinstance(msg, dict):
                    await websocket.send_json({"event": "error", "error": "json_object_required"})
                    continue
                for out_msg in bridge.handle_event(state, msg):
                    await websocket.send_json(out_msg)
                if str(msg.get("event") or "").lower() == "stop":
                    break
        except WebSocketDisconnect:
            if state.call_id:
                service.end_call(state.call_id)

    @app.websocket("/ws/telephony/exotel")
    async def ws_exotel(websocket: WebSocket) -> None:
        await _serve_pstn_ws(websocket, "exotel")

    @app.websocket("/ws/telephony/plivo")
    async def ws_plivo(websocket: WebSocket) -> None:
        await _serve_pstn_ws(websocket, "plivo")

    # Unified HTTP route delegate (exact parity with JsonRouter)
    @app.get("/browser-call", response_class=HTMLResponse)
    async def browser_call() -> HTMLResponse:
        return HTMLResponse(content=browser_call_test_page())

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PATCH", "DELETE"])
    async def dispatch(full_path: str, request: Request) -> Response:
        path = f"/{full_path}"
        if request.url.query:
            path = f"{path}?{request.url.query}"
        payload: dict[str, Any] = {}
        if request.method in ("POST", "PATCH"):
            raw = await request.body()
            if raw:
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    return JSONResponse(status_code=400, content={"error": "invalid_json"})
                if not isinstance(parsed, dict):
                    return JSONResponse(status_code=400, content={"error": "json_object_required"})
                payload = parsed
        client_ip = request.client.host if request.client else "127.0.0.1"
        status, headers, body = router.handle_json(
            request.method,
            path,
            payload=payload,
            headers=dict(request.headers),
            client_ip=client_ip,
        )
        media_type = headers.pop("Content-Type", "application/json")
        return Response(content=body, status_code=status, headers=headers, media_type=media_type)

    app.state.service = service
    app.state.router = router
    return app


app = create_app()
