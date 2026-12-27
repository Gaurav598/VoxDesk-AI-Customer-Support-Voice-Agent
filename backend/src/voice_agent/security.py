import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

VALID_ROLES = ("admin", "agent", "viewer")

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": {
        "read:runtime",
        "read:analytics",
        "read:knowledge",
        "read:calls",
        "read:tickets",
        "read:whatsapp",
    },
    "agent": {
        "read:runtime",
        "read:analytics",
        "read:knowledge",
        "write:knowledge",
        "read:calls",
        "write:calls",
        "read:tickets",
        "write:tickets",
        "read:whatsapp",
        "use:stt",
        "use:tts",
    },
    "admin": {
        "read:runtime",
        "read:analytics",
        "read:knowledge",
        "write:knowledge",
        "delete:knowledge",
        "read:calls",
        "write:calls",
        "read:tickets",
        "write:tickets",
        "delete:tickets",
        "read:whatsapp",
        "use:stt",
        "use:tts",
        "admin:users",
        "admin:seed",
    },
}

_EPHEMERAL_SECRET = secrets.token_urlsafe(32)


def get_jwt_secret() -> str:
    env_secret = os.getenv("AUTH_JWT_SECRET", "").strip()
    return env_secret if env_secret else _EPHEMERAL_SECRET


def get_jwt_ttl_seconds() -> int:
    try:
        return max(300, int(os.getenv("AUTH_JWT_TTL_SECONDS", "86400")))
    except ValueError:
        return 86400


def hash_password(password: str, *, iterations: int = 200_000) -> str:
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, raw_iters, raw_salt, raw_digest = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(raw_iters)
        salt = base64.b64decode(raw_salt.encode())
        expected = base64.b64decode(raw_digest.encode())
    except Exception:
        return False
    computed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(computed, expected)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))


def create_access_token(
    *,
    user_id: str,
    email: str,
    organization_id: str,
    role: str,
    secret: str | None = None,
    ttl_seconds: int | None = None,
) -> str:
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role: {role}")
    now = int(time.time())
    ttl = ttl_seconds if ttl_seconds is not None else get_jwt_ttl_seconds()
    signing_key = (secret or get_jwt_secret()).encode("utf-8")
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user_id,
        "email": email,
        "org_id": organization_id,
        "role": role,
        "iat": now,
        "exp": now + ttl,
    }
    signing_input = f"{_b64url_encode(json.dumps(header, separators=(',', ':')).encode())}.{_b64url_encode(json.dumps(payload, separators=(',', ':')).encode())}"
    signature = hmac.new(signing_key, signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(signature)}"


def verify_access_token(token: str, secret: str | None = None) -> dict[str, Any] | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    header_b64, payload_b64, sig_b64 = parts
    signing_key = (secret or get_jwt_secret()).encode("utf-8")
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(signing_key, signing_input, hashlib.sha256).digest()
    try:
        actual_sig = _b64url_decode(sig_b64)
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception:
        return None
    if header.get("alg") != "HS256":
        return None
    if not hmac.compare_digest(actual_sig, expected_sig):
        return None
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or int(time.time()) >= int(exp):
        return None
    if payload.get("role") not in VALID_ROLES:
        return None
    return payload


@dataclass(frozen=True)
class Principal:
    user_id: str
    email: str
    organization_id: str
    role: str
    auth_type: str  # "jwt" | "api_token" | "anonymous"

    def has_permission(self, permission: str) -> bool:
        return permission in ROLE_PERMISSIONS.get(self.role, set())


def resolve_principal(
    headers: dict[str, str],
    *,
    api_token: str | None = None,
    jwt_secret: str | None = None,
    auth_required: bool = False,
) -> Principal | None:
    lowered = {k.lower(): v for k, v in headers.items()}

    auth_header = lowered.get("authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        bearer = auth_header[7:].strip()
        claims = verify_access_token(bearer, secret=jwt_secret)
        if not claims:
            return None
        return Principal(
            user_id=str(claims["sub"]),
            email=str(claims.get("email", "")),
            organization_id=str(claims.get("org_id", "")),
            role=str(claims["role"]),
            auth_type="jwt",
        )

    provided_token = lowered.get("x-voice-agent-token", "")
    if api_token:
        if provided_token and hmac.compare_digest(provided_token, api_token):
            return Principal(
                user_id="service-token",
                email="service@voxdesk.local",
                organization_id="*",
                role="admin",
                auth_type="api_token",
            )
        return None

    if auth_required:
        return None

    return Principal(
        user_id="local-dev",
        email="local@voxdesk.local",
        organization_id="*",
        role="admin",
        auth_type="anonymous",
    )


def get_allowed_origins() -> list[str]:
    raw = os.getenv(
        "CORS_ALLOWED_ORIGINS",
        "http://localhost:3001,http://127.0.0.1:3001,http://localhost:8088,http://127.0.0.1:8088",
    ).strip()
    if not raw:
        return []
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def cors_origin_header(request_origin: str | None, allowed_origins: list[str] | None = None) -> tuple[str | None, bool]:
    """Return (Access-Control-Allow-Origin value or None, add_vary_origin)."""
    origins = allowed_origins if allowed_origins is not None else get_allowed_origins()
    if "*" in origins:
        return "*", False
    if not request_origin:
        return None, True
    if request_origin in origins:
        return request_origin, True
    return None, True


class RateLimiter:
    """Thread-safe sliding-window rate limiter keyed by (client_key, bucket)."""

    def __init__(self, max_requests: int = 120, window_seconds: int = 60) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(1, int(window_seconds))
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, *, prefix: str = "RATE_LIMIT", default_max: int = 120, default_window: int = 60) -> "RateLimiter":
        try:
            max_req = int(os.getenv(f"{prefix}_REQUESTS", str(default_max)))
        except ValueError:
            max_req = default_max
        try:
            window = int(os.getenv(f"{prefix}_WINDOW_SECONDS", str(default_window)))
        except ValueError:
            window = default_window
        return cls(max_requests=max_req, window_seconds=window)

    def check(self, key: str, *, max_requests: int | None = None) -> tuple[bool, int, int]:
        """Return (allowed, remaining, retry_after_seconds)."""
        limit = max_requests if max_requests is not None else self.max_requests
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            timestamps = [ts for ts in self._hits.get(key, []) if ts > cutoff]
            if len(timestamps) >= limit:
                retry_after = max(1, int(self.window_seconds - (now - timestamps[0])) + 1)
                self._hits[key] = timestamps
                return False, 0, retry_after
            timestamps.append(now)
            self._hits[key] = timestamps
            remaining = max(0, limit - len(timestamps))
            return True, remaining, 0
