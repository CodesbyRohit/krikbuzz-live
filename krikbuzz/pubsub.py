"""Distributed EventBus (Redis Pub/Sub + local), atomic Lua rate limiting, and leader election."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Awaitable, Callable, Optional

from .config import Settings
from .metrics import MetricsRegistry

try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None  # type: ignore[assignment]

logger = logging.getLogger("krikbuzz.pubsub")

# Atomic sliding-window rate limiter Lua script (returns 1 if allowed, 0 if limited)
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local count = redis.call('ZCARD', key)
if count >= limit then
  return 0
end
redis.call('ZADD', key, now, member)
redis.call('PEXPIRE', key, math.ceil(window * 1000) + 1000)
return 1
"""

# Atomic compare-and-renew leader lease
_RENEW_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('PEXPIRE', KEYS[1], ARGV[2])
end
return 0
"""

# Atomic compare-and-delete leader lease
_RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


EventCallback = Callable[[str, str], Awaitable[None]]


class EventBus:
    def __init__(self, settings: Settings, metrics: Optional[MetricsRegistry] = None):
        self.settings = settings
        self.metrics = metrics
        self._redis: Any = None
        self._sub_task: Optional[asyncio.Task[None]] = None
        self._on_event: Optional[EventCallback] = None
        self._closing = False
        self._connected = False
        self._rl_seq = 0
        self._local_rl: dict[str, list[float]] = {}
        self._local_rl_lock = asyncio.Lock()

    @property
    def uses_redis(self) -> bool:
        return bool(self.settings.uses_redis and aioredis is not None)

    @property
    def is_connected(self) -> bool:
        return self._connected if self.uses_redis else True

    def channel(self, match_id: str) -> str:
        return f"{self.settings.redis_channel_prefix}:match:{match_id}"

    async def start(self, on_event: EventCallback, match_id: str) -> None:
        self._on_event = on_event
        if not self.uses_redis:
            return
        self._redis = aioredis.from_url(
            self.settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_timeout=5.0,
            socket_connect_timeout=5.0,
            health_check_interval=15,
        )
        try:
            await self._redis.ping()
            self._connected = True
        except Exception as exc:
            self._connected = False
            if self.metrics:
                self.metrics.inc("redis_errors")
            logger.warning("Redis initial ping failed (%s); subscriber will retry with backoff", exc)
        self._sub_task = asyncio.create_task(self._subscribe_loop(match_id))

    async def _subscribe_loop(self, match_id: str) -> None:
        chan = self.channel(match_id)
        backoff = 0.25
        while not self._closing:
            pubsub = None
            try:
                sub_client = aioredis.from_url(
                    self.settings.redis_url,
                    encoding="utf-8",
                    decode_responses=True,
                    socket_connect_timeout=5.0,
                    health_check_interval=15,
                )
                pubsub = sub_client.pubsub()
                await pubsub.subscribe(chan)
                self._connected = True
                backoff = 0.25
                logger.info("Subscribed to Redis channel %s", chan)
                while not self._closing:
                    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                    if msg and msg.get("type") == "message":
                        data = msg.get("data")
                        if isinstance(data, str) and self._on_event is not None:
                            await self._on_event(match_id, data)
                    await asyncio.sleep(0.005)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._connected = False
                if self.metrics:
                    self.metrics.inc("redis_errors")
                jitter = random.uniform(0, backoff * 0.4)
                logger.warning("Redis pubsub disconnected (%s); retrying in %.2fs", exc, backoff + jitter)
                await asyncio.sleep(backoff + jitter)
                backoff = min(backoff * 2.0, 10.0)
            finally:
                if pubsub is not None:
                    try:
                        await pubsub.unsubscribe(chan)
                        await pubsub.aclose()
                    except Exception:
                        pass

    async def publish(self, match_id: str, serialized_json: str) -> None:
        """Publish serialized event to Redis (if enabled) or deliver directly locally."""
        if self.uses_redis and self._redis is not None:
            try:
                await self._redis.publish(self.channel(match_id), serialized_json)
                self._connected = True
                return
            except Exception as exc:
                self._connected = False
                if self.metrics:
                    self.metrics.inc("redis_errors")
                logger.warning("Redis publish failed (%s); falling back to local fan-out", exc)
        if self._on_event is not None:
            await self._on_event(match_id, serialized_json)

    async def check_rate_limit(
        self,
        bucket_key: str,
        limit: int,
        window_seconds: float,
    ) -> Optional[bool]:
        """Atomic Redis sliding-window rate check.

        Returns True (allowed), False (rate limited), or None if Redis is unavailable
        (caller can fall back to DB-backed atomic rate check).
        """
        if not (self.uses_redis and self._redis is not None):
            return None
        self._rl_seq += 1
        now = time.time()
        member = f"{now:.6f}-{self.settings.instance_id}-{self._rl_seq}"
        try:
            res = await self._redis.eval(
                _SLIDING_WINDOW_LUA,
                1,
                f"{self.settings.redis_channel_prefix}:rl:{bucket_key}",
                str(now),
                str(window_seconds),
                str(limit),
                member,
            )
            return bool(int(res) == 1)
        except Exception as exc:
            if self.metrics:
                self.metrics.inc("redis_errors")
            logger.warning("Redis rate limiter error (%s)", exc)
            return None

    async def check_local_rate_limit(
        self,
        bucket_key: str,
        limit: int,
        window_seconds: float,
    ) -> bool:
        now = time.time()
        cutoff = now - window_seconds
        async with self._local_rl_lock:
            arr = [t for t in self._local_rl.get(bucket_key, []) if t > cutoff]
            if len(arr) >= limit:
                self._local_rl[bucket_key] = arr
                return False
            arr.append(now)
            self._local_rl[bucket_key] = arr
            return True

    # ------------------------------------------------------------------
    # Leader election lease for single authoritative simulator
    # ------------------------------------------------------------------
    async def acquire_leader_lease(self, key: str, ttl_ms: int = 8000) -> bool:
        if not (self.uses_redis and self._redis is not None):
            return self.settings.process_role in {"all", "simulator"}
        try:
            ok = await self._redis.set(
                f"{self.settings.redis_channel_prefix}:leader:{key}",
                self.settings.instance_id,
                nx=True,
                px=ttl_ms,
            )
            if ok:
                return True
            # Already owned by us? Renew lease.
            renewed = await self._redis.eval(
                _RENEW_LOCK_LUA,
                1,
                f"{self.settings.redis_channel_prefix}:leader:{key}",
                self.settings.instance_id,
                str(ttl_ms),
            )
            return bool(int(renewed) == 1)
        except Exception as exc:
            if self.metrics:
                self.metrics.inc("redis_errors")
            logger.warning("Redis leader lease check failed (%s)", exc)
            return False

    async def release_leader_lease(self, key: str) -> None:
        if not (self.uses_redis and self._redis is not None):
            return
        try:
            await self._redis.eval(
                _RELEASE_LOCK_LUA,
                1,
                f"{self.settings.redis_channel_prefix}:leader:{key}",
                self.settings.instance_id,
            )
        except Exception:
            pass

    async def ping(self) -> bool:
        if not self.uses_redis:
            return True
        if self._redis is None:
            return False
        try:
            await self._redis.ping()
            return True
        except Exception:
            return False

    async def close(self) -> None:
        self._closing = True
        if self._sub_task is not None:
            self._sub_task.cancel()
            await asyncio.gather(self._sub_task, return_exceptions=True)
            self._sub_task = None
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except Exception:
                pass
            self._redis = None
