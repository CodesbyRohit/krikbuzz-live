# Test Report — Krikbuzz Live

All results below are from **real executed runs** on Windows (Python 3.13.17, Node v24.22.3, Playwright Chromium, Lighthouse CLI).

## Summary Matrix

| Suite | Command | Result | Evidence |
|---|---|---|---|
| Baseline smoke test | `python test.py` | **PASS** | 150 deliveries across 50 WS clients, max **5.87 ms** (improved from baseline 7.53 ms) |
| Comprehensive pytest suite | `python -m pytest tests -v --tb=short` | **18 / 18 PASS** (2.59 s) | All auth, security, cricket, race, Redis, AI, moderation, push, migration tests |
| WebSocket load benchmark | `python scripts/bench_ws.py` | **PASS** | 50/100/250/500 clients, 2,700/2,700 deliveries, 0 missing/dups/order errors, max 95.24 ms at 500 clients |
| JS syntax & manifest | `node --check` + JSON parse | **PASS** | `app.js`, `charts.js`, `db-client.js`, `sw.js`, `manifest.json` |
| Python bytecode compile | `python -m compileall -q krikbuzz server.py scripts` | **PASS** | Zero syntax errors |
| Playwright E2E + responsive + offline PWA | `python scripts/verify_browser.py` | **PASS** | Live WS update, signup, prediction, chat+react, grounded Ask, 9/9 viewports zero overflow, offline SW+IDB reload verified |
| Lighthouse Desktop | `python scripts/run_lighthouse.py` | **100 / 100 / 100 / 100** | LCP `0.6 s`, CLS `0.025`, TBT `0 ms`, FCP `0.3 s` |
| Lighthouse Mobile | `python scripts/run_lighthouse.py` | **96 / 100 / 100 / 100** | LCP `2.7 s`, CLS `0.045`, TBT `40 ms`, FCP `1.4 s` (LCP slightly above 2.5 s internal target under simulated throttling) |
| Legacy `match.db` integrity | SQLite check | **PASS** | Original 36 balls (`seq` 1..36) intact; idempotent migration tested on copy |

## Detailed Pytest Coverage (`18 / 18 PASS`)

1. `test_cricket_engine.py`:
   - `test_scoring_rules_and_extras`: `Wd`, `Nb+4` (free hit), `Lb1` (no bowler run conceded), over end & strike rotation
   - `test_prediction_bucket_points`: exact (`10`), adjacent (`3`), miss (`0`)
   - `test_5000_deliveries_invariants`: **5,200 deliveries**, 30+ innings, 15+ complete matches — run conservation (`runs == sum(batters) + extras`), wicket conservation, legal ball bounds, over totals, FoW count, match result strings
   - `test_exact_tie_and_chase_completion`: forced exact tie & 10-wicket chase win
   - `test_legacy_baseline_match_db_hydration`: hydrates baseline `match.db` (36 balls) and advances seamlessly to `seq` 37
2. `test_security_auth.py`:
   - `test_auth_argon2id_roles_logout_and_revocation`: Argon2id hash format, privilege escalation blocked (`role: "admin"` ignored), `/simulate` `403`, logout revokes token (`401`), CSP/security headers
   - `test_legacy_scrypt_user_login_auto_rehashes_to_argon2id`: seamless upgrade on login
   - `test_login_throttling_and_cors_ws_origin`: brute-force `429`, CORS preflight `403`/`204`, WS `Origin` `403`, malformed JSON `400`, oversized payload `400`/`413`
3. `test_predictions_race.py`:
   - `test_concurrent_duplicate_predictions_and_first_ball_race`: 12 simultaneous duplicate picks → **1× `200`, 11× `409`**, future-over rejection, pick racing first-ball `Wd`, exact-once `+10` scoring
   - `test_single_over_finalization_across_restart`: DB restart preserves exact single scoring
4. `test_realtime_redis.py`:
   - `test_multi_instance_redis_pubsub_and_single_leader`: 2 independent aiohttp instances connected to a real TCP RESP2 broker — single leader lease (`True, False`), cross-instance WS fan-out, atomic Lua rate limit spanning BOTH instances (5 allowed, 6th → `429`)
   - `test_reconnect_replay_gap_recovery_and_zero_duplicates`: replay after disconnect, ping/pong, missed-Redis-message DB gap recovery (`11, 12, 13` in order!), 52-ball 2-minute disconnect replay
   - `test_migration_preserves_baseline_match_db_copy`: double-boot idempotent migration preserving all 36 legacy balls
5. `test_ai_guardrails.py`:
   - `test_60_plus_ordinary_and_adversarial_ask_questions`: **64 questions** (43 supported + paraphrases, 21 prompt-injection/SQLi/off-topic traps — 100% accuracy & refusal)
   - `test_commentary_fact_validation`: rejects invented shot directions, speeds, distances, crowd reactions, event mismatches
   - `test_moderation_en_hi_hinglish_and_cricket_banter`: blocks English, obfuscated, Hinglish, Devanagari Hindi, prompt injections; allows benign cricket banter
   - `test_mocked_llm_outage_returns_503_moderation_and_summary_has_3_highlights`: strict `503` outage, `422` block, `200` allow, mocked LLM commentary & intent extraction, 3-highlight summary even during outage
6. `test_chat_push_api.py`:
   - `test_chat_dedup_reactions_push_and_metrics`: `clientMsgId` dedup, reaction toggle, invalid emoji `400`, VAPID key & HTTPS-only subscribe/unsubscribe, `/api/ready`, JSON + Prometheus `/api/metrics`, unknown match `404`

## Playwright E2E, Responsive & Offline PWA (`artifacts/playwright_report.json`)

- **Live WS push**: `AUS 43/1 -> AUS 49/1` — PASS
- **Signup / Prediction / Chat + Reaction / Grounded Ask**: All PASS
- **Browser APIs in Chromium**: `speechRecognition: true`, `speechSynthesis: true`, `pushManager: true`, `serviceWorker: true`, `indexedDB: true`
- **Offline reload**: Service Worker active (`krikbuzz-shell-v2`), cached scoreboard rendered (`AUS 49/1`), offline banner visible — PASS
- **Responsive horizontal overflow check (9/9 viewports zero overflow)**:
  - `320×640`, `360×740`, `390×844`, `412×915`, `768×1024`, `1024×768`, `1366×768`, `1440×900`, `1920×1080` — ALL `overflow: false`
- **Console errors during online flows**: 0 (`page_errors: []`). Only intentional offline-step `ERR_INTERNET_DISCONNECTED` logged during `set_offline(True)`.

## Untested / Blocked External Dependencies

- **Live external LLM API calls** (`GEMINI_API_KEY` / `GROQ_API_KEY` / `OPENROUTER_API_KEY` / `LLM_KEY`): NOT SET in environment. Integration, schema validation, retries, fact validator, strict 503 outage, and mocked responses are fully tested; live provider call verification awaits credentials.
- **Live PostgreSQL & Docker Compose runtime**: Docker daemon and `psql` are not installed locally; schemas, `asyncpg` driver, migrator, Dockerfile, Compose, and Nginx config are authored and ready to run in a Docker/PG environment.
- **End-to-end OS push delivery through FCM/Mozilla**: Local VAPID key generation, HTTPS endpoint validation, persistence, and `pywebpush` dispatch code are implemented; real push delivery to a closed tab requires HTTPS origin + browser push service.
- **Minor warning noted**: `aiohttp` emits `NotAppKeyWarning` for `app["runtime"]` (cosmetic; zero functional impact).
