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

---

## Database Data Model & ER Diagram

Derived directly from [`migrations/001_init_postgres.sql`](migrations/001_init_postgres.sql) (PostgreSQL production) and [`migrations/002_init_sqlite.sql`](migrations/002_init_sqlite.sql) (SQLite WAL local dev).

```mermaid
erDiagram
    USERS ||--o{ SESSIONS : "holds"
    USERS ||--o{ PICKS : "submits"
    USERS ||--o{ CHAT : "posts"
    USERS ||--o{ CHAT_REACTIONS : "reacts"
    USERS ||--o{ PUSH_SUBSCRIPTIONS : "optional link"
    MATCHES ||--o{ BALLS : "contains"
    MATCHES ||--o{ INNINGS_SUMMARIES : "summarizes"
    MATCHES ||--o{ OVER_FINALIZATIONS : "finalizes"
    MATCHES ||--o{ PICKS : "scopes"
    MATCHES ||--o{ CHAT : "scopes"
    MATCHES ||--o{ PUSH_SUBSCRIPTIONS : "alerts for"
    CHAT ||--o{ CHAT_REACTIONS : "receives"

    USERS {
        text email PK
        text user_id UK
        text name
        text password_hash
        text password_algo
        bytea salt
        text role "CHECK fan|admin"
        double created_at
        double updated_at
    }
    SESSIONS {
        text token_hash PK
        text email FK
        double created_at
        double expires_at
        double revoked_at
    }
    LOGIN_ATTEMPTS {
        bigint id PK
        text bucket_key
        double attempted_at
        boolean success
    }
    MATCHES {
        text match_id PK
        text format
        text title
        text status
        bigint current_seq
        int current_innings
        int current_over
        boolean over_locked
        double last_ball_ts
        double updated_at
    }
    BALLS {
        text match_id PK, FK
        bigint seq PK
        int innings
        int ov
        jsonb data
        text commentary_source
        double ts
    }
    INNINGS_SUMMARIES {
        text match_id PK, FK
        int innings PK
        text team
        jsonb summary_json
        text source
        double created_at
    }
    OVER_FINALIZATIONS {
        text match_id PK, FK
        int innings PK
        int ov PK
        int over_runs
        bigint finalized_seq
        double finalized_at
    }
    PICKS {
        text match_id PK, FK
        text email PK, FK
        int innings PK
        int ov PK
        text bucket "CHECK 0-5|6-10|11+"
        int points
        int actual_runs
        double created_at
        double scored_at
    }
    CHAT {
        bigint id PK
        text match_id FK
        text email FK
        text user_name
        text text
        text client_msg_id "partial UK w/ match_id,email"
        text moderation_status
        text moderation_source
        double ts
    }
    CHAT_REACTIONS {
        bigint message_id PK, FK
        text email PK, FK
        text emoji PK
        double created_at
    }
    PUSH_SUBSCRIPTIONS {
        text endpoint PK
        text email
        text match_id FK
        text p256dh
        text auth
        text user_agent
        boolean notify_wickets
        boolean notify_innings
        double created_at
        double last_success_at
        int failures
    }
    MODERATION_AUDIT {
        bigint id PK
        text match_id
        text email
        text decision
        text source
        text reason
        double ts
    }
    META {
        text key PK
        text value
        double updated_at
    }
```

### Schema Constraints, Keys & Indexes (PostgreSQL Production)

