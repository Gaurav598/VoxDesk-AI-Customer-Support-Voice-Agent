import base64
import hashlib
import hmac
import os
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import urlencode
from xml.sax.saxutils import escape as xml_escape


@dataclass(frozen=True)
class InboundCallEvent:
    provider: str
    call_id: str
    organization_phone: str
    caller_phone: str


def verify_exotel_signature(
    *,
    payload_or_params: Mapping[str, str],
    signature_header: str | None,
    secret: str | None = None,
    dry_run: bool | None = None,
) -> bool:
    resolved_secret = (secret if secret is not None else os.getenv("EXOTEL_WEBHOOK_SECRET", "")).strip()
    is_dry_run = dry_run if dry_run is not None else (os.getenv("EXOTEL_DRY_RUN", "true").lower() != "false")
    if not resolved_secret:
        return is_dry_run
    if not signature_header:
        return False
    canonical = "&".join(f"{k}={payload_or_params[k]}" for k in sorted(payload_or_params))
    digest = hmac.new(resolved_secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    expected_b64 = base64.b64encode(
        hmac.new(resolved_secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).digest()
    ).decode("ascii")
    return hmac.compare_digest(signature_header.strip(), digest) or hmac.compare_digest(
        signature_header.strip(), expected_b64
    )


def verify_plivo_signature(
    *,
    url: str,
    params: Mapping[str, str],
    signature_header: str | None,
    auth_token: str | None = None,
    nonce: str | None = None,
    dry_run: bool | None = None,
) -> bool:
    resolved_token = (auth_token if auth_token is not None else os.getenv("PLIVO_AUTH_TOKEN", "")).strip()
    is_dry_run = dry_run if dry_run is not None else (os.getenv("PLIVO_DRY_RUN", "true").lower() != "false")
    if not resolved_token:
        return is_dry_run
    if not signature_header:
        return False
    if nonce:
        # Plivo V3 signature format: HMAC-SHA256(url + nonce (+ sorted k/v on POST))
        base = url + nonce
        if params:
            base += "".join(f"{k}{params[k]}" for k in sorted(params))
        digest = base64.b64encode(
            hmac.new(resolved_token.encode("utf-8"), base.encode("utf-8"), hashlib.sha256).digest()
        ).decode("ascii")
        return hmac.compare_digest(signature_header.strip(), digest)
    # Plivo V2 signature format: HMAC-SHA256(url + sorted_params)
    base_v2 = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    digest_v2 = base64.b64encode(
        hmac.new(resolved_token.encode("utf-8"), base_v2.encode("utf-8"), hashlib.sha256).digest()
    ).decode("ascii")
    return hmac.compare_digest(signature_header.strip(), digest_v2)


def build_stream_xml(*, provider: str, stream_url: str, call_id: str, organization_id: str = "demo-org") -> str:
    """Build Exotel/Plivo XML response instructing carrier to bridge bidirectional audio stream."""
    query = urlencode({"call_id": call_id, "organization_id": organization_id})
    full_url = f"{stream_url}{'&' if '?' in stream_url else '?'}{query}"
    escaped_url = xml_escape(full_url, {'"': "&quot;"})
    if provider == "plivo":
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response>"
            f'<Stream bidirectional="true" keepCallAlive="true" contentType="audio/x-mulaw;rate=8000">{escaped_url}</Stream>'
            "</Response>"
        )
    # Exotel Voicebot / Stream XML
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        "<Connect>"
        f'<Stream url="{escaped_url}" />'
        "</Connect>"
        "</Response>"
    )


class ExotelAdapter:
    def parse_inbound_call(self, payload: dict) -> InboundCallEvent:
        return InboundCallEvent(
            provider="exotel",
            call_id=str(payload.get("CallSid") or payload.get("call_sid") or payload["call_id"]),
            organization_phone=str(payload.get("To") or payload.get("CallTo") or payload.get("to") or ""),
            caller_phone=str(payload.get("From") or payload.get("CallFrom") or payload.get("from") or ""),
        )


class PlivoAdapter:
    def parse_inbound_call(self, payload: dict) -> InboundCallEvent:
        return InboundCallEvent(
            provider="plivo",
            call_id=str(payload.get("CallUUID") or payload.get("call_uuid") or payload["call_id"]),
            organization_phone=str(payload.get("To") or payload.get("to") or ""),
            caller_phone=str(payload.get("From") or payload.get("from") or ""),
        )
