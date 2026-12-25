# Krikbuzz Live — Real-Time Cricket Match Centre

**Live Production URL**: **https://krikbuzz-live-77m9.onrender.com**  
**Repository**: https://github.com/CodesbyRohit/krikbuzz-live  
**Verification Evidence**: [SUBMISSION_EVIDENCE.md](SUBMISSION_EVIDENCE.md) · [AI_INTEGRATION_REPORT.md](AI_INTEGRATION_REPORT.md) · [TEST_REPORT.md](TEST_REPORT.md) · [ARCHITECTURE.md](ARCHITECTURE.md)

An always-live **India vs Australia T20** match centre built with **Python 3.13**, **aiohttp**, native **WebSockets**, **PostgreSQL** (`asyncpg`, with **SQLite WAL** for local dev), **Redis Pub/Sub** (multi-instance horizontal scaling), **Argon2id** authentication, official **Google Gen AI SDK (`gemini-3.5-flash-lite`)**, genuine **Web Push (VAPID)**, **Offline PWA + IndexedDB**, and **Voice Ask-the-Match (English & Hindi)**.

---

## Feature Status Table

| Feature | Status | Evidence / Notes |
|---|---|---|
| Always-live T20 simulator (`demo`, ~2.3 s cadence) | **Verified (Prod)** | Max gap `2.448 s` on Render; 5,200-delivery invariant sweep PASS |
| Auth (`signup`, `login`, `logout`, Argon2id, RBAC, throttling) | **Verified (Prod + Local)** | Public signup always `role: "fan"`; `/simulate` `403` for fans; logout revokes (`401`) |
| Realtime WebSocket fan-out + replay (`10/30/60 s`) | **Verified (Prod)** | 50 clients × 30 ticks = `1,500/1,500`, `0` missing/dups/order errors; `10/30/60 s` replay PASS |
| Predictions (`0-5`, `6-10`, `11+`), locking & leaderboard | **Verified (Prod)** | Exact `10`, adjacent `3`, miss `0`; future/dup/late `409`; live WS leaderboard broadcast |
| Fan chat, `429` rate limit (5/10 s), moderation (`422`), reactions | **Verified (Prod)** | `[200,200,200,200,200,429]`; EN + Hinglish abuse `422`; reactions & dedup PASS |
| Live AI Commentary (Gemini micro-batch) | **Verified (Prod)** | **`98.66%` (`367/372`) AI coverage**; `31/32` window `100%` fact-validated; `0` quota errors |
| Ask the Match (EN / Hindi / Hinglish + guardrails) | **Verified (Prod + Local)** | 79 grounded/adversarial test cases PASS; prompt injection refused (`guardrail`) |
| AI Innings Summaries (exact 3 verified `#seq` highlights) | **Verified (Prod)** | `4/4` persisted `source: "ai"`, all `#seq` IDs confirmed in PostgreSQL |
| Offline PWA + IndexedDB Scorecard | **Verified (Prod)** | `krikbuzz-shell-v3` SW active; offline reload rendered `AUS 114/6` (45 cached balls) |
| Responsive UI (`320px–1920px`), Dark Mode, 8 SVG Charts, A11y | **Verified (Prod)** | `9/9` viewports zero overflow; Desktop Lighthouse `100/100/100/100`, Mobile `96/100/100/100` |
| Voice Ask-the-Match (`en-IN` / `hi-IN` + TTS) | **Partial (Manual Mic Pending)** | Browser APIs & UI verified live in Chromium; real mic speech capture requires manual test |
| Genuine Web Push Notifications (VAPID) | **Partial (Manual OS Push Pending)** | VAPID endpoint (`enabled: true`), HTTPS check & SW push handler verified; closed-tab OS banner requires manual permission grant |
| Multi-instance Redis Pub/Sub & Docker Compose | **Verified (Local Only)** | Verified via TCP RESP2 test broker + Docker image build in CI; **unavailable** as multi-node cluster on current single-container Render deployment (`redis.enabled: false`) |
| Public `/api/metrics` auth lock | **Partial (Config Pending)** | Returns `200` (non-secret counters only); set `METRICS_TOKEN` on Render to require Bearer auth |

