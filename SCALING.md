# Scaling & 100,000-Fan Analysis — Krikbuzz Live

## Horizontal Scaling Architecture (Implemented)

- **Shared Persistence**: PostgreSQL 16 (`asyncpg` connection pool, row-level `FOR UPDATE` locking on `matches`).
- **Single Authoritative Simulator**: Dedicated `PROCESS_ROLE=simulator` service in Docker Compose; plus atomic Redis leader lease (`SET key id NX PX ttl_ms` + compare-and-renew Lua) when multiple `PROCESS_ROLE=all` nodes run.
- **Event Distribution**: Redis Pub/Sub channel `krikbuzz:match:<id>` fans out each committed ball once to all gateways (`app-1`, `app-2`, …).
- **Atomic Distributed Rate Limiting**: Redis Lua sorted-set sliding window (`ZREMRANGEBYSCORE + ZCARD + ZADD + PEXPIRE`) enforces 5 chat messages / 10s across **all** gateways atomically.
- **Gap Recovery**: Each gateway checks `seq > cursor + 1`; if a Redis message is missed, it transparently replays the gap from PostgreSQL before delivering the live frame.

## Measured Local Capacity vs. 100,000 Concurrent Fans

Our real local loopback benchmark (`scripts/bench_ws.py`, Python 3.13 + aiohttp, ~2 KB ball payload):
- **50 clients**: p95 `13.96 ms`, RSS `79.4 MB` (+8.4 MB over baseline)
- **250 clients**: p95 `48.84 ms`, RSS `120.4 MB` (+36.0 MB)
- **500 clients**: p95 `93.71 ms`, RSS `154.1 MB` (+43.7 MB, ~87 KB/socket)

### What Breaks First at 100,000 Concurrent Fans?

1. **Egress Bandwidth & Serialization Overhead (~First Wall)**
   A ~2 KB enriched ball JSON sent every 2.3s to 100,000 fans equals **~200 MB per delivery (~700 Mbps sustained)** before TLS/WebSocket framing.
   - *Fix*: Send compact **delta** ball frames (`~220 bytes`, 9× smaller!) over WS, keeping full scorecard snapshots on HTTP + CDN edge cache. Add per-message broadcast pre-encoding (already done: single `json.dumps` per publish).
2. **Per-Process Event Loop & Socket Count (~Second Wall)**
   At ~87 KB/socket in Python `aiohttp`, 100k sockets on one process would consume **~8.7 GB RSS**, hit `ulimit -n`, and push single-core broadcast loop latency above 1s.
   - *Fix*: Shard across **20–30 stateless gateways** (3,500–5,000 WS connections each behind L4/L7 LB with `SO_REUSEPORT`), or run thin fan-out edge workers (Go/Rust/uWebSockets/Cloudflare Durable Objects).
3. **Reconnect Storms (Thundering Herd)**
   If a gateway restarts and 5,000 clients reconnect simultaneously asking for `balls?since=...`, PostgreSQL read IOPS spike sharply.
   - *Fix*: Jittered exponential backoff (already implemented client-side), **Redis ring-buffer cache** of the last 200 serialized balls per match (`LRANGE`) so 99% of replays never touch Postgres, and read replicas for deep history.
4. **Redis Single-Channel Fan-out & Chat Flood**
   100k fans sending active chat amplifies broadcasts `O(N × M)`.
   - *Fix*: Separate `match:balls` (critical priority) from `match:chat` (coalesced/sharded chat rooms or sampled "top cheers" view), edge-level rate limiting, and Redis Cluster / Streams for durable replay.
5. **PostgreSQL Write Contention**
   Simulator emits only ~0.43 writes/sec, which Postgres easily absorbs; **predictions** spiking right before an over locks are the real hot row.
   - *Fix*: Connection pooling (PgBouncer), short transactions, pre-warmed upcoming-over flag in Redis, and partitioning `picks`/`chat` by `match_id` and date.
