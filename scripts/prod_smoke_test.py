"""Single-URL Competition Contract Smoke Test & 50-Client WebSocket Benchmark.

Verifies ALL 10 mandatory judge endpoints on ONE public base URL:
  1. GET  /api/health
  2. GET  /api/matches
  3. GET  /api/matches/demo/balls?since=0
  4. POST /api/auth/signup
  5. POST /api/auth/login
  6. POST /api/matches/demo/predictions
  7. GET  /api/matches/demo/leaderboard
  8. POST /api/matches/demo/chat  (+ moderation 422 check)
  9. POST /api/matches/demo/ask
 10. WS   /ws?matchId=demo&since=0 (+ 50-client live fan-out benchmark!)

Also verifies GET / returns the web app HTML, /api/ready reports simulator healthy,
and live deliveries arrive continuously without exceeding the 3.0s target cadence
(small network jitter allowance in --max-gap-s).

Usage:
    python scripts/prod_smoke_test.py --url https://your-single-url.onrender.com --full --ws-clients 50 --ticks 3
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
    ws_clients: int = 50,
    ticks: int = 3,
    max_gap_s: float = 4.5,
) -> Dict[str, Any]:
    base = base_url.rstrip("/")
    ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
    report: Dict[str, Any] = {
        "target": base,
        "frontend_url": frontend_url or base,
        "mandatory_endpoints": {},
        "extra_checks": {},
        "ws_benchmark": {},
        "simulator_cadence": {},
        "overall": "PENDING",
    }
    failures: List[str] = []

    def record(bucket: str, name: str, ok: bool, detail: Any) -> None:
        report[bucket][name] = {"status": "PASS" if ok else "FAIL", "detail": detail}
        if not ok:
            failures.append(f"{name}: {detail}")

    connector = TCPConnector(limit=max(80, ws_clients + 30))
    timeout = ClientTimeout(total=20)
    async with ClientSession(connector=connector, timeout=timeout) as session:
        # Single-origin homepage HTML check
        try:
            async with session.get(f"{base}/") as r:
                txt = await r.text()
                record("extra_checks", "homepage_html", r.status == 200 and "krikbuzz" in txt.lower(), {"http": r.status})
        except Exception as exc:
            record("extra_checks", "homepage_html", False, f"{type(exc).__name__}: {exc}")

        if frontend_url and frontend_url.rstrip("/") != base:
            try:
                async with session.get(frontend_url.rstrip("/") + "/") as r:
                    record("extra_checks", "split_frontend_home", r.status == 200, {"http": r.status})
            except Exception as exc:
                record("extra_checks", "split_frontend_home", False, f"{type(exc).__name__}: {exc}")

        # 1. GET /api/health
        try:
            async with session.get(f"{base}/api/health") as r:
                body = await r.json()
                record("mandatory_endpoints", "GET /api/health", r.status == 200 and body == {"status": "ok"}, {"http": r.status, "body": body})
        except Exception as exc:
            record("mandatory_endpoints", "GET /api/health", False, f"{type(exc).__name__}: {exc}")
            report["overall"] = "FAIL"
            report["failures"] = failures
            return report

        # Readiness check
        try:
            async with session.get(f"{base}/api/ready") as r:
                body = await r.json()
                record(
                    "extra_checks",
                    "GET /api/ready",
                    r.status == 200 and body.get("status") == "ready",
                    {
                        "http": r.status,
                        "db": body.get("db"),
                        "redis": body.get("redis"),
                        "ai": body.get("ai"),
                        "simulatorLeader": body.get("simulatorLeader"),
                    },
                )
        except Exception as exc:
            record("extra_checks", "GET /api/ready", False, f"{type(exc).__name__}: {exc}")

        # 2. GET /api/matches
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
                record("mandatory_endpoints", "GET /api/matches", ok, {"http": r.status, "seq": latest_seq, "next": next_over})
        except Exception as exc:
            record("mandatory_endpoints", "GET /api/matches", False, f"{type(exc).__name__}: {exc}")

        # 3. GET /api/matches/demo/balls?since=0
        try:
            async with session.get(f"{base}/api/matches/demo/balls?since=0") as r:
                body = await r.json()
                balls = body.get("balls") or []
                seqs = [int(b["seq"]) for b in balls]
                ordered = len(seqs) >= 1 and seqs == sorted(seqs) and len(seqs) == len(set(seqs))
                record("mandatory_endpoints", "GET /api/matches/demo/balls?since=0", r.status == 200 and ordered, {"http": r.status, "count": len(balls), "min_seq": seqs[0] if seqs else None, "max_seq": seqs[-1] if seqs else None})
        except Exception as exc:
            record("mandatory_endpoints", "GET /api/matches/demo/balls?since=0", False, f"{type(exc).__name__}: {exc}")

        # 7. GET /api/matches/demo/leaderboard
        try:
            async with session.get(f"{base}/api/matches/demo/leaderboard") as r:
                body = await r.json()
                ok = r.status == 200 and isinstance(body.get("leaderboard"), list)
                record("mandatory_endpoints", "GET /api/matches/demo/leaderboard", ok, {"http": r.status, "players": len(body.get("leaderboard", []))})
        except Exception as exc:
            record("mandatory_endpoints", "GET /api/matches/demo/leaderboard", False, f"{type(exc).__name__}: {exc}")

        # 10. WS /ws?matchId=demo&since=0 (full replay from 0) + 50-client live benchmark
        try:
            ws_headers = {"Origin": frontend_url} if frontend_url else {}
            ws_zero = await session.ws_connect(f"{ws_base}/ws?matchId=demo&since=0", headers=ws_headers)
            first_msg = await ws_zero.receive_json(timeout=8)
            ok_zero = first_msg.get("type") == "ball" and isinstance(first_msg.get("seq"), int) and first_msg["seq"] >= 1
            await ws_zero.close()
            record("mandatory_endpoints", "WS /ws?matchId=demo&since=0", ok_zero, {"first_seq": first_msg.get("seq"), "type": first_msg.get("type")})

            # Refresh current seq right before opening N-client fan-out
            async with session.get(f"{base}/api/matches") as mr:
                start_seq = int((await mr.json())["matches"][0]["score"]["seq"])

            sockets = await asyncio.gather(
                *(session.ws_connect(f"{ws_base}/ws?matchId=demo&since={start_seq}", headers=ws_headers) for _ in range(ws_clients))
            )
            latencies: List[float] = []
            delivery_times: Dict[int, float] = {}
            missing = 0
            duplicates = 0
            order_err = 0

            async def listen(ws) -> None:
                nonlocal missing, duplicates, order_err
                last_seen = start_seq
                got = 0
                while got < ticks:
                    m = await ws.receive_json(timeout=15)
                    if m.get("type") != "ball":
                        continue
                    s = int(m["seq"])
                    if s <= last_seen:
                        duplicates += 1
                        continue
                    if s > last_seen + 1:
                        order_err += 1
                        missing += s - last_seen - 1
                    now = time.time()
                    latencies.append(max(0.0, (now - float(m["ts"])) * 1000.0))
                    delivery_times.setdefault(s, time.monotonic())
                    last_seen = s
                    got += 1

            t0 = time.perf_counter()
            await asyncio.gather(*(listen(ws) for ws in sockets))
            wall_s = round(time.perf_counter() - t0, 2)
            await asyncio.gather(*(ws.close() for ws in sockets))
            latencies.sort()

            seqs_seen = sorted(delivery_times)
            gaps = [round(delivery_times[seqs_seen[i]] - delivery_times[seqs_seen[i - 1]], 3) for i in range(1, len(seqs_seen))]
            max_gap = max(gaps) if gaps else 0.0
            report["simulator_cadence"] = {
                "seqs": seqs_seen,
                "inter_ball_gaps_s": gaps,
                "max_gap_s": max_gap,
                "continuous_pass": max_gap <= max_gap_s if gaps else True,
            }

            bench = {
                "clients": ws_clients,
                "ticks": ticks,
                "expected": ws_clients * ticks,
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
            record("extra_checks", f"ws_{ws_clients}_client_benchmark", missing == 0 and duplicates == 0 and order_err == 0 and bench["max_ms"] < 1500.0, bench)
            record("extra_checks", "simulator_continuous_cadence", report["simulator_cadence"]["continuous_pass"], report["simulator_cadence"])
        except Exception as exc:
            record("mandatory_endpoints", "WS /ws?matchId=demo&since=0", False, f"{type(exc).__name__}: {exc}")

        # 4, 5, 6, 8, 9 — Authenticated mandatory contract endpoints
        if full:
            tag = uuid.uuid4().hex[:8]
            email = f"smoke-{tag}@krikbuzz.test"
            pwd = f"Sm0ke!{tag}"
            try:
                # 4. POST /api/auth/signup
                async with session.post(f"{base}/api/auth/signup", json={"email": email, "name": "Smoke Fan", "password": pwd, "role": "admin"}) as r:
                    body = await r.json()
                    ok_su = r.status == 200 and bool(body.get("token")) and body.get("user", {}).get("role") == "fan"
                    record("mandatory_endpoints", "POST /api/auth/signup", ok_su, {"http": r.status, "role": body.get("user", {}).get("role")})

                # 5. POST /api/auth/login
                async with session.post(f"{base}/api/auth/login", json={"email": email, "password": pwd}) as r:
                    body = await r.json()
                    token = body.get("token", "")
                    ok_li = r.status == 200 and bool(token) and body.get("user", {}).get("email") == email
                    record("mandatory_endpoints", "POST /api/auth/login", ok_li, {"http": r.status})

                hdr = {"Authorization": f"Bearer {token}"}

                # Admin RBAC check
                async with session.post(f"{base}/api/matches/demo/simulate", json={}, headers=hdr) as r:
                    record("extra_checks", "admin_simulate_403_for_fan", r.status == 403, {"http": r.status})

                # 6. POST /api/matches/demo/predictions (+ duplicate 409)
                async with session.get(f"{base}/api/matches") as mr:
                    nx = (await mr.json())["matches"][0]["next"]
                pred = {"innings": nx[0], "over": nx[1], "bucket": "6-10"}
                async with session.post(f"{base}/api/matches/demo/predictions", json=pred, headers=hdr) as r1:
                    s1 = r1.status
                async with session.post(f"{base}/api/matches/demo/predictions", json=pred, headers=hdr) as r2:
                    s2 = r2.status
                record("mandatory_endpoints", "POST /api/matches/demo/predictions", s1 == 200 and s2 == 409, {"first": s1, "duplicate": s2})

                # 8. POST /api/matches/demo/chat (+ abuse 422)
                async with session.post(f"{base}/api/matches/demo/chat", json={"text": "Great match!"}, headers=hdr) as r_ok:
                    s_ok = r_ok.status
                async with session.post(f"{base}/api/matches/demo/chat", json={"text": "you are an idiot"}, headers=hdr) as r_bad:
                    s_bad = r_bad.status
                record("mandatory_endpoints", "POST /api/matches/demo/chat", s_ok in (200, 503) and s_bad == 422, {"cheer_http": s_ok, "abuse_http": s_bad})
                if s_ok == 503:
                    record("extra_checks", "chat_live_moderation_available", False, "HTTP 503 on cheer (provider unavailable/quota exhausted)")

                # 9. POST /api/matches/demo/ask
                async with session.post(f"{base}/api/matches/demo/ask", json={"question": "What is the current score?"}, headers=hdr) as r:
                    body = await r.json()
                    ok_ask = r.status == 200 and isinstance(body.get("answer"), str) and isinstance(body.get("seq"), int) and not body.get("refused")
                    record("mandatory_endpoints", "POST /api/matches/demo/ask", ok_ask, {"http": r.status, "source": body.get("source"), "seq": body.get("seq")})

                # Logout revocation
                async with session.post(f"{base}/api/auth/logout", headers=hdr) as r:
                    lo = r.status
                async with session.get(f"{base}/api/auth/me", headers=hdr) as r:
                    me = r.status
                record("extra_checks", "auth_logout_revocation", lo == 200 and me == 401, {"logout": lo, "me_after": me})
            except Exception as exc:
                record("extra_checks", "full_auth_e2e", False, f"{type(exc).__name__}: {exc}")

    report["overall"] = "PASS" if not failures else "FAIL"
    report["failures"] = failures
    return report


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--url", required=True, help="Single public base URL (e.g. https://krikbuzz-live.onrender.com)")
    p.add_argument("--frontend-url", default="", help="Optional separate frontend URL if split")
    p.add_argument("--full", action="store_true", help="Run all 10 mandatory endpoints including auth, predictions, chat, ask")
    p.add_argument("--ws-clients", type=int, default=50)
    p.add_argument("--ticks", type=int, default=3)
    p.add_argument("--max-gap-s", type=float, default=4.5)
    args = p.parse_args()
    res = asyncio.run(
        run_smoke(
            args.url,
            frontend_url=args.frontend_url,
            full=args.full,
            ws_clients=args.ws_clients,
            ticks=args.ticks,
            max_gap_s=args.max_gap_s,
        )
    )
    print(json.dumps(res, indent=2))
    if res["overall"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
