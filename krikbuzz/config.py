"""Validated environment configuration (zero hardcoded secrets)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Tuple

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
except ImportError:
    pass


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int, minimum: int = 0, maximum: int = 10_000_000) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    val = int(raw.strip())
    if not (minimum <= val <= maximum):
        raise ValueError(f"{name}={val} out of valid range [{minimum}, {maximum}]")
    return val


def _float_env(name: str, default: float, minimum: float = 0.0, maximum: float = 3600.0) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    val = float(raw.strip())
    if not (minimum <= val <= maximum):
        raise ValueError(f"{name}={val} out of valid range [{minimum}, {maximum}]")
    return val


def _csv_env(name: str) -> Tuple[str, ...]:
    raw = os.getenv(name, "")
    return tuple(x.strip().rstrip("/") for x in raw.split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    port: int = 8080
    host: str = "0.0.0.0"
    env: str = "development"
    instance_id: str = "local-1"
    process_role: str = "all"  # all | gateway | simulator
    log_level: str = "INFO"

    # Storage
    db_path: str = "match.db"
    database_url: str = ""
    pg_pool_min: int = 2
    pg_pool_max: int = 15

    # Redis
    redis_url: str = ""
    redis_channel_prefix: str = "krikbuzz"

    # Simulator
    match_id: str = "demo"
    sim_interval_seconds: float = 2.3
    sim_autostart: bool = True

    # Security
    allowed_origins: Tuple[str, ...] = field(default_factory=tuple)
    trust_proxy_headers: bool = False
    session_ttl_seconds: int = 604800
    login_max_attempts: int = 10
    login_window_seconds: int = 300
    api_max_body_bytes: int = 16384
    ws_max_msg_bytes: int = 2048
    ws_queue_size: int = 256
    ws_heartbeat_seconds: float = 20.0

    # Rate limits
    chat_max_messages: int = 5
    chat_window_seconds: int = 10
    ask_max_per_min: int = 20

    # AI / LLM
    llm_provider: str = "auto"  # auto | openai | gemini | groq | openrouter | disabled
    llm_key: str = ""
    llm_url: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 6.0
    llm_max_retries: int = 2
    llm_max_concurrency: int = 3
    llm_circuit_failures: int = 4
    llm_circuit_reset_seconds: float = 30.0
    llm_cache_ttl_seconds: float = 120.0
    ai_commentary_min_interval_seconds: float = 0.0
    ai_commentary_batch_size: int = 3
    ai_commentary_flush_seconds: float = 6.5
    ai_commentary_queue_max: int = 64
    strict_ai_moderation: bool = True

    # Web Push
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:admin@krikbuzz.local"

    # Observability
    metrics_enabled: bool = True
    metrics_token: str = ""

    @property
    def is_production(self) -> bool:
        return self.env.lower() in {"prod", "production"}

    @property
    def uses_postgres(self) -> bool:
        return bool(self.database_url.strip())

    @property
    def uses_redis(self) -> bool:
        return bool(self.redis_url.strip())

    @property
    def ai_enabled(self) -> bool:
        return bool(self.llm_key and self.llm_provider != "disabled")


def _resolve_llm() -> Tuple[str, str, str, str]:
    """Resolve provider, API key, endpoint URL, and default model from environment."""
    provider = os.getenv("LLM_PROVIDER", "auto").strip().lower()
    if provider == "disabled":
        return "disabled", "", "", ""

    gemini_model = os.getenv("GEMINI_MODEL", "").strip() or "gemini-3.5-flash-lite"
    candidates = [
        (
            "gemini",
            os.getenv("GEMINI_API_KEY", "").strip(),
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            gemini_model,
        ),
        (
            "groq",
            os.getenv("GROQ_API_KEY", "").strip(),
            "https://api.groq.com/openai/v1/chat/completions",
            "llama-3.3-70b-versatile",
        ),
        (
            "openrouter",
            os.getenv("OPENROUTER_API_KEY", "").strip(),
            "https://openrouter.ai/api/v1/chat/completions",
            "google/gemini-2.0-flash-001",
        ),
        (
            "openai",
            os.getenv("LLM_KEY", "").strip() or os.getenv("OPENAI_API_KEY", "").strip(),
            "https://api.openai.com/v1/chat/completions",
            "gpt-4o-mini",
        ),
    ]

    custom_url = os.getenv("LLM_URL", "").strip()
    custom_model = os.getenv("LLM_MODEL", "").strip()
    custom_key = os.getenv("LLM_KEY", "").strip()

    if provider != "auto":
        for name, key, default_url, default_model in candidates:
            if name == provider:
                resolved_key = custom_key or key
                return name, resolved_key, custom_url or default_url, custom_model or default_model
        # Generic OpenAI-compatible provider name
        return provider, custom_key, custom_url or "https://api.openai.com/v1/chat/completions", custom_model or "gpt-4o-mini"

    if custom_key and custom_url:
        return "openai", custom_key, custom_url, custom_model or "gpt-4o-mini"

    for name, key, default_url, default_model in candidates:
        if key:
            return name, key, custom_url or default_url, custom_model or default_model

    return "auto", "", custom_url, custom_model


def load_settings() -> Settings:
    provider, llm_key, llm_url, llm_model = _resolve_llm()
    role = os.getenv("PROCESS_ROLE", "all").strip().lower()
    if role not in {"all", "gateway", "simulator"}:
        raise ValueError(f"Invalid PROCESS_ROLE={role!r}; expected all|gateway|simulator")

    db_val = os.getenv("DB", "match.db").strip() or "match.db"
    pg_url = os.getenv("DATABASE_URL", "").strip()

    return Settings(
        port=_int_env("PORT", 8080, 1, 65535),
        host=os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0",
        env=os.getenv("ENV", "development").strip() or "development",
        instance_id=os.getenv("INSTANCE_ID", f"node-{os.getpid()}").strip(),
        process_role=role,
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        db_path=db_val,
        database_url=pg_url,
        pg_pool_min=_int_env("PG_POOL_MIN", 2, 1, 100),
        pg_pool_max=_int_env("PG_POOL_MAX", 15, 1, 200),
        redis_url=os.getenv("REDIS_URL", "").strip(),
        redis_channel_prefix=os.getenv("REDIS_CHANNEL_PREFIX", "krikbuzz").strip() or "krikbuzz",
        match_id=os.getenv("MATCH_ID", "demo").strip() or "demo",
        sim_interval_seconds=_float_env("SIM_INTERVAL_SECONDS", 2.3, 0.05, 60.0),
        sim_autostart=_bool_env("SIM_AUTOSTART", True),
        allowed_origins=_csv_env("ALLOWED_ORIGINS"),
        trust_proxy_headers=_bool_env("TRUST_PROXY_HEADERS", False),
        session_ttl_seconds=_int_env("SESSION_TTL_SECONDS", 604800, 60, 86400 * 90),
        login_max_attempts=_int_env("LOGIN_MAX_ATTEMPTS", 10, 1, 1000),
        login_window_seconds=_int_env("LOGIN_WINDOW_SECONDS", 300, 10, 3600),
        api_max_body_bytes=_int_env("API_MAX_BODY_BYTES", 16384, 1024, 1_048_576),
        ws_max_msg_bytes=_int_env("WS_MAX_MSG_BYTES", 2048, 256, 65536),
        ws_queue_size=_int_env("WS_QUEUE_SIZE", 256, 16, 4096),
        ws_heartbeat_seconds=_float_env("WS_HEARTBEAT_SECONDS", 20.0, 5.0, 120.0),
        chat_max_messages=_int_env("CHAT_MAX_MESSAGES", 5, 1, 100),
        chat_window_seconds=_int_env("CHAT_WINDOW_SECONDS", 10, 1, 300),
        ask_max_per_min=_int_env("ASK_MAX_PER_MIN", 20, 1, 300),
        llm_provider=provider,
        llm_key=llm_key,
        llm_url=llm_url,
        llm_model=llm_model,
        llm_timeout_seconds=_float_env("LLM_TIMEOUT_SECONDS", 6.0, 0.5, 30.0),
        llm_max_retries=_int_env("LLM_MAX_RETRIES", 2, 0, 5),
        llm_max_concurrency=_int_env("LLM_MAX_CONCURRENCY", 3, 1, 20),
        llm_circuit_failures=_int_env("LLM_CIRCUIT_FAILURES", 4, 1, 50),
        llm_circuit_reset_seconds=_float_env("LLM_CIRCUIT_RESET_SECONDS", 30.0, 1.0, 600.0),
        llm_cache_ttl_seconds=_float_env("LLM_CACHE_TTL_SECONDS", 120.0, 0.0, 3600.0),
        ai_commentary_min_interval_seconds=_float_env("AI_COMMENTARY_MIN_INTERVAL_SECONDS", 0.0, 0.0, 120.0),
        ai_commentary_batch_size=_int_env("AI_COMMENTARY_BATCH_SIZE", 3, 1, 8),
        ai_commentary_flush_seconds=_float_env("AI_COMMENTARY_FLUSH_SECONDS", 6.5, 0.5, 30.0),
        ai_commentary_queue_max=_int_env("AI_COMMENTARY_QUEUE_MAX", 64, 4, 512),
        strict_ai_moderation=_bool_env("STRICT_AI_MODERATION", True),
        vapid_public_key=os.getenv("VAPID_PUBLIC_KEY", "").strip(),
        vapid_private_key=os.getenv("VAPID_PRIVATE_KEY", "").strip(),
        vapid_subject=os.getenv("VAPID_SUBJECT", "mailto:admin@krikbuzz.local").strip(),
        metrics_enabled=_bool_env("METRICS_ENABLED", True),
        metrics_token=os.getenv("METRICS_TOKEN", "").strip(),
    )
