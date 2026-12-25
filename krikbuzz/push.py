"""Genuine Web Push Notifications (RFC 8291/8292 VAPID) via pywebpush + cryptography."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from .config import Settings
from .db import Database
from .metrics import MetricsRegistry

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from pywebpush import WebPushException, webpush
except ImportError:
    webpush = None  # type: ignore[assignment]
    WebPushException = Exception  # type: ignore[assignment,misc]
    ec = None  # type: ignore[assignment]
    serialization = None  # type: ignore[assignment]

logger = logging.getLogger("krikbuzz.push")


def _generate_vapid_pair() -> tuple[str, str]:
    """Generate a URL-safe base64 uncompressed P-256 public key and PEM private key."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    pub_b64 = base64.urlsafe_b64encode(pub_bytes).rstrip(b"=").decode("ascii")
    return pub_b64, priv_pem


def is_valid_push_endpoint(url: str) -> bool:
    try:
        parsed = urlparse(url)
        return parsed.scheme == "https" and bool(parsed.netloc) and len(url) <= 2048
    except Exception:
        return False


class PushService:
    def __init__(self, settings: Settings, db: Database, metrics: MetricsRegistry):
        self.settings = settings
        self.db = db
        self.metrics = metrics
        self.public_key: str = settings.vapid_public_key
        self.private_key: str = settings.vapid_private_key
        self.subject: str = settings.vapid_subject
        self._available = webpush is not None and ec is not None

    @property
    def enabled(self) -> bool:
        return self._available and bool(self.public_key and self.private_key)

    async def init(self) -> None:
        if not self._available:
            logger.warning("pywebpush/cryptography unavailable; Web Push disabled")
            return
        if self.public_key and self.private_key:
            return
        # Load or generate persisted local dev VAPID keys inside DB meta table
        stored_pub = await self.db.get_meta("vapid_public_key")
        stored_priv = await self.db.get_meta("vapid_private_key")
        if stored_pub and stored_priv:
            self.public_key = stored_pub
            self.private_key = stored_priv
            return
        pub, priv = _generate_vapid_pair()
        await self.db.set_meta("vapid_public_key", pub)
        await self.db.set_meta("vapid_private_key", priv)
        self.public_key = pub
        self.private_key = priv
        logger.info("Generated local VAPID keypair and stored in DB meta table")

    def _send_one_sync(self, sub: Dict[str, Any], payload_json: str) -> tuple[bool, bool]:
        """Returns (success, should_prune)."""
        try:
            webpush(
                subscription_info={
                    "endpoint": sub["endpoint"],
                    "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
                },
                data=payload_json,
                vapid_private_key=self.private_key,
                vapid_claims={"sub": self.subject},
                ttl=120,
                timeout=5,
            )
            return True, False
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                return False, True
            logger.warning("Web Push delivery error (status=%s)", status)
            return False, False
        except Exception as exc:
            logger.warning("Web Push unexpected error: %s", type(exc).__name__)
            return False, False

    async def notify_event(
        self,
        match_id: str,
        *,
        event_kind: str,
        title: str,
        body: str,
        url: str,
        tag: str,
        seq: int,
    ) -> Dict[str, int]:
        """Deliver genuine encrypted Web Push payloads to all matching subscribers."""
        if not self.enabled:
            return {"sent": 0, "failed": 0, "pruned": 0}
        subs = await self.db.list_push_subscriptions(match_id, event_kind=event_kind)
        if not subs:
            return {"sent": 0, "failed": 0, "pruned": 0}
        payload = json.dumps(
            {
                "title": title,
                "body": body,
                "url": url,
                "tag": tag,
                "seq": seq,
                "matchId": match_id,
                "kind": event_kind,
            }
        )
        sent = failed = pruned = 0
        # Dispatch concurrently with small worker cap
        sem = asyncio.Semaphore(8)

        async def _dispatch(sub: Dict[str, Any]) -> None:
            nonlocal sent, failed, pruned
            async with sem:
                ok, should_prune = await asyncio.to_thread(self._send_one_sync, sub, payload)
                if ok:
                    sent += 1
                    self.metrics.inc("push_sent")
                    await self.db.mark_push_result(sub["endpoint"], success=True)
                elif should_prune:
                    pruned += 1
                    self.metrics.inc("push_pruned")
                    await self.db.delete_push_subscription(sub["endpoint"])
                else:
                    failed += 1
                    self.metrics.inc("push_failed")
                    await self.db.mark_push_result(sub["endpoint"], success=False)

        await asyncio.gather(*(_dispatch(s) for s in subs))
        return {"sent": sent, "failed": failed, "pruned": pruned}
