import base64
import io
import math
import struct
import wave
from dataclasses import dataclass, field
from typing import Any

from voice_agent.platform import PlatformService
from voice_agent.stt import TranscriberProtocol
from voice_agent.tts_engine import TTSEngine


def ulaw_byte_to_linear(u_val: int) -> int:
    """ITU-T G.711 mu-law byte -> 16-bit signed linear PCM sample (pure stdlib)."""
    u_val = (~u_val) & 0xFF
    sign = u_val & 0x80
    exponent = (u_val >> 4) & 0x07
    mantissa = u_val & 0x0F
    sample = ((mantissa << 3) + 0x84) << exponent
    sample -= 0x84
    return -sample if sign else sample


def ulaw_to_pcm16(mulaw_bytes: bytes) -> bytes:
    samples = [ulaw_byte_to_linear(b) for b in mulaw_bytes]
    return struct.pack(f"<{len(samples)}h", *samples)


def linear_to_ulaw_byte(sample: int) -> int:
    bias = 0x84
    clip = 32635
    sign = 0x80 if sample < 0 else 0x00
    if sample < 0:
        sample = -sample
    if sample > clip:
        sample = clip
    sample += bias
    exponent = 7
    exp_mask = 0x4000
    while exponent > 0 and not (sample & exp_mask):
        exponent -= 1
        exp_mask >>= 1
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return (~(sign | (exponent << 4) | mantissa)) & 0xFF


def pcm16_to_ulaw(pcm_bytes: bytes) -> bytes:
    count = len(pcm_bytes) // 2
    if count == 0:
        return b""
    samples = struct.unpack(f"<{count}h", pcm_bytes[: count * 2])
    return bytes(linear_to_ulaw_byte(s) for s in samples)


def pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 8000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def pcm16_rms(pcm_bytes: bytes) -> float:
    count = len(pcm_bytes) // 2
    if count == 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", pcm_bytes[: count * 2])
    return math.sqrt(sum(s * s for s in samples) / count)


@dataclass
class PSTNStreamState:
    provider: str
    stream_sid: str = ""
    call_id: str = ""
    organization_id: str = "demo-org"
    caller_phone: str = "pstn-caller"
    language: str = "en-IN"
    sample_rate: int = 8000
    encoding: str = "mulaw"
    pcm_buffer: bytearray = field(default_factory=bytearray)
    silence_chunks: int = 0
    dtmf_digits: list[str] = field(default_factory=list)


