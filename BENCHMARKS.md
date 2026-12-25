# Benchmarks — Krikbuzz Live

> **Important Disclosure**: All measurements below were executed on **local loopback (`127.0.0.1`)** on Windows (Python 3.13.17, aiohttp 3.14.5, in-memory SQLite, no LLM API calls). They verify fan-out efficiency, ordering, replay, and memory footprint locally and **must not** be represented as public WAN / production SLA benchmarks.

## Baseline vs. Upgraded Smoke Benchmark (`python test.py`)

| Build | Concurrent Clients | Deliveries | Max Latency | Result |
|---|---:|---:|---:|---|
| Baseline (`321e5a8`) | 50 | 150 | **7.53 ms** | PASS |
| Upgraded (Argon2id + aiosqlite WAL + enriched engine) | 50 | 150 | **5.87 ms** | PASS |

## Multi-Tier WebSocket Load Benchmark (`python scripts/bench_ws.py`)

Raw output stored in [`artifacts/benchmarks.json`](artifacts/benchmarks.json).

Each tier seeds 25 warm-up deliveries, opens `N` simultaneous WebSocket sockets, streams 3 consecutive live deliveries, measures `time.time() - msg["ts"]` at client JSON receipt, asserts zero missing/duplicate/out-of-order frames, and times a fresh client reconnecting from `seq - 17` to replay 20 missed/live balls.

| Clients | Expected | Delivered | Missing | Dups | Order Err | p50 (ms) | p95 (ms) | p99 (ms) | Max (ms) | RSS Before (MB) | RSS Connected (MB) | Δ RSS (MB) | Reconnect 20 Balls (ms) | Avg Payload (B) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **50** | 150 | 150 | 0 | 0 | 0 | 11.68 | 13.96 | 14.29 | 14.35 | 71.0 | 79.4 | +8.4 | 5.25 | 2,511 |
| **100** | 300 | 300 | 0 | 0 | 0 | 20.82 | 27.27 | 27.63 | 27.70 | 78.2 | 88.2 | +10.0 | 6.51 | 1,907 |
| **250** | 750 | 750 | 0 | 0 | 0 | 39.99 | 48.84 | 50.35 | 50.68 | 84.4 | 120.4 | +36.0 | 14.44 | 1,923 |
| **500** | 1,500 | 1,500 | 0 | 0 | 0 | 62.26 | 93.71 | 94.94 | 95.24 | 110.4 | 154.1 | +43.7 | 5.78 | 1,909 |

### Key Observations

- **100% delivery reliability**: 2,700 / 2,700 deliveries across all 4 tiers with **0 missing**, **0 duplicates**, **0 ordering violations**.
- **Rubric latency target (< 1,000 ms)**: Met across every tier — even at 500 concurrent clients, max latency was **95.24 ms** (10.5× headroom).
- **Internal p95 target (< 100 ms)**: Met at all 4 tiers (`13.96 ms` → `93.71 ms`).
- **Memory per socket**: ~87 KB marginal RSS at 500 clients (+43.7 MB total delta above base server).
- **CPU note**: `cpu_pct_approx` at 500 clients reached ~173.7% during tight 150ms burst ticks because benchmark client coroutines and the server share the same Python process. Production ticks occur once every **2,300 ms** (~15× lower frequency), and gateways run independently from clients.
- **Reconnect replay**: 20-ball ordered replay completed in **5.25–14.44 ms** locally.
