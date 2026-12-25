"""Realtime replay, dedup, gap detection, restart recovery & 2-instance Redis Pub/Sub tests."""

from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from conftest import make_settings
from krikbuzz.app import create_app


@pytest.mark.asyncio
async def test_multi_instance_redis_pubsub_and_single_leader(redis_broker, tmp_path):
    redis_url = await redis_broker.start()
    db_file = str(tmp_path / "shared.db")
    try:
        # Instance A (all: leader candidate) and Instance B (all: standby candidate) share SQLite + Redis
        app_a = create_app(make_settings(db_path=db_file, redis_url=redis_url, instance_id="node-a", sim_autostart=False))
        app_b = create_app(make_settings(db_path=db_file, redis_url=redis_url, instance_id="node-b", sim_autostart=False))

        async with TestClient(TestServer(app_a)) as ca, TestClient(TestServer(app_b)) as cb:
            # Verify leader election grants lease to EXACTLY ONE instance
            lead_a = await app_a["runtime"].bus.acquire_leader_lease("demo", ttl_ms=5000)
            lead_b = await app_b["runtime"].bus.acquire_leader_lease("demo", ttl_ms=5000)
            assert (lead_a, lead_b) in ((True, False), (False, True))

            # Seed opening ball on instance A
            b1 = await app_a["runtime"].tick("demo", forced_event=4)
            await asyncio.sleep(0.05)

            # Fan connects to instance B (separate WS gateway!)
            ws_b = await cb.ws_connect("/ws?matchId=demo&since=0")
            m1 = await ws_b.receive_json(timeout=3)
            assert m1["type"] == "ball" and m1["seq"] == b1["seq"]

            # Instance A emits live ball -> published to Redis -> received by WS client on Instance B!
            b2 = await app_a["runtime"].tick("demo", forced_event=6)
            m2 = await ws_b.receive_json(timeout=3)
            assert m2["type"] == "ball" and m2["seq"] == b2["seq"] and m2["event"] == 6

            # Atomic distributed Redis rate limiter spans BOTH instances (5 msgs / 10s total across A + B!)
            ua = await (await ca.post("/api/auth/signup", json={"email": "dist@ex.com", "name": "Dist", "password": "password1"})).json()
            h = {"Authorization": f"Bearer {ua['token']}"}
            assert (await ca.post("/api/matches/demo/chat", json={"text": "1"}, headers=h)).status == 200
            assert (await cb.post("/api/matches/demo/chat", json={"text": "2"}, headers=h)).status == 200
            assert (await ca.post("/api/matches/demo/chat", json={"text": "3"}, headers=h)).status == 200
            assert (await cb.post("/api/matches/demo/chat", json={"text": "4"}, headers=h)).status == 200
            assert (await ca.post("/api/matches/demo/chat", json={"text": "5"}, headers=h)).status == 200
            # 6th across instance B MUST be 429!
            assert (await cb.post("/api/matches/demo/chat", json={"text": "6"}, headers=h)).status == 429

            await ws_b.close()
    finally:
        await redis_broker.stop()


@pytest.mark.asyncio
async def test_reconnect_replay_gap_recovery_and_zero_duplicates(tmp_path):
    db_file = str(tmp_path / "replay.db")
    app = create_app(make_settings(db_path=db_file, ws_queue_size=16))
    rt = app["runtime"]
    async with TestClient(TestServer(app)) as c:
        for _ in range(10):
            await rt.tick("demo", forced_event=1)

        # Simulate fan who disconnected at seq 3 and missed 7 balls (and 50+ balls)
        ws = await c.ws_connect("/ws?matchId=demo&since=3")
        seen = []
        for _ in range(7):
            m = await ws.receive_json(timeout=3)
            if m["type"] == "ball":
                seen.append(m["seq"])
        assert seen == [4, 5, 6, 7, 8, 9, 10]

        # Test app-level ping/pong
        await ws.send_json({"type": "ping"})
        pong = await ws.receive_json(timeout=3)
        assert pong["type"] == "pong" and pong["cursor"] == 10

        # Simulate missed Redis message gap: emit seq 11 & 12 directly to DB, then publish ONLY seq 13!
        b11 = await rt.db.record_ball_and_finalize("demo", lambda p: __import__("krikbuzz.cricket", fromlist=["delivery"]).delivery(p, 2))
        b12 = await rt.db.record_ball_and_finalize("demo", lambda p: __import__("krikbuzz.cricket", fromlist=["delivery"]).delivery(p, 3))
        await rt.tick("demo", forced_event=4)  # seq 13 broadcast directly

        got = []
        for _ in range(3):
            m = await ws.receive_json(timeout=3)
            if m["type"] == "ball":
                got.append(m["seq"])
        # Hub MUST detect gap (13 > 10 + 1) and recover 11, 12 from DB BEFORE 13!
        assert got == [11, 12, 13]
        await ws.close()

        # Simulate 2-minute disconnect (52 missed balls)
        for _ in range(52):
            await rt.tick("demo", forced_event=0)
        ws2 = await c.ws_connect("/ws?matchId=demo&since=13")
        replayed = []
        for _ in range(52):
            m = await ws2.receive_json(timeout=5)
            if m["type"] == "ball":
                replayed.append(m["seq"])
        assert replayed == list(range(14, 66))
        await ws2.close()


@pytest.mark.asyncio
async def test_migration_preserves_baseline_match_db_copy(tmp_path):
    from pathlib import Path
    import shutil
    src = Path(__file__).resolve().parent.parent / "match.db"
    if not src.exists():
        pytest.skip("No baseline match.db present")
    dst = tmp_path / "copy_match.db"
    shutil.copy2(src, dst)

    # Boot app twice against copied baseline DB (idempotent migration)
    for _ in range(2):
        app = create_app(make_settings(db_path=str(dst), sim_autostart=False))
        async with TestClient(TestServer(app)) as c:
            balls = (await (await c.get("/api/matches/demo/balls?since=0")).json())["balls"]
            assert len(balls) == 36
            assert balls[0]["seq"] == 1 and balls[-1]["seq"] == 36
            m = (await (await c.get("/api/matches")).json())["matches"][0]
            assert m["score"]["runs"] == 63 and m["score"]["wickets"] == 2