---

## Installation and Local Setup

### Prerequisites
- Python 3.12+ (developed and verified on Python 3.13.17)
- Optional: Node.js 20+ (JS checks), Docker (multi-instance Compose stack)

### Windows PowerShell Quick Start

```powershell
git clone https://github.com/CodesbyRohit/krikbuzz-live.git
cd krikbuzz-live

python -m pip install -r requirements.txt
Copy-Item .env.example .env

# Run offline tests (no API keys required)
python test.py
python -m pytest tests -v --tb=short

# Start the live server on http://localhost:8080
python server.py
```

### Multi-Instance Docker Compose Stack

Starts Nginx reverse proxy (`:8080`), 2 stateless WebSocket/API gateways (`app-1`, `app-2`), 1 dedicated `simulator`, `postgres:16-alpine`, and `redis:7-alpine`:

```powershell
Copy-Item .env.example .env
# Edit .env with strong POSTGRES_PASSWORD and optional GEMINI_API_KEY
docker compose up --build
```

---

## Environment Variable Configuration

Copy [`.env.example`](.env.example) to `.env` (**never commit `.env`**; ignored by `.gitignore` and `.dockerignore`). Local development runs with **zero** variables set (uses SQLite WAL `match.db` and auto-generated dev VAPID keys).

| Variable | Purpose | Default / Example |
|---|---|---|
| `PORT` / `HOST` | Bind address & port | `8080` / `0.0.0.0` |
| `ENV` | `development` or `production` (enforces strict Origin/HSTS) | `development` |
| `DB` | Local SQLite WAL path when `DATABASE_URL` is empty | `match.db` |
| `DATABASE_URL` | PostgreSQL DSN for production | `postgresql://...` (secret) |
| `REDIS_URL` | Redis DSN for multi-instance Pub/Sub & Lua rate limits | `""` (optional single-node) |
| `ALLOWED_ORIGINS` | Comma-separated CORS & WebSocket `Origin` allowlist | `http://localhost:8080` |
| `TRUST_PROXY_HEADERS` | Honor `X-Forwarded-*` behind Nginx/Render | `false` (`true` on Render) |
| `PROCESS_ROLE` | `all`, `gateway`, or `simulator` | `all` |
| `SIM_INTERVAL_SECONDS` | Target delivery cadence | `2.3` |
| `GEMINI_API_KEY` | Official `google-genai` key (server-only, never exposed) | `""` (secret) |
| `GEMINI_MODEL` | Configurable Flash model | `gemini-3.5-flash-lite` |
| `LLM_PROVIDER` | `auto`, `gemini`, `groq`, `openrouter`, `openai`, `disabled` | `auto` |
| `AI_COMMENTARY_BATCH_SIZE` | Deliveries per structured Gemini batch call | `3` |
| `AI_COMMENTARY_FLUSH_SECONDS` | Max wait before flushing partial batch | `6.5` |
| `STRICT_AI_MODERATION` | Return `503` when configured AI moderation is down | `true` |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` | Fixed EC P-256 keys for Web Push across restarts | auto-generated in dev |
| `METRICS_TOKEN` | Optional Bearer token protecting `/api/metrics` | `""` |

---

## Test Login & Safe Admin Testing Instructions

### Self-Service Fan Signup (Public UI & API)
No shared default credentials exist. Every evaluator/fan can create their own account (minimum 8-character password; public signup **always** assigns `role: "fan"`):

- **Browser UI**: Open https://krikbuzz-live-77m9.onrender.com → click **Sign in** → **Create account** → enter name, email, and password.
- **API (PowerShell)**:
  ```powershell
  $signup = Invoke-RestMethod -Method Post -Uri "https://krikbuzz-live-77m9.onrender.com/api/auth/signup" `
    -ContentType "application/json" `
    -Body '{"email":"judge-demo@example.com","password":"StrongPassword123","name":"Judge"}'
  $token = $signup.token
  # Use Authorization: Bearer $token on protected routes (predictions, chat, ask, logout)
  ```

### Safe Local Admin Testing (Never Exposed Publicly)
Public signup ignores any client-supplied `"role": "admin"` field. To test `POST /api/matches/demo/simulate` **locally** after signing up an account against your local SQLite `match.db`:

```powershell
python -c "import sqlite3; c=sqlite3.connect('match.db'); c.execute(\"UPDATE users SET role='admin' WHERE email='you@example.com'\"); c.commit(); print('updated:', c.total_changes)"
```

*(For a self-hosted PostgreSQL database, run `UPDATE users SET role='admin' WHERE email='you@example.com';` in a trusted `psql` session.)* Never commit or publish admin tokens or production credentials.

---

## Architecture Overview

```mermaid
flowchart LR
    Fans["Browsers / PWA\n(WS + REST + SW + IndexedDB)"]
    App["Krikbuzz Live (Docker / aiohttp)\nServes /, /api/*, and /ws\nhttps://krikbuzz-live-77m9.onrender.com"]
    PG[("PostgreSQL 16\n(SQLite WAL locally)")]
    Redis[("Redis 7 (Multi-Instance)\nPub/Sub + Lua RL + Leader Lease")]
    Gemini["Gemini API\ngemini-3.5-flash-lite\n(google-genai SDK)"]
    Push["Browser Push Gateways\n(VAPID)"]

    Fans <-->|"HTTPS / WSS"| App
    App <-->|"Persist-before-publish"| PG
    App <-->|"Horizontal fan-out"| Redis
    App -.->|"Async off hot path"| Gemini
    App -.->|"Async wicket / innings"| Push
