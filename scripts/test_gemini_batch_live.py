"""Limited real Gemini micro-batch verification covering 7 delivery types in ONE API call!

Uses only 1–2 Gemini API calls total to stay strictly inside free-tier quota.
NEVER prints secret values.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

from krikbuzz.ai import AIService
from krikbuzz.config import load_settings
from krikbuzz.metrics import MetricsRegistry


async def main() -> None:
    if not os.getenv("GEMINI_API_KEY"):
        raise SystemExit("GEMINI_API_KEY not set")
    os.environ["LLM_PROVIDER"] = "gemini"
    os.environ["LLM_TIMEOUT_SECONDS"] = "15"
    os.environ["LLM_MAX_RETRIES"] = "0"
    cfg = load_settings()
    metrics = MetricsRegistry("batch-qa")
    ai = AIService(cfg, metrics)
    await ai.start()
    try:
        # Batch 1: 4 deliveries including wicket (bowled), four, six, dot (1 API call!)
        b_batch1 = [
            {"matchId": "demo", "seq": 1001, "team": "IND", "batter": "Arjun", "bowler": "Starc", "event": 0, "ballRuns": 0, "extraRuns": 0, "runs": 0, "wickets": 0, "overs": "0.1", "phase": "Powerplay", "commentary": "fb-dot"},
            {"matchId": "demo", "seq": 1002, "team": "IND", "batter": "Arjun", "bowler": "Starc", "event": 4, "ballRuns": 4, "extraRuns": 0, "runs": 4, "wickets": 0, "overs": "0.2", "phase": "Powerplay", "commentary": "fb-four"},
            {"matchId": "demo", "seq": 1003, "team": "IND", "batter": "Arjun", "bowler": "Starc", "event": 6, "ballRuns": 6, "extraRuns": 0, "runs": 10, "wickets": 0, "overs": "0.3", "phase": "Powerplay", "commentary": "fb-six"},
            {"matchId": "demo", "seq": 1004, "team": "IND", "batter": "Arjun", "bowler": "Starc", "event": "W", "ballRuns": 0, "extraRuns": 0, "runs": 10, "wickets": 1, "overs": "0.4", "phase": "Powerplay", "dismissal": "b Starc", "commentary": "fb-wkt"},
        ]
        # Batch 2: 3 extra/special deliveries: Wd, Nb+4, Lb1 (1 API call!)
        b_batch2 = [
            {"matchId": "demo", "seq": 1005, "team": "IND", "batter": "Kabir", "bowler": "Starc", "event": "Wd", "ballRuns": 1, "extraRuns": 1, "runs": 11, "wickets": 1, "overs": "0.4", "phase": "Powerplay", "commentary": "fb-wd"},
            {"matchId": "demo", "seq": 1006, "team": "IND", "batter": "Kabir", "bowler": "Starc", "event": "Nb+4", "ballRuns": 5, "extraRuns": 1, "runs": 16, "wickets": 1, "overs": "0.4", "phase": "Powerplay", "commentary": "fb-nb4"},
            {"matchId": "demo", "seq": 1007, "team": "IND", "batter": "Kabir", "bowler": "Starc", "event": "Lb1", "ballRuns": 1, "extraRuns": 1, "runs": 17, "wickets": 1, "overs": "0.5", "phase": "Powerplay", "commentary": "fb-lb1"},
        ]

        r1 = await ai.generate_commentary_batch(b_batch1)
        r2 = await ai.generate_commentary_batch(b_batch2)
        all_r = {**r1, **r2}
        ai_hits = sum(1 for _, src in all_r.values() if src == "ai")
        summary = {
            "model": cfg.llm_model,
            "api_calls_used": metrics.counters["ai_calls_total"],
            "deliveries_tested": len(all_r),
            "ai_accepted": ai_hits,
            "fallback_count": len(all_r) - ai_hits,
            "ai_coverage_pct": round(100.0 * ai_hits / len(all_r), 1),
            "fallback_pct": round(100.0 * (len(all_r) - ai_hits) / len(all_r), 1),
            "items": [
                {"seq": s, "event": next(x["event"] for x in b_batch1 + b_batch2 if x["seq"] == s), "source": src, "text": txt}
                for s, (txt, src) in sorted(all_r.items())
            ],
            "circuit_state": ai._breaker.state,
        }
        out = ROOT / "artifacts" / "gemini_batch_live.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    finally:
        await ai.close()


if __name__ == "__main__":
    asyncio.run(main())
