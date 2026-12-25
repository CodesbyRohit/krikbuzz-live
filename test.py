"""Backward-compatible smoke test preserving every original baseline contract assertion."""

from __future__ import annotations

import asyncio
import os
import time

os.environ["DB"] = ":memory:"
os.environ["LLM_PROVIDER"] = "disabled"
os.environ.pop("LLM_KEY", None)
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("GROQ_API_KEY", None)
os.environ.pop("OPENROUTER_API_KEY", None)
os.environ.pop("OPENAI_API_KEY", None)
os.environ.pop("REDIS_URL", None)
os.environ.pop("DATABASE_URL", None)

from aiohttp.test_utils import TestClient, TestServer

import server as s


async def main() -> None:
    b = s.delivery({}, "Wd")
    assert b["legal"] == 0 and b["runs"] == 1
    for _ in range(6):
        b = s.delivery(b, 1)
    assert b["done"] and b["overs"] == "1.0" and b["overRuns"] == 7
    assert [s.points("0-5", r) for r in [5, 6, 10, 11]] == [10, 3, 3, 0]

    app = s.create_app(s.load_settings())
    rt = app["runtime"]
    rt.rng.seed(42)

    async with TestClient(TestServer(app)) as c:
        base = "/api/matches/demo/"
        assert await (await c.get("/api/health")).json() == {"status": "ok"}
        u = dict(email="a@b.in", name="A", password="pass1234", role="admin")
        h: dict[str, str] = {}

        async def post(path: str, data: dict | None = None, status: int = 200) -> dict:
            r = await c.post(
                path if path.startswith("/") else base + path,
                json=data if data is not None else {},
                headers=h,
            )
            assert r.status == status, (path, r.status, await r.text())
            return await r.json()

        for k in ["signup", "login"]:
            v = await post("/api/auth/" + k, u)
            assert v["user"]["role"] == "fan"
            h = {"Authorization": "Bearer " + v["token"]}

        await post("simulate", status=403)
        d = dict(innings=1, over=2, bucket="6-10")
        await post("predictions", d)
        await post("predictions", d, 409)
        await post("chat", dict(text="idiot"), 422)
        for _ in range(5):
            await post("chat", dict(text="Nice"))
        await post("chat", dict(text="Nice"), 429)
        assert "only" in (await post("ask", dict(question="who wins tomorrow?")))["answer"]
        assert "runs" in (await post("ask", dict(question="who is the top scorer?")))["answer"]

        await rt.db.set_user_role("a@b.in", "admin")
        while True:
            b = await post("simulate")
            if b["over"] == 2 and b["done"]:
                break
            assert b["seq"] < 50

        board = await rt.db.get_leaderboard("demo")
        assert board[0]["points"] == s.points("6-10", b["overRuns"])
        await post("predictions", d, 409)

        n = b["seq"]
        assert len((await (await c.get(base + "balls?since=" + str(n - 3))).json())["balls"]) == 3

        async def connect(since_n: int):
            return await c.ws_connect("/ws?matchId=demo&since=" + str(since_n))

        sockets = await asyncio.gather(*(connect(n) for _ in range(50)))

        async def read(ws, seq: int) -> float:
            while True:
                m = await ws.receive_json(timeout=5)
                if m["type"] == "ball":
                    assert m["seq"] == seq, (m["seq"], seq)
                    return time.time() - m["ts"]

        times = []
        for i in range(1, 4):
            times.extend(await asyncio.gather(*(read(ws, n + i) for ws in sockets)))
        assert max(times) < 1
        print("150 deliveries, max ms", round(max(times) * 1000, 2))
        await asyncio.gather(*(w.close() for w in sockets))

        ws = await connect(n)
        for i in range(1, 5):
            await read(ws, n + i)
        await ws.close()
        print("PASS")


if __name__ == "__main__":
    asyncio.run(main())
