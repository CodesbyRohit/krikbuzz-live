"""Final 101+ Acceptance Audit against live production URL.

Checks:
1. Reconnect replay after 10s, 30s, and 60s disconnects (exact-once, ordered, before live balls)
2. Prediction scoring (exact +10, adjacent +3, incorrect 0), over locking (409), duplicate (409), WS leaderboard update
3. Production chat rate limiting (5 allowed, 6th returns HTTP 429 within 10s) + abuse 422
4. Sustained Gemini commentary coverage across >= 30 deliveries (AI vs fallback %, latency, factual validation)
5. AI innings summaries (exact 3 highlights referencing valid persisted delivery sequences)
6. Web Push VAPID public endpoint & validation
8. Public secret exposure & diagnostic endpoint security audit (headers, CORS, WS Origin, dotfiles)

Does NOT expose secrets. Does NOT purchase anything or mutate production code.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp import ClientSession, ClientTimeout, TCPConnector

from krikbuzz.ai import validate_commentary
from krikbuzz.cricket import points

BASE = os.getenv("PROD_URL", "https://krikbuzz-live-77m9.onrender.com").rstrip("/")
WS_BASE = BASE.replace("https://", "wss://").replace("http://", "ws://")


async def _signup(session: ClientSession, prefix: str) -> Tuple[str, str]:
    tag = uuid.uuid4().hex[:8]
    email = f"{prefix}-{tag}@krikbuzz-audit.test"
    pwd = f"Aud!t{tag}99"
    async with session.post(f"{BASE}/api/auth/signup", json={"email": email, "name": prefix.title(), "password": pwd, "role": "admin"}) as r:
        body = await r.json()
        assert r.status == 200 and body.get("user", {}).get("role") == "fan", (r.status, body)
        return email, body["token"]


async def _logout(session: ClientSession, token: str) -> None:
    try:
        async with session.post(f"{BASE}/api/auth/logout", headers={"Authorization": f"Bearer {token}"}) as _:
            pass
    except Exception:
        pass


async def _audit_security(session: ClientSession) -> Dict[str, Any]:
    out: Dict[str, Any] = {"headers": {}, "sensitive_paths": {}, "cors_ws_origin": {}, "diagnostics": {}}
    # Security headers on / and /api/health
    async with session.get(f"{BASE}/") as r:
        for h in [
            "Content-Security-Policy",
            "Strict-Transport-Security",
            "X-Content-Type-Options",
            "X-Frame-Options",
            "Referrer-Policy",
            "Permissions-Policy",
            "Cross-Origin-Opener-Policy",
            "Server",
        ]:
            out["headers"][h] = r.headers.get(h)

    # Probe sensitive paths — must NEVER expose source/secrets/db
    for p in ["/.env", "/.git/config", "/server.py", "/match.db", "/krikbuzz/config.py", "/requirements.txt", "/Dockerfile"]:
        async with session.get(f"{BASE}{p}") as r:
            body = (await r.read())[:80]
            out["sensitive_paths"][p] = {"http": r.status, "exposed": r.status == 200 and len(body) > 0}

    # CORS + WS Origin rejection for evil origin
    async with session.options(f"{BASE}/api/matches", headers={"Origin": "https://evil.attacker.example"}) as r:
        out["cors_ws_origin"]["evil_cors_preflight_http"] = r.status
    async with session.get(f"{BASE}/ws?matchId=demo&since=0", headers={"Origin": "https://evil.attacker.example"}) as r:
        out["cors_ws_origin"]["evil_ws_origin_http"] = r.status

    # Diagnostic endpoints visibility
    async with session.get(f"{BASE}/api/ready") as r:
        rb = await r.json()
        out["diagnostics"]["api_ready_http"] = r.status
        out["diagnostics"]["api_ready_keys"] = sorted(rb.keys()) if isinstance(rb, dict) else []
        out["diagnostics"]["api_ready_sample"] = rb
        raw = json.dumps(rb)
        out["diagnostics"]["ready_contains_secret_word"] = any(
            k in raw for k in ("AIza", "postgres://", "postgresql://", "redis://", "private_key", "BEGIN PRIVATE")
        )
    async with session.get(f"{BASE}/api/metrics") as r:
        txt = await r.text()
        out["diagnostics"]["api_metrics_http"] = r.status
        out["diagnostics"]["api_metrics_protected"] = r.status in (401, 403, 404)
        out["diagnostics"]["api_metrics_bytes"] = len(txt)
    async with session.get(f"{BASE}/config.js") as r:
        cfg_txt = await r.text()
        out["diagnostics"]["config_js_http"] = r.status
        out["diagnostics"]["config_js_clean"] = "AIza" not in cfg_txt and "GEMINI" not in cfg_txt

    # Push VAPID endpoint check
    async with session.get(f"{BASE}/api/push/vapid-public-key") as r:
        pb = await r.json()
        out["diagnostics"]["push_vapid_http"] = r.status
        out["diagnostics"]["push_enabled"] = pb.get("enabled")
        out["diagnostics"]["push_key_len"] = len(pb.get("publicKey") or "")
    async with session.post(f"{BASE}/api/push/subscribe", json={"endpoint": "http://insecure.example/p", "keys": {"p256dh": "a" * 30, "auth": "b" * 20}}) as r:
        out["diagnostics"]["push_rejects_http_endpoint"] = r.status

    return out


async def _audit_chat_rate_limit(session: ClientSession) -> Dict[str, Any]:
    _, tok = await _signup(session, "rl")
    hdr = {"Authorization": f"Bearer {tok}"}
    try:
        # Use repeated benign cheer so we test rate limiter cleanly without burning extra Gemini calls after #1 cache
        statuses: List[Dict[str, Any]] = []
        t0 = time.perf_counter()
        for i in range(6):
            rt0 = time.perf_counter()
            async with session.post(f"{BASE}/api/matches/demo/chat", json={"text": "Great bowling team!"}, headers=hdr) as r:
                body = await r.json()
                statuses.append({"n": i + 1, "http": r.status, "code": body.get("code"), "ms": round((time.perf_counter() - rt0) * 1000, 1)})
        elapsed = round(time.perf_counter() - t0, 2)

        # Abuse check (HTTP 422)
        async with session.post(f"{BASE}/api/matches/demo/chat", json={"text": "you are an idiot"}, headers=hdr) as r:
            abuse_status = r.status
            abuse_body = await r.json()

        return {
            "elapsed_s": elapsed,
            "messages": statuses,
            "status_sequence": [x["http"] for x in statuses],
            "rate_limit_pass": [x["http"] for x in statuses] == [200, 200, 200, 200, 200, 429],
            "abuse_http": abuse_status,
            "abuse_code": abuse_body.get("code"),
        }
    finally:
        await _logout(session, tok)


async def _audit_summaries(session: ClientSession) -> Dict[str, Any]:
    async with session.get(f"{BASE}/api/matches/demo/summaries") as r:
        data = await r.json()
    summaries = data.get("summaries") or []
    verified = []
    for s in summaries[:3]:
        hls = s.get("highlights") or []
        seqs = [int(h["seq"]) for h in hls if isinstance(h.get("seq"), int)]
        min_s = min(seqs) if seqs else 1
        # Verify referenced seqs exist in persisted DB
        existing = set()
        async with session.get(f"{BASE}/api/matches/demo/balls?since={max(0, min_s - 1)}&limit=1000") as br:
            balls = (await br.json()).get("balls") or []
            existing = {int(b["seq"]) for b in balls}
        verified.append({
            "innings": s.get("innings"),
            "team": s.get("team"),
            "finalScore": s.get("finalScore"),
            "source": s.get("source"),
            "highlight_count": len(hls),
            "seqs": seqs,
            "all_seqs_exist_in_db": all(sq in existing for sq in seqs),
            "highlights": hls,
        })
    return {
        "total_summaries_persisted": len(summaries),
        "checked": verified,
        "all_have_3_valid_highlights": bool(verified) and all(v["highlight_count"] == 3 and v["all_seqs_exist_in_db"] for v in verified),
    }


async def _verify_replay(session: ClientSession, disconnect_seq: int, wait_s: int) -> Dict[str, Any]:
    await asyncio.sleep(wait_s)
    async with session.get(f"{BASE}/api/matches") as r:
        current_seq = int((await r.json())["matches"][0]["score"]["seq"])
    expected_missed = list(range(disconnect_seq + 1, current_seq + 1))

    t0 = time.perf_counter()
    ws = await session.ws_connect(f"{WS_BASE}/ws?matchId=demo&since={disconnect_seq}")
    received: List[int] = []
    try:
        target_total = len(expected_missed) + 2  # all missed + 2 subsequent live balls
        while len(received) < target_total:
            m = await ws.receive_json(timeout=12)
            if m.get("type") == "ball":
                received.append(int(m["seq"]))
    finally:
        await ws.close()

    replay_ms = round((time.perf_counter() - t0) * 1000, 1)
    expected_full = list(range(disconnect_seq + 1, disconnect_seq + 1 + len(received)))
    missed_slice = received[: len(expected_missed)]
    live_slice = received[len(expected_missed) :]
    return {
        "disconnect_after_s": wait_s,
        "disconnect_seq": disconnect_seq,
        "current_seq_on_reconnect": current_seq,
        "missed_count": len(expected_missed),
        "received_missed": missed_slice[:5] + (["..."] if len(missed_slice) > 10 else []) + missed_slice[-5:] if len(missed_slice) > 10 else missed_slice,
        "received_live_after_replay": live_slice,
        "exact_once_in_order_before_live": received == expected_full,
        "duplicates": len(received) - len(set(received)),
        "recovery_including_2_live_ms": replay_ms,
    }


async def _audit_predictions(session: ClientSession) -> Dict[str, Any]:
    # Sign up 3 users picking 0-5, 6-10, 11+ on the next predictable over
    _, t_low = await _signup(session, "pred-low")
    _, t_mid = await _signup(session, "pred-mid")
    _, t_high = await _signup(session, "pred-high")
    _, t_late = await _signup(session, "pred-late")
    tokens = [t_low, t_mid, t_high, t_late]
    try:
        async with session.get(f"{BASE}/api/matches") as r:
            m = (await r.json())["matches"][0]
            target_inn, target_ov = m["next"]
            start_seq = int(m["score"]["seq"])

        # Test future over manipulation rejected (409)
        async with session.post(
            f"{BASE}/api/matches/demo/predictions",
            json={"innings": target_inn, "over": target_ov + 3, "bucket": "0-5"},
            headers={"Authorization": f"Bearer {t_low}"},
        ) as r:
            future_status = r.status

        # Submit 0-5, 6-10, 11+
        picks = {}
        for name, tok, bucket in [("low", t_low, "0-5"), ("mid", t_mid, "6-10"), ("high", t_high, "11+")]:
            async with session.post(
                f"{BASE}/api/matches/demo/predictions",
                json={"innings": target_inn, "over": target_ov, "bucket": bucket},
                headers={"Authorization": f"Bearer {tok}"},
            ) as r:
                picks[name] = {"bucket": bucket, "http": r.status}

        # Duplicate pick rejected (409)
        async with session.post(
            f"{BASE}/api/matches/demo/predictions",
            json={"innings": target_inn, "over": target_ov, "bucket": "0-5"},
            headers={"Authorization": f"Bearer {t_low}"},
        ) as r:
            dup_status = r.status

        # Listen on WS until target over starts (verify late pick 409) AND finishes (verify WS leaderboard event!)
        ws = await session.ws_connect(f"{WS_BASE}/ws?matchId=demo&since={start_seq}")
        late_status = None
        over_runs = None
        ws_lb_received = False
        deadline = time.monotonic() + 75.0
        try:
            while time.monotonic() < deadline:
                msg = await ws.receive_json(timeout=12)
                if msg.get("type") == "ball":
                    if msg["innings"] == target_inn and msg["over"] == target_ov and late_status is None:
                        # First delivery of target over just landed — try late prediction!
                        async with session.post(
                            f"{BASE}/api/matches/demo/predictions",
                            json={"innings": target_inn, "over": target_ov, "bucket": "6-10"},
                            headers={"Authorization": f"Bearer {t_late}"},
                        ) as lr:
                            late_status = lr.status
                    if msg["innings"] == target_inn and msg["over"] == target_ov and msg.get("done"):
                        over_runs = int(msg["overRuns"])
                    if msg["innings"] > target_inn or (msg["innings"] == target_inn and msg["over"] > target_ov and over_runs is None):
                        # Innings ended early
                        break
                elif msg.get("type") == "leaderboard":
                    if msg.get("innings") == target_inn and msg.get("over") == target_ov:
                        ws_lb_received = True
                        if over_runs is not None:
                            break
        finally:
            await ws.close()

        # Verify scored points for all 3 users against exact formula
        scored = {}
        for name, tok, bucket in [("low", t_low, "0-5"), ("mid", t_mid, "6-10"), ("high", t_high, "11+")]:
            async with session.get(f"{BASE}/api/matches/demo/predictions/me", headers={"Authorization": f"Bearer {tok}"}) as r:
                me = await r.json()
                row = next((h for h in me.get("history", []) if h["innings"] == target_inn and h["over"] == target_ov), None)
                exp_pts = points(bucket, over_runs) if over_runs is not None else None
                scored[name] = {
                    "bucket": bucket,
                    "expected_points": exp_pts,
                    "actual_points": row.get("points") if row else None,
                    "actual_runs": row.get("actualRuns") if row else None,
                    "rank": me.get("rank"),
                    "match": (row is not None and row.get("points") == exp_pts) if exp_pts is not None else False,
                }

        return {
            "target": [target_inn, target_ov],
            "over_runs": over_runs,
            "future_over_http": future_status,
            "picks_http": picks,
            "duplicate_http": dup_status,
            "late_pick_after_first_ball_http": late_status,
            "ws_leaderboard_broadcast": ws_lb_received,
            "scores": scored,
            "observed_points_values": sorted({v["actual_points"] for v in scored.values() if v["actual_points"] is not None}),
            "all_scores_match_formula": over_runs is not None and all(v["match"] for v in scored.values()),
        }
    finally:
        for tok in tokens:
            await _logout(session, tok)


async def _audit_commentary_30(session: ClientSession, start_seq: int, target_balls: int = 32) -> Dict[str, Any]:
    balls_seen: Dict[int, Dict[str, Any]] = {}
    ball_rx_ts: Dict[int, float] = {}
    comm_updates: Dict[int, Dict[str, Any]] = {}
    comm_delays_ms: List[float] = []

    ws = await session.ws_connect(f"{WS_BASE}/ws?matchId=demo&since={start_seq}")
    deadline = time.monotonic() + 105.0
    try:
        while time.monotonic() < deadline:
            if len(balls_seen) >= target_balls:
                # Wait briefly for final micro-batch flush (~8s)
                if len(comm_updates) >= len(balls_seen) or (time.monotonic() - max(ball_rx_ts.values())) > 10.0:
                    break
            try:
                msg = await ws.receive_json(timeout=10)
            except asyncio.TimeoutError:
                break
            now = time.time()
            if msg.get("type") == "ball":
                sq = int(msg["seq"])
                if sq not in balls_seen and len(balls_seen) < target_balls:
                    balls_seen[sq] = msg
                    ball_rx_ts[sq] = now
            elif msg.get("type") == "commentary":
                sq = int(msg["seq"])
                comm_updates[sq] = msg
                if sq in ball_rx_ts:
                    comm_delays_ms.append(round((now - ball_rx_ts[sq]) * 1000, 1))
    finally:
        await ws.close()

    # Cross-check persisted DB state via HTTP
    min_seq = min(balls_seen) if balls_seen else start_seq + 1
    persisted: Dict[int, Dict[str, Any]] = {}
    async with session.get(f"{BASE}/api/matches/demo/balls?since={min_seq - 1}&limit=200") as r:
        for b in (await r.json()).get("balls") or []:
            persisted[int(b["seq"])] = b

    ai_count = 0
    fb_count = 0
    fact_ok = 0
    fact_fail = []
    samples = []
    for sq in sorted(balls_seen):
        pb = persisted.get(sq, balls_seen[sq])
        src = pb.get("commentarySource", "fallback")
        txt = pb.get("commentary", "")
        if src == "ai":
            ai_count += 1
            ok, reason = validate_commentary(txt, pb)
            if ok:
                fact_ok += 1
            else:
                fact_fail.append({"seq": sq, "event": pb.get("event"), "reason": reason, "text": txt})
            if len(samples) < 6:
                samples.append({"seq": sq, "event": pb.get("event"), "source": src, "text": txt})
        else:
            fb_count += 1

    total = ai_count + fb_count
    comm_delays_ms.sort()
    p50 = comm_delays_ms[len(comm_delays_ms) // 2] if comm_delays_ms else 0.0
    p95 = comm_delays_ms[max(0, int(len(comm_delays_ms) * 0.95) - 1)] if comm_delays_ms else 0.0
    async with session.get(f"{BASE}/api/ready") as rr:
        ready_after = await rr.json()

    return {
        "total_balls": total,
        "ai_count": ai_count,
        "fallback_count": fb_count,
        "ai_pct": round(100.0 * ai_count / total, 1) if total else 0.0,
        "fallback_pct": round(100.0 * fb_count / total, 1) if total else 0.0,
        "ws_commentary_updates_received": len(comm_updates),
        "commentary_delay_ms": {"p50": p50, "p95": p95, "max": comm_delays_ms[-1] if comm_delays_ms else 0.0},
        "fact_validated_ai_ok": fact_ok,
        "fact_validated_ai_failures": fact_fail,
        "ai_status_after": ready_after.get("ai"),
        "samples": samples,
    }


async def main() -> None:
    report: Dict[str, Any] = {"production_url": BASE, "started_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    async with ClientSession(connector=TCPConnector(limit=40), timeout=ClientTimeout(total=20)) as session:
        # Initial snapshot seq
        async with session.get(f"{BASE}/api/matches") as r:
            snap = await r.json()
            start_seq = int(snap["matches"][0]["score"]["seq"])
        report["initial_seq"] = start_seq

        # Run quick audits first
        report["security_audit"] = await _audit_security(session)
        report["chat_rate_limit"] = await _audit_chat_rate_limit(session)
        report["innings_summaries"] = await _audit_summaries(session)

        # Refresh anchor seq right before concurrent 10/30/60s replays + predictions + 32-ball AI coverage!
        async with session.get(f"{BASE}/api/matches") as r:
            anchor_seq = int((await r.json())["matches"][0]["score"]["seq"])

        r10, r30, r60, preds, comm = await asyncio.gather(
            _verify_replay(session, anchor_seq, 10),
            _verify_replay(session, anchor_seq, 30),
            _verify_replay(session, anchor_seq, 60),
            _audit_predictions(session),
            _audit_commentary_30(session, anchor_seq, 32),
        )
        report["reconnect_replays"] = {"10s": r10, "30s": r30, "60s": r60}
        report["predictions_scoring"] = preds
        report["sustained_commentary_30"] = comm

    out = ROOT / "artifacts" / "prod_final_audit.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
