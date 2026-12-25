# Krikbuzz Live — Project Checkpoint

Last updated: 2026-12-25T16:33+05:30
Baseline commit: `321e5a8` (`chore: snapshot baseline krikbuzz-live before upgrades`)
Backup location: `C:\Users\Sarika Srivastava\.gemini\antigravity\brain\637f831f-9475-4e1a-989e-005d4dee7af7\scratch\baseline-backup`

## Baseline Evidence
- `python test.py` -> PASS (`150 deliveries, max ms 7.53`)
- Existing `match.db` preserved: 36 balls (`seq` 1..36, innings 1, IND 63/2, 5.5 ov, CRR 10.8), 0 users, 0 chat, 0 picks
- Installed runtimes: Python 3.13.17, Node v24.22.3, npm 12.2.3, Playwright Chromium/Firefox/WebKit, Chrome, Edge, Lighthouse CLI
- Installed Python deps added: `redis`, `cryptography`, `pywebpush`, `argon2-cffi` (plus pre-installed `aiohttp`, `aiosqlite`, `asyncpg`, `pydantic`, `python-dotenv`, `pytest`)
- Docker/Redis/Postgres binaries: NOT installed locally (Docker Compose + configs + Redis wire-protocol tests provided; Postgres/Docker deployment documented as unverified locally if daemon absent)

## Pending External Credentials
- LLM API key (`GEMINI_API_KEY` / `GROQ_API_KEY` / `OPENROUTER_API_KEY` / `LLM_KEY`) — NOT SET (provider abstraction, mocked & adversarial tests, and deterministic fallbacks will be built and tested; live provider verification marked BLOCKED until key is supplied)
- `DATABASE_URL` (PostgreSQL) — NOT SET (asyncpg driver, migrations, and SQLite->PG migrator will be built; local SQLite WAL active by default)
- `REDIS_URL` — NOT SET (real `redis.asyncio` Pub/Sub + Lua atomic rate limiter + leader election built and verified via real TCP RESP2 test broker)
- `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` — auto-generated locally for dev Web Push; supply fixed env vars for production

## Phase Status
- [x] Phase 0: Inspection, baseline test, backup, Git init (`321e5a8`)
- [ ] Phase 1: Backend, security, async DB (SQLite WAL + PostgreSQL asyncpg + migration)
- [ ] Phase 2: Cricket engine (full T20 stats, extras, FoW, partnerships, bowlers, legacy hydration)
- [ ] Phase 3: Realtime architecture (WS hub, Redis Pub/Sub, leader election, replay/recovery)
- [ ] Phase 4: Predictions & leaderboard (atomic lock, history, rank/accuracy/streak, single finalization)
- [ ] Phase 5: Real AI integration (provider abstraction, commentary, Ask-the-Match, EN/HI/Hinglish moderation, innings summary)
- [ ] Phase 6: Fan chat (atomic 5/10s rate limit, reactions, dedup, timestamps, moderation audit)
- [ ] Phase 7: Premium product redesign (emerald/lime, light+dark, stadium SVG, scorecard, 8 SVG charts, responsive 320-1920px, WCAG AA)
- [ ] Phase 8: Bonus features (Web Push VAPID, Offline PWA + IndexedDB, Voice Ask EN/HI + TTS)
- [ ] Phase 9: Automated QA (unit, security, race, Redis, AI 60+ Qs, benchmarks 50/100/250/500, Playwright, screenshots, Lighthouse)
- [ ] Phase 10: DevOps & complete documentation set + final rubric audit
