"""Complete, rule-accurate T20 cricket simulation & legacy hydration engine."""

from __future__ import annotations

import copy
import random
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

BUCKETS = ["0-5", "6-10", "11+"]

IND_BATTERS = ["Arjun", "Dev", "Kabir", "Raj", "Aman", "Ravi", "Jai", "Shiv", "Neel", "Ishaan", "Om"]
AUS_BATTERS = ["Max", "Finn", "Jack", "Lee", "Tom", "Dan", "Will", "Sam", "Josh", "Ben", "Pat"]

IND_BOWLERS = ["Bumrah", "Arshdeep", "Siraj", "Kuldeep", "Hardik"]
AUS_BOWLERS = ["Starc", "Cummins", "Hazlewood", "Zampa", "Maxwell"]

IND_TEAM = {"code": "IND", "name": "India", "short": "IND", "color": "#1d4ed8"}
AUS_TEAM = {"code": "AUS", "name": "Australia", "short": "AUS", "color": "#eab308"}

ALL_EVENTS = [0, 1, 2, 3, 4, 6, "W", "Wd", "Nb", "Nb+1", "Nb+4", "Lb1", "B1"]

# T20 phase-aware weighted outcomes (statistically realistic ~7.5-9.5 RPO)
_POWERPLAY_EVENTS: List[Any] = [
    0, 0, 0, 0, 0, 0, 0, 0,
    1, 1, 1, 1, 1, 1, 1, 1, 1,
    2, 2, 2, 3,
    4, 4, 4, 4, 4,
    6, 6,
    "W", "W",
    "Wd", "Nb", "Lb1",
]
_MIDDLE_EVENTS: List[Any] = [
    0, 0, 0, 0, 0, 0, 0,
    1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
    2, 2, 2, 2, 3,
    4, 4, 4,
    6, 6,
    "W", "W",
    "Wd", "Lb1", "B1",
]
_DEATH_EVENTS: List[Any] = [
    0, 0, 0, 0,
    1, 1, 1, 1, 1, 1, 1,
    2, 2, 2, 3,
    4, 4, 4, 4,
    6, 6, 6, 6,
    "W", "W", "W",
    "Wd", "Wd", "Nb", "Nb+1", "Nb+4", "Lb1",
]
# Fixed deterministic bowl order per over (1-indexed over 1..20 -> bowler idx 0..4)
_BOWLER_SCHEDULE = [0, 1, 0, 2, 1, 2, 3, 4, 3, 4, 3, 4, 2, 3, 4, 0, 1, 2, 0, 1]


def points(bucket: str, over_runs: int) -> int:
    """Award 10 for exact bucket, 3 for adjacent, 0 otherwise."""
    target_idx = int(over_runs > 5) + int(over_runs > 10)
    dist = abs(BUCKETS.index(bucket) - target_idx)
    return [10, 3, 0][dist]


def bucket_for_runs(over_runs: int) -> str:
    if over_runs <= 5:
        return "0-5"
    if over_runs <= 10:
        return "6-10"
    return "11+"


def upcoming(ball: Optional[Dict[str, Any]]) -> List[int]:
    """Return [innings, over] for the next predictable over."""
    if not ball:
        return [1, 1]
    i, o = int(ball["innings"]), int(ball["over"])
    if ball.get("end") or o >= 20:
        return [i + 1, 1]
    return [i, o + 1]


def _team_info(innings: int) -> Tuple[str, str, List[str], List[str], str]:
    if innings % 2 == 1:
        return "IND", "India", IND_BATTERS, AUS_BOWLERS, "AUS"
    return "AUS", "Australia", AUS_BATTERS, IND_BOWLERS, "IND"


def _phase_for_over(over: int) -> str:
    if over <= 6:
        return "Powerplay"
    if over <= 15:
        return "Middle"
    return "Death"


def _bowler_for_over(over: int, bowlers: List[str]) -> str:
    idx = _BOWLER_SCHEDULE[(max(1, over) - 1) % len(_BOWLER_SCHEDULE)]
    return bowlers[idx % len(bowlers)]


