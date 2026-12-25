# Production Recovery Report — P0 Vercel HTTP 500 Diagnosis & Fix

## 1. Exact Root Cause Confirmed (Live Probe Evidence)

Probed `https://krikbuzz-live-blond-nine.vercel.app/` directly on `2026-12-25`:

| Endpoint | HTTP Status | `X-Vercel-Error` | Evidence |
|---|---:|---|---|
| `GET /` | **200** | `None` | Served directly from `public/index.html` by Vercel CDN |
| `GET /api/health` | **500** | `FUNCTION_INVOCATION_FAILED` | `bom1::jfn7d-1798199434962-7155e28176c9` |
| `GET /api/matches` | **500** | `FUNCTION_INVOCATION_FAILED` | `bom1::bqm9z-1798199437241-95ac92151072` |
| `GET /ws?matchId=demo&since=0` | **500** | `FUNCTION_INVOCATION_FAILED` | `bom1::9qxkh-1798199439484-d7ec0a9ed1bb` |
| `GET /config.js` | **500** | `FUNCTION_INVOCATION_FAILED` | `bom1::jfn7d-1798199441669-ce9a7c2c267a` |

### Why It Failed
1. Without `vercel.json` / `.vercelignore`, Vercel's Python runtime auto-detected **`server.py`** (`app = create_app(settings)`) and routed every non-static path (even missing `/config.js`) into it.
2. Vercel Python Serverless Functions require **WSGI/ASGI** or `BaseHTTPRequestHandler` — **`aiohttp.web.Application` is neither**, causing immediate crash (`FUNCTION_INVOCATION_FAILED`).
3. Fundamentally, **Vercel Serverless Functions cannot run persistent WebSockets (`/ws`), a continuous 2.3s background simulator, or writable local SQLite WAL storage**.

## 2. Single-URL Production Architecture (Competition Primary)

Because judges evaluate **all 10 mandatory API and WebSocket contracts against one single public base URL**, deploy the **entire application** (frontend `public/` + `aiohttp` REST API + persistent `/ws` + continuous 2.3s simulator) inside **one always-on Docker container** (Render / Fly.io / Railway). Preserving the Vercel URL is optional.

```mermaid
flowchart LR
    Judges["Judges / Fans"]
    Host["Single Always-On Docker Host\n(Render / Fly.io / Railway)\nONE base URL serves /, /api/*, AND /ws"]
    PG[("PostgreSQL\n(DATABASE_URL)")]
    Redis[("Redis\n(REDIS_URL, optional single-node)")]
    Gemini["Gemini API\n(gemini-3.5-flash-lite)"]

    Judges -->|"HTTPS + WSS (single origin)"| Host
    Host <--> PG
    Host <--> Redis
    Host -.->|"Server-side secret only"| Gemini
```

- **Continuous simulator guarantee**: `SIM_AUTOSTART=true`, `SIM_INTERVAL_SECONDS=2.3`, `PROCESS_ROLE=all`. The simulator is **never disabled** to conserve Gemini quota — if Gemini hits `429 RESOURCE_EXHAUSTED`, the circuit breaker opens cleanly and deliveries continue on schedule with deterministic factual fallback commentary.
- **Vercel optional**: [vercel.json](vercel.json) + [.vercelignore](.vercelignore) remain in place so the existing Vercel frontend stops throwing HTTP 500s if pointed at `BACKEND_URL`, though the **single always-on container URL** is the recommended URL to submit to judges.
- **Free-tier sleep caveat**: Render Free Web Services sleep after ~15 min inactivity (pausing the simulator until woken); keep an always-on tier (Fly.io `min_machines_running = 1` / `auto_stop_machines = "off"`, Railway, or Render Starter) if continuous 24/7 uptime without cold starts is required.

## 3. Code & Config Fixes Completed (Local, Zero Paid Resources Purchased)

