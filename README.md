# Krikbuzz Live — Production Real-Time Cricket Match Centre

An always-live India vs Australia T20 match centre engineered with **Python 3.13**, **aiohttp**, native **WebSockets**, **SQLite (WAL)** / **PostgreSQL (`asyncpg`)**, **Redis Pub/Sub**, **Argon2id** auth, **grounded AI integration**, genuine **Web Push (VAPID)**, **Offline PWA + IndexedDB**, and **Voice Ask-the-Match (English & Hindi)**.

## Quick Start (Windows PowerShell)

```powershell
# 1. Install dependencies
python -m pip install -r requirements.txt

# 2. Optional: configure LLM / PostgreSQL / Redis / VAPID
Copy-Item .env.example .env

# 3. Run baseline smoke test & comprehensive pytest suite
python test.py
python -m pytest tests -v --tb=short

# 4. Start the live match centre on http://localhost:8080
python server.py
```

Open http://localhost:8080. Public live viewing works immediately. Create an account (8-character minimum password) to submit over predictions, chat with emoji reactions, and ask grounded AI questions.

To promote an existing user to admin (never possible via public signup):

```powershell
python -c "import sqlite3; c=sqlite3.connect('match.db'); c.execute(\"UPDATE users SET role='admin' WHERE email='you@example.com'\"); c.commit()"
```

## Multi-Instance Production Stack (Docker Compose)

```powershell
docker compose up --build
```

Starts Nginx reverse proxy (`:8080`), two independent stateless WebSocket/API gateways (`app-1`, `app-2`), one dedicated `simulator`, `postgres:16-alpine`, and `redis:7-alpine`.

## Key Features

- **Cricket Engine (`krikbuzz/cricket.py`)**: Full T20 simulation (20 overs, 2 innings, 10 wickets, `Wd`, `Nb`, `Nb+1`, `Nb+4`, `Lb1`, `B1`, free hits, strike rotation, end-of-over changes, target/chase/tie handling, partnerships, FoW, bowler economy, previous innings, automatic restart, legacy `match.db` hydration). Verified across 5,200 deliveries with exact run-conservation invariants.
- **Realtime Delivery (`krikbuzz/ws.py`, `krikbuzz/pubsub.py`)**: Persist-before-publish, strictly increasing `seq`, ordered replay, duplicate suppression, missed-Redis-message gap recovery from DB, bounded client queues, slow-consumer eviction (`1013`), heartbeats, Redis Pub/Sub multi-instance fan-out, leader election lease, and atomic Lua sliding-window rate limiting.
- **Security & Auth (`krikbuzz/security.py`)**: Argon2id hashing (with seamless scrypt auto-rehash on login), SHA-256 hashed session tokens, server-side logout revocation, login throttling, strict `fan`/`admin` RBAC, configurable CORS & WebSocket `Origin` checks, CSP & security headers, zero `innerHTML` for user data.
- **AI Integration (`krikbuzz/ai.py`)**: Multi-provider OpenAI-compatible abstraction (Gemini, Groq, OpenRouter, OpenAI). Async factual commentary with anti-hallucination validator, grounded Ask-the-Match (`intent extraction → Pydantic validation → allowlisted deterministic query`), EN/HI/Hinglish layered moderation (banter-safe, HTTP 422 block / HTTP 503 on strict outage), and auto-generated 3-highlight innings summaries.
- **Predictions & Leaderboard**: Atomic lock on first ball (including extras), 1 pick/fan/innings/over, `+10` exact / `+3` adjacent / `0` miss, idempotent single over finalization, personal rank/accuracy/streak/history, and live Top-10 leaderboard updates.
- **Fan Chat**: Persistent match-scoped chat, atomic 5 messages / 10s rate limit (`429`), moderation (`422`), `clientMsgId` deduplication, timestamps, quick cheers, and live emoji reactions.
- **Bonus Features**:
  - **Web Push Notifications**: Genuine RFC 8291/8292 VAPID via `pywebpush` & Service Worker `push` + `notificationclick` deep links.
  - **Offline PWA**: Installable `manifest.json`, original PNG & maskable icons, versioned Service Worker (`krikbuzz-shell-v2`), safe update reload prompt, and IndexedDB persistence of scoreboard & ball history with explicit offline banner.
  - **Voice Ask-the-Match**: Web Speech API (`en-IN` / `hi-IN`), editable transcript, submit/cancel controls, TTS answer playback (`speechSynthesis`), and unsupported-browser fallback.

## Documentation Index

- [ARCHITECTURE.md](ARCHITECTURE.md) — System design & sequence diagrams
- [API_CONTRACT.md](API_CONTRACT.md) — Complete REST & WebSocket contract
- [AI_GUARDRAILS.md](AI_GUARDRAILS.md) — Grounding, anti-hallucination & moderation design
- [SCALING.md](SCALING.md) — Horizontal scaling & 100k-fan bottleneck analysis
- [DEPLOYMENT.md](DEPLOYMENT.md) — Production setup, env vars & migration CLI
- [SECURITY.md](SECURITY.md) — Threat model, controls & audit findings
- [TEST_REPORT.md](TEST_REPORT.md) — Executed test suites, Playwright & Lighthouse evidence
- [BENCHMARKS.md](BENCHMARKS.md) — Local WS benchmarks (50/100/250/500 clients)
- [DEMO_SCRIPT.md](DEMO_SCRIPT.md) — Three-minute judge walkthrough
- [RUBRIC_AUDIT.md](RUBRIC_AUDIT.md) — Evidence-based rubric compliance matrix
- [PROJECT_CHECKPOINT.md](PROJECT_CHECKPOINT.md) — Incremental execution history & credentials status