def _new_batter_entry(name: str, order: int) -> Dict[str, Any]:
    return {
        "name": name,
        "order": order,
        "runs": 0,
        "balls": 0,
        "fours": 0,
        "sixes": 0,
        "sr": 0.0,
        "out": False,
        "dismissal": "not out",
    }


def _new_bowler_entry(name: str) -> Dict[str, Any]:
    return {
        "name": name,
        "legal": 0,
        "overs": "0.0",
        "maidens": 0,
        "runs": 0,
        "wickets": 0,
        "wides": 0,
        "noballs": 0,
        "economy": 0.0,
    }


def _format_overs(legal: int) -> str:
    return f"{legal // 6}.{legal % 6}"


def _calc_sr(runs: int, balls: int) -> float:
    return round(100.0 * runs / balls, 1) if balls > 0 else 0.0


def _calc_econ(runs: int, legal: int) -> float:
    return round(6.0 * runs / legal, 2) if legal > 0 else 0.0


def choose_event(prev: Optional[Dict[str, Any]], rng: Optional[random.Random] = None) -> Any:
    """Pick a statistically realistic T20 delivery outcome."""
    r = rng or random
    fresh = not prev or bool(prev.get("end"))
    next_legal = 0 if fresh else int(prev.get("legal", 0))
    over = next_legal // 6 + 1
    free_hit = False if fresh else bool(prev.get("freeHit", False))

    if over <= 6:
        pool = _POWERPLAY_EVENTS
    elif over <= 15:
        pool = _MIDDLE_EVENTS
    else:
        pool = _DEATH_EVENTS

    ev = r.choice(pool)
    # On a free hit, standard bowler dismissals cannot happen in our sim
    if free_hit and ev == "W":
        ev = r.choice([0, 1, 2, 4, 6])
    return ev


def _summarise_innings(state: Dict[str, Any]) -> Dict[str, Any]:
    bstats = state.get("batterStats", {})
    top_batters = sorted(
        bstats.values(),
        key=lambda x: (-x["runs"], x["balls"], x["order"]),
    )[:4]
    wstats = state.get("bowlerStats", {})
    top_bowlers = sorted(
        [b for b in wstats.values() if b["legal"] > 0 or b["runs"] > 0],
        key=lambda x: (-x["wickets"], x["runs"], -x["legal"]),
    )[:4]
    return {
        "innings": state.get("innings"),
        "team": state.get("team"),
        "runs": state.get("runs", 0),
        "wickets": state.get("wickets", 0),
        "overs": state.get("overs", "0.0"),
        "legal": state.get("legal", 0),
        "runRate": state.get("runRate", 0.0),
        "extras": copy.deepcopy(state.get("extras", {"total": 0, "wides": 0, "noballs": 0, "byes": 0, "legbyes": 0})),
        "overTotals": copy.deepcopy(state.get("overTotals", [])),
        "fow": copy.deepcopy(state.get("fow", [])),
        "topBatters": [dict(x) for x in top_batters],
        "topBowlers": [dict(x) for x in top_bowlers],
        "batterStats": copy.deepcopy(bstats),
        "bowlerStats": copy.deepcopy(wstats),
        "partnerships": copy.deepcopy(state.get("partnerships", [])),
    }


