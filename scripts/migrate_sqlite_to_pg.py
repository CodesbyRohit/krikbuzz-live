"""Idempotent migration CLI: copy existing SQLite match.db data into PostgreSQL.

Usage:
    python scripts/migrate_sqlite_to_pg.py --sqlite match.db --pg postgresql://user:pass@host:5432/krikbuzz
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from krikbuzz.cricket import hydrate_legacy_ball

try:
    import asyncpg
except ImportError:
    asyncpg = None


async def migrate(sqlite_path: str, pg_dsn: str, match_id: str = "demo") -> dict[str, int]:
    if asyncpg is None:
        raise RuntimeError("asyncpg is required")
    if not Path(sqlite_path).exists():
        raise FileNotFoundError(f"SQLite file not found: {sqlite_path}")

    sconn = sqlite3.connect(sqlite_path)
    sconn.row_factory = sqlite3.Row
    tables = {r[0] for r in sconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

    pg = await asyncpg.connect(dsn=pg_dsn)
    counts = {"users": 0, "balls": 0, "picks": 0, "chat": 0, "summaries": 0, "push_subscriptions": 0}
    try:
        schema_sql = (ROOT / "migrations" / "001_init_postgres.sql").read_text(encoding="utf-8")
        await pg.execute(schema_sql)

        now = time.time()
        await pg.execute(
            """
            INSERT INTO matches(match_id, format, title, status, current_seq, current_innings, current_over, over_locked, updated_at)
            VALUES ($1, 'T20', 'India vs Australia', 'live', 0, 1, 1, FALSE, $2)
            ON CONFLICT (match_id) DO NOTHING
            """,
            match_id,
            now,
        )

        # Users (preserve legacy scrypt hashes safely as BYTEA so existing logins keep working & rehash to Argon2id on login)
        if "users" in tables:
            cols = {r[1] for r in sconn.execute("PRAGMA table_info(users)").fetchall()}
            for r in sconn.execute("SELECT * FROM users").fetchall():
                d = dict(r)
                uid = d.get("user_id") or uuid.uuid4().hex
                p_hash = d.get("password_hash")
                p_algo = d.get("password_algo") or ("argon2id" if p_hash else "scrypt")
                raw_salt = d.get("salt")
                raw_pwd = d.get("password")
                if not p_hash and raw_pwd is not None:
                    # Store hex-encoded legacy scrypt digest; migrate to Argon2id automatically on login
                    p_hash = bytes(raw_pwd).hex()
                    p_algo = "scrypt"
                await pg.execute(
                    """
                    INSERT INTO users(email, user_id, name, password_hash, password_algo, salt, role, created_at, updated_at)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$8)
                    ON CONFLICT (email) DO NOTHING
                    """,
                    d["email"],
                    uid,
                    d.get("name") or d["email"].split("@")[0],
                    str(p_hash or ""),
                    p_algo,
                    bytes(raw_salt) if raw_salt is not None else None,
                    d.get("role") if d.get("role") in ("fan", "admin") else "fan",
                    float(d.get("created_at") or now),
                )
                counts["users"] += 1

        # Balls (hydrate legacy seq rows idempotently so all stats are consistent)
        if "balls" in tables:
            by_innings: dict[int, list[dict]] = {}
            rows = sconn.execute("SELECT seq, innings, ov, data FROM balls ORDER BY seq ASC").fetchall()
            for r in rows:
                data = json.loads(r["data"])
                inn = int(r["innings"] or data.get("innings", 1))
                hist = by_innings.setdefault(inn, [])
                hist.append(data)
                enriched = hydrate_legacy_ball(data, hist)
                await pg.execute(
                    """
                    INSERT INTO balls(match_id, seq, innings, ov, data, commentary_source, ts)
                    VALUES ($1,$2,$3,$4,$5::jsonb,$6,$7)
                    ON CONFLICT (match_id, seq) DO NOTHING
                    """,
                    match_id,
                    int(r["seq"]),
                    inn,
                    int(r["ov"] or enriched.get("over", 1)),
                    json.dumps(enriched),
                    enriched.get("commentarySource", "fallback"),
                    float(enriched.get("ts", now)),
                )
                counts["balls"] += 1
            if rows:
                last_seq = int(rows[-1]["seq"])
                last_d = json.loads(rows[-1]["data"])
                await pg.execute(
                    """
                    UPDATE matches SET current_seq=$2, current_innings=$3, current_over=$4, over_locked=$5, updated_at=$6
                    WHERE match_id=$1
                    """,
                    match_id,
                    last_seq,
                    int(last_d.get("innings", 1)),
                    int(last_d.get("over", 1)),
                    not bool(last_d.get("done")),
                    now,
                )

        # Picks
        if "picks" in tables:
            for r in sconn.execute("SELECT * FROM picks").fetchall():
                d = dict(r)
                await pg.execute(
                    """
                    INSERT INTO picks(match_id, email, innings, ov, bucket, points, actual_runs, created_at, scored_at)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                    ON CONFLICT (match_id, email, innings, ov) DO NOTHING
                    """,
                    d.get("match_id") or match_id,
                    d["email"],
                    int(d["innings"]),
                    int(d["ov"]),
                    d["bucket"],
                    int(d["points"]) if d.get("points") is not None else None,
                    int(d["actual_runs"]) if d.get("actual_runs") is not None else None,
                    float(d.get("created_at") or now),
                    float(d["scored_at"]) if d.get("scored_at") is not None else None,
                )
                counts["picks"] += 1

        # Chat
        if "chat" in tables:
            for r in sconn.execute("SELECT * FROM chat ORDER BY id ASC").fetchall():
                d = dict(r)
                await pg.execute(
                    """
                    INSERT INTO chat(id, match_id, email, user_name, text, client_msg_id, moderation_status, moderation_source, ts)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    int(d["id"]),
                    d.get("match_id") or match_id,
                    d["email"],
                    d.get("name") or "Fan",
                    d["text"],
                    d.get("client_msg_id"),
                    d.get("moderation_status") or "allow",
                    d.get("moderation_source") or "local",
                    float(d.get("ts") or now),
                )
                counts["chat"] += 1
            await pg.execute("SELECT setval(pg_get_serial_sequence('chat', 'id'), COALESCE((SELECT MAX(id) FROM chat), 1))")

        return counts
    finally:
        await pg.close()
        sconn.close()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--sqlite", default=os.getenv("DB", "match.db"))
    p.add_argument("--pg", default=os.getenv("DATABASE_URL", ""))
    p.add_argument("--match-id", default=os.getenv("MATCH_ID", "demo"))
    args = p.parse_args()
    if not args.pg:
        raise SystemExit("Provide --pg or set DATABASE_URL")
    counts = asyncio.run(migrate(args.sqlite, args.pg, args.match_id))
    print("Migration complete:", json.dumps(counts))


if __name__ == "__main__":
    main()