| Table | Primary Key | Foreign Keys / Constraints | Indexes |
|---|---|---|---|
| `users` | `(email)` | `user_id UNIQUE`, `CHECK (role IN ('fan', 'admin'))` | PK + UK on `user_id` |
| `sessions` | `(token_hash)` | `email → users(email) ON DELETE CASCADE` | `idx_sessions_email(email)`, `idx_sessions_expires(expires_at)` |
| `login_attempts` | `(id)` (`BIGSERIAL`) | — | `idx_login_attempts_key_ts(bucket_key, attempted_at)` |
| `matches` | `(match_id)` | Row-level `FOR UPDATE` anchor for predictions & ticks | PK |
| `balls` | `(match_id, seq)` | Strictly monotonic `seq` per match | `idx_balls_match_innings_ov(match_id, innings, ov)`, `idx_balls_match_ts(match_id, ts)` |
| `innings_summaries` | `(match_id, innings)` | One persisted summary per innings | PK |
| `over_finalizations` | `(match_id, innings, ov)` | `ON CONFLICT DO NOTHING` guarantees **exact-once** over scoring | PK |
| `picks` | **`(match_id, email, innings, ov)`** | `email → users(email) ON DELETE CASCADE`, `CHECK (bucket IN ('0-5','6-10','11+'))` | `idx_picks_match_innings_ov(match_id, innings, ov)`, `idx_picks_email(email, created_at DESC)` |
| `chat` | `(id)` (`BIGSERIAL`) | `email → users(email) ON DELETE CASCADE` | `idx_chat_match_id(match_id, id DESC)`, `idx_chat_email_ts(email, ts)`, partial unique `idx_chat_dedup(match_id, email, client_msg_id) WHERE client_msg_id IS NOT NULL` |
| `chat_reactions` | `(message_id, email, emoji)` | `message_id → chat(id) ON DELETE CASCADE`, `email → users(email) ON DELETE CASCADE` | `idx_reactions_msg(message_id)` |
| `push_subscriptions` | `(endpoint)` | HTTPS endpoint validated in app; auto-pruned on `404`/`410` or 5 failures | `idx_push_match(match_id)` |
| `moderation_audit` | `(id)` (`BIGSERIAL`) | Records `block`/`unavailable` decisions without storing raw secrets | `idx_mod_audit_ts(ts DESC)` |
| `meta` | `(key)` | Stores local dev VAPID keypair when env vars are absent | PK |

> **Prediction Uniqueness Guarantee**: `picks` enforces composite PK `(match_id, email, innings, ov)` at the database engine level **plus** transactional serialization via `SELECT match_id FROM matches WHERE match_id=$1 FOR UPDATE` (PostgreSQL) / `BEGIN IMMEDIATE` (SQLite). Concurrent duplicate submissions yield strictly `1× 200` and `N-1× 409`.

---

## Architectural Trade-offs

| Decision | Chosen Option | Alternative | Trade-off Rationale |
|---|---|---|---|
| **Database** | **PostgreSQL** (prod) + **SQLite WAL** (local dev) | SQLite-only or Postgres-only | SQLite WAL enables zero-setup local dev & fast in-memory CI tests, while PostgreSQL provides durable multi-node storage, `JSONB`, row-level `FOR UPDATE` locks, `pg_try_advisory_lock`, and `BIGSERIAL` concurrency in production. Dual support adds modest SQL maintenance overhead (mitigated by shared tests and idempotent migration CLI). |
| **Distribution** | **Redis Pub/Sub + Lua** (multi-node) / in-process queue (single-node) | Always-require Redis or no Redis | Single-container Render deployment runs cleanly today with zero Redis cost (`redis.enabled: false`), while setting `REDIS_URL` instantly unlocks multi-gateway fan-out, atomic cross-instance Lua rate limits, and Redis leader leases (`docker-compose.yml`). |
| **Realtime Transport** | **Native WebSockets** | HTTP polling / SSE | Polling wastes bandwidth and adds up to 1–2× interval latency; SSE is unidirectional (cannot carry client `ping`/`pong`). Native WebSockets deliver sub-100 ms local / ~70 ms P50 WAN bidirectional framing with minimal header overhead (`aiohttp` built-in). |
| **AI Commentary** | **Micro-batching (3 balls / call)** | 1 call / ball or 1 call / 10 s throttle | Naive 1 call/ball (`26.1 RPM`) trips free-tier Gemini `429 RESOURCE_EXHAUSTED`; throttling to 1/10 s skips balls. Micro-batching adds ~3.8 s P50 delay for the secondary `AI` commentary upgrade while keeping **initial ball delivery at 0 ms AI delay** and achieving **`98.66%` live AI coverage** (~8.7 RPM, 3× cheaper). |
| **Consistency vs Availability** | **Strong consistency** for balls/picks/chat; **eventual / graceful degradation** for AI commentary & metrics | Pure AP or pure CP | Unpersisted balls or double-scored overs break match integrity (**CP**: persist-before-publish, atomic `over_finalizations`). Slow or failed AI commentary never blocks live cricket (**AP/fallback**: deterministic factual lines). Configured AI moderation intentionally **fails closed (`503`)** when `STRICT_AI_MODERATION=true` to prioritize safety over chat availability. |

