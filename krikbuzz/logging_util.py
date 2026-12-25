"""Structured JSON logging with automatic secret redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from typing import Any, Dict

_SECRET_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.I),
    re.compile(r"((?:api[_-]?key|token|password|secret|authorization)\s*[:=]\s*[\"']?)([^\s\"',}&]+)", re.I),
    re.compile(r"(postgres(?:ql)?://[^:]+:)([^@]+)(@)", re.I),
]


def redact(text: str) -> str:
    out = text
    for pat in _SECRET_PATTERNS:
        if pat.groups == 3:
            out = pat.sub(r"\1[REDACTED]\3", out)
        else:
            out = pat.sub(r"\1[REDACTED]", out)
    return out


class JsonFormatter(logging.Formatter):
    def __init__(self, instance_id: str = "local"):
        super().__init__()
        self.instance_id = instance_id

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "ts": round(time.time(), 3),
            "level": record.levelname,
            "logger": record.name,
            "instance": self.instance_id,
            "msg": redact(record.getMessage()),
        }
        extra_fields = getattr(record, "fields", None)
        if isinstance(extra_fields, dict):
            for k, v in extra_fields.items():
                if any(s in k.lower() for s in ("password", "token", "secret", "key", "auth")):
                    payload[k] = "[REDACTED]"
                elif isinstance(v, str):
                    payload[k] = redact(v)
                else:
                    payload[k] = v
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", instance_id: str = "local") -> logging.Logger:
    logger = logging.getLogger("krikbuzz")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter(instance_id=instance_id))
        logger.addHandler(handler)
    else:
        for h in logger.handlers:
            h.setFormatter(JsonFormatter(instance_id=instance_id))
    logger.propagate = False
    return logger


def log_event(logger: logging.Logger, level: int, msg: str, **fields: Any) -> None:
    logger.log(level, msg, extra={"fields": fields})
