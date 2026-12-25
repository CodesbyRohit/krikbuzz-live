"""Real WebSocket Load Benchmark (50, 100, 250, 500 concurrent clients).

Measures:
- Total deliveries, missing balls, duplicates, ordering violations
- p50, p95, p99, max delivery latency (server timestamp -> client JSON receipt on localhost)
- Process RSS memory delta (MB) & CPU utilization (%)
- Reconnect recovery time after disconnecting at seq-20

NOTE: These are LOCAL loopback measurements. Do not represent them as public WAN SLAs.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp import ClientSession, TCPConnector
from aiohttp.test_utils import TestServer

from krikbuzz.app import create_app
from krikbuzz.config import Settings


def _rss_mb() -> float:
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return pmc.WorkingSetSize / (1024 * 1024)
    except Exception:
        pass
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    except Exception:
        return 0.0


def _pct(sorted_vals: List[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, math.ceil(p * len(sorted_vals)) - 1))
    return round(sorted_vals[idx], 2)


async def run_tier(client_count: int, num_ticks: int = 3) -> Dict[str, object]:
    cfg = Settings(
        db_path=":memory:",
        sim_autostart=False,
        ws_queue_size=128,
        env="bench",
        log_level="ERROR",
        instance_id=f"bench-{client_count}",
    )
    app = create_app(cfg)
    rt = app["runtime"]
    server = TestServer(app)
    await server.start_server()
    base_ws = str(server.make_url("/ws")).replace("http://", "ws://")

    try:
        # Seed 25 balls so replay benchmark is realistic too
        for _ in range(25):
            await rt.tick("demo")
        start_seq = 25

        rss_before = _rss_mb()
        cpu_before = time.process_time()

        connector = TCPConnector(limit=client_count + 50, force_close=False)
        async with ClientSession(connector=connector) as session:
            # Open sockets in batches of 50 to avoid ephemeral burst pressure
            sockets = []
            for i in range(0, client_count, 50):
                batch_size = min(50, client_count - i)
                batch = await asyncio.gather(
                    *(session.ws_connect(f"{base_ws}?matchId=demo&since={start_seq}") for _ in range(batch_size))
                )
                sockets.extend(batch)

            rss_connected = _rss_mb()
            latencies_ms: List[float] = []
            duplicates = 0
            ordering_violations = 0
            missing = 0
            delivered = 0

            async def listen(ws) -> None:
                nonlocal duplicates, ordering_violations, missing, delivered
                expected = start_seq + 1
                got = 0
                while got < num_ticks:
                    msg = await ws.receive_json(timeout=10)
                    if msg.get("type") != "ball":
                        continue
                    seq = int(msg["seq"])
                    if seq < expected:
                        duplicates += 1
                        continue
                    if seq > expected:
                        ordering_violations += 1
                        missing += seq - expected
                    latencies_ms.append(max(0.0, (time.time() - float(msg["ts"])) * 1000.0))
                    expected = seq + 1
                    got += 1
                    delivered += 1

            listeners = [asyncio.create_task(listen(ws)) for ws in sockets]
            await asyncio.sleep(0.05)

            wall_t0 = time.perf_counter()
            for _ in range(num_ticks):
                await rt.tick("demo")
                await asyncio.sleep(0.15)
            await asyncio.gather(*listeners)
            wall_elapsed = max(0.001, time.perf_counter() - wall_t0)

            cpu_after = time.process_time()
            cpu_pct = round(((cpu_after - cpu_before) / wall_elapsed) * 100.0, 1)

            # Reconnect recovery benchmark (client missed 20 balls)
            rec_t0 = time.perf_counter()
            rec_ws = await session.ws_connect(f"{base_ws}?matchId=demo&since={start_seq - 17}")
            rec_seen = []
            while len(rec_seen) < 17 + num_ticks:
                m = await rec_ws.receive_json(timeout=5)
                if m.get("type") == "ball":
                    rec_seen.append(m["seq"])
            rec_ms = round((time.perf_counter() - rec_t0) * 1000.0, 2)
            await rec_ws.close()
            assert rec_seen == list(range(start_seq - 16, start_seq + num_ticks + 1))

            await asyncio.gather(*(ws.close() for ws in sockets))

        latencies_ms.sort()
        sample_ball_bytes = len(json.dumps(rt.db.get_cached_last_ball("demo") or {}))
        return {
            "clients": client_count,
            "ticks": num_ticks,
            "expected_deliveries": client_count * num_ticks,
            "delivered": delivered,
            "missing": missing,
            "duplicates": duplicates,
            "ordering_violations": ordering_violations,
            "p50_ms": _pct(latencies_ms, 0.50),
            "p95_ms": _pct(latencies_ms, 0.95),
            "p99_ms": _pct(latencies_ms, 0.99),
            "max_ms": round(latencies_ms[-1], 2) if latencies_ms else 0.0,
            "rss_before_mb": round(rss_before, 1),
            "rss_connected_mb": round(rss_connected, 1),
            "cpu_pct_approx": cpu_pct,
            "reconnect_20_balls_ms": rec_ms,
            "payload_bytes": sample_ball_bytes,
        }
    finally:
        await server.close()


async def main() -> None:
    tiers = [50, 100, 250, 500]
    results = []
    for n in tiers:
        try:
            res = await run_tier(n, num_ticks=3)
            results.append(res)
            print(json.dumps(res))
        except Exception as exc:
            err = {"clients": n, "error": f"{type(exc).__name__}: {exc}"}
            results.append(err)
            print(json.dumps(err))

    out_path = ROOT / "artifacts" / "benchmarks.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
