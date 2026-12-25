# Deployment Guide — Krikbuzz Live

> **Important**: WebSocket hubs and the always-on match simulator require a hosting platform supporting **persistent WebSocket connections and continuous background processes** (e.g., Railway, Render Web Service, Fly.io, DigitalOcean App Platform, AWS ECS/EC2, GCP Cloud Run with min-instances=1 / Compute Engine). Do **not** deploy the simulator or WS hub on short-lived stateless serverless functions.

## Environment Variables

Copy `.env.example` to `.env` (never commit `.env`):

| Variable | Required in Prod | Default | Purpose |
|---|---|---|---|
| `ENV` | Yes | `development` | Set `production` to enforce strict Origin/CORS and HSTS |
| `DATABASE_URL` | Yes | `""` | PostgreSQL DSN (`postgresql://...`). Empty uses SQLite `DB` |
| `REDIS_URL` | Multi-node | `""` | Redis DSN for Pub/Sub, Lua rate limits, leader election |
| `ALLOWED_ORIGINS` | Yes | localhost | Comma-separated exact origins for CORS & WS `Origin` |
| `TRUST_PROXY_HEADERS` | Behind proxy | `false` | Set `true` behind Nginx/Cloudflare/ALB for real client IP |
| `PROCESS_ROLE` | Multi-node | `all` | `all`, `gateway`, or `simulator` |
| `GEMINI_API_KEY` / `GROQ_API_KEY` / `OPENROUTER_API_KEY` / `LLM_KEY` | For live AI | `""` | Server-side LLM key (auto-detected) |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` | For Web Push | auto-gen (dev) | Fixed EC P-256 keys across replicas & restarts |
| `VAPID_SUBJECT` | For Web Push | `mailto:admin@krikbuzz.local` | Contact URI for push services |
| `METRICS_TOKEN` | Recommended | `""` | Protects `/api/metrics` with Bearer token |

## Docker Compose (2 Gateways + Dedicated Simulator + Postgres + Redis + Nginx)

```powershell
Copy-Item .env.example .env
# Edit .env with strong POSTGRES_PASSWORD, ALLOWED_ORIGINS, optional LLM & VAPID keys
docker compose up -d --build
docker compose ps
Invoke-RestMethod http://localhost:8080/api/ready
```

## Migrating Existing SQLite `match.db` to PostgreSQL

The migrator is **idempotent** (`ON CONFLICT DO NOTHING`) and preserves legacy `seq` rows, hydrated stats, users (rehashed to Argon2id on next login), picks, and chat:

```powershell
python scripts/migrate_sqlite_to_pg.py --sqlite match.db --pg "postgresql://krikbuzz:PASSWORD@HOST:5432/krikbuzz"
```

## Generating Production VAPID Keys

```powershell
python -c "import base64; from cryptography.hazmat.primitives.asymmetric import ec; from cryptography.hazmat.primitives import serialization; k=ec.generate_private_key(ec.SECP256R1()); print('VAPID_PUBLIC_KEY=' + base64.urlsafe_b64encode(k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).rstrip(b'=').decode()); print(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())"
```

## Operational Checks

- Liveness probe: `GET /api/health` → `{"status":"ok"}`
- Readiness probe: `GET /api/ready` → checks DB + Redis connectivity (`200` / `503`)
- Prometheus scrape: `GET /api/metrics?format=prometheus`
- Graceful shutdown: handles `SIGTERM`/`SIGINT`, closes WS sockets with code `1001`, releases Redis leader lease, drains DB pool.