```

Full ER diagram, trade-offs, and sequence diagrams: [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Actual Production Benchmark Results

Measured live against **https://krikbuzz-live-77m9.onrender.com** (PostgreSQL + live Gemini enabled):

| Metric | Production Result |
|---|---|
| 50 concurrent WS clients × 30 ticks | **1,500 / 1,500 delivered** (`0` missing, `0` dups, `0` order errors) |
| WS delivery latency | **P50 `70.02 ms`** · **P95 `214.23 ms`** · **P99 `250.67 ms`** · **Max `528.73 ms`** |
| Max simulator inter-ball gap | **`2.448 s`** (target `< 3.0 s`) |
| Reconnect replay (`10 s` / `30 s` / `60 s`) | **3 / 3 PASS** — exact-once ascending before live, `0` duplicates |
| Prediction scoring (`0-5`, `6-10`, `11+` vs 16 runs) | **`0`, `3`, `10` pts** exact match + `409` locks + WS broadcast |
| Chat rate limit (6 msgs in 1.22 s) | **`[200, 200, 200, 200, 200, 429]`** + EN/HI abuse **`422`** |
| Sustained Gemini AI commentary (372 live balls) | **`98.66%` AI (`367/372`)**, `1.34%` fallback, `0` quota errors, `0` dropped |
| AI Innings Summaries | **`4 / 4` AI**, exact **3** verified `#seq` highlights |
| Offline PWA / Responsive / A11y | **9/9 viewports** zero overflow, offline cached `AUS 114/6` (45 balls), `0` page errors |

Full logs & commands: [SUBMISSION_EVIDENCE.md](SUBMISSION_EVIDENCE.md). Local 50–500 client benchmarks: [BENCHMARKS.md](BENCHMARKS.md).

---

## AI Grounding Strategy & Reconnection Mechanism

- **Grounding**: Commentary uses micro-batched structured JSON (`CommentaryBatch`) validated by `validate_commentary()` (forbids invented shot directions/speeds/distances/lengths/crowd reactions and enforces exact dismissal modes). Ask-the-Match uses `injection shield → structured intent → Pydantic schema → deterministic Python calculation → numeric verification` (`_verify_numbers_grounded`). See [AI_GUARDRAILS.md](AI_GUARDRAILS.md).
- **Reconnection**: Clients persist `lastSeq` in IndexedDB and reconnect with exponential backoff + jitter to `/ws?matchId=demo&since=<lastSeq>`. The server registers the bounded queue **before** reading DB replay batches, suppresses duplicates (`seq <= cursor`), and recovers missed Redis messages via DB gap detection (`seq > cursor + 1`).

