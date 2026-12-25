"""Chat reactions, dedup, rate limiting, Web Push subscription lifecycle, metrics & readiness tests."""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer

from conftest import make_settings
from krikbuzz.app import create_app


@pytest.mark.asyncio
async def test_chat_dedup_reactions_push_and_metrics():
    app = create_app(make_settings())
    rt = app["runtime"]
    async with TestClient(TestServer(app)) as c:
        await rt.tick("demo", forced_event=1)
        u = await (await c.post("/api/auth/signup", json={"email": "c@ex.com", "name": "C", "password": "password1"})).json()
        h = {"Authorization": f"Bearer {u['token']}"}

        # Idempotent clientMsgId deduplication
        m1 = await (await c.post("/api/matches/demo/chat", json={"text": "Go India!", "clientMsgId": "dedup-1"}, headers=h)).json()
        m2 = await (await c.post("/api/matches/demo/chat", json={"text": "Go India!", "clientMsgId": "dedup-1"}, headers=h)).json()
        assert m1["id"] == m2["id"]
        assert "ts" in m1

        # Toggle emoji reaction on & off
        r1 = await (await c.post(f"/api/matches/demo/chat/{m1['id']}/react", json={"emoji": "🔥"}, headers=h)).json()
        assert r1["reactions"]["🔥"] == 1
        r2 = await (await c.post(f"/api/matches/demo/chat/{m1['id']}/react", json={"emoji": "🔥"}, headers=h)).json()
        assert r2["reactions"].get("🔥", 0) == 0

        # Invalid reaction emoji rejected
        assert (await c.post(f"/api/matches/demo/chat/{m1['id']}/react", json={"emoji": "DROP"}, headers=h)).status == 400

        # Push VAPID key & subscribe/unsubscribe lifecycle
        vk = await (await c.get("/api/push/vapid-public-key")).json()
        assert vk["enabled"] is True and len(vk["publicKey"]) > 40

        # Reject non-HTTPS endpoint
        bad_sub = await c.post("/api/push/subscribe", json={"endpoint": "http://insecure/push", "keys": {"p256dh": "a" * 30, "auth": "b" * 20}})
        assert bad_sub.status == 400

        ep = "https://fcm.googleapis.com/fcm/send/test-sub-123"
        good_sub = await c.post(
            "/api/push/subscribe",
            json={"endpoint": ep, "keys": {"p256dh": "a" * 40, "auth": "b" * 22}, "notifyWickets": True},
            headers=h,
        )
        assert good_sub.status == 200
        assert await rt.db.count_push_subscriptions("demo") == 1

        unsub = await c.delete("/api/push/subscribe", json={"endpoint": ep})
        assert unsub.status == 200 and (await unsub.json())["removed"] is True
        assert await rt.db.count_push_subscriptions("demo") == 0

        # Readiness & Prometheus metrics
        ready = await c.get("/api/ready")
        assert ready.status == 200
        rdata = await ready.json()
        assert rdata["status"] == "ready" and rdata["db"]["ok"] is True

        m_json = await (await c.get("/api/metrics")).json()
        assert m_json["counters"]["balls_generated"] >= 1
        assert m_json["counters"]["chat_accepted"] == 1

        m_prom = await c.get("/api/metrics?format=prometheus")
        txt = await m_prom.text()
        assert "krikbuzz_active_ws_connections" in txt
        assert "krikbuzz_balls_generated_total" in txt

        # Unknown match returns 404
        assert (await c.get("/api/matches/other/balls?since=0")).status == 404
        assert (await c.get("/api/matches/demo/analytics")).status == 200
