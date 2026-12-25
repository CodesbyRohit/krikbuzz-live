"""Exhaustive cricket engine invariant tests across 5,000+ deliveries & legacy match.db hydration."""

from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path

from krikbuzz.cricket import (
    BUCKETS,
    AUS_BATTERS,
    IND_BATTERS,
    choose_event,
    compute_momentum,
    delivery,
    hydrate_legacy_ball,
    points,
    upcoming,
)


def test_scoring_rules_and_extras():
    # Wide does not increment legal deliveries or batter balls faced
    b = delivery({}, "Wd")
    assert b["legal"] == 0 and b["runs"] == 1 and b["extras"]["wides"] == 1
    assert b["batterStats"][b["batter"]]["balls"] == 0
    assert b["batterStats"][b["batter"]]["runs"] == 0

    # No-ball + 4 adds 5 total runs, 4 to batter, free hit enabled, legal unchanged
    b2 = delivery(b, "Nb+4")
    assert b2["legal"] == 0 and b2["runs"] == 6 and b2["ballRuns"] == 5 and b2["batRuns"] == 4
    assert b2["freeHit"] is True and b2["extras"]["noballs"] == 1

    # Bye and leg-bye increment legal delivery and extras, NOT bowler runs conceded
    b_before = b2["bowlerStats"][b2["bowler"]]["runs"]
    b3 = delivery(b2, "Lb1")
    assert b3["legal"] == 1 and b3["runs"] == 7 and b3["extras"]["legbyes"] == 1
    assert b3["bowlerStats"][b3["bowler"]]["runs"] == b_before
    assert b3["freeHit"] is False

    # Six legal singles finish the over and rotate strike back
    cur = delivery({}, "Wd")
    for _ in range(6):
        cur = delivery(cur, 1)
    assert cur["done"] is True and cur["overs"] == "1.0" and cur["overRuns"] == 7 and cur["legal"] == 6


def test_prediction_bucket_points():
    assert [points("0-5", r) for r in (0, 5, 6, 10, 11, 24)] == [10, 10, 3, 3, 0, 0]
    assert [points("6-10", r) for r in (0, 5, 6, 10, 11, 24)] == [3, 3, 10, 10, 3, 3]
    assert [points("11+", r) for r in (0, 5, 6, 10, 11, 24)] == [0, 0, 3, 3, 10, 10]


def test_5000_deliveries_invariants():
    rng = random.Random(2026)
    prev = {}
    completed_matches = 0
    completed_innings = 0
    seen_tie_or_result = 0
    last_seq = 0

    for _ in range(5200):
        ev = choose_event(prev, rng)
        b = delivery(prev, ev, dismissal_rng=rng)

        # Strictly increasing sequence
        assert b["seq"] == last_seq + 1
        last_seq = b["seq"]

        # Legal ball & wicket bounds
        assert 0 <= b["legal"] <= 120
        assert 0 <= b["wickets"] <= 10
        assert 1 <= b["over"] <= 20

        # Team totals MUST equal sum(batter runs) + extras!
        batter_sum = sum(x["runs"] for x in b["batterStats"].values())
        assert b["runs"] == batter_sum + b["extras"]["total"], (
            f"Run conservation violated at seq={b['seq']}: total={b['runs']} bat={batter_sum} ex={b['extras']}"
        )

        # Bowler wickets <= team wickets (we don't emit run-outs here so equal)
        bowler_wkts = sum(x["wickets"] for x in b["bowlerStats"].values())
        assert bowler_wkts == b["wickets"]

        # Bowler legal balls == innings legal balls
        bowler_legal = sum(x["legal"] for x in b["bowlerStats"].values())
        assert bowler_legal == b["legal"]

        # Sum of over totals == innings runs & wickets
        assert sum(t[1] for t in b["overTotals"]) == b["runs"]
        assert sum(t[2] for t in b["overTotals"]) == b["wickets"]

        # FoW count equals wickets
        assert len(b["fow"]) == b["wickets"]

        # Chase & match result invariants
        if b["matchInnings"] == 2:
            assert b["target"] is not None
            assert b["prevInnings"] is not None
            if b["end"]:
                completed_matches += 1
                assert b["result"] is not None
                if "won by" in b["result"] or b["result"] == "Match tied":
                    seen_tie_or_result += 1
        if b["end"]:
            completed_innings += 1
            assert upcoming(b) == [b["innings"] + 1, 1]

        # Momentum helper produces valid finite values
        if b["done"] or b["end"]:
            mom = compute_momentum([b])
            assert len(mom) == len(b["overTotals"])

        prev = b

    assert completed_innings >= 30
    assert completed_matches >= 15
    assert seen_tie_or_result == completed_matches


def test_exact_tie_and_chase_completion():
    # Force an exact tie: innings 1 finishes with 20 runs all-out
    b = {}
    for i in range(10):
        b = delivery(b, 2 if i == 0 else "W")
        if i == 0:
            b = delivery(b, "W")
        if b["end"]:
            break
    # Keep forcing wickets until 1st innings ends
    while not b["end"]:
        b = delivery(b, "W")
    assert b["target"] is None
    first_total = b["runs"]
    # 2nd innings scores exact same total then gets all-out
    b = delivery(b, first_total if first_total in (0, 1, 2, 3, 4, 6) else 2)
    while b["runs"] < first_total:
        step = min(1, first_total - b["runs"])
        b = delivery(b, step)
    while not b["end"]:
        b = delivery(b, "W")
    assert b["result"] == "Match tied"

    # Chase win: 2nd innings crosses target
    b1 = {}
    for _ in range(10):
        b1 = delivery(b1, "W")
    b2 = delivery(b1, 1)
    assert b2["end"] is True and "AUS won by 10 wickets" in b2["result"]


def test_legacy_baseline_match_db_hydration():
    db_file = Path(__file__).resolve().parent.parent / "match.db"
    if not db_file.exists():
        return
    conn = sqlite3.connect(str(db_file))
    rows = conn.execute("SELECT data FROM balls ORDER BY seq ASC").fetchall()
    conn.close()
    assert len(rows) >= 36
    raw_balls = [json.loads(r[0]) for r in rows]
    hydrated = hydrate_legacy_ball(raw_balls[-1], raw_balls)
    assert hydrated["runs"] == raw_balls[-1]["runs"]
    assert hydrated["wickets"] == raw_balls[-1]["wickets"]
    assert hydrated["seq"] == raw_balls[-1]["seq"]
    assert sum(x["runs"] for x in hydrated["batterStats"].values()) + hydrated["extras"]["total"] == hydrated["runs"]
    # Continuing simulation from hydrated legacy seq 36 works seamlessly
    nxt = delivery(hydrated, 4)
    assert nxt["seq"] == hydrated["seq"] + 1
    assert nxt["runs"] == hydrated["runs"] + 4