class PSTNMediaBridge:
    """Handles bidirectional Exotel / Plivo media stream WebSocket protocol frames."""

    def __init__(
        self,
        service: PlatformService,
        transcriber: TranscriberProtocol | None = None,
        tts_engine: TTSEngine | None = None,
        provider: str = "exotel",
        silence_rms_threshold: float = 220.0,
        silence_chunks_to_flush: int = 15,
    ) -> None:
        self.service = service
        self.transcriber = transcriber
        self.tts_engine = tts_engine
        self.provider = provider
        self.silence_rms_threshold = silence_rms_threshold
        self.silence_chunks_to_flush = silence_chunks_to_flush

    def handle_event(self, state: PSTNStreamState, message: dict[str, Any]) -> list[dict[str, Any]]:
        event = str(message.get("event") or "").lower()
        if event == "connected":
            return [{"event": "connected_ack", "provider": self.provider}]

        if event == "start":
            start = message.get("start") or {}
            state.stream_sid = str(
                start.get("streamSid") or start.get("stream_sid") or start.get("streamId") or message.get("stream_sid") or ""
            )
            custom = start.get("customParameters") or start.get("custom_parameters") or {}
            state.call_id = str(
                start.get("callSid") or start.get("call_sid") or start.get("callId") or custom.get("call_id") or state.call_id
            )
            state.organization_id = str(custom.get("organization_id") or state.organization_id)
            state.caller_phone = str(custom.get("caller_phone") or start.get("from") or state.caller_phone)
            state.language = str(custom.get("language") or state.language)
            media_fmt = start.get("mediaFormat") or start.get("media_format") or {}
            if media_fmt.get("sampleRate"):
                state.sample_rate = int(media_fmt["sampleRate"])
            if media_fmt.get("encoding"):
                state.encoding = str(media_fmt["encoding"]).lower()
            return [
                {
                    "event": "started",
                    "provider": self.provider,
                    "stream_sid": state.stream_sid,
                    "call_id": state.call_id,
                }
            ]

        if event == "dtmf":
            digit = str((message.get("dtmf") or {}).get("digit") or "")
            if digit:
                state.dtmf_digits.append(digit)
            return [{"event": "dtmf_received", "digit": digit}]

        if event == "media":
            media = message.get("media") or {}
            payload_b64 = media.get("payload") or ""
            if not payload_b64:
                return []
            raw_chunk = base64.b64decode(payload_b64)
            pcm_chunk = ulaw_to_pcm16(raw_chunk) if "mulaw" in state.encoding or "ulaw" in state.encoding else raw_chunk
            state.pcm_buffer.extend(pcm_chunk)
            if pcm16_rms(pcm_chunk) < self.silence_rms_threshold:
                state.silence_chunks += 1
            else:
                state.silence_chunks = 0
            # Optional explicit transcript shortcut (useful for carrier-side STT or testing)
            if media.get("transcript"):
                state.pcm_buffer.clear()
                state.silence_chunks = 0
                return self._run_turn(state, str(media["transcript"]))
            if state.silence_chunks >= self.silence_chunks_to_flush and len(state.pcm_buffer) >= state.sample_rate:
                return self.flush_audio(state)
            return []

        if event == "transcript":
            text = str(message.get("text") or "").strip()
            if text:
                return self._run_turn(state, text)
            return []

        if event == "flush":
            return self.flush_audio(state)

        if event == "stop":
            responses = self.flush_audio(state) if state.pcm_buffer else []
            if state.call_id:
                self.service.end_call(state.call_id)
            responses.append({"event": "stopped", "call_id": state.call_id, "provider": self.provider})
            return responses

        return [{"event": "ignored", "reason": f"unsupported_event:{event}"}]

    def flush_audio(self, state: PSTNStreamState) -> list[dict[str, Any]]:
        if not state.pcm_buffer:
            return []
        wav_bytes = pcm16_to_wav(bytes(state.pcm_buffer), sample_rate=state.sample_rate)
        state.pcm_buffer.clear()
        state.silence_chunks = 0
        if not self.transcriber:
            return [{"event": "stt_unavailable", "bytes_received": len(wav_bytes)}]
        try:
            transcript = self.transcriber.transcribe_bytes(wav_bytes, suffix=".wav", language=state.language)
        except RuntimeError as error:
            return [{"event": "stt_error", "error": str(error)}]
        if not transcript.strip():
            return []
        return self._run_turn(state, transcript.strip())

    def _run_turn(self, state: PSTNStreamState, text: str) -> list[dict[str, Any]]:
        result = self.service.handle_support_turn(
            organization_id=state.organization_id,
            caller_phone=state.caller_phone,
            text=text,
            language=state.language,
            call_id=state.call_id or None,
        )
        state.call_id = result["call_id"]
        outbound: list[dict[str, Any]] = [
            {
                "event": "turn_result",
                "call_id": result["call_id"],
                "transcript": text,
                "reply": result["reply"],
                "intent": result["intent"],
                "ticket_id": result["ticket_id"],
                "actions": result["actions"],
            }
        ]
        if self.tts_engine:
            audio = self.tts_engine.synthesize(result["reply"], result["language"] or state.language)
            outbound.append(
                {
                    "event": "media",
                    "stream_sid": state.stream_sid,
                    "media": {
                        "content_type": audio.content_type,
                        "payload": base64.b64encode(audio.data).decode("ascii"),
                    },
                }
            )
        return outbound