def _fallback_commentary(
    batter: str,
    bowler: str,
    event: Any,
    dismissal: Optional[str],
    runs: int,
    wickets: int,
    free_hit: bool,
    rng: Optional[random.Random] = None,
) -> str:
    """Strictly factual fallback commentary — zero invented shot directions, speeds, or crowd claims."""
    r = rng or random
    fh = " (free hit)" if free_hit else ""
    if event == "Wd":
        return f"{bowler} bowls a wide to {batter}; 1 extra added ({runs}/{wickets})."
    if event == "Nb":
        return f"No-ball from {bowler} to {batter}; 1 extra added and a free hit follows."
    if event == "Nb+1":
        return f"No-ball from {bowler}; {batter} adds 1 run plus the extra, free hit next."
    if event == "Nb+4":
        return f"No-ball from {bowler} and {batter} scores 4 off the bat; 5 total, free hit next."
    if event == "Lb1":
        return f"Leg-bye taken off {bowler}; 1 extra added ({runs}/{wickets})."
    if event == "B1":
        return f"Bye taken off {bowler}; 1 extra added ({runs}/{wickets})."
    if event == "W":
        how = dismissal or f"out off {bowler}"
        return f"Wicket! {batter} is dismissed ({how}). Score moves to {runs}/{wickets}."
    if event == 0:
        return r.choice([
            f"{batter} plays a dot ball{fh} off {bowler}. No run.",
            f"No run added as {bowler} keeps {batter} quiet{fh}.",
            f"Dot ball{fh}: {bowler} to {batter}, score stays {runs}/{wickets}.",
        ])
    if event == 1:
        return r.choice([
            f"{batter} takes a single{fh} off {bowler}.",
            f"One run added by {batter} against {bowler}{fh}.",
        ])
    if event == 2:
        return f"{batter} picks up two runs{fh} off {bowler}."
    if event == 3:
        return f"Three runs taken by {batter}{fh} off {bowler}."
    if event == 4:
        return f"FOUR! {batter} hits a boundary{fh} off {bowler}."
    if event == 6:
        return f"SIX! {batter} clears the rope for six{fh} off {bowler}."
    return f"{batter} · {event}."


