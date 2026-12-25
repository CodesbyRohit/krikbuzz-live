# API Contract — Krikbuzz Live

All non-negotiable baseline endpoints and response shapes are preserved with backward-compatible extensions.

## Base URL & Authentication

- Default local URL: `http://localhost:8080`
- Protected endpoints require header: `Authorization: Bearer <token>`
- Error envelope (consistent JSON): `{"error": "<human message>", "code": "<machine_code>"}`

## Health, Readiness & Observability

| Method | Path | Auth | Response |
|---|---|---|---|
| `GET` | `/api/health` | Public | Exact baseline shape: `{"status":"ok"}` |
| `GET` | `/api/ready` | Public | `{"status":"ready"\|"degraded","db":{...},"redis":{...},"ai":{...},"push":{...},"activeWs":N}` (`200`/`503`) |
| `GET` | `/api/metrics` | Optional Bearer (`METRICS_TOKEN`) | JSON snapshot, or Prometheus exposition (`?format=prometheus` or `Accept: text/plain`) |

## Authentication & Sessions

| Method | Path | Auth | Request | Response |
|---|---|---|---|---|
| `POST` | `/api/auth/signup` | Public | `{"email","password","name"}` (password ≥ 8 chars; `role` ignored, always `"fan"`) | `{"token","expiresAt","user":{"id","email","name","role"}}` |
| `POST` | `/api/auth/login` | Public | `{"email","password"}` (throttled → `429`) | `{"token","expiresAt","user":{"id","email","name","role"}}` |
| `POST` | `/api/auth/logout` | Bearer | `{}` | `{"ok":true}` (revokes token server-side immediately) |
| `GET` | `/api/auth/me` | Bearer | — | `{"user":{"id","email","name","role"}}` |

## Matches, Balls, Analytics & Summaries

| Method | Path | Auth | Response |
|---|---|---|---|
| `GET` | `/api/matches` | Public | `{"matches":[{"id":"demo","title":"India vs Australia","format":"T20","status":"live","score":{...},"next":[innings,over],"nextBallEtaTs":float,"simIntervalSeconds":2.3,"aiEnabled":bool,"pushEnabled":bool}]}` |
| `GET` | `/api/matches/:id/balls?since=<seq>&limit=<n>` | Public | `{"balls":[...]}` (ascending order, `seq > since`, max limit 1000) |
| `GET` | `/api/matches/:id/analytics` | Public | Over totals, momentum array + documented formula, batters, bowlers, partnerships, FoW, summaries |
| `GET` | `/api/matches/:id/summaries` | Public | `{"summaries":[...]}` (persisted innings summaries with 3 verified `#seq` highlights) |
| `POST` | `/api/matches/:id/simulate` | Bearer (`admin` only) | Advances 1 delivery; returns persisted ball (`403` for fans) |

## Realtime WebSocket

`GET /ws?matchId=demo&since=<seq>`

- Unknown `matchId` returns `404`. Disallowed `Origin` returns `403`.
- Every ball frame guarantees: `{"type":"ball","seq":<strictly increasing int>, ...}`.
- Additional event frames on the same socket:
  - `{"type":"commentary","seq":int,"commentary":str,"commentarySource":"ai"}`
  - `{"type":"chat","id":int,"matchId":"demo","name":str,"text":str,"ts":float,"reactions":{}}`
  - `{"type":"reaction","matchId":"demo","messageId":int,"reactions":{...}}`
  - `{"type":"leaderboard","matchId":"demo","innings":int,"over":int,"overRuns":int,"leaderboard":[...]}`
  - `{"type":"innings_summary","matchId":"demo","innings":int,"team":str,"summary":{...}}`
  - Client may send `{"type":"ping"}` → server replies `{"type":"pong","ts":float,"cursor":int}`.
- Slow consumers exceeding bounded queue capacity receive close code `1013` so they reconnect cleanly from their last `seq`.

## Predictions & Leaderboard

| Method | Path | Auth | Request / Response |
|---|---|---|---|
| `POST` | `/api/matches/:id/predictions` | Bearer | Body: `{"innings":1,"over":2,"bucket":"0-5"\|"6-10"\|"11+"}`. Returns `200` if locked for upcoming over, `409` on duplicate or locked/future over. |
| `GET` | `/api/matches/:id/predictions/me` | Bearer | Personal `history`, `points`, `rank`, `totalPlayers`, `scored`, `exact`, `adjacent`, `accuracy`, `streak` |
| `GET` | `/api/matches/:id/leaderboard` | Public | `{"leaderboard":[{"rank","userId","name","points","scored","exact","adjacent","accuracy"}]}` |

## Fan Chat & Reactions

| Method | Path | Auth | Request / Response |
|---|---|---|---|
| `GET` | `/api/matches/:id/chat` | Public | `{"chat":[{"id","matchId","name","text","ts","reactions":{}}]}` |
| `POST` | `/api/matches/:id/chat` | Bearer | Body: `{"text":"...","clientMsgId":"optional-id"}`. Returns `200` msg, `422` blocked abuse, `429` > 5 msgs / 10s, `503` strict AI moderation outage. |
| `POST` | `/api/matches/:id/chat/:msgId/react` | Bearer | Body: `{"emoji":"🔥"\|"🏏"\|"👏"\|"🎉"\|"😱"\|"6️⃣"}`. Toggles reaction & broadcasts update. |

## Grounded AI Ask-the-Match

| Method | Path | Auth | Request / Response |
|---|---|---|---|
| `POST` | `/api/matches/:id/ask` | Bearer | Body: `{"question":"..."}`. Returns `{"answer":"...","seq":int,"intent":str,"source":"ai"\|"local"\|"guardrail","refused":bool,"supportingStats":{...}}` |

## Web Push (VAPID)

| Method | Path | Auth | Request / Response |
|---|---|---|---|
| `GET` | `/api/push/vapid-public-key` | Public | `{"enabled":bool,"publicKey":str\|null}` |
| `POST` | `/api/push/subscribe` | Optional Bearer | Body: `{"endpoint":"https://...","keys":{"p256dh":"...","auth":"..."},"notifyWickets":bool,"notifyInnings":bool}` |
| `DELETE` | `/api/push/subscribe` | Public | Body: `{"endpoint":"https://..."}` → `{"ok":true,"removed":bool}` |
