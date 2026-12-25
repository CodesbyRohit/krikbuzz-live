"""Main aiohttp application factory for Krikbuzz Live."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

from aiohttp import web

from .ai import AIService
from .config import Settings, load_settings
from .cricket import BUCKETS, choose_event, compute_momentum, delivery, upcoming
from .db import Database
from .logging_util import configure_logging, log_event
from .metrics import MetricsRegistry
from .pubsub import EventBus
from .push import PushService, is_valid_push_endpoint
from .security import (
    ApiError,
    AuthUser,
    apply_security_headers,
    check,
    digest_token,
    extract_bearer_token,
    generate_token,
    get_client_ip,
    hash_password,
    is_origin_allowed,
    validate_email,
    validate_name,
    validate_password,
    verify_password,
)
from .ws import WebSocketHub

PUBLIC_DIR = Path(__file__).resolve().parent.parent / "public"
ALLOWED_REACTIONS = {"🔥", "🏏", "👏", "🎉", "😱", "6️⃣"}


def _json_response(data: Any, status: int = 200) -> web.Response:
    return web.json_response(data, status=status)


def _parse_since(req: web.Request) -> int:
    raw = req.query.get("since", "0")
    try:
        n = int(raw)
    except ValueError:
        raise ApiError(400, "Invalid 'since' sequence number", "invalid_since")
    check(0 <= n < 2**63, 400, "Invalid 'since' sequence number", "invalid_since")
    return n


async def _read_json(req: web.Request, *, required: bool = False) -> Dict[str, Any]:
    if not req.can_read_body:
        if required:
            raise ApiError(400, "JSON body required", "missing_body")
        return {}
    raw = await req.read()
    if not raw:
        if required:
            raise ApiError(400, "JSON body required", "missing_body")
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ApiError(400, "Malformed JSON payload", "invalid_json")
    check(isinstance(data, dict), 400, "Expected JSON object", "invalid_json")
    return data


def _validate_text_field(d: Dict[str, Any], key: str, max_len: int) -> str:
    val = d.get(key)
    check(isinstance(val, str), 400, f"'{key}' must be a string", f"invalid_{key}")
    cleaned = val.strip()
    check(bool(cleaned) and len(cleaned) <= max_len, 400, f"'{key}' must be 1 to {max_len} characters", f"invalid_{key}")
    return cleaned


class KrikbuzzRuntime:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.logger = configure_logging(settings.log_level, settings.instance_id)
        self.metrics = MetricsRegistry(settings.instance_id)
        self.db = Database(settings, self.metrics)
        self.bus = EventBus(settings, self.metrics)
        self.ws_hub = WebSocketHub(settings, self.db, self.metrics)
        self.ai = AIService(settings, self.metrics)
        self.push = PushService(settings, self.db, self.metrics)
        self.tasks: Set[asyncio.Task[Any]] = set()
        self.stop_event = asyncio.Event()
        self.is_leader = False
        self.last_tick_mono = 0.0
        self.next_ball_eta_ts: Optional[float] = None
        self.rng = random.Random()
        self._sim_lock = asyncio.Lock()
        self._commentary_queue: Deque[Tuple[str, Dict[str, Any], float]] = deque()
        self._commentary_queued_keys: Set[Tuple[str, int]] = set()
        self._commentary_wake = asyncio.Event()

    def spawn(self, coro: Any) -> asyncio.Task[Any]:
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    async def publish(self, match_id: str, obj: Dict[str, Any]) -> None:
        raw = json.dumps(obj, separators=(",", ":"))
        await self.bus.publish(match_id, raw)

    def _enqueue_commentary(self, match_id: str, ball: Dict[str, Any]) -> None:
        key = (match_id, int(ball["seq"]))
        if key in self._commentary_queued_keys:
            return
        max_q = self.settings.ai_commentary_queue_max
        while len(self._commentary_queue) >= max_q:
            old_mid, old_ball, _ = self._commentary_queue.popleft()
            self._commentary_queued_keys.discard((old_mid, int(old_ball["seq"])))
            self.metrics.inc("ai_commentary_dropped")
            self.metrics.inc("ai_commentary_fallback")
        self._commentary_queue.append((match_id, dict(ball), time.monotonic()))
        self._commentary_queued_keys.add(key)
        self.metrics.set_gauge("ai_commentary_queue_depth", len(self._commentary_queue))
        self._commentary_wake.set()

    async def _commentary_worker(self) -> None:
        """Background quota-aware micro-batch worker: never blocks live WebSocket delivery."""
        batch_size = self.settings.ai_commentary_batch_size
        flush_s = self.settings.ai_commentary_flush_seconds
        while not self.stop_event.is_set():
            if not self._commentary_queue:
                self._commentary_wake.clear()
                try:
                    await asyncio.wait_for(self._commentary_wake.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                continue
            oldest_ts = self._commentary_queue[0][2]
            age = time.monotonic() - oldest_ts
            if len(self._commentary_queue) < batch_size and age < flush_s:
                wait_for = max(0.05, min(flush_s - age, 0.5))
                self._commentary_wake.clear()
                try:
                    await asyncio.wait_for(self._commentary_wake.wait(), timeout=wait_for)
                except asyncio.TimeoutError:
                    pass
                continue

            # Drain up to batch_size items grouped by match_id
            items: List[Tuple[str, Dict[str, Any]]] = []
            for _ in range(min(batch_size, len(self._commentary_queue))):
                mid, ball, _ = self._commentary_queue.popleft()
                self._commentary_queued_keys.discard((mid, int(ball["seq"])))
                items.append((mid, ball))
            self.metrics.set_gauge("ai_commentary_queue_depth", len(self._commentary_queue))

            grouped: Dict[str, List[Dict[str, Any]]] = {}
            for mid, ball in items:
                grouped.setdefault(mid, []).append(ball)

            for mid, batch_balls in grouped.items():
                try:
                    results = await self.ai.generate_commentary_batch(batch_balls)
                    for b in batch_balls:
                        seq = int(b["seq"])
                        text, source = results.get(seq, (str(b.get("commentary", "")), "fallback"))
                        if source == "ai" and text != b.get("commentary"):
                            await self.db.update_ball_commentary(mid, seq, text, source)
                            await self.publish(
                                mid,
                                {
                                    "type": "commentary",
                                    "matchId": mid,
                                    "seq": seq,
                                    "commentary": text,
                                    "commentarySource": source,
                                },
                            )
                except Exception as exc:
                    log_event(self.logger, logging.WARNING, "commentary_batch_error", error=type(exc).__name__)

    async def _enrich_commentary(self, match_id: str, ball: Dict[str, Any]) -> None:
        self._enqueue_commentary(match_id, ball)

    async def _build_innings_summary(self, match_id: str, innings: int, team: str) -> None:
        try:
            inn_balls = await self.db.get_balls_for_innings(match_id, innings)
            if not inn_balls:
                return
            summary = await self.ai.generate_innings_summary(inn_balls)
            if not summary:
                return
            await self.db.save_innings_summary(match_id, innings, team, summary, summary.get("source", "fallback"))
            await self.publish(
                match_id,
                {
                    "type": "innings_summary",
                    "matchId": match_id,
                    "innings": innings,
                    "team": team,
                    "summary": summary,
                },
            )
            await self.push.notify_event(
                match_id,
                event_kind="innings",
                title=f"Innings Complete • {summary['finalScore']}",
                body=summary.get("narrative", "View full scorecard and highlights."),
                url=f"/?matchId={match_id}#summary",
                tag=f"innings-{match_id}-{innings}",
                seq=int(summary.get("endSeq", 0)),
            )
        except Exception as exc:
            log_event(self.logger, logging.WARNING, "innings_summary_error", error=type(exc).__name__)

    async def _notify_wicket(self, match_id: str, ball: Dict[str, Any]) -> None:
        try:
            await self.push.notify_event(
                match_id,
                event_kind="wicket",
                title=f"WICKET! {ball['team']} {ball['runs']}/{ball['wickets']} ({ball['overs']} ov)",
                body=f"{ball['batter']} out ({ball.get('dismissal', 'wicket')}) off {ball['bowler']}",
                url=f"/?matchId={match_id}&seq={ball['seq']}",
                tag=f"wicket-{match_id}-{ball['seq']}",
                seq=int(ball["seq"]),
            )
        except Exception as exc:
            log_event(self.logger, logging.WARNING, "wicket_push_error", error=type(exc).__name__)

    async def tick(self, match_id: Optional[str] = None, forced_event: Any = None) -> Dict[str, Any]:
        """Execute one atomic persist-before-publish simulation delivery."""
        mid = match_id or self.settings.match_id
        t0 = time.perf_counter()
        async with self._sim_lock:
            def _builder(prev: Optional[Dict[str, Any]]) -> Dict[str, Any]:
                ev = forced_event if forced_event is not None else choose_event(prev, self.rng)
                b = delivery(prev, ev, dismissal_rng=self.rng)
                b["matchId"] = mid
                return b

            ball, finalized = await self.db.record_ball_and_finalize(mid, _builder)

        self.metrics.inc("balls_generated")
        self.metrics.set_gauge("last_ball_seq", float(ball["seq"]))
        self.metrics.set_gauge("simulator_last_heartbeat_ts", time.time())
        self.metrics.observe("sim_tick_duration_ms", (time.perf_counter() - t0) * 1000.0)
        self.next_ball_eta_ts = time.time() + self.settings.sim_interval_seconds

        # Attach authoritative timing metadata only inside live broadcast envelope
        ball_out = dict(ball)
        ball_out["nextBallEtaTs"] = self.next_ball_eta_ts
        await self.publish(mid, ball_out)
        self.metrics.inc("balls_broadcast")

        if finalized:
            lb = await self.db.get_leaderboard(mid, limit=100)
            await self.publish(
                mid,
                {
                    "type": "leaderboard",
                    "matchId": mid,
                    "innings": ball["innings"],
                    "over": ball["over"],
                    "overRuns": ball["overRuns"],
                    "leaderboard": lb,
                },
            )

        # All slow/external work runs strictly off the ball-delivery path
        if self.ai.configured:
            self._enqueue_commentary(mid, ball)
        if ball.get("event") == "W":
            self.spawn(self._notify_wicket(mid, dict(ball)))
        if ball.get("end"):
            self.spawn(self._build_innings_summary(mid, int(ball["innings"]), str(ball["team"])))

        return ball

    async def simulator_loop(self) -> None:
        mid = self.settings.match_id
        interval = self.settings.sim_interval_seconds
        log_event(self.logger, logging.INFO, "simulator_loop_started", role=self.settings.process_role, interval=interval)
        next_at = time.monotonic()
        try:
            while not self.stop_event.is_set():
                # Leader election ensures only ONE instance simulates (Redis lease or PG advisory lock)
                try:
                    if self.bus.uses_redis:
                        acquired = await self.bus.acquire_leader_lease(mid, ttl_ms=max(6000, int(interval * 3000)))
                    elif self.db.is_postgres and self.settings.process_role in {"all", "simulator"}:
                        acquired = await self.db.acquire_pg_leader_lock()
                    else:
                        acquired = self.settings.process_role in {"all", "simulator"}
                except Exception:
                    acquired = False

                self.is_leader = acquired
                self.metrics.set_gauge("simulator_is_leader", 1.0 if acquired else 0.0)

                if acquired:
                    try:
                        await self.tick(mid)
                    except Exception as exc:
                        log_event(self.logger, logging.ERROR, "simulator_tick_failed", error=type(exc).__name__)
                    now = time.monotonic()
                    next_at = max(next_at + interval, now + 0.05)
                    wait_s = max(0.0, next_at - now)
                else:
                    # Standby gateway checks lease periodically
                    wait_s = min(interval, 1.5)
                    next_at = time.monotonic() + wait_s

                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=wait_s)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass
        finally:
            if self.is_leader:
                if self.bus.uses_redis:
                    await self.bus.release_leader_lease(mid)
                elif self.db.is_postgres:
                    await self.db.release_pg_leader_lock()
            self.is_leader = False
            self.metrics.set_gauge("simulator_is_leader", 0.0)


def create_app(settings: Optional[Settings] = None) -> web.Application:
    cfg = settings or load_settings()
    rt = KrikbuzzRuntime(cfg)

    @web.middleware
    async def error_and_security_middleware(req: web.Request, handler: Any) -> web.StreamResponse:
        if req.method == "OPTIONS":
            origin = req.headers.get("Origin")
            if origin and not is_origin_allowed(origin, req, cfg):
                return _json_response({"error": "Origin not allowed", "code": "cors_denied"}, status=403)
            resp = web.Response(status=204)
            apply_security_headers(resp, req, cfg)
            return resp

        try:
            resp = await handler(req)
        except ApiError as exc:
            payload: Dict[str, Any] = {"error": exc.message, "code": exc.code}
            if exc.extra:
                payload.update(exc.extra)
            resp = _json_response(payload, status=exc.status)
        except web.HTTPException as exc:
            resp = _json_response({"error": exc.reason or "Request error", "code": f"http_{exc.status}"}, status=exc.status)
        except Exception as exc:
            rt.metrics.inc("http_errors_5xx")
            log_event(rt.logger, logging.ERROR, "unhandled_error", path=req.path, error=type(exc).__name__)
            resp = _json_response({"error": "Internal server error", "code": "internal_error"}, status=500)

        apply_security_headers(resp, req, cfg)
        return resp

    app = web.Application(middlewares=[error_and_security_middleware], client_max_size=cfg.api_max_body_bytes)
    app["runtime"] = rt

    async def on_startup(_app: web.Application) -> None:
        await rt.db.connect()
        await rt.push.init()
        await rt.ai.start()
        await rt.bus.start(rt.ws_hub.deliver_local, cfg.match_id)
        if rt.ai.configured:
            rt.spawn(rt._commentary_worker())

        # Ensure match always has an opening delivery when starting empty & autostart enabled
        last = await rt.db.get_last_ball(cfg.match_id, hydrate=True)
        if last is None and cfg.sim_autostart and cfg.process_role in {"all", "simulator"}:
            await rt.tick(cfg.match_id)

        if cfg.sim_autostart and cfg.process_role in {"all", "simulator"}:
            rt.spawn(rt.simulator_loop())
        elif cfg.process_role == "gateway":
            log_event(rt.logger, logging.INFO, "gateway_mode_started", instance=cfg.instance_id)

    async def on_cleanup(_app: web.Application) -> None:
        rt.stop_event.set()
        await rt.ws_hub.shutdown()
        for t in list(rt.tasks):
            t.cancel()
        if rt.tasks:
            await asyncio.gather(*rt.tasks, return_exceptions=True)
        await rt.bus.close()
        await rt.ai.close()
        await rt.db.close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    # ------------------------------------------------------------------
    # Auth helper
    # ------------------------------------------------------------------
    async def require_auth(req: web.Request) -> AuthUser:
        token = extract_bearer_token(req)
        check(bool(token), 401, "Please sign in", "auth_required")
        token_h = digest_token(token)  # type: ignore[arg-type]
        u = await rt.db.get_session_user(token_h)
        check(u is not None, 401, "Session expired or invalid", "auth_invalid")
        return AuthUser(
            email=u["email"],
            user_id=u["user_id"],
            name=u["name"],
            role=u["role"],
            token_hash=token_h,
        )

    def ensure_match(req: web.Request) -> str:
        mid = req.match_info.get("id", "")
        check(mid == cfg.match_id, 404, "Unknown match", "match_not_found")
        return mid

    # ------------------------------------------------------------------
    # Health, Readiness & Metrics
    # ------------------------------------------------------------------
    async def health(_req: web.Request) -> web.Response:
        # Strict contract match: {"status":"ok"}
        return _json_response({"status": "ok"})

    async def ready(_req: web.Request) -> web.Response:
        db_ok = await rt.db.ping()
        redis_ok = await rt.bus.ping()
        ok = db_ok and (redis_ok or not cfg.uses_redis)
        return _json_response(
            {
                "status": "ready" if ok else "degraded",
                "instanceId": cfg.instance_id,
                "role": cfg.process_role,
                "db": {"backend": rt.db.backend, "ok": db_ok},
                "redis": {"enabled": rt.bus.uses_redis, "ok": redis_ok},
                "ai": rt.ai.status_info(),
                "push": {"enabled": rt.push.enabled},
                "simulatorLeader": rt.is_leader,
                "activeWs": rt.ws_hub.active_count(),
            },
            status=200 if ok else 503,
        )

    async def metrics_endpoint(req: web.Request) -> web.Response:
        check(cfg.metrics_enabled, 404, "Metrics disabled", "disabled")
        if cfg.metrics_token:
            token = extract_bearer_token(req)
            check(token == cfg.metrics_token, 401, "Invalid metrics token", "auth_required")
        wants_prom = (
            req.query.get("format") == "prometheus"
            or "text/plain" in req.headers.get("Accept", "")
        )
        if wants_prom:
            return web.Response(text=rt.metrics.to_prometheus(), content_type="text/plain")
        return _json_response(rt.metrics.snapshot())

    # ------------------------------------------------------------------
    # Auth endpoints
    # ------------------------------------------------------------------
    async def signup(req: web.Request) -> web.Response:
        d = await _read_json(req, required=True)
        email = validate_email(d.get("email"))
        pwd = validate_password(d.get("password"), is_signup=True)
        name = validate_name(d.get("name"))

        # Throttle abusive signup bursts per IP
        ip = get_client_ip(req, cfg)
        allowed = await rt.bus.check_rate_limit(f"signup:{ip}", 20, 300)
        if allowed is None:
            allowed = await rt.bus.check_local_rate_limit(f"signup:{ip}", 20, 300)
        check(allowed, 429, "Too many signup attempts. Try again shortly.", "rate_limited")

        pwd_hash = await hash_password(pwd)
        # Public signup NEVER grants admin privileges regardless of request body!
        created = await rt.db.create_user(email, name, pwd_hash, role="fan")
        check(created is not None, 409, "Email already registered", "email_exists")

        token = generate_token()
        expires = await rt.db.create_session(digest_token(token), email, cfg.session_ttl_seconds)
        log_event(rt.logger, logging.INFO, "user_signup", userId=created["user_id"])
        return _json_response(
            {
                "token": token,
                "expiresAt": expires,
                "user": {
                    "id": created["user_id"],
                    "email": created["email"],
                    "name": created["name"],
                    "role": created["role"],
                },
            }
        )

    async def login(req: web.Request) -> web.Response:
        d = await _read_json(req, required=True)
        email = validate_email(d.get("email"))
        pwd = validate_password(d.get("password"), is_signup=False)

        ip = get_client_ip(req, cfg)
        bucket_ip = f"ip:{ip}"
        bucket_email = f"email:{email}"
        fails_ip = await rt.db.count_recent_login_failures(bucket_ip, cfg.login_window_seconds)
        fails_email = await rt.db.count_recent_login_failures(bucket_email, cfg.login_window_seconds)
        if fails_ip >= cfg.login_max_attempts * 3 or fails_email >= cfg.login_max_attempts:
            raise ApiError(429, "Too many failed login attempts. Please wait and retry.", "login_throttled")

        user = await rt.db.get_user_by_email(email)
        if not user:
            await verify_password(pwd, None)
            await rt.db.record_login_attempt(bucket_ip, False)
            await rt.db.record_login_attempt(bucket_email, False)
            raise ApiError(401, "Invalid credentials", "invalid_credentials")

        ok, needs_rehash = await verify_password(
            pwd,
            user.get("password_hash"),
            algo=str(user.get("password_algo", "argon2id")),
            legacy_salt=user.get("salt"),
        )
        if not ok:
            await rt.db.record_login_attempt(bucket_ip, False)
            await rt.db.record_login_attempt(bucket_email, False)
            raise ApiError(401, "Invalid credentials", "invalid_credentials")

        if needs_rehash:
            new_hash = await hash_password(pwd)
            await rt.db.upgrade_user_password_hash(email, new_hash)

        await rt.db.record_login_attempt(bucket_ip, True)
        await rt.db.record_login_attempt(bucket_email, True)
        token = generate_token()
        expires = await rt.db.create_session(digest_token(token), email, cfg.session_ttl_seconds)
        return _json_response(
            {
                "token": token,
                "expiresAt": expires,
                "user": {
                    "id": user["user_id"],
                    "email": user["email"],
                    "name": user["name"],
                    "role": user["role"],
                },
            }
        )

    async def logout(req: web.Request) -> web.Response:
        user = await require_auth(req)
        await rt.db.revoke_session(user.token_hash)
        return _json_response({"ok": True})

    async def me(req: web.Request) -> web.Response:
        user = await require_auth(req)
        return _json_response(
            {
                "user": {
                    "id": user.user_id,
                    "email": user.email,
                    "name": user.name,
                    "role": user.role,
                }
            }
        )

    # ------------------------------------------------------------------
    # Match read endpoints
    # ------------------------------------------------------------------
    async def list_matches(_req: web.Request) -> web.Response:
        last = await rt.db.get_last_ball(cfg.match_id, hydrate=True)
        return _json_response(
            {
                "matches": [
                    {
                        "id": cfg.match_id,
                        "title": "India vs Australia",
                        "format": "T20",
                        "status": "live",
                        "score": last,
                        "next": upcoming(last),
                        "nextBallEtaTs": rt.next_ball_eta_ts,
                        "simIntervalSeconds": cfg.sim_interval_seconds,
                        "aiEnabled": rt.ai.configured,
                        "pushEnabled": rt.push.enabled,
                    }
                ]
            }
        )

    async def get_balls(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        since_seq = _parse_since(req)
        limit = min(int(req.query.get("limit", "500")), 1000)
        check(limit >= 1, 400, "Invalid limit")
        balls = await rt.db.get_balls_since(mid, since_seq, limit=limit)
        return _json_response({"balls": balls})

    async def get_analytics(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        last = await rt.db.get_last_ball(mid, hydrate=True)
        if not last:
            return _json_response({"innings": 1, "momentum": [], "overTotals": [], "summaries": []})
        inn_balls = await rt.db.get_balls_for_innings(mid, int(last["innings"]))
        summaries = await rt.db.get_innings_summaries(mid, limit=6)
        return _json_response(
            {
                "matchId": mid,
                "seq": last["seq"],
                "innings": last["innings"],
                "team": last["team"],
                "overTotals": last.get("overTotals", []),
                "prevInnings": last.get("prevInnings"),
                "batterStats": last.get("batterStats", {}),
                "bowlerStats": last.get("bowlerStats", {}),
                "partnerships": last.get("partnerships", []),
                "currentPartnership": last.get("partnership"),
                "fow": last.get("fow", []),
                "momentum": compute_momentum([last]),
                "momentumFormula": "(over_runs - baseline_rpo) - (over_wickets * 6.0); baseline = 8.0 (1st inn) or target/20 (2nd inn)",
                "inningsBallsCount": len(inn_balls),
                "summaries": summaries,
            }
        )

    async def get_summaries(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        summaries = await rt.db.get_innings_summaries(mid, limit=10)
        return _json_response({"summaries": summaries})

    async def get_leaderboard(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        lb = await rt.db.get_leaderboard(mid, limit=100)
        return _json_response({"leaderboard": lb})

    # ------------------------------------------------------------------
    # Predictions
    # ------------------------------------------------------------------
    async def create_prediction(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        user = await require_auth(req)
        d = await _read_json(req, required=True)
        innings = d.get("innings")
        over = d.get("over")
        bucket = d.get("bucket")
        check(type(innings) is int and type(over) is int, 400, "innings and over must be integers", "invalid_prediction")
        check(isinstance(bucket, str) and bucket in BUCKETS, 400, "bucket must be one of 0-5, 6-10, 11+", "invalid_bucket")

        ok, reason, payload = await rt.db.submit_prediction(mid, user.email, innings, over, bucket)
        if not ok:
            rt.metrics.inc("predictions_rejected")
            if reason == "duplicate":
                raise ApiError(409, "Already predicted for this over", "already_predicted")
            raise ApiError(409, "Over locked or unavailable", "over_locked", extra=payload or {})
        rt.metrics.inc("predictions_accepted")
        return _json_response({"innings": innings, "over": over, "bucket": bucket, "status": "locked"})

    async def my_predictions(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        user = await require_auth(req)
        summary = await rt.db.get_user_predictions(mid, user.email, limit=30)
        return _json_response(summary)

    # ------------------------------------------------------------------
    # Chat & Reactions
    # ------------------------------------------------------------------
    async def get_chat(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        messages = await rt.db.get_chat_history(mid, limit=50)
        return _json_response({"chat": messages})

    async def post_chat(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        user = await require_auth(req)
        d = await _read_json(req, required=True)
        text = _validate_text_field(d, "text", 300)
        client_msg_id = d.get("clientMsgId")
        if client_msg_id is not None:
            check(isinstance(client_msg_id, str) and 1 <= len(client_msg_id) <= 80, 400, "Invalid clientMsgId")

        # 1. Atomic distributed Redis rate check (falls back to DB check inside insert_chat_message)
        rl_redis = await rt.bus.check_rate_limit(
            f"chat:{mid}:{user.email}",
            cfg.chat_max_messages,
            cfg.chat_window_seconds,
        )
        if rl_redis is False:
            rt.metrics.inc("chat_rate_limited")
            raise ApiError(429, f"Five messages per {cfg.chat_window_seconds} seconds", "rate_limited")
        if rl_redis is None:
            # Pre-check before spending LLM moderation call when Redis isn't enabled
            recent = await rt.db.count_recent_chat(mid, user.email, cfg.chat_window_seconds)
            if recent >= cfg.chat_max_messages:
                rt.metrics.inc("chat_rate_limited")
                raise ApiError(429, f"Five messages per {cfg.chat_window_seconds} seconds", "rate_limited")

        # 2. Layered moderation (EN + HI + Hinglish + optional LLM)
        mod = await rt.ai.moderate_message(text)
        if mod.decision == "block":
            rt.metrics.inc("chat_moderation_blocked")
            await rt.db.record_moderation_audit(mid, user.email, "block", mod.source, mod.reason)
            raise ApiError(422, "Keep chat respectful", "moderation_blocked", extra={"reason": mod.reason})
        if mod.decision == "unavailable":
            rt.metrics.inc("chat_moderation_unavailable")
            await rt.db.record_moderation_audit(mid, user.email, "unavailable", mod.source, mod.reason)
            raise ApiError(503, "Moderation unavailable", "moderation_unavailable")

        # 3. Atomic insert + dedup + final rate-limit check
        msg, rate_limited, is_dup = await rt.db.insert_chat_message(
            mid,
            user.email,
            user.name,
            text,
            client_msg_id=client_msg_id,
            moderation_status="allow",
            moderation_source=mod.source,
            max_messages=cfg.chat_max_messages,
            window_seconds=cfg.chat_window_seconds,
            skip_rate_limit=(rl_redis is True),
        )
        if rate_limited:
            rt.metrics.inc("chat_rate_limited")
            raise ApiError(429, f"Five messages per {cfg.chat_window_seconds} seconds", "rate_limited")
        assert msg is not None
        if not is_dup:
            rt.metrics.inc("chat_accepted")
            await rt.publish(mid, msg)
        return _json_response(msg)

    async def react_chat(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        user = await require_auth(req)
        try:
            msg_id = int(req.match_info["msg_id"])
        except ValueError:
            raise ApiError(400, "Invalid message id")
        d = await _read_json(req, required=True)
        emoji = d.get("emoji")
        check(isinstance(emoji, str) and emoji in ALLOWED_REACTIONS, 400, "Unsupported reaction emoji")
        res = await rt.db.toggle_chat_reaction(mid, msg_id, user.email, emoji)
        check(res is not None, 404, "Chat message not found")
        await rt.publish(mid, res)  # type: ignore[arg-type]
        return _json_response(res)

    # ------------------------------------------------------------------
    # Ask the Match (AI grounded QA)
    # ------------------------------------------------------------------
    async def ask(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        user = await require_auth(req)
        d = await _read_json(req, required=True)
        question = _validate_text_field(d, "question", 300)

        allowed = await rt.bus.check_rate_limit(f"ask:{user.email}", cfg.ask_max_per_min, 60)
        if allowed is None:
            allowed = await rt.bus.check_local_rate_limit(f"ask:{user.email}", cfg.ask_max_per_min, 60)
        check(allowed, 429, "Too many questions. Please pause briefly.", "rate_limited")

        last = await rt.db.get_last_ball(mid, hydrate=True)
        check(last is not None, 503, "No match data yet", "match_empty")
        inn_balls = await rt.db.get_balls_for_innings(mid, int(last["innings"]))  # type: ignore[index]
        # Hydrate legacy innings balls so queries like last_six_balls / previous_over have full info
        result = await rt.ai.ask_match(question, last, inn_balls)  # type: ignore[arg-type]
        return _json_response(result)

    # ------------------------------------------------------------------
    # Admin Simulate
    # ------------------------------------------------------------------
    async def simulate(req: web.Request) -> web.Response:
        mid = ensure_match(req)
        user = await require_auth(req)
        check(user.role == "admin", 403, "Admin only", "forbidden")
        ball = await rt.tick(mid)
        return _json_response(ball)

    # ------------------------------------------------------------------
    # Web Push Subscriptions
    # ------------------------------------------------------------------
    async def push_vapid(_req: web.Request) -> web.Response:
        return _json_response({"enabled": rt.push.enabled, "publicKey": rt.push.public_key if rt.push.enabled else None})

    async def push_subscribe(req: web.Request) -> web.Response:
        d = await _read_json(req, required=True)
        endpoint = d.get("endpoint")
        keys = d.get("keys")
        check(isinstance(endpoint, str) and is_valid_push_endpoint(endpoint), 400, "Valid HTTPS push endpoint required")
        check(isinstance(keys, dict), 400, "Push subscription keys required")
        p256dh = keys.get("p256dh")
        auth_key = keys.get("auth")
        check(isinstance(p256dh, str) and 10 <= len(p256dh) <= 256, 400, "Invalid p256dh key")
        check(isinstance(auth_key, str) and 10 <= len(auth_key) <= 128, 400, "Invalid auth key")

        # Associate email if signed in, otherwise allow anonymous match alerts
        email = None
        token = extract_bearer_token(req)
        if token:
            u = await rt.db.get_session_user(digest_token(token))
            if u:
                email = u["email"]

        await rt.db.upsert_push_subscription(
            endpoint,
            p256dh,
            auth_key,
            email=email,
            match_id=str(d.get("matchId") or cfg.match_id),
            user_agent=req.headers.get("User-Agent", ""),
            notify_wickets=bool(d.get("notifyWickets", True)),
            notify_innings=bool(d.get("notifyInnings", True)),
        )
        return _json_response({"ok": True, "subscribed": True})

    async def push_unsubscribe(req: web.Request) -> web.Response:
        d = await _read_json(req, required=True)
        endpoint = d.get("endpoint")
        check(isinstance(endpoint, str) and len(endpoint) > 0, 400, "Endpoint required")
        removed = await rt.db.delete_push_subscription(endpoint)
        return _json_response({"ok": True, "removed": removed})

    # ------------------------------------------------------------------
    # WebSocket
    # ------------------------------------------------------------------
    async def ws_handler(req: web.Request) -> web.WebSocketResponse:
        origin = req.headers.get("Origin")
        if origin and not is_origin_allowed(origin, req, cfg):
            raise ApiError(403, "WebSocket origin not allowed", "origin_denied")
        match_id = req.query.get("matchId", "")
        check(match_id == cfg.match_id, 404, "Unknown match", "match_not_found")
        since_seq = _parse_since(req)
        return await rt.ws_hub.handle_connection(req, match_id, since_seq)

    # ------------------------------------------------------------------
    # Static frontend
    # ------------------------------------------------------------------
    async def index(_req: web.Request) -> web.FileResponse:
        resp = web.FileResponse(PUBLIC_DIR / "index.html")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    async def sw(_req: web.Request) -> web.FileResponse:
        resp = web.FileResponse(PUBLIC_DIR / "sw.js")
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        resp.headers["Service-Worker-Allowed"] = "/"
        return resp

    # Routes
    app.router.add_get("/api/health", health)
    app.router.add_get("/api/ready", ready)
    app.router.add_get("/api/metrics", metrics_endpoint)
    app.router.add_post("/api/auth/signup", signup)
    app.router.add_post("/api/auth/login", login)
    app.router.add_post("/api/auth/logout", logout)
    app.router.add_get("/api/auth/me", me)

    app.router.add_get("/api/matches", list_matches)
    app.router.add_get("/api/matches/{id}/balls", get_balls)
    app.router.add_get("/api/matches/{id}/analytics", get_analytics)
    app.router.add_get("/api/matches/{id}/summaries", get_summaries)
    app.router.add_get("/api/matches/{id}/leaderboard", get_leaderboard)
    app.router.add_get("/api/matches/{id}/predictions/me", my_predictions)
    app.router.add_post("/api/matches/{id}/predictions", create_prediction)
    app.router.add_get("/api/matches/{id}/chat", get_chat)
    app.router.add_post("/api/matches/{id}/chat", post_chat)
    app.router.add_post("/api/matches/{id}/chat/{msg_id}/react", react_chat)
    app.router.add_post("/api/matches/{id}/ask", ask)
    app.router.add_post("/api/matches/{id}/simulate", simulate)

    app.router.add_get("/api/push/vapid-public-key", push_vapid)
    app.router.add_post("/api/push/subscribe", push_subscribe)
    app.router.add_delete("/api/push/subscribe", push_unsubscribe)

    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/", index)
    app.router.add_get("/sw.js", sw)
    app.router.add_static("/", PUBLIC_DIR, show_index=False)

    return app