def delivery(
    prev: Optional[Dict[str, Any]],
    event: Any,
    *,
    ts: Optional[float] = None,
    dismissal_rng: Optional[random.Random] = None,
) -> Dict[str, Any]:
    """Advance the match by a single delivery. Preserves exact backward-compatible fields."""
    prev = prev or {}
    fresh = not prev or bool(prev.get("end"))
    innings = int(prev.get("innings", 0)) + (1 if fresh else 0)
    match_number = (innings + 1) // 2
    match_innings = 1 if innings % 2 == 1 else 2

    team, team_name, batters_list, bowlers_list, bowling_team = _team_info(innings)
    s = {} if fresh else prev

    # Previous innings summary (persisted into 2nd innings for easy UI/API access)
    prev_innings_summary: Optional[Dict[str, Any]]
    if match_innings == 2:
        if fresh:
            prev_innings_summary = _summarise_innings(prev)
        else:
            prev_innings_summary = copy.deepcopy(s.get("prevInnings"))
    else:
        prev_innings_summary = None

    striker_idx, non_striker_idx = list(s.get("pair", [0, 1]))
    legal_before = int(s.get("legal", 0))
    over = legal_before // 6 + 1
    bowler_name = _bowler_for_over(over, bowlers_list)
    was_free_hit = False if fresh else bool(s.get("freeHit", False))

    # Classify event
    is_wide = event == "Wd"
    is_noball = isinstance(event, str) and event.startswith("Nb")
    is_bye = event == "B1"
    is_legbye = event == "Lb1"
    is_wicket = event == "W"
    is_legal = not (is_wide or is_noball)
    is_extra = is_wide or is_noball or is_bye or is_legbye

    bat_runs = 0
    extra_runs = 0
    bowler_runs_conceded = 0
    if is_wide:
        extra_runs = 1
        bowler_runs_conceded = 1
    elif is_noball:
        extra_runs = 1
        if "+" in event:
            bat_runs = int(event.split("+")[1])
        bowler_runs_conceded = 1 + bat_runs
    elif is_bye or is_legbye:
        extra_runs = 1
        bowler_runs_conceded = 0
    elif is_wicket:
        bat_runs = 0
    else:
        bat_runs = int(event)
        bowler_runs_conceded = bat_runs

    ball_runs = bat_runs + extra_runs
    legal = legal_before + (1 if is_legal else 0)
    runs = int(s.get("runs", 0)) + ball_runs
    wickets = int(s.get("wickets", 0)) + (1 if is_wicket else 0)

    target: Optional[int]
    if match_innings == 1:
        target = None
    else:
        target = (int(prev["runs"]) + 1) if fresh else int(s["target"])

    over_runs_before = int(s.get("overRuns", 0)) if s.get("over") == over else 0
    over_runs = over_runs_before + ball_runs
    over_wickets_before = int(s.get("overWickets", 0)) if s.get("over") == over else 0
    over_wickets = over_wickets_before + (1 if is_wicket else 0)
    over_bat_bowler_runs_before = int(s.get("overBowlerRuns", 0)) if s.get("over") == over else 0
    over_bowler_runs = over_bat_bowler_runs_before + bowler_runs_conceded
    over_ended_normal = is_legal and legal % 6 == 0
    chase_won = bool(target is not None and runs >= target)
    all_out = wickets >= 10
    innings_end = (legal == 120) or all_out or chase_won
    over_done = innings_end or over_ended_normal

    # Batter stats (copy so we never mutate previous dict)
    legacy_stats: Dict[str, int] = dict(s.get("stats", {}))
    batter_stats: Dict[str, Dict[str, Any]] = copy.deepcopy(s.get("batterStats", {}))
    if not batter_stats:
        # Ensure legacy stats map into batterStats if hydrated mid-innings
        for idx, nm in enumerate(batters_list):
            if nm in legacy_stats:
                entry = _new_batter_entry(nm, idx + 1)
                entry["runs"] = int(legacy_stats[nm])
                batter_stats[nm] = entry

    striker_name = batters_list[striker_idx]
    non_striker_name = batters_list[non_striker_idx]
    if striker_name not in batter_stats:
        batter_stats[striker_name] = _new_batter_entry(striker_name, striker_idx + 1)
    if non_striker_name not in batter_stats:
        batter_stats[non_striker_name] = _new_batter_entry(non_striker_name, non_striker_idx + 1)

    b_entry = batter_stats[striker_name]
    if not is_wide:
        b_entry["balls"] += 1
        b_entry["runs"] += bat_runs
        if bat_runs == 4:
            b_entry["fours"] += 1
        elif bat_runs == 6:
            b_entry["sixes"] += 1
    b_entry["sr"] = _calc_sr(b_entry["runs"], b_entry["balls"])
    legacy_stats[striker_name] = b_entry["runs"]
    if non_striker_name not in legacy_stats:
        legacy_stats[non_striker_name] = batter_stats[non_striker_name]["runs"]

    # Bowler stats
    bowler_stats: Dict[str, Dict[str, Any]] = copy.deepcopy(s.get("bowlerStats", {}))
    if bowler_name not in bowler_stats:
        bowler_stats[bowler_name] = _new_bowler_entry(bowler_name)
    w_entry = bowler_stats[bowler_name]
    if is_legal:
        w_entry["legal"] += 1
    w_entry["runs"] += bowler_runs_conceded
    if is_wide:
        w_entry["wides"] += 1
    if is_noball:
        w_entry["noballs"] += 1
    if over_ended_normal and over_bowler_runs == 0:
        w_entry["maidens"] += 1
    w_entry["overs"] = _format_overs(w_entry["legal"])
    w_entry["economy"] = _calc_econ(w_entry["runs"], w_entry["legal"])

    # Extras
    extras: Dict[str, int] = dict(s.get("extras", {"total": 0, "wides": 0, "noballs": 0, "byes": 0, "legbyes": 0}))
    extras["total"] += extra_runs
    if is_wide:
        extras["wides"] += 1
    elif is_noball:
        extras["noballs"] += 1
    elif is_bye:
        extras["byes"] += 1
    elif is_legbye:
        extras["legbyes"] += 1

    # Current partnership & completed partnerships
    cur_p = copy.deepcopy(
        s.get(
            "partnership",
            {
                "wicket": wickets + 1,
                "batters": [striker_name, non_striker_name],
                "runs": 0,
                "balls": 0,
            },
        )
    )
    if cur_p.get("batters") != [striker_name, non_striker_name] and set(cur_p.get("batters", [])) != {striker_name, non_striker_name}:
        cur_p["batters"] = [striker_name, non_striker_name]
    cur_p["runs"] += ball_runs
    if not is_wide:
        cur_p["balls"] += 1
    partnerships: List[Dict[str, Any]] = copy.deepcopy(s.get("partnerships", []))
    fow: List[Dict[str, Any]] = copy.deepcopy(s.get("fow", []))

    dismissal_text: Optional[str] = None
    dr = dismissal_rng or random
    if is_wicket:
        kind = dr.choice(["bowled", "caught", "lbw", "caught", "bowled"])
        if kind == "caught":
            fielder = bowlers_list[(over + wickets) % len(bowlers_list)]
            dismissal_text = f"c {fielder} b {bowler_name}"
        elif kind == "lbw":
            dismissal_text = f"lbw b {bowler_name}"
        else:
            dismissal_text = f"b {bowler_name}"
        b_entry["out"] = True
        b_entry["dismissal"] = dismissal_text
        w_entry["wickets"] += 1
        fow.append(
            {
                "wicket": wickets,
                "score": runs,
                "overs": _format_overs(legal),
                "batter": striker_name,
                "dismissal": dismissal_text,
            }
        )
        partnerships.append(copy.deepcopy(cur_p))

    # Over-by-over summary: list of [over, runs, wickets]
    over_totals: List[List[int]] = copy.deepcopy(s.get("overTotals", []))
    if over_totals and over_totals[-1][0] == over:
        over_totals[-1] = [over, over_runs, over_wickets]
    else:
        over_totals.append([over, over_runs, over_wickets])

    # Next striker/non-striker logic
    next_striker_idx, next_non_striker_idx = striker_idx, non_striker_idx
    if is_wicket:
        if wickets < 10:
            next_striker_idx = wickets + 1
            next_name = batters_list[next_striker_idx]
            if next_name not in batter_stats:
                batter_stats[next_name] = _new_batter_entry(next_name, next_striker_idx + 1)
            cur_p = {
                "wicket": wickets + 1,
                "batters": [next_name, non_striker_name],
                "runs": 0,
                "balls": 0,
            }
    elif not is_wide:
        if (bat_runs + (extra_runs if (is_bye or is_legbye) else 0)) % 2 == 1:
            next_striker_idx, next_non_striker_idx = next_non_striker_idx, next_striker_idx

    if over_done:
        next_striker_idx, next_non_striker_idx = next_non_striker_idx, next_striker_idx

    # Free hit carries onto next delivery when a no-ball occurs; otherwise consumed on legal ball
    next_free_hit = False if innings_end else (True if is_noball else (was_free_hit and not is_legal))

    balls_remaining = max(0, 120 - legal)
    run_rate = round(6.0 * runs / legal, 2) if legal > 0 else 0.0
    runs_needed: Optional[int] = None
    required_rr: Optional[float] = None
    projected_score: Optional[int] = None
    result_text: Optional[str] = None

    if match_innings == 1:
        if legal >= 6:
            projected_score = int(round(run_rate * 20))
    else:
        runs_needed = max(0, int(target) - runs) if target is not None else None
        if not innings_end and balls_remaining > 0 and runs_needed is not None:
            required_rr = round(6.0 * runs_needed / balls_remaining, 2)
        else:
            required_rr = 0.0
        if innings_end and target is not None:
            first_score = target - 1
            if runs >= target:
                wk_left = 10 - wickets
                result_text = f"{team} won by {wk_left} wicket{'s' if wk_left != 1 else ''} ({balls_remaining} ball{'s' if balls_remaining != 1 else ''} left)"
            elif runs == first_score:
                result_text = "Match tied"
            else:
                margin = first_score - runs
                result_text = f"{bowling_team} won by {margin} run{'s' if margin != 1 else ''}"

    next_seq = int(prev.get("seq", 0)) + 1
    now_ts = time.time() if ts is None else ts
    commentary = _fallback_commentary(
        striker_name,
        bowler_name,
        event,
        dismissal_text,
        runs,
        wickets,
        was_free_hit,
        rng=dr,
    )

    return {
        "type": "ball",
        "matchId": prev.get("matchId", "demo"),
        "seq": next_seq,
        "innings": innings,
        "matchNumber": match_number,
        "matchInnings": match_innings,
        "team": team,
        "teamName": team_name,
        "bowlingTeam": bowling_team,
        "target": target,
        "over": over,
        "ballInOver": ((legal - 1) % 6 + 1) if is_legal else (legal_before % 6 + 1),
        "event": event,
        "ballRuns": ball_runs,
        "batRuns": bat_runs,
        "extraRuns": extra_runs,
        "isLegal": is_legal,
        "isExtra": is_extra,
        "freeHit": next_free_hit,
        "wasFreeHit": was_free_hit,
        "legal": legal,
        "overs": _format_overs(legal),
        "runs": runs,
        "wickets": wickets,
        "runRate": run_rate,
        "requiredRunRate": required_rr,
        "runsNeeded": runs_needed,
        "ballsRemaining": balls_remaining,
        "projectedScore": projected_score,
        "projectedIsEstimate": projected_score is not None,
        "phase": _phase_for_over(over),
        "overRuns": over_runs,
        "overWickets": over_wickets,
        "overBowlerRuns": over_bowler_runs,
        "pair": [next_striker_idx, next_non_striker_idx],
        "batter": striker_name,
        "nonStriker": non_striker_name,
        "bowler": bowler_name,
        "dismissal": dismissal_text,
        "stats": legacy_stats,
        "batterStats": batter_stats,
        "bowlerStats": bowler_stats,
        "extras": extras,
        "partnership": cur_p,
        "partnerships": partnerships,
        "fow": fow,
        "overTotals": over_totals,
        "prevInnings": prev_innings_summary,
        "end": innings_end,
        "done": over_done,
        "result": result_text,
        "commentary": commentary,
        "commentarySource": "fallback",
        "ts": now_ts,
    }


