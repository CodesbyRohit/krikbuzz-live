# Krikbuzz Live

Run from the extracted project root with Python 3.12.

```sh
python -m pip install -r requirements.txt
python test.py
python server.py
```

Visit http://localhost:8080 and create an account with an eight-character minimum password. Public viewing works immediately. Sign in for chat, questions and predictions. Set PORT and DB (default match.db) in the environment. For deployment use one always-on process, persistent disk with room for SQLite WAL, HTTPS and WebSocket upgrade forwarding. The container needs a writable /data volume. Never serve the project root as static content.

## Model setup

Set LLM_KEY on the server. Optional LLM_URL defaults to https://api.openai.com/v1/chat/completions and LLM_MODEL to gpt-4o-mini. Use an OpenAI-compatible chat completions provider. Configured providers receive ball facts, normalized supported questions and fan messages for moderation. Without credentials the app uses deterministic commentary, local question matching and a basic abuse filter only. Test with credentials before judging AI quality. Provider timeout is four seconds. Unavailable configured moderation returns 503. Blocked messages return 422.

Commentary goes out immediately with the ball. An asynchronous model selects one of several valid sentences based solely on batter and event. A commentary update carries the same seq. Ask accepts a narrow set of current-innings questions such as “Who is the top scorer?”, “What is the run rate?” and “How many wickets?”. A local allowlist bounds the question scope and the model can veto unsupported questions. Only application code renders numbers from the stored snapshot at the response seq. Free-form model text never reaches the answer. Unsupported wording can be refused even when the underlying stat exists.

## Contract and operations

GET /api/matches returns matches with id demo, latest score and next [innings,over]. GET /api/matches/demo/balls?since=0 returns balls in ascending order. The score fields are cumulative. ballRuns includes wides, legal counts legal balls, overs uses cricket notation. Each pair of 20-over innings starts a new game. Innings IDs increase across games. Predictions use one-based over numbers. Over 20 opens the following innings' first over. Unplayed picks expire on early innings completion. The leaderboard accumulates across loops. Each completed or shortened over awards 10/3/0 by bucket distance.

Signup always creates a fan. To promote an existing verified account, use a trusted SQLite console against DB and run UPDATE users SET role='admin' WHERE email='your-lowercase-email'; then POST /api/matches/demo/simulate with its bearer token to advance one delivery. Roles are queried on each protected request. Session tokens expire after seven days. Browser sign-out clears the local token only. Add session revocation, login throttling, retention policies and stricter moderation before public production use.

## Walkthrough

- Connect /ws?matchId=demo&since=42. The server registers a bounded queue before reading persisted rows in batches. It skips any queued ball already covered by replay and then streams new deliveries. An overloaded client disconnects and resumes from its last seq. The browser keeps 40 recent balls and renders 30. History remains available through HTTP. On localhost or HTTPS reload offline after the service worker installs. Voice input depends on browser speech support.
- One event loop serializes prediction acceptance and delivery writes. The unique key prevents duplicate picks. A wide locks the over even though it leaves legal unchanged. The score and awards commit before broadcast.
- test.py runs on an in-memory server without model calls. It checks scoring, roles, chat limits, grounded answers, replay and 50 simultaneous sockets over three live balls. Latency uses server timestamp to client receipt on the same machine. Repeat externally before claiming a public SLA.
- At 100,000 fans, socket memory, network egress and per-client event-loop work are likely bottlenecks. A 1 KB event costs roughly 100 MB per broadcast before overhead. Load test realistic chat and reconnect storms. Move persistence to Postgres with a single elected simulator and transactional outbox. Distribute sequenced events via Redis to sharded gateways, recover gaps from the database, cache recent history and rate limit at the edge. This build has no distributed hub, push notifications or AI innings summaries.
