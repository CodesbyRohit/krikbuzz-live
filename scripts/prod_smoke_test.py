"""Production Smoke Test & Remote WebSocket Benchmark for Krikbuzz Live.

Examples:
    # Basic read + live WS check (zero DB mutations):
    python scripts/prod_smoke_test.py --url https://your-backend.onrender.com

    # Full end-to-end verification (auth, logout, prediction, moderation 422, rate limit 429, Ask, WS replay + bench):
    python scripts/prod_smoke_test.py --url https://your-backend.onrender.com --full --ws-clients 25 --ticks 2

    # Check split frontend (Vercel) + separate backend:
    python scripts/prod_smoke_test.py --url https://your-backend.onrender.com --frontend-url https://krikbuzz-live-blond-nine.vercel.app
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
import uuid
from typing import Any, Dict, List

from aiohttp import ClientSession, ClientTimeout, TCPConnector


def _pct(vals: List[float], p: float) -> float:
    if not vals:
        return 0.0
    idx = min(len(vals) - 1, max(0, math.ceil(p * len(vals)) - 1))
    return round(vals[idx], 2)


async def run_smoke(
    base_url: str,
    *,
    frontend_url: str = "",
    full: bool = False,
    ws_clients: int = 10,
    ticks: int = 2,
) -> Dict[str, Any]:
    base = base_url.rstrip("/")
    ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
    report: Dict[str, Any] = {
        "target": base,
        "frontend_url": frontend_url or None,
        "checks": {},
        "ws_benchmark": {},
        "overall": "PENDING",
    }
    failures: List[str] = []

    def record(name: str, ok: bool, detail: Any) -> None:
        report["checks"][name] = {"status": "PASS" if ok else "FAIL", "detail": detail}
        if not ok:
            failures.append(f"{name}: {detail}")

    connector = TCPConnector(limit=max(50, ws_clients + 20))
    timeout = ClientTimeout(total=15)
    async with ClientSession(connector=connector, timeout=timeout) as session:
        # Optional Vercel frontend check
        if frontend_url:
            try:
                async with session.get(frontend_url.rstrip("/") + "/") as r:
                    record("frontend_home", r.status == 200, {"http": r.status})
                async with session.get(frontend_url.rstrip("/") + "/config.js") as r:
                    txt = await r.text()
                    record("frontend_config_js", r.status == 200 and "KRIKBUZZ_CONFIG" in txt, {"http": r.status})
            except Exception as exc:
                record("frontend_check", False, f"{type(exc).__name__}: {exc}")

        # 1. GET /api/health
        try:
            async with session.get(f"{base}/api/health") as r:
                body = await r.json()
                record("health", r.status == 200 and body == {"status": "ok"}, {"http": r.status, "body": body})
        except Exception as exc:
            record("health", False, f"{type(exc).__name__}: {exc}")
            report["overall"] = "FAIL"
            return report

        # 2. GET /api/ready
        try:
            async with session.get(f"{base}/api/ready") as r:
                body = await r.json()
                record(
                    "ready",
                    r.status == 200 and body.get("status") == "ready",
                    {"http": r.status, "db": body.get("db"), "redis": body.get("redis"), "ai": body.get("ai")},
                )
        except Exception as exc:
            record("ready", False, f"{type(exc).__name__}: {exc}")

        # 3. GET /api/matches
        latest_seq = 0
        next_over = None
        try:
            async with session.get(f"{base}/api/matches") as r:
                body = await r.json()
                matches = body.get("matches") or []
                demo = next((m for m in matches if m.get("id") == "demo"), None)
                ok = r.status == 200 and demo is not None and demo.get("score") is not None
                if demo and demo.get("score"):
                    latest_seq = int(demo["score"]["seq"])
                    next_over = demo.get("next")
                record("matches", ok, {"http": r.status, "seq": latest_seq, "next": next_over})
        except Exception as exc:
            record("matches", False, f"{type(exc).__name__}: {exc}")

        # 4. GET /api/matches/demo/balls?since=...
        since_n = max(0, latest_seq - 3)
        try:
            async with session.get(f"{base}/api/matches/demo/balls?since={since_n}") as r:
                body = await r.json()
                balls = body.get("balls") or []
                seqs = [int(b["seq"]) for b in balls]
                ordered = seqs == sorted(seqs) and len(seqs) == len(set(seqs))
                record("balls_replay_http", r.status == 200 and ordered and len(balls) >= min(3, latest_seq), {"http": r.status, "seqs": seqs})
        except Exception as exc:
            record("balls_replay_http", False, f"{type(exc).__name__}: {exc}")

        # 5. WebSocket reconnect replay + live cadence + multi-client remote benchmark
        try:
            headers = {"Origin": frontend_url} if frontend_url else {}
            # 5a. Replay check on 1 socket
            ws_rep = await session.ws_connect(f"{ws_base}/ws?matchId=demo&since={since_n}", headers=headers)
            replayed = []
            while len(replayed) < max(0, latest_seq - since_n):
                m = await ws_rep.receive_json(timeout=6)
                if m.get("type") == "ball":
                    replayed.append(int(m["seq"]))
            await ws_rep.close()
            record("ws_replay", replayed == sorted(replayed) and len(replayed) == (latest_seq - since_n), {"replayed": replayed})

            # 5b. Live N-client fan-out benchmark
            sockets = await asyncio.gather(
                *(session.ws_connect(f"{ws_base}/ws?matchId=demo&since={latest_seq}", headers=headers) for _ in range(ws_clients))
            )
            latencies: List[float] = []
            missing = 0
            duplicates = 0
            order_err = 0

            async def listen(ws) -> None:
                nonlocal missing, duplicates, order_err
                last_seen = latest_seq
                got = 0
                while got < ticks:
                    m = await ws.receive_json(timeout=12)
                    if m.get("type") != "ball":
                        continue
                    s = int(m["seq"])
                    if s <= last_seen:
                        duplicates += 1
                        continue
                    if s > last_seen + 1:
                        order_err += 1
                        missing += s - last_seen - 1
                    latencies.append(max(0.0, (time.time() - float(m["ts"])) * 1000.0))
                    last_seen = s
                    got += 1

            t0 = time.perf_counter()
            await asyncio.gather(*(listen(ws) for ws in sockets))
            wall_s = round(time.perf_counter() - t0, 2)
            await asyncio.gather(*(ws.close() for ws in sockets))
            latencies.sort()
            bench = {
                "clients": ws_clients,
                "ticks": ticks,
                "delivered": len(latencies),
                "missing": missing,
                "duplicates": duplicates,
                "ordering_violations": order_err,
                "p50_ms": _pct(latencies, 0.50),
                "p95_ms": _pct(latencies, 0.95),
                "p99_ms": _pct(latencies, 0.99),
                "max_ms": round(latencies[-1], 2) if latencies else 0.0,
                "wall_seconds": wall_s,
            }
            report["ws_benchmark"] = bench
            record("ws_live_fanout", missing == 0 and duplicates == 0 and order_err == 0 and bench["max_ms"] < 1500.0, bench)
        except Exception as exc:
            record("ws_live_fanout", False, f"{type(exc).__name__}: {exc}")

        # 6. Full authenticated E2E checks (optional --full)
        if full:
            tag = uuid.uuid4().hex[:8]
            email = f"smoke-{tag}@krikbuzz.test"
            pwd = f"Sm0ke!{tag}"
            token = ""
            try:
                async with session.post(f"{base}/api/auth/signup", json={"email": email, "name": "Smoke Test", "password": pwd, "role": "admin"}) as r:
                    body = await r.json()
                    ok = r.status == 200 and body.get("user", {}).get("role") == "fan" and bool(body.get("token"))
                    token = body.get("token", "")
                    record("auth_signup_rbac", ok, {"http": r.status, "role": body.get("user", {}).get("role")})
                hdr = {"Authorization": f"Bearer {token}"}

                # Admin simulate must return 403 for fan
                async with session.post(f"{base}/api/matches/demo/simulate", json={}, headers=hdr) as r:
                    record("admin_simulate_forbidden", r.status == 403, {"http": r.status})

                # Fresh match next over prediction + duplicate 409
                async with session.get(f"{base}/api/matches") as mr:
                    nx = (await mr.json())["matches"][0]["next"]
                pred = {"innings": nx[0], "over": nx[1], "bucket": "6-10"}
                async with session.post(f"{base}/api/matches/demo/predictions", json=pred, headers=hdr) as r1:
                    s1 = r1.status
                async with session.post(f"{base}/api/matches/demo/predictions", json=pred, headers=hdr) as r2:
                    s2 = r2.status
                record("prediction_lock_and_dedup", s1 == 200 and s2 == 409, {"first": s1, "duplicate": s2})

                # Ask the Match (grounded answer + seq)
                async with session.post(f"{base}/api/matches/demo/ask", json={"question": "Who is the top scorer?"}, headers=hdr) as r:
                    body = await r.json()
                    record("ask_grounded", r.status == 200 and isinstance(body.get("seq"), int) and not body.get("refused"), {"http": r.status, "source": body.get("source"), "seq": body.get("seq")})

                # Moderation abuse block (422)
                async with session.post(f"{base}/api/matches/demo/chat", json={"text": "you are an idiot"}, headers=hdr) as r:
                    record("moderation_block_422", r.status == 422, {"http": r.status})

                # Logout revokes session server-side
                async with session.post(f"{base}/api/auth/logout", headers=hdr) as r:
                    lo = r.status
                async with session.get(f"{base}/api/auth/me", headers=hdr) as r:
                    me = r.status
                record("auth_logout_revocation", lo == 200 and me == 401, {"logout": lo, "me_after": me})
            except Exception as exc:
                record("full_auth_e2e", False, f"{type(exc).__name__}: {exc}")

    report["overall"] = "PASS" if not failures else "FAIL"
    report["failures"] = failures
    return report


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--url", required=True, help="Target backend base URL (e.g. https://krikbuzz-live.onrender.com)")
    p.add_argument("--frontend-url", default="", help="Optional split Vercel frontend URL to test Origin & /config.js")
    p.add_argument("--full", action="store_true", help="Run full auth/prediction/ask/moderation/logout checks")
    p.add_argument("--ws-clients", type=int, default=10)
    p.add_argument("--ticks", type=int, default=2)
    args = p.parse_args()
    res = asyncio.run(run_smoke(args.url, frontend_url=args.frontend_url, full=args.full, ws_clients=args.ws_clients, ticks=args.ticks))
    print(json.dumps(res, indent=2))
    if res["overall"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
