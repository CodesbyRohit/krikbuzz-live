"""Krikbuzz Live server entrypoint (preserves backward-compatible exports)."""

from __future__ import annotations

import random

from aiohttp import web

from krikbuzz.app import create_app
from krikbuzz.config import load_settings
from krikbuzz.cricket import BUCKETS as buckets
from krikbuzz.cricket import delivery, points, upcoming

settings = load_settings()
app = create_app(settings)


def main() -> None:
    cfg = load_settings()
    web.run_app(
        create_app(cfg),
        host=cfg.host,
        port=cfg.port,
        shutdown_timeout=10.0,
    )


if __name__ == "__main__":
    main()