def hydrate_legacy_ball(raw: Dict[str, Any], history_in_innings: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Enrich a legacy baseline ball (missing batterStats/bowlerStats/etc.) accurately from history."""
    if "batterStats" in raw and "bowlerStats" in raw and "overTotals" in raw:
        return raw

    b = copy.deepcopy(raw)
    innings = int(b.get("innings", 1))
    team, team_name, batters_list, bowlers_list, bowling_team = _team_info(innings)
    b.setdefault("matchId", "demo")
    b.setdefault("matchNumber", (innings + 1) // 2)
    b.setdefault("matchInnings", 1 if innings % 2 == 1 else 2)
    b.setdefault("team", team)
    b.setdefault("teamName", team_name)
    b.setdefault("bowlingTeam", bowling_team)

    batter_stats: Dict[str, Dict[str, Any]] = {}
    bowler_stats: Dict[str, Dict[str, Any]] = {}
    extras = {"total": 0, "wides": 0, "noballs": 0, "byes": 0, "legbyes": 0}
    over_map: Dict[int, List[int]] = {}
    fow: List[Dict[str, Any]] = []
    partnerships: List[Dict[str, Any]] = []
    cur_p = {"wicket": 1, "batters": batters_list[:2], "runs": 0, "balls": 0}

    for hb in history_in_innings:
        ev = hb.get("event")
        ov = int(hb.get("over", 1))
        name = hb.get("batter", batters_list[0])
        bwl = _bowler_for_over(ov, bowlers_list)
        br = int(hb.get("ballRuns", 0))
        is_wd = ev == "Wd"
        is_w = ev == "W"
        if name not in batter_stats:
            idx = batters_list.index(name) if name in batters_list else len(batter_stats)
            batter_stats[name] = _new_batter_entry(name, idx + 1)
        if bwl not in bowler_stats:
            bowler_stats[bwl] = _new_bowler_entry(bwl)

        be = batter_stats[name]
        we = bowler_stats[bwl]
        if not is_wd:
            be["balls"] += 1
            be["runs"] += 0 if is_w else br
            if br == 4:
                be["fours"] += 1
            elif br == 6:
                be["sixes"] += 1
            we["legal"] += 1
            cur_p["balls"] += 1
        else:
            extras["total"] += 1
            extras["wides"] += 1
            we["wides"] += 1
        we["runs"] += br
        be["sr"] = _calc_sr(be["runs"], be["balls"])
        we["overs"] = _format_overs(we["legal"])
        we["economy"] = _calc_econ(we["runs"], we["legal"])
        cur_p["runs"] += br

        if ov not in over_map:
            over_map[ov] = [ov, 0, 0]
        over_map[ov][1] += br
        if is_w:
            over_map[ov][2] += 1
            be["out"] = True
            be["dismissal"] = f"b {bwl}"
            we["wickets"] += 1
            fow.append(
                {
                    "wicket": hb.get("wickets", len(fow) + 1),
                    "score": hb.get("runs", 0),
                    "overs": hb.get("overs", "0.0"),
                    "batter": name,
                    "dismissal": f"b {bwl}",
                }
            )
            partnerships.append(copy.deepcopy(cur_p))
            next_idx = int(hb.get("wickets", len(fow))) + 1
            next_batter = batters_list[min(next_idx, len(batters_list) - 1)]
            cur_p = {"wicket": len(fow) + 1, "batters": [next_batter, name], "runs": 0, "balls": 0}

    pair = b.get("pair", [0, 1])
    non_striker = batters_list[pair[1]] if len(pair) > 1 and pair[1] < len(batters_list) else batters_list[1]
    striker = b.get("batter", batters_list[pair[0]] if pair[0] < len(batters_list) else batters_list[0])
    cur_p["batters"] = [striker, non_striker]

    # Ensure active pair exist in batter_stats
    for idx in pair:
        if 0 <= idx < len(batters_list):
            nm = batters_list[idx]
            if nm not in batter_stats:
                batter_stats[nm] = _new_batter_entry(nm, idx + 1)

    legal = int(b.get("legal", 0))
    runs = int(b.get("runs", 0))
    target = b.get("target")
    ov = int(b.get("over", 1))
    b.setdefault("ballInOver", (legal - 1) % 6 + 1 if legal else 1)
    b.setdefault("batRuns", 0 if b.get("event") in ("Wd", "W") else int(b.get("ballRuns", 0)))
    b.setdefault("extraRuns", 1 if b.get("event") == "Wd" else 0)
    b.setdefault("isLegal", b.get("event") != "Wd")
    b.setdefault("isExtra", b.get("event") == "Wd")
    b.setdefault("freeHit", False)
    b.setdefault("wasFreeHit", False)
    b.setdefault("ballsRemaining", max(0, 120 - legal))
    b.setdefault("runsNeeded", max(0, target - runs) if target is not None else None)
    b.setdefault(
        "requiredRunRate",
        round(6.0 * max(0, target - runs) / max(1, 120 - legal), 2) if target is not None and legal < 120 else None,
    )
    b.setdefault("projectedScore", int(round(b.get("runRate", 0) * 20)) if target is None and legal >= 6 else None)
    b.setdefault("projectedIsEstimate", b.get("projectedScore") is not None)
    b.setdefault("phase", _phase_for_over(ov))
    b.setdefault("overWickets", over_map.get(ov, [ov, 0, 0])[2])
    b.setdefault("overBowlerRuns", over_map.get(ov, [ov, 0, 0])[1])
    b.setdefault("nonStriker", non_striker)
    b.setdefault("bowler", _bowler_for_over(ov, bowlers_list))
    b.setdefault("dismissal", f"b {_bowler_for_over(ov, bowlers_list)}" if b.get("event") == "W" else None)
    b["batterStats"] = batter_stats
    b["bowlerStats"] = bowler_stats
    b["extras"] = extras
    b["partnership"] = cur_p
    b["partnerships"] = partnerships
    b["fow"] = fow
    b["overTotals"] = [over_map[k] for k in sorted(over_map)]
    b.setdefault("prevInnings", None)
    b.setdefault("result", None)
    b.setdefault("commentarySource", "fallback")
    return b


def compute_momentum(balls_in_innings: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Documented match momentum index per completed/active over:
      momentum = (over_runs - baseline_rpo) - (over_wickets * 6.0)
    where baseline_rpo = 8.0 for T20 1st innings, or target/20 for 2nd innings.
    Positive favors batting side; negative favors bowling side.
    """
    if not balls_in_innings:
        return []
    last = balls_in_innings[-1]
    target = last.get("target")
    baseline = round(target / 20.0, 2) if target else 8.0
    out = []
    for ov, runs, wkts in last.get("overTotals", []):
        score = round((runs - baseline) - (wkts * 6.0), 2)
        out.append({"over": ov, "runs": runs, "wickets": wkts, "baseline": baseline, "momentum": score})
    return out