## Scaling Strategy for 100,000 Concurrent Fans

1. **First wall — Egress bandwidth**: `~2 KB × 100,000 ≈ 200 MB / delivery` (~`700 Mbps`). Move WS deliveries to compact `~220 B` delta frames; serve full scorecards via HTTP + CDN cache.
2. **Gateway sharding**: At `~87 KB` marginal RSS/socket in `aiohttp`, shard across `20–30` stateless gateways (`3.5k–5k` connections each behind L4/L7 LB) or dedicated Go/Rust/edge fan-out workers.
3. **Reconnect storm buffer**: Cache the last 200 serialized balls in a Redis ring buffer (`LRANGE`) so jittered reconnect bursts never hit PostgreSQL.
4. **Separate chat from ball channel**: Isolate critical `match:balls` Pub/Sub from high-volume `match:chat` traffic and enforce edge rate limits.

Full analysis: [SCALING.md](SCALING.md).

---

## Answering the 10 Key Engineering Interview Questions

1. **How does a reconnecting fan receive every missed delivery in order before live deliveries?**
   The WS hub registers the client's bounded `asyncio.Queue` **before** issuing the DB replay query (`seq > since`). It streams persisted rows in ascending batches of 128, advancing `client.cursor`. Once caught up, it drains the queue, suppresses duplicates (`seq <= cursor`), and delivers new live frames. If a gap is detected (`seq > cursor + 1`), it synchronously replays missing rows from DB before delivering the live frame.

2. **How do you prevent the AI from hallucinating cricket statistics?**
   Every `POST /api/matches/:id/ask` question flows through an injection shield → LLM structured intent extraction (`AskIntent` Pydantic schema) → allowlisted deterministic Python function operating directly on persisted match snapshots. Free-form LLM prose never calculates or supplies numbers. Commentary passes `validate_commentary()` which rejects shot directions, bowling speeds, distances, crowd reactions, dismissal-mode mismatches, and event mismatches.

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
   In Docker Compose, only `simulator` runs with `PROCESS_ROLE=simulator` while gateways run with `PROCESS_ROLE=gateway` (`SIM_AUTOSTART=false`). With Redis, `PROCESS_ROLE=all` nodes compete for an atomic Redis lease (`SET key id NX PX ttl_ms`). With PostgreSQL and no Redis, nodes compete for `pg_try_advisory_lock(74829104)`.

8. **How are offline scorecards synchronized?**
   Every received ball is persisted to IndexedDB (`krikbuzz-live-v2`, pruned to recent 260 balls) alongside a `snapshot` KV record (`lastSeq`, `lastUpdatedAt`). On reload without network, the Service Worker serves the cached shell and the UI hydrates immediately from IndexedDB with an explicit offline banner and timestamp. Upon reconnection, the browser opens `/ws?matchId=demo&since=<lastSeq>` to replay every missed delivery in order.

9. **How are abusive messages prevented from reaching fans?**
   Messages are never broadcast before passing: (1) Unicode/zero-width/leetspeak/spacing normalization, (2) deterministic EN/HI/Hinglish abuse & threat filter (tuned to spare benign cricket banter), and (3) contextual LLM moderation when configured (returning HTTP `422` on block or HTTP `503` on provider outage). Only approved messages are committed and broadcast.

10. **How was the sub-second latency requirement actually measured?**
    Locally via `scripts/bench_ws.py` (50–500 sockets on loopback) and publicly via `scripts/prod_smoke_test.py` against `https://krikbuzz-live-77m9.onrender.com` (50 concurrent sockets × 30 live ticks = 1,500/1,500 deliveries, P50 `70.02 ms`, P95 `214.23 ms`, P99 `250.67 ms`, Max `528.73 ms`). See [SUBMISSION_EVIDENCE.md](SUBMISSION_EVIDENCE.md) and [BENCHMARKS.md](BENCHMARKS.md).
