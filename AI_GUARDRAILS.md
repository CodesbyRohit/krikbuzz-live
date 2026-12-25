# AI Guardrails — Krikbuzz Live

## Design Principle

The LLM **never** acts as the source of truth for cricket statistics, never executes SQL, never emits arbitrary prose as an official number, and never sits on the WebSocket ball-delivery hot path.

## Supported Providers

Configured strictly via server-side environment variables (never exposed to frontend):

- `GEMINI_API_KEY` → `generativelanguage.googleapis.com/v1beta/openai/chat/completions` (`gemini-2.0-flash`)
- `GROQ_API_KEY` → `api.groq.com/openai/v1/chat/completions` (`llama-3.3-70b-versatile`)
- `OPENROUTER_API_KEY` → `openrouter.ai/api/v1/chat/completions` (`google/gemini-2.0-flash-001`)
- `LLM_KEY` / `OPENAI_API_KEY` → OpenAI or custom `LLM_URL` + `LLM_MODEL`

All calls use bounded timeouts (`LLM_TIMEOUT_SECONDS=4.5`) and bounded retries with jitter (`LLM_MAX_RETRIES=2`).

## 1. AI Commentary Pipeline

1. Simulator commits and broadcasts the delivery immediately with factual fallback text (`commentarySource="fallback"`).
2. Background task sends **only recorded JSON delivery facts** (`team`, `batter`, `bowler`, `event`, `ballRuns`, `extraRuns`, `score`, `overs`, `phase`, `target`, `runsNeeded`, `dismissal`, `wasFreeHit`).
3. Post-generation `validate_commentary()` checks:
   - Length (10–220 chars), single-line, no prompt leakage.
   - Blocks hallucinated details via `_FORBIDDEN_COMMENTARY_TERMS` (shot directions like `cover drive`, `mid-off`, `square leg`, speeds like `km/h`/`mph`, distances in metres/yards, delivery types like `yorker`/`bouncer`/`googly`, edges, diving catches, and crowd claims like `crowd roars`).
   - Verifies player name presence and event consistency (rejects claiming `six` on a dot ball or `wicket` on a legal scoring ball).
4. Validated commentary updates DB and emits `{"type":"commentary","seq":seq,"commentary":...,"commentarySource":"ai"}`. Failures fall back silently and increment `ai_commentary_fallback`.

## 2. Grounded Ask-the-Match Pipeline

```
Question
  → Unicode normalization (NFKC, zero-width stripping)
  → Prompt-injection & SQLi shield (_INJECTION_PATTERNS)
  → LLM structured intent extraction (JSON mode) OR local parser
  → Pydantic schema validation (AskIntent, Literal[23 intents])
  → Allowlisted deterministic Python calculator over stored match state
  → Response with exact answer, seq, intent, source, refused, supportingStats
```

**Verified intents (22 + `unsupported`):** `top_scorer`, `batting`, `score`, `wickets`, `sixes`, `fours`, `best_strike_rate`, `previous_over`, `last_six_balls`, `highest_over`, `partnership`, `required_run_rate`, `chase_equation`, `most_wickets`, `last_three_overs`, `compare_innings`, `run_rate`, `overs`, `extras`, `fall_of_wickets`, `projected_score`, `current_bowler`.

Verified against **64 ordinary & adversarial test cases** in `tests/test_ai_guardrails.py` (100% pass).

## 3. Layered EN / HI / Hinglish Moderation

1. **Normalization**: NFKC Unicode normalization, zero-width removal, leetspeak decoding (`1→i`, `0→o`, `@→a`, `$→s`, `3→e`, `4→a`), spaced-letter collapsing (`f.u.c.k` / `f u c k`), repeated-character collapsing (`fuuuuck`).
2. **High-confidence deterministic filter**: English profanity/harassment/threats, Hinglish (Romanized Hindi), Hindi (Devanagari), and prompt-injection payloads.
3. **Cricket-banter preservation**: Tested to allow `"killed it over the rope"`, `"smashed through the defense"`, `"dead ball"`, `"attacking field"`, `"brutal bounce"`, and Hindi praise.
4. **Contextual AI moderation** (when LLM key set): Delimited `<fan_msg>...</fan_msg>` prompt returning validated `ModerationVerdict` JSON.
   - `"block"` → HTTP `422` + audit row in `moderation_audit`.
   - Provider outage / timeout / invalid JSON with `STRICT_AI_MODERATION=true` → HTTP `503` (fail closed; verified in tests).

## 4. Innings Summary

Automatically generated when `ball["end"] == True`. Always returns:
- `finalScore`, `topPerformer` (`batter` & `bowler`), `narrative`, `turningPoints`
- **Exactly 3** highlights referencing valid delivery `seq` integers from the stored innings.
- Explicitly tagged `source: "ai"` or `"fallback"`.