- **[vercel.json](vercel.json)** + **[.vercelignore](.vercelignore)**: Locks Vercel strictly to static `public/` hosting; excludes `server.py`, `requirements.txt`, `krikbuzz/`, `migrations/`, `match.db*`, `.env*` so `@vercel/python` can **never** crash on `server.py` again.
- **[scripts/build_vercel_config.mjs](scripts/build_vercel_config.mjs)** + **[public/config.js](public/config.js)**: Build-time generation of `window.KRIKBUZZ_CONFIG = { apiBase, wsBase }` from `BACKEND_URL` / `PUBLIC_API_BASE` / `PUBLIC_WS_BASE` (empty same-origin default on localhost & single-origin hosts; zero secrets ever written!).
- **[public/app.js](public/app.js)**, **[public/index.html](public/index.html)**, **[public/sw.js](public/sw.js)**: Routes **every** `fetch` (incl. logout & push subscribe/unsubscribe) and `WebSocket` through `API_BASE`/`WS_BASE`. Service Worker bumped to `krikbuzz-shell-v3` with network-first `/config.js`.
- **Always-on Docker Host Blueprints**: [render.yaml](render.yaml), [fly.toml](fly.toml), [railway.json](railway.json), and hardened [Dockerfile](Dockerfile) (`HEALTHCHECK` now respects dynamic `$PORT`).
- **Single-Simulator Guarantee (with OR without Redis)**: Added PostgreSQL session-scoped advisory lock (`pg_try_advisory_lock(74829104)`) in [krikbuzz/db.py](krikbuzz/db.py) & [krikbuzz/app.py](krikbuzz/app.py) alongside existing Redis leader lease.
- **Production Smoke Test & Remote WS Benchmark**: [scripts/prod_smoke_test.py](scripts/prod_smoke_test.py) verifying `/api/health`, `/api/ready`, `/api/matches`, HTTP replay, WS replay, N-client remote WS benchmark, and optional `--full` auth/RBAC/prediction/dedup/Ask/moderation(`422`)/logout revocation checks!
- **CORS & WS Origin Test**: Added `test_vercel_origin_cors_and_config_js` in [tests/test_security_auth.py](tests/test_security_auth.py) verifying `https://krikbuzz-live-blond-nine.vercel.app` is allowed on both CORS preflight and WS upgrade, while `/config.js` leaks zero secrets.

## 4. What Requires Your Hosting Account Configuration (Cannot Be Done Without Your Login)

1. **Deploy the Docker backend** using one free/always-on provider (see [DEPLOYMENT.md](DEPLOYMENT.md) for exact steps):
   - **Render**: New → Blueprint → point to `CodesbyRohit/krikbuzz-live` (`render.yaml` detected automatically).
   - **Fly.io**: `fly launch --no-deploy` (uses `fly.toml`) → `fly secrets set ...` → `fly deploy`.
   - **Railway**: New Project → Deploy from GitHub Repo (uses `railway.json` + `Dockerfile`).
2. **Set backend secrets in the host dashboard** (NEVER commit): `GEMINI_API_KEY`, `DATABASE_URL` (e.g. Neon/Supabase free Postgres), optional `REDIS_URL` (e.g. Upstash Redis), `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `ALLOWED_ORIGINS=https://krikbuzz-live-blond-nine.vercel.app`.
3. **Set `BACKEND_URL` in Vercel** (Settings → Environment Variables → `BACKEND_URL=https://<your-backend-host>`) and trigger a Vercel redeploy so `scripts/build_vercel_config.mjs` populates `public/config.js`!
4. **Run live public verification** after both are up:
   ```powershell
   python scripts/prod_smoke_test.py --url https://<your-backend-host> --frontend-url https://krikbuzz-live-blond-nine.vercel.app --full --ws-clients 25 --ticks 2
   ```

## 5. Production Readiness Status

- **Code & Config**: **READY** (verified locally via `prod_smoke_test.py`, `pytest`, `test.py`, and CI checks).
- **Public Production URL (`krikbuzz-live-blond-nine.vercel.app`)**: **NOT YET RECOVERED** — requires pushing these config changes and provisioning the always-on Docker backend in your hosting account (no hosting purchased or external deploy triggered autonomously).
