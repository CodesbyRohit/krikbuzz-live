# Architecture — Krikbuzz Live

Krikbuzz Live retains a lightweight, high-throughput **aiohttp** async runtime while cleanly separating storage, distributed messaging, simulation leadership, WebSocket fan-out, AI enrichment, and Web Push off the delivery hot path.

## High-Level System Architecture

```mermaid
flowchart LR
    Fans["Browsers / PWA\n(WS + REST + SW + IDB)"]
    Proxy["Nginx Reverse Proxy\n(WS Upgrade, TLS, Rate Limit)"]
    G1["Gateway App 1\n(PROCESS_ROLE=gateway)"]
    G2["Gateway App 2\n(PROCESS_ROLE=gateway)"]
    Sim["Authoritative Simulator\n(Leader Lease / PROCESS_ROLE=simulator)"]
    PG[("PostgreSQL 16\n(or SQLite WAL in dev)")]
    Redis[("Redis 7\nPub/Sub + Lua RL + Leader Lock")]
    LLM["LLM Provider\n(Gemini / Groq / OpenRouter / OpenAI)"]
    Push["Browser Push Services\n(FCM / Mozilla / Safari VAPID)"]

    Fans <-->|"WSS / HTTPS"| Proxy
    Proxy <--> G1
    Proxy <--> G2
    Sim -->|"1. Atomic Commit (seq, picks)"| PG
    Sim -->|"2. Publish JSON Event"| Redis
    Redis -->|"Fan-out"| G1
    Redis -->|"Fan-out"| G2
    G1 -->|"Replay / Gaps / Auth / Chat"| PG
    G2 -->|"Replay / Gaps / Auth / Chat"| PG
    G1 <-->|"Atomic Lua Rate Limit"| Redis
    G2 <-->|"Atomic Lua Rate Limit"| Redis
    Sim -.->|"Async Off-Path"| LLM
    Sim -.->|"Async Wicket/Innings"| Push
    G1 -.->|"Moderation / Intent"| LLM
    G2 -.->|"Moderation / Intent"| LLM
```

## Persist-Before-Publish & Reconnect Replay Sequence

```mermaid
sequenceDiagram
    participant C as Reconnecting Fan Client
    participant WS as WebSocket Hub (Gateway)
    participant DB as PostgreSQL / SQLite
    participant Bus as Redis Pub/Sub
    participant Sim as Simulator

    C->>WS: GET /ws?matchId=demo&since=42
    Note over WS: 1. Register bounded asyncio.Queue BEFORE reading DB
    WS->>DB: SELECT seq, data FROM balls WHERE seq > 42 ORDER BY seq LIMIT 128
    Sim->>DB: BEGIN -> INSERT seq=45 + finalize over -> COMMIT
    Sim->>Bus: PUBLISH krikbuzz:match:demo {type:ball, seq:45}
    Bus->>WS: Enqueue seq=45 into client's bounded queue
    DB-->>WS: Batch [43, 44, 45]
    WS-->>C: Send 43, 44, 45 (cursor advances to 45)
    Note over WS: 2. Drain queue -> skip seq=45 (<= cursor, dedup!)
    Sim->>DB: COMMIT seq=46
    Sim->>Bus: PUBLISH seq=46
    Bus->>WS: Enqueue seq=46
    WS-->>C: Send 46 (cursor=46)
    Note over WS: If Redis drops seq=47 and seq=48 arrives:\nseq(48) > cursor(46)+1 triggers DB replay of 47 before 48!
```

## Answering the 10 Key Engineering Interview Questions

1. **How does a reconnecting fan receive every missed delivery in order before live deliveries?**
   The WS hub registers the client's bounded `asyncio.Queue` **before** issuing the DB replay query (`seq > since`). It streams persisted rows in ascending batches of 128, advancing `client.cursor`. Once caught up, it drains the queue, suppresses duplicates (`seq <= cursor`), and delivers new live frames. If a gap is detected (`seq > cursor + 1`), it synchronously replays missing rows from DB before delivering the live frame.

