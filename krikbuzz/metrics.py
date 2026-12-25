"""Operational metrics registry (JSON + Prometheus exposition format)."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import Deque, Dict, List


class _SampleWindow:
    def __init__(self, maxlen: int = 512):
        self._samples: Deque[float] = deque(maxlen=maxlen)

    def add(self, value: float) -> None:
        self._samples.append(value)

    def summary(self) -> Dict[str, float]:
        if not self._samples:
            return {"count": 0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0}
        vals = sorted(self._samples)
        n = len(vals)

        def pct(p: float) -> float:
            idx = min(n - 1, max(0, math.ceil(p * n) - 1))
            return round(vals[idx], 2)

        return {
            "count": n,
            "p50": pct(0.50),
            "p95": pct(0.95),
            "p99": pct(0.99),
            "max": round(vals[-1], 2),
        }


class MetricsRegistry:
    def __init__(self, instance_id: str = "local"):
        self.instance_id = instance_id
        self.started_at = time.time()
        self._lock = threading.Lock()
        self.counters: Dict[str, int] = {
            "balls_generated": 0,
            "balls_broadcast": 0,
            "ws_connections_total": 0,
            "ws_disconnects_total": 0,
            "ws_slow_consumer_drops": 0,
            "ws_replay_requests": 0,
            "ws_replay_balls_sent": 0,
            "chat_accepted": 0,
            "chat_rate_limited": 0,
            "chat_moderation_blocked": 0,
            "chat_moderation_unavailable": 0,
            "moderation_allow": 0,
            "moderation_block": 0,
            "moderation_error": 0,
            "ai_calls_total": 0,
            "ai_fallback_total": 0,
            "ai_cache_hits": 0,
            "ai_circuit_open_rejects": 0,
            "ai_quota_errors": 0,
            "ai_commentary_ai": 0,
            "ai_commentary_fallback": 0,
            "ai_commentary_batches": 0,
            "ai_commentary_dropped": 0,
            "ai_ask_total": 0,
            "ai_ask_refused": 0,
            "ai_summary_ai": 0,
            "ai_summary_fallback": 0,
            "predictions_accepted": 0,
            "predictions_rejected": 0,
            "overs_finalized": 0,
            "db_errors": 0,
            "redis_errors": 0,
            "push_sent": 0,
            "push_failed": 0,
            "push_pruned": 0,
            "http_errors_5xx": 0,
        }
        self.gauges: Dict[str, float] = {
            "active_ws_connections": 0.0,
            "ws_max_queue_depth": 0.0,
            "simulator_is_leader": 0.0,
            "simulator_last_heartbeat_ts": 0.0,
            "last_ball_seq": 0.0,
            "ai_commentary_queue_depth": 0.0,
        }
        self.histograms: Dict[str, _SampleWindow] = {
            "ball_delivery_latency_ms": _SampleWindow(1024),
            "replay_duration_ms": _SampleWindow(512),
            "ai_latency_ms": _SampleWindow(512),
            "sim_tick_duration_ms": _SampleWindow(512),
            "db_query_ms": _SampleWindow(512),
        }

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self.counters[name] = self.counters.get(name, 0) + amount

    def set_gauge(self, name: str, value: float) -> None:
        with self._lock:
            self.gauges[name] = float(value)

    def observe(self, name: str, value: float) -> None:
        with self._lock:
            if name not in self.histograms:
                self.histograms[name] = _SampleWindow()
            self.histograms[name].add(value)

    def snapshot(self) -> Dict[str, object]:
        with self._lock:
            hb = self.gauges.get("simulator_last_heartbeat_ts", 0.0)
            hb_age = round(time.time() - hb, 2) if hb > 0 else None
            ai_total = self.counters["ai_commentary_ai"] + self.counters["ai_commentary_fallback"]
            ai_fallback_rate = (
                round(self.counters["ai_commentary_fallback"] / ai_total, 4) if ai_total else 0.0
            )
            ai_coverage_pct = (
                round(100.0 * self.counters["ai_commentary_ai"] / ai_total, 2) if ai_total else 0.0
            )
            return {
                "instance_id": self.instance_id,
                "uptime_seconds": round(time.time() - self.started_at, 1),
                "counters": dict(self.counters),
                "gauges": {
                    **self.gauges,
                    "simulator_heartbeat_age_seconds": hb_age,
                },
                "latencies_ms": {k: v.summary() for k, v in self.histograms.items()},
                "derived": {
                    "ai_commentary_fallback_rate": ai_fallback_rate,
                    "ai_commentary_coverage_pct": ai_coverage_pct,
                },
            }

    def to_prometheus(self) -> str:
        snap = self.snapshot()
        lines: List[str] = [
            f"# Krikbuzz Live metrics for instance {self.instance_id}",
        ]
        for k, v in snap["counters"].items():  # type: ignore[union-attr]
            lines.append(f"# TYPE krikbuzz_{k}_total counter")
            lines.append(f"krikbuzz_{k}_total {v}")
        for k, v in snap["gauges"].items():  # type: ignore[union-attr]
            if v is not None:
                lines.append(f"# TYPE krikbuzz_{k} gauge")
                lines.append(f"krikbuzz_{k} {v}")
        for k, stats in snap["latencies_ms"].items():  # type: ignore[union-attr]
            lines.append(f"# TYPE krikbuzz_{k} summary")
            lines.append(f'krikbuzz_{k}{{quantile="0.5"}} {stats["p50"]}')
            lines.append(f'krikbuzz_{k}{{quantile="0.95"}} {stats["p95"]}')
            lines.append(f'krikbuzz_{k}{{quantile="0.99"}} {stats["p99"]}')
            lines.append(f'krikbuzz_{k}_max {stats["max"]}')
            lines.append(f'krikbuzz_{k}_count {stats["count"]}')
        return "\n".join(lines) + "\n"
