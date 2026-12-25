import os, asyncio, time

os.environ["DB"] = ":memory:"
os.environ.pop("LLM_KEY", None)
import server as s

s.random.seed(42)
from aiohttp.test_utils import TestClient, TestServer


async def main():
    b = s.delivery({}, "Wd")
    assert b["legal"] == 0 and b["runs"] == 1
    for _ in range(6):
        b = s.delivery(b, 1)
    assert b["done"] and b["overs"] == "1.0" and b["overRuns"] == 7
    assert [s.points("0-5", r) for r in [5, 6, 10, 11]] == [10, 3, 3, 0]
    async with TestClient(TestServer(s.app)) as c:
        base = "/api/matches/demo/"
        assert await (await c.get("/api/health")).json() == {"status": "ok"}
        u = dict(email="a@b.in", name="A", password="pass1234", role="admin")
        h = {}

        async def post(path, data={}, status=200):
            r = await c.post(
                path if path.startswith("/") else base + path, json=data, headers=h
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
        assert (
            "only" in (await post("ask", dict(question="who wins tomorrow?")))["answer"]
        )
        assert (
            "runs"
            in (await post("ask", dict(question="who is the top scorer?")))["answer"]
        )
        with s.db:
            s.db.execute("update users set role='admin'")
        while True:
            b = await post("simulate")
            if b["over"] == 2 and b["done"]:
                break
            assert b["seq"] < 50
        assert s.board()[0]["points"] == s.points("6-10", b["overRuns"])
        await post("predictions", d, 409)
        n = b["seq"]
        assert (
            len(
                (await (await c.get(base + "balls?since=" + str(n - 3))).json())[
                    "balls"
                ]
            )
            == 3
        )

        async def connect(n):
            return await c.ws_connect("/ws?matchId=demo&since=" + str(n))

        sockets = await asyncio.gather(*(connect(n) for _ in range(50)))

        async def read(ws, seq):
            while True:
                m = await ws.receive_json(timeout=4)
                if m["type"] == "ball":
                    assert m["seq"] == seq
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


asyncio.run(main())
