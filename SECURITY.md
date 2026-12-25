# Security Posture & Audit — Krikbuzz Live

## Controls Implemented

| Domain | Control | Status |
|---|---|---|
| Password Hashing | Argon2id (`time_cost=2, memory_cost=32 MiB, parallelism=1`) via `argon2-cffi`; legacy `scrypt` verified & auto-rehashed on login | Verified (`tests/test_security_auth.py`) |
| Session Tokens | 32-byte `secrets.token_urlsafe(32)`, stored exclusively as SHA-256 hash, TTL expiry, server-side revocation on logout | Verified |
| Timing Attack Guard | Dummy Argon2id verification on unknown email logins | Implemented |
| RBAC | Public signup hardcodes `role="fan"` ignoring client payload; DB `CHECK (role IN ('fan','admin'))`; `/simulate` enforces `admin` | Verified (`403`) |
| Brute-force Protection | Persistent per-IP & per-email failed-login throttling (`login_attempts`) returning HTTP `429` | Verified |
| Payload & Validation | `client_max_size=16384`, strict JSON parsing, typed field length/regex checks, strict consistent `{"error","code"}` JSON responses | Verified |
| SQL Injection | 100% parameterized queries (`?` in SQLite, `$1..$N` in PostgreSQL); zero SQL string interpolation from user/LLM input | Verified |
| XSS Prevention | Zero `innerHTML` for dynamic/user data; DOM constructed strictly with `textContent` / `createElement` / `createElementNS` | Verified |
| CSP & Headers | Strict CSP (`default-src 'self'; script-src 'self'; frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `COOP`, prod `HSTS` | Verified |
| CORS & WS Origin | Configurable `ALLOWED_ORIGINS` allowlist enforced on HTTP preflight and WebSocket upgrade (`403` on disallowed origin) | Verified |
| Secret Hygiene | `.env` gitignored; `.env.example` placeholder-only; LLM keys server-only; structured JSON logger redacts Bearer tokens, passwords, DSNs, and API keys | Verified |
| AI Prompt Injection | Delimited untrusted user inputs, regex injection shield, Pydantic schema validation, fail-closed `503` moderation on provider outage | Verified |
| Web Push Safety | HTTPS-only endpoint validation, encrypted RFC 8291 payloads via `pywebpush`, automatic pruning on HTTP `404`/`410` or 5 consecutive failures | Verified |
| Container Hardening | Non-root `USER 10001` (`krikbuzz`), slim Python 3.13 image, explicit `HEALTHCHECK` | Verified (manifest) |

## Remaining Security Recommendations for Public Production

1. **TLS termination**: Deploy behind HTTPS reverse proxy/CDN (required for Web Push, Service Worker, HSTS, and WSS).
2. **External secrets manager**: Store `LLM_KEY`, `DATABASE_URL`, `VAPID_PRIVATE_KEY`, and `METRICS_TOKEN` in platform secrets (not `.env` files).
3. **Edge WAF & DDoS**: Put Cloudflare / ALB WAF in front of Nginx for volumetric floods and connection-rate limits on `/ws`.
4. **Live CSP tightness**: Currently `style-src 'self' 'unsafe-inline'` is included solely for dynamic SVG/bar width styles set via JS `el.style.width`; migrating bar widths to CSS custom properties or SVG attributes could remove `'unsafe-inline'` entirely.
5. **Session cleanup job**: Add periodic pruning of expired/revoked `sessions` and old `login_attempts` rows.
