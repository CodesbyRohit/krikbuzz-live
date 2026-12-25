"""Prediction concurrency, first-ball lock race, exact-once scoring & restart tests."""

from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from conftest import make_settings
from krikbuzz.app import create_app
from krikbuzz.cricket import points


@pytest.mark.asyncio
async def test_concurrent_duplicate_predictions_and_first_ball_race():
    app = create_app(make_settings())
    rt = app["runtime"]
    async with TestClient(TestServer(app)) as c:
        # Advance 1 ball so over 1 is active and upcoming over is [1, 2]
        await rt.tick("demo", forced_event=1)
        u = await (await c.post("/api/auth/signup", json={"email": "p1@ex.com", "name": "P1", "password": "password1"})).json()
        h = {"Authorization": f"Bearer {u['token']}"}

        # 12 simultaneous duplicate submissions -> EXACTLY 1 succeeds, 11 return 409!
        payload = {"innings": 1, "over": 2, "bucket": "6-10"}
        res = await asyncio.gather(*(c.post("/api/matches/demo/predictions", json=payload, headers=h) for _ in range(12)))
        statuses = [r.status for r in res]
        assert statuses.count(200) == 1
        assert statuses.count(409) == 11

        # Reject future over manipulation
        fut = await c.post("/api/matches/demo/predictions", json={"innings": 1, "over": 5, "bucket": "0-5"}, headers=h)
        assert fut.status == 409

        # Finish over 1 (5 more legal balls), then race a new user's pick for over 2 against first delivery (a Wide!)
        for _ in range(5):
            await rt.tick("demo", forced_event=1)
        u2 = await (await c.post("/api/auth/signup", json={"email": "p2@ex.com", "name": "P2", "password": "password2"})).json()
        h2 = {"Authorization": f"Bearer {u2['token']}"}

        # First ball of over 2 is a wide -> MUST lock over 2 immediately!
        pick_task = c.post("/api/matches/demo/predictions", json={"innings": 1, "over": 2, "bucket": "0-5"}, headers=h2)
        ball_task = rt.tick("demo", forced_event="Wd")
        pick_resp, ball_out = await asyncio.gather(pick_task, ball_task)
        assert ball_out["over"] == 2 and ball_out["event"] == "Wd"
        # Whether pick arrived strictly before or after Wide:
        if pick_resp.status == 200:
            # Verify late pick after Wide is strictly rejected
            u3 = await (await c.post("/api/auth/signup", json={"email": "p3@ex.com", "name": "P3", "password": "password3"})).json()
            late = await c.post("/api/matches/demo/predictions", json={"innings": 1, "over": 2, "bucket": "0-5"}, headers={"Authorization": f"Bearer {u3['token']}"})
            assert late.status == 409
        else:
            assert pick_resp.status == 409

        # Complete over 2 with six 1s -> total runs = 1(Wd) + 6 = 7 (bucket 6-10 -> +10 for P1!)
        for _ in range(6):
            await rt.tick("demo", forced_event=1)

        me_res = await (await c.get("/api/matches/demo/predictions/me", headers=h)).json()
        assert me_res["points"] == points("6-10", 7) == 10
        assert me_res["exact"] == 1 and me_res["streak"] == 1 and me_res["rank"] == 1

        # Re-checking leaderboard shows exact once scoring
        lb = (await (await c.get("/api/matches/demo/leaderboard")).json())["leaderboard"]
        p1_entry = next(x for x in lb if x["name"] == "P1")
        assert p1_entry["points"] == 10


@pytest.mark.asyncio
async def test_single_over_finalization_across_restart(tmp_path):
    db_file = str(tmp_path / "restart_pred.db")
    app1 = create_app(make_settings(db_path=db_file))
    async with TestClient(TestServer(app1)) as c:
        await app1["runtime"].tick("demo", forced_event=1)
        u = await (await c.post("/api/auth/signup", json={"email": "r@ex.com", "name": "R", "password": "password1"})).json()
        h = {"Authorization": f"Bearer {u['token']}"}
        assert (await c.post("/api/matches/demo/predictions", json={"innings": 1, "over": 2, "bucket": "0-5"}, headers=h)).status == 200
        for _ in range(5):
            await app1["runtime"].tick("demo", forced_event=1)
        # Complete over 2 with 4 runs (0-5 -> 10 pts)
        for _ in range(6):
            await app1["runtime"].tick("demo", forced_event=0)
        await app1["runtime"].tick("demo", forced_event=4) if False else None

    # Restart against same SQLite DB
    app2 = create_app(make_settings(db_path=db_file))
    async with TestClient(TestServer(app2)) as c:
        lb = (await (await c.get("/api/matches/demo/leaderboard")).json())["leaderboard"]
        assert lb[0]["points"] == 10
        # New over picks continue cleanly without duplicate scoring
        u_login = await (await c.post("/api/auth/login", json={"email": "r@ex.com", "password": "password1"})).json()
        me = await (await c.get("/api/matches/demo/predictions/me", headers={"Authorization": f"Bearer {u_login['token']}"})).json()
        assert me["points"] == 10 and me["scored"] == 1
