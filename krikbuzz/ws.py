"""Production WebSocket Hub with ordered replay, gap recovery, backpressure & slow-consumer handling."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from aiohttp import WSMsgType, web

from .config import Settings
from .db import Database
from .metrics import MetricsRegistry

logger = logging.getLogger("krikbuzz.ws")


@dataclass(eq=False)
class _Client:
    ws: web.WebSocketResponse
    match_id: str
    queue: asyncio.Queue[Optional[str]]
    cursor: int
    connected_at: float = field(default_factory=time.time)
    dropped: bool = False


class WebSocketHub:
    def __init__(self, settings: Settings, db: Database, metrics: MetricsRegistry):
        self.settings = settings
        self.db = db
        self.metrics = metrics
        self._rooms: Dict[str, Set[_Client]] = {}
        self._closing = False

    def active_count(self, match_id: Optional[str] = None) -> int:
        if match_id is not None:
            return len(self._rooms.get(match_id, ()))
        return sum(len(s) for s in self._rooms.values())

    def max_queue_depth(self) -> int:
        depth = 0
        for room in self._rooms.values():
            for c in room:
                d = c.queue.qsize()
                if d > depth:
                    depth = d
        return depth

    def _update_gauges(self) -> None:
        self.metrics.set_gauge("active_ws_connections", self.active_count())
        self.metrics.set_gauge("ws_max_queue_depth", self.max_queue_depth())

    async def deliver_local(self, match_id: str, serialized_json: str) -> None:
        """Fan-out an already-serialized event to every local WebSocket client in match room."""
        room = self._rooms.get(match_id)
        if not room:
            return
        max_q = 0
        for client in tuple(room):
            if client.queue.full():
                # Slow consumer protection: evict oldest sentinel and disconnect cleanly so client replays.
                client.dropped = True
                room.discard(client)
                self.metrics.inc("ws_slow_consumer_drops")
                try:
                    client.queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    client.queue.put_nowait(None)
                except asyncio.QueueFull:
                    pass
                continue
            try:
                client.queue.put_nowait(serialized_json)
                d = client.queue.qsize()
                if d > max_q:
                    max_q = d
            except asyncio.QueueFull:
                client.dropped = True
                room.discard(client)
                self.metrics.inc("ws_slow_consumer_drops")
        self.metrics.set_gauge("active_ws_connections", self.active_count())
        self.metrics.set_gauge("ws_max_queue_depth", max_q)

    async def _replay_from_db(self, client: _Client) -> None:
        """Stream all persisted balls strictly after client.cursor in ascending order."""
        t0 = time.perf_counter()
        sent = 0
        while not self._closing and not client.ws.closed:
            batch = await self.db.get_balls_since_raw(client.match_id, client.cursor, limit=128)
            for seq, raw in batch:
                await client.ws.send_str(raw)
                client.cursor = seq
                sent += 1
            if len(batch) < 128:
                break
            await asyncio.sleep(0)
        if sent > 0:
            self.metrics.inc("ws_replay_requests")
            self.metrics.inc("ws_replay_balls_sent", sent)
            self.metrics.observe("replay_duration_ms", (time.perf_counter() - t0) * 1000.0)

    async def handle_connection(
        self,
        req: web.Request,
        match_id: str,
        since_seq: int,
    ) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(
            heartbeat=self.settings.ws_heartbeat_seconds,
            max_msg_size=self.settings.ws_max_msg_bytes,
            compress=False,  # Avoid CPU spike & BREACH overhead on high-fanout JSON ticks
        )
        await ws.prepare(req)

        q: asyncio.Queue[Optional[str]] = asyncio.Queue(maxsize=self.settings.ws_queue_size)
        client = _Client(ws=ws, match_id=match_id, queue=q, cursor=since_seq)

        # Register BEFORE querying DB so zero live events slip through the replay window
        self._rooms.setdefault(match_id, set()).add(client)
        self.metrics.inc("ws_connections_total")
        self._update_gauges()

        async def writer() -> None:
            await self._replay_from_db(client)
            while not self._closing:
                data = await client.queue.get()
                if data is None:
                    if client.dropped and not ws.closed:
                        await ws.close(code=1013, message=b"Slow consumer; reconnect from last seq")
                    return
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                if obj.get("type") == "ball":
                    seq = int(obj.get("seq", 0))
                    if seq <= client.cursor:
                        continue  # Duplicate suppression
                    if client.cursor > 0 and seq > client.cursor + 1:
                        # Gap detected (e.g. missed Redis message): recover from DB before live frame
                        logger.info(
                            "WS gap detected for match=%s cursor=%s live_seq=%s; recovering from DB",
                            match_id,
                            client.cursor,
                            seq,
                        )
                        await self._replay_from_db(client)
                        if seq <= client.cursor:
                            continue
                    await ws.send_str(data)
                    client.cursor = seq
                    ts = obj.get("ts")
                    if isinstance(ts, (int, float)):
                        self.metrics.observe("ball_delivery_latency_ms", max(0.0, (time.time() - ts) * 1000.0))
                else:
                    await ws.send_str(data)

        async def reader() -> None:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    if len(msg.data) <= 256:
                        try:
                            payload = json.loads(msg.data)
                            if isinstance(payload, dict) and payload.get("type") == "ping":
                                await ws.send_str(
                                    json.dumps({"type": "pong", "ts": time.time(), "cursor": client.cursor})
                                )
                        except ValueError:
                            pass
                elif msg.type == WSMsgType.ERROR:
                    break

        tasks = [asyncio.create_task(writer()), asyncio.create_task(reader())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            pass
        finally:
            room = self._rooms.get(match_id)
            if room is not None:
                room.discard(client)
            self.metrics.inc("ws_disconnects_total")
            self._update_gauges()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if not ws.closed:
                await ws.close()
        return ws

    async def shutdown(self) -> None:
        self._closing = True
        close_tasks: List[asyncio.Task[Any]] = []
        for room in list(self._rooms.values()):
            for client in list(room):
                try:
                    client.queue.put_nowait(None)
                except asyncio.QueueFull:
                    pass
                if not client.ws.closed:
                    close_tasks.append(
                        asyncio.create_task(client.ws.close(code=1001, message=b"Server shutting down"))
                    )
        if close_tasks:
            await asyncio.gather(*close_tasks, return_exceptions=True)
        self._rooms.clear()
        self._update_gauges()