2. **How do you prevent the AI from hallucinating cricket statistics?**
   Every `POST /api/matches/:id/ask` question flows through an injection shield → LLM structured intent extraction (`AskIntent` Pydantic schema) → allowlisted deterministic Python function operating directly on persisted match snapshots. Free-form LLM prose never calculates or supplies numbers. Commentary passes `validate_commentary()` which rejects shot directions, bowling speeds, distances, crowd reactions, and event mismatches.

3. **What breaks first at 100,000 concurrent fans?**
   Network egress bandwidth and per-socket kernel/process memory (`~1.9–2.5 KB` JSON × `100,000` ≈ `200 MB/delivery` before TLS/TCP framing ≈ `~700 Mbps` average egress), followed by single-gateway event-loop serialization/write syscalls and Redis subscriber fan-out if too many gateways subscribe to one channel. See [SCALING.md](SCALING.md).

4. **How are duplicate predictions and duplicate scoring prevented?**
   Predictions use a composite primary key `(match_id, email, innings, ov)` plus atomic lock validation (`BEGIN IMMEDIATE` on SQLite / `SELECT ... FOR UPDATE` on PostgreSQL `matches` row) inside a single transaction. Over finalization inserts into `over_finalizations(match_id, innings, ov)` with `ON CONFLICT DO NOTHING` inside the same transaction as ball persistence, making scoring strictly exactly-once across retries and restarts.

5. **What happens if Redis, PostgreSQL, or the AI provider fails?**
   - **AI outage**: Simulator and WS delivery are completely unaffected; commentary falls back to deterministic factual lines (`source="fallback"`). Configured moderation fails closed with HTTP `503` (when `STRICT_AI_MODERATION=true`).
   - **Redis outage**: Subscribers reconnect with exponential backoff + jitter; publishers fall back to local fan-out; rate limiting falls back to DB-backed atomic checks; missed Pub/Sub events are automatically filled by DB gap recovery (`seq > cursor + 1`).
   - **PostgreSQL outage**: `/api/ready` returns `503`, simulator pauses new broadcasts (never publishes unpersisted balls!), and connected clients retain cached IndexedDB state with an offline/reconnecting indicator.

6. **How do multiple WebSocket servers receive the same delivery?**
   The single simulator publishes serialized JSON once to Redis channel `krikbuzz:match:demo`. Every gateway instance (`app-1`, `app-2`, …) subscribes to that channel and fans out to its local room's client queues.

7. **How do you ensure there is only one simulator?**
   In Docker Compose, only `simulator` runs with `PROCESS_ROLE=simulator` while gateways run with `PROCESS_ROLE=gateway` (`SIM_AUTOSTART=false`). Additionally, in `PROCESS_ROLE=all` deployments with Redis, nodes compete for an atomic Redis lease (`SET key id NX PX ttl_ms`) renewed via compare-and-expire Lua script so only the lease holder ticks.

8. **How are offline scorecards synchronized?**
   Every received ball is persisted to IndexedDB (`krikbuzz-live-v2`, pruned to recent 260 balls) alongside a `snapshot` KV record (`lastSeq`, `lastUpdatedAt`). On reload without network, the Service Worker serves the cached shell and the UI hydrates immediately from IndexedDB with an explicit offline banner and timestamp. Upon reconnection, the browser opens `/ws?matchId=demo&since=<lastSeq>` to replay every missed delivery in order.

9. **How are abusive messages prevented from reaching fans?**
   Messages are never broadcast before passing: (1) Unicode/zero-width/leetspeak/spacing normalization, (2) deterministic EN/HI/Hinglish abuse & threat filter (tuned to spare benign cricket banter), and (3) contextual LLM moderation when configured (returning HTTP `422` on block or HTTP `503` on provider outage). Only approved messages are committed and broadcast.

10. **How was the sub-second latency requirement actually measured?**
    `scripts/bench_ws.py` spawns real local aiohttp `ClientSession` WebSocket clients (50, 100, 250, 500 concurrent sockets) against a live TCP `TestServer`, persists 25 warm-up balls, then records `time.time() - msg["ts"]` for 3 consecutive live deliveries per client alongside reconnect replay timing, RSS WorkingSet memory, and CPU usage. Results are local loopback measurements — see [BENCHMARKS.md](BENCHMARKS.md).
