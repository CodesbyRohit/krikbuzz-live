"""Authentication, password hashing, token lifecycle, CORS, Origin & security headers."""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import time
from dataclasses import dataclass
from typing import Optional, Tuple

from aiohttp import web
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from .config import Settings

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
SAFE_NAME_RE = re.compile(r"^[\w .,'\-()]+$", re.UNICODE)

# Argon2id tuned for responsive local & production auth without blocking the event loop
_PH = PasswordHasher(
    time_cost=2,
    memory_cost=32768,  # 32 MiB
    parallelism=1,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

# Precomputed dummy hash to mitigate user-enumeration timing attacks
_DUMMY_HASH = _PH.hash("krikbuzz-dummy-timing-guard-value")


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str = "error", extra: Optional[dict] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.extra = extra or {}


def check(condition: bool, status: int = 400, message: str = "Invalid request", code: str = "bad_request") -> None:
    if not condition:
        raise ApiError(status, message, code)


def digest_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def validate_email(raw: object) -> str:
    check(isinstance(raw, str), 400, "Email is required", "invalid_email")
    email = raw.strip().lower()  # type: ignore[union-attr]
    check(3 <= len(email) <= 254 and bool(EMAIL_RE.fullmatch(email)), 400, "Enter a valid email address", "invalid_email")
    return email


def validate_password(raw: object, *, is_signup: bool) -> str:
    check(isinstance(raw, str), 400, "Password is required", "invalid_password")
    pwd = raw  # type: ignore[assignment]
    check(1 <= len(pwd) <= 256, 400, "Invalid password length", "invalid_password")
    if is_signup:
        check(len(pwd) >= 8, 400, "Use at least eight characters", "weak_password")
    return pwd


def validate_name(raw: object) -> str:
    check(isinstance(raw, str), 400, "Name is required", "invalid_name")
    name = " ".join(raw.strip().split())  # type: ignore[union-attr]
    check(1 <= len(name) <= 40, 400, "Name must be 1 to 40 characters", "invalid_name")
    check(not re.search(r"[<>\x00-\x1f]", name), 400, "Name contains invalid characters", "invalid_name")
    return name


def hash_password_sync(password: str) -> str:
    return _PH.hash(password)


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(hash_password_sync, password)


def verify_password_sync(
    password: str,
    stored_hash: object,
    algo: str = "argon2id",
    legacy_salt: Optional[bytes] = None,
) -> Tuple[bool, bool]:
    """Verify password. Returns (is_valid, needs_rehash)."""
    if stored_hash is None:
        try:
            _PH.verify(_DUMMY_HASH, password)
        except Exception:
            pass
        return False, False

    if algo == "scrypt" or isinstance(stored_hash, (bytes, bytearray, memoryview)):
        if legacy_salt is None:
            return False, False
        raw_expected = bytes(stored_hash)  # type: ignore[arg-type]
        raw_salt = bytes(legacy_salt)
        computed = hashlib.scrypt(password.encode("utf-8"), salt=raw_salt, n=16384, r=8, p=1)
        ok = secrets.compare_digest(computed, raw_expected)
        return ok, ok  # Rehash legacy scrypt into Argon2id on login

    hash_str = str(stored_hash)
    if not hash_str.startswith("$argon2"):
        return False, False
    try:
        _PH.verify(hash_str, password)
        return True, _PH.check_needs_rehash(hash_str)
    except (VerifyMismatchError, InvalidHashError):
        return False, False


async def verify_password(
    password: str,
    stored_hash: object,
    algo: str = "argon2id",
    legacy_salt: Optional[bytes] = None,
) -> Tuple[bool, bool]:
    return await asyncio.to_thread(verify_password_sync, password, stored_hash, algo, legacy_salt)


def extract_bearer_token(req: web.Request) -> Optional[str]:
    header = req.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    token = header[7:].strip()
    if not token or len(token) > 512:
        return None
    return token


def get_client_ip(req: web.Request, settings: Settings) -> str:
    if settings.trust_proxy_headers:
        xff = req.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if xff:
            return xff[:64]
        xri = req.headers.get("X-Real-IP", "").strip()
        if xri:
            return xri[:64]
    return (req.remote or "unknown")[:64]


def _host_origin(req: web.Request, settings: Settings) -> str:
    scheme = req.headers.get("X-Forwarded-Proto", req.scheme) if settings.trust_proxy_headers else req.scheme
    return f"{scheme}://{req.host}".rstrip("/").lower()


def is_origin_allowed(origin: Optional[str], req: web.Request, settings: Settings) -> bool:
    """Validate HTTP CORS / WebSocket Origin header against same-origin + allowlist."""
    if not origin:
        # Non-browser clients (curl, load tests, mobile native) omit Origin.
        return True
    norm = origin.strip().rstrip("/").lower()
    if norm == _host_origin(req, settings):
        return True
    allowlist = {o.lower() for o in settings.allowed_origins}
    if norm in allowlist:
        return True
    if not settings.is_production:
        if re.fullmatch(r"https?://(localhost|127\.0\.0\.1|\[\:\:1\])(:\d+)?", norm):
            return True
    return False


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "microphone=(self), geolocation=(), camera=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "font-src 'self'; "
        "connect-src 'self' ws: wss:; "
        "manifest-src 'self'; "
        "worker-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    ),
}


def apply_security_headers(resp: web.StreamResponse, req: web.Request, settings: Settings) -> None:
    if isinstance(resp, web.WebSocketResponse):
        return
    for k, v in SECURITY_HEADERS.items():
        if k not in resp.headers:
            resp.headers[k] = v
    if settings.is_production and (
        req.scheme == "https" or req.headers.get("X-Forwarded-Proto") == "https"
    ):
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    origin = req.headers.get("Origin")
    if origin and is_origin_allowed(origin, req, settings):
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, X-Client-Request-Id"
        resp.headers["Access-Control-Max-Age"] = "600"


@dataclass
class AuthUser:
    email: str
    user_id: str
    name: str
    role: str
    token_hash: str