---

## Honest AI Usage Log

| Tool / Model | Role in This Project | Verification / Human Oversight |
|---|---|---|
| **ChatGPT / Codex** | Produced the initial baseline prototype (`321e5a8`: single-file `server.py`, basic HTML/JS/CSS, `ground.svg`, `sw.js`, `test.py`, `Dockerfile`, `README.md`). | Audited line-by-line; latent `opts[k]` `NameError`, missing auth revocation/throttling, missing extras, and basic AI templates identified and fixed. |
| **Antigravity (Google DeepMind)** | Performed full architecture refactor into `krikbuzz/`, Argon2id/security hardening, T20 cricket engine + hydration, PostgreSQL/Redis support, micro-batched `google-genai` integration, UI redesign + 8 SVG charts, PWA/Web Push/Voice, CI/Docker/Render configs, automated test suite (25 pytest tests), Playwright/Lighthouse/production audits, and documentation. | Every claim backed by executable test logs, live Render probes, GitHub Actions CI runs, screenshots, and full-history secret scans. |
| **Google Gemini (`gemini-3.5-flash-lite`)** | Runtime AI engine integrated via official `google-genai` SDK for live micro-batched commentary, EN/HI/Hinglish Ask-the-Match intent extraction & grounded phrasing, contextual chat moderation, and 3-highlight innings summaries. | Constrained by Pydantic schemas, deterministic math calculators, `validate_commentary()`, `_verify_numbers_grounded()`, and circuit breaker. Never generates official match numbers directly. |

---

## Known Limitations

1. **Free-tier Gemini daily quota (RPD)**: Micro-batching kept live commentary at **`98.66%`** coverage inside free-tier RPM limits (`~8.7 RPM` vs `~26.1 RPM`), yet continuous unbounded 24/7 operation (`~12,500` batched calls/day) can hit free daily caps unless running demo windows or upgraded quota.
2. **Single-container Render deployment**: Production currently runs 1 container (`redis.enabled: false`) backed by PostgreSQL; multi-gateway Redis Pub/Sub scaling is implemented and tested locally via TCP RESP2 broker and `docker-compose.yml`.
3. **Public `/api/metrics`**: Currently readable (`HTTP 200`, non-secret counters/latencies only). Set `METRICS_TOKEN` in Render env vars to require Bearer auth.
4. **Render free-tier spin-down**: Free Render Web Services sleep after ~15 min inactivity until woken by HTTP traffic or an uptime monitor.
5. **Manual-only bonus checks**: Live microphone speech capture (Voice Ask) and closed-tab OS Web Push banners require interactive permission grants on a real browser/device.
6. **Scaling to 100,000 fans**: First bottleneck is egress bandwidth (`~2 KB × 100k ≈ 200 MB/delivery`). See [SCALING.md](SCALING.md) for compact delta frames, Redis replay ring buffer, and gateway sharding.

---

## Documentation Index

- [SUBMISSION_EVIDENCE.md](SUBMISSION_EVIDENCE.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [API_CONTRACT.md](API_CONTRACT.md)
- [AI_GUARDRAILS.md](AI_GUARDRAILS.md) · [AI_INTEGRATION_REPORT.md](AI_INTEGRATION_REPORT.md)
- [SCALING.md](SCALING.md) · [DEPLOYMENT.md](DEPLOYMENT.md) · [SECURITY.md](SECURITY.md)
- [TEST_REPORT.md](TEST_REPORT.md) · [BENCHMARKS.md](BENCHMARKS.md) · [DEMO_SCRIPT.md](DEMO_SCRIPT.md) · [RUBRIC_AUDIT.md](RUBRIC_AUDIT.md)
