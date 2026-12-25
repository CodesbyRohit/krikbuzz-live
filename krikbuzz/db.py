"""Unified async Database layer: SQLite (aiosqlite WAL) + PostgreSQL (asyncpg pool).

Guarantees:
- Idempotent migrations preserving existing baseline match.db rows (seq 1..36+).
- Parameterized queries everywhere.
- Atomic transactions for ball persistence, prediction locking, and single over finalization.
- Legacy baseline ball hydration so seq 36 transitions seamlessly to enriched seq 37.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiosqlite

from .config import Settings
from .cricket import BUCKETS, hydrate_legacy_ball, points, upcoming
from .metrics import MetricsRegistry

try:
    import asyncpg
except ImportError:
    asyncpg = None  # type: ignore[assignment]

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
logger = logging.getLogger("krikbuzz.db")


def _safe_json(val: Any) -> Any:
    if isinstance(val, str):
        return json.loads(val)
    return val


class Database:
    def __init__(self, settings: Settings, metrics: Optional[MetricsRegistry] = None):
        self.settings = settings
        self.metrics = metrics
        self.backend = "postgres" if settings.uses_postgres else "sqlite"
        self._sqlite: Optional[aiosqlite.Connection] = None
        self._sqlite_lock = asyncio.Lock()
        self._pg_pool: Any = None
        self._pg_leader_conn: Any = None
        self._ready = False
        self._cached_last_ball: Dict[str, Dict[str, Any]] = {}

    @property
    def is_postgres(self) -> bool:
        return self.backend == "postgres"

    @property
    def is_ready(self) -> bool:
        return self._ready

    async def connect(self) -> None:
        if self.is_postgres:
            if asyncpg is None:
                raise RuntimeError("asyncpg is required for DATABASE_URL")
            self._pg_pool = await asyncpg.create_pool(
                dsn=self.settings.database_url,
                min_size=self.settings.pg_pool_min,
                max_size=self.settings.pg_pool_max,
                command_timeout=15,
            )
            await self._migrate_postgres()
        else:
            db_path = self.settings.db_path
            if db_path != ":memory:":
                parent = Path(db_path).parent
                if str(parent) not in ("", "."):
                    parent.mkdir(parents=True, exist_ok=True)
            self._sqlite = await aiosqlite.connect(db_path, timeout=15.0)
            self._sqlite.row_factory = aiosqlite.Row
            await self._sqlite.execute("PRAGMA journal_mode=WAL")
            await self._sqlite.execute("PRAGMA synchronous=NORMAL")
            await self._sqlite.execute("PRAGMA busy_timeout=10000")
            await self._sqlite.execute("PRAGMA foreign_keys=ON")
            await self._migrate_sqlite()

        await self._ensure_match_row(self.settings.match_id)
        await self._warm_cache(self.settings.match_id)
        self._ready = True

    async def acquire_pg_leader_lock(self, lock_id: int = 74829104) -> bool:
        """Session-scoped PostgreSQL advisory lock ensuring single simulator even without Redis."""
        if not self.is_postgres or self._pg_pool is None:
            return True
        if self._pg_leader_conn is not None:
            try:
                await self._pg_leader_conn.fetchval("SELECT 1")
                return True
            except Exception:
                await self.release_pg_leader_lock(lock_id)
        try:
            conn = await self._pg_pool.acquire()
            locked = bool(await conn.fetchval("SELECT pg_try_advisory_lock($1)", lock_id))
            if locked:
                self._pg_leader_conn = conn
                return True
            await self._pg_pool.release(conn)
            return False
        except Exception:
            return False

    async def release_pg_leader_lock(self, lock_id: int = 74829104) -> None:
        conn = self._pg_leader_conn
        self._pg_leader_conn = None
        if conn is not None and self._pg_pool is not None:
            try:
                await conn.fetchval("SELECT pg_advisory_unlock($1)", lock_id)
            except Exception:
                pass
            try:
                await self._pg_pool.release(conn)
            except Exception:
                pass

    async def close(self) -> None:
        self._ready = False
        await self.release_pg_leader_lock()
        if self._pg_pool is not None:
            await self._pg_pool.close()
            self._pg_pool = None
        if self._sqlite is not None:
            await self._sqlite.close()
            self._sqlite = None

    async def ping(self) -> bool:
        try:
            if self.is_postgres:
                async with self._pg_pool.acquire() as conn:
                    await conn.fetchval("SELECT 1")
            else:
                async with self._sqlite.execute("SELECT 1") as cur:
                    await cur.fetchone()
            return True
        except Exception:
            if self.metrics:
                self.metrics.inc("db_errors")
            return False

    # ------------------------------------------------------------------
    # Migrations (idempotent, preserves existing rows)
    # ------------------------------------------------------------------
    async def _migrate_postgres(self) -> None:
        sql = (MIGRATIONS_DIR / "001_init_postgres.sql").read_text(encoding="utf-8")
        async with self._pg_pool.acquire() as conn:
            await conn.execute(sql)

    async def _sqlite_columns(self, table: str) -> set[str]:
        async with self._sqlite.execute(f"PRAGMA table_info({table})") as cur:
            rows = await cur.fetchall()
            return {r[1] for r in rows}

    async def _sqlite_add_col(self, table: str, col: str, ddl: str) -> None:
        cols = await self._sqlite_columns(table)
        if col not in cols:
            await self._sqlite.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    async def _migrate_sqlite(self) -> None:
        sql = (MIGRATIONS_DIR / "002_init_sqlite.sql").read_text(encoding="utf-8")
        async with self._sqlite_lock:
            await self._sqlite.executescript(sql)
            # Upgrade legacy baseline tables safely without deleting rows
            await self._sqlite_add_col("users", "user_id", "TEXT")
            await self._sqlite_add_col("users", "password_hash", "TEXT")
            await self._sqlite_add_col("users", "password_algo", "TEXT DEFAULT 'scrypt'")
            await self._sqlite_add_col("users", "created_at", "REAL")
            await self._sqlite_add_col("users", "updated_at", "REAL")
            # Backfill user_id for any legacy users
            async with self._sqlite.execute("SELECT email FROM users WHERE user_id IS NULL OR user_id=''") as cur:
                legacy_users = await cur.fetchall()
            now = time.time()
            for r in legacy_users:
                await self._sqlite.execute(
                    "UPDATE users SET user_id=?, created_at=coalesce(created_at,?), updated_at=coalesce(updated_at,?) WHERE email=?",
                    (uuid.uuid4().hex, now, now, r[0]),
                )

            await self._sqlite_add_col("sessions", "created_at", "REAL")
            await self._sqlite_add_col("sessions", "revoked_at", "REAL")
            await self._sqlite.execute("CREATE INDEX IF NOT EXISTS idx_sessions_email ON sessions(email)")

            await self._sqlite_add_col("balls", "match_id", "TEXT DEFAULT 'demo'")
            await self._sqlite_add_col("balls", "commentary_source", "TEXT DEFAULT 'fallback'")
            await self._sqlite_add_col("balls", "ts", "REAL")
            await self._sqlite.execute("CREATE INDEX IF NOT EXISTS idx_balls_match_seq ON balls(match_id, seq)")

            await self._sqlite_add_col("picks", "match_id", "TEXT DEFAULT 'demo'")
            await self._sqlite_add_col("picks", "actual_runs", "INTEGER")
            await self._sqlite_add_col("picks", "created_at", "REAL")
            await self._sqlite_add_col("picks", "scored_at", "REAL")
            await self._sqlite.execute("CREATE INDEX IF NOT EXISTS idx_picks_match_innings_ov ON picks(match_id, innings, ov)")

            await self._sqlite_add_col("chat", "match_id", "TEXT DEFAULT 'demo'")
            await self._sqlite_add_col("chat", "client_msg_id", "TEXT")
            await self._sqlite_add_col("chat", "moderation_status", "TEXT DEFAULT 'allow'")
            await self._sqlite_add_col("chat", "moderation_source", "TEXT DEFAULT 'local'")
            await self._sqlite.execute("CREATE INDEX IF NOT EXISTS idx_chat_match_id ON chat(match_id, id)")
            await self._sqlite.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_dedup ON chat(match_id, email, client_msg_id) "
                "WHERE client_msg_id IS NOT NULL"
            )
            await self._sqlite.commit()

    async def _ensure_match_row(self, match_id: str) -> None:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO matches(match_id, format, title, status, current_seq, current_innings, current_over, over_locked, updated_at)
                    VALUES ($1, 'T20', 'India vs Australia', 'live', 0, 1, 1, FALSE, $2)
                    ON CONFLICT (match_id) DO NOTHING
                    """,
                    match_id,
                    now,
                )
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute(
                    """
                    INSERT OR IGNORE INTO matches(match_id, format, title, status, current_seq, current_innings, current_over, over_locked, updated_at)
                    VALUES (?, 'T20', 'India vs Australia', 'live', 0, 1, 1, 0, ?)
                    """,
                    (match_id, now),
                )
                await self._sqlite.commit()

    async def _warm_cache(self, match_id: str) -> None:
        last = await self.get_last_ball(match_id, hydrate=True)
        if last:
            self._cached_last_ball[match_id] = last
            # Keep matches row aligned with latest ball seq
            now = time.time()
            locked = not bool(last.get("done"))
            if self.is_postgres:
                async with self._pg_pool.acquire() as conn:
                    await conn.execute(
                        """
                        UPDATE matches
                        SET current_seq=$2, current_innings=$3, current_over=$4, over_locked=$5, last_ball_ts=$6, updated_at=$7
                        WHERE match_id=$1
                        """,
                        match_id,
                        int(last["seq"]),
                        int(last["innings"]),
                        int(last["over"]),
                        locked,
                        float(last.get("ts", now)),
                        now,
                    )
            else:
                async with self._sqlite_lock:
                    await self._sqlite.execute(
                        """
                        UPDATE matches
                        SET current_seq=?, current_innings=?, current_over=?, over_locked=?, last_ball_ts=?, updated_at=?
                        WHERE match_id=?
                        """,
                        (
                            int(last["seq"]),
                            int(last["innings"]),
                            int(last["over"]),
                            int(locked),
                            float(last.get("ts", now)),
                            now,
                            match_id,
                        ),
                    )
                    await self._sqlite.commit()

    # ------------------------------------------------------------------
    # Meta key/value store (used e.g. for local dev VAPID persistence)
    # ------------------------------------------------------------------
    async def get_meta(self, key: str) -> Optional[str]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                return await conn.fetchval("SELECT value FROM meta WHERE key=$1", key)
        async with self._sqlite.execute("SELECT value FROM meta WHERE key=?", (key,)) as cur:
            row = await cur.fetchone()
            return row[0] if row else None

    async def set_meta(self, key: str, value: str) -> None:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO meta(key, value, updated_at) VALUES ($1, $2, $3)
                    ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=EXCLUDED.updated_at
                    """,
                    key,
                    value,
                    now,
                )
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute(
                    "INSERT INTO meta(key, value, updated_at) VALUES (?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, value, now),
                )
                await self._sqlite.commit()

    # ------------------------------------------------------------------
    # Users & Sessions
    # ------------------------------------------------------------------
    async def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                r = await conn.fetchrow(
                    "SELECT email, user_id, name, password_hash, password_algo, salt, role FROM users WHERE email=$1",
                    email,
                )
                return dict(r) if r else None
        async with self._sqlite.execute(
            "SELECT email, user_id, name, password_hash, password_algo, salt, password, role FROM users WHERE email=?",
            (email,),
        ) as cur:
            r = await cur.fetchone()
            if not r:
                return None
            return {
                "email": r["email"],
                "user_id": r["user_id"] or "",
                "name": r["name"],
                "password_hash": r["password_hash"] if r["password_hash"] else r["password"],
                "password_algo": r["password_algo"] or ("scrypt" if not r["password_hash"] else "argon2id"),
                "salt": r["salt"],
                "role": r["role"],
            }

    async def create_user(
        self,
        email: str,
        name: str,
        password_hash: str,
        *,
        role: str = "fan",
    ) -> Optional[Dict[str, Any]]:
        """Public signup always enforces role='fan' at caller; DB enforces CHECK constraint."""
        user_id = uuid.uuid4().hex
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    INSERT INTO users(email, user_id, name, password_hash, password_algo, salt, role, created_at, updated_at)
                    VALUES ($1, $2, $3, $4, 'argon2id', NULL, $5, $6, $6)
                    ON CONFLICT (email) DO NOTHING
                    RETURNING email, user_id, name, role
                    """,
                    email,
                    user_id,
                    name,
                    password_hash,
                    role,
                    now,
                )
                return dict(row) if row else None
        async with self._sqlite_lock:
            cur = await self._sqlite.execute(
                """
                INSERT OR IGNORE INTO users(email, user_id, name, salt, password, password_hash, password_algo, role, created_at, updated_at)
                VALUES (?, ?, ?, NULL, NULL, ?, 'argon2id', ?, ?, ?)
                """,
                (email, user_id, name, password_hash, role, now, now),
            )
            await self._sqlite.commit()
            if not cur.rowcount:
                return None
            return {"email": email, "user_id": user_id, "name": name, "role": role}

    async def upgrade_user_password_hash(self, email: str, password_hash: str) -> None:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE users SET password_hash=$2, password_algo='argon2id', salt=NULL, updated_at=$3 WHERE email=$1",
                    email,
                    password_hash,
                    now,
                )
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute(
                    "UPDATE users SET password_hash=?, password_algo='argon2id', salt=NULL, password=NULL, updated_at=? WHERE email=?",
                    (password_hash, now, email),
                )
                await self._sqlite.commit()

    async def set_user_role(self, email: str, role: str) -> bool:
        if role not in ("fan", "admin"):
            raise ValueError("Invalid role")
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                res = await conn.execute(
                    "UPDATE users SET role=$2, updated_at=$3 WHERE email=$1",
                    email,
                    role,
                    now,
                )
                return res.endswith("1")
        async with self._sqlite_lock:
            cur = await self._sqlite.execute(
                "UPDATE users SET role=?, updated_at=? WHERE email=?",
                (role, now, email),
            )
            await self._sqlite.commit()
            return cur.rowcount > 0

    async def create_session(self, token_hash: str, email: str, ttl_seconds: int) -> float:
        now = time.time()
        expires = now + ttl_seconds
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO sessions(token_hash, email, created_at, expires_at) VALUES ($1, $2, $3, $4)",
                    token_hash,
                    email,
                    now,
                    expires,
                )
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute(
                    "INSERT INTO sessions(hash, email, expires, created_at, revoked_at) VALUES (?, ?, ?, ?, NULL)",
                    (token_hash, email, expires, now),
                )
                await self._sqlite.commit()
        return expires

    async def get_session_user(self, token_hash: str) -> Optional[Dict[str, Any]]:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                r = await conn.fetchrow(
                    """
                    SELECT u.email, u.user_id, u.name, u.role
                    FROM sessions s
                    JOIN users u ON u.email = s.email
                    WHERE s.token_hash=$1 AND s.expires_at>$2 AND s.revoked_at IS NULL
                    """,
                    token_hash,
                    now,
                )
                return dict(r) if r else None
        async with self._sqlite.execute(
            """
            SELECT u.email, u.user_id, u.name, u.role
            FROM sessions s
            JOIN users u ON u.email = s.email
            WHERE s.hash=? AND s.expires>? AND s.revoked_at IS NULL
            """,
            (token_hash, now),
        ) as cur:
            r = await cur.fetchone()
            return (
                {
                    "email": r["email"],
                    "user_id": r["user_id"] or "",
                    "name": r["name"],
                    "role": r["role"],
                }
                if r
                else None
            )

    async def revoke_session(self, token_hash: str) -> None:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE sessions SET revoked_at=$2 WHERE token_hash=$1 AND revoked_at IS NULL",
                    token_hash,
                    now,
                )
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute(
                    "UPDATE sessions SET revoked_at=? WHERE hash=? AND revoked_at IS NULL",
                    (now, token_hash),
                )
                await self._sqlite.commit()

    async def revoke_all_sessions(self, email: str) -> None:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE sessions SET revoked_at=$2 WHERE email=$1 AND revoked_at IS NULL",
                    email,
                    now,
                )
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute(
                    "UPDATE sessions SET revoked_at=? WHERE email=? AND revoked_at IS NULL",
                    (now, email),
                )
                await self._sqlite.commit()

    # ------------------------------------------------------------------
    # Login throttling
    # ------------------------------------------------------------------
    async def count_recent_login_failures(self, bucket_key: str, window_seconds: int) -> int:
        cutoff = time.time() - window_seconds
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                return int(
                    await conn.fetchval(
                        "SELECT COUNT(*) FROM login_attempts WHERE bucket_key=$1 AND attempted_at>$2 AND success=FALSE",
                        bucket_key,
                        cutoff,
                    )
                )
        async with self._sqlite.execute(
            "SELECT COUNT(*) FROM login_attempts WHERE bucket_key=? AND attempted_at>? AND success=0",
            (bucket_key, cutoff),
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0

    async def record_login_attempt(self, bucket_key: str, success: bool) -> None:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO login_attempts(bucket_key, attempted_at, success) VALUES ($1, $2, $3)",
                    bucket_key,
                    now,
                    success,
                )
                if success:
                    await conn.execute(
                        "DELETE FROM login_attempts WHERE bucket_key=$1 AND success=FALSE",
                        bucket_key,
                    )
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute(
                    "INSERT INTO login_attempts(bucket_key, attempted_at, success) VALUES (?, ?, ?)",
                    (bucket_key, now, int(success)),
                )
                if success:
                    await self._sqlite.execute(
                        "DELETE FROM login_attempts WHERE bucket_key=? AND success=0",
                        (bucket_key,),
                    )
                await self._sqlite.commit()

    # ------------------------------------------------------------------
    # Balls & match persistence
    # ------------------------------------------------------------------
    async def _hydrate_if_needed(self, match_id: str, ball: Dict[str, Any]) -> Dict[str, Any]:
        if "batterStats" in ball and "bowlerStats" in ball and "overTotals" in ball:
            return ball
        innings = int(ball.get("innings", 1))
        seq = int(ball.get("seq", 0))
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT data FROM balls WHERE match_id=$1 AND innings=$2 AND seq<=$3 ORDER BY seq ASC",
                    match_id,
                    innings,
                    seq,
                )
                hist = [_safe_json(r["data"]) for r in rows]
        else:
            async with self._sqlite.execute(
                "SELECT data FROM balls WHERE coalesce(match_id,'demo')=? AND innings=? AND seq<=? ORDER BY seq ASC",
                (match_id, innings, seq),
            ) as cur:
                rows = await cur.fetchall()
                hist = [_safe_json(r[0]) for r in rows]
        return hydrate_legacy_ball(ball, hist)

    async def get_last_ball(self, match_id: str = "demo", *, hydrate: bool = True) -> Optional[Dict[str, Any]]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT data FROM balls WHERE match_id=$1 ORDER BY seq DESC LIMIT 1",
                    match_id,
                )
                raw = _safe_json(row["data"]) if row else None
        else:
            async with self._sqlite.execute(
                "SELECT data FROM balls WHERE coalesce(match_id,'demo')=? ORDER BY seq DESC LIMIT 1",
                (match_id,),
            ) as cur:
                row = await cur.fetchone()
                raw = _safe_json(row[0]) if row else None
        if not raw:
            return None
        if hydrate:
            raw = await self._hydrate_if_needed(match_id, raw)
        return raw

    def get_cached_last_ball(self, match_id: str = "demo") -> Optional[Dict[str, Any]]:
        return self._cached_last_ball.get(match_id)

    async def get_balls_since(
        self,
        match_id: str = "demo",
        since_seq: int = 0,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT data FROM balls WHERE match_id=$1 AND seq>$2 ORDER BY seq ASC LIMIT $3",
                    match_id,
                    since_seq,
                    limit,
                )
                return [_safe_json(r["data"]) for r in rows]
        async with self._sqlite.execute(
            "SELECT data FROM balls WHERE coalesce(match_id,'demo')=? AND seq>? ORDER BY seq ASC LIMIT ?",
            (match_id, since_seq, limit),
        ) as cur:
            rows = await cur.fetchall()
            return [_safe_json(r[0]) for r in rows]

    async def get_balls_since_raw(
        self,
        match_id: str = "demo",
        since_seq: int = 0,
        limit: int = 128,
    ) -> List[Tuple[int, str]]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT seq, data::text FROM balls WHERE match_id=$1 AND seq>$2 ORDER BY seq ASC LIMIT $3",
                    match_id,
                    since_seq,
                    limit,
                )
                return [(int(r[0]), str(r[1])) for r in rows]
        async with self._sqlite.execute(
            "SELECT seq, data FROM balls WHERE coalesce(match_id,'demo')=? AND seq>? ORDER BY seq ASC LIMIT ?",
            (match_id, since_seq, limit),
        ) as cur:
            rows = await cur.fetchall()
            return [(int(r[0]), str(r[1])) for r in rows]

    async def get_balls_for_innings(self, match_id: str, innings: int) -> List[Dict[str, Any]]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT data FROM balls WHERE match_id=$1 AND innings=$2 ORDER BY seq ASC",
                    match_id,
                    innings,
                )
                return [_safe_json(r["data"]) for r in rows]
        async with self._sqlite.execute(
            "SELECT data FROM balls WHERE coalesce(match_id,'demo')=? AND innings=? ORDER BY seq ASC",
            (match_id, innings),
        ) as cur:
            rows = await cur.fetchall()
            return [_safe_json(r[0]) for r in rows]

    async def get_balls_for_over(self, match_id: str, innings: int, over: int) -> List[Dict[str, Any]]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT data FROM balls WHERE match_id=$1 AND innings=$2 AND ov=$3 ORDER BY seq ASC",
                    match_id,
                    innings,
                    over,
                )
                return [_safe_json(r["data"]) for r in rows]
        async with self._sqlite.execute(
            "SELECT data FROM balls WHERE coalesce(match_id,'demo')=? AND innings=? AND ov=? ORDER BY seq ASC",
            (match_id, innings, over),
        ) as cur:
            rows = await cur.fetchall()
            return [_safe_json(r[0]) for r in rows]

    async def record_ball_and_finalize(
        self,
        match_id: str,
        build_ball_fn: Any,
    ) -> Tuple[Dict[str, Any], bool]:
        """Atomically persist next delivery and finalize over predictions exactly once.

        Returns (persisted_ball, finalized_leaderboard_flag).
        Persist-before-publish is guaranteed because commit completes before return.
        """
        t0 = time.perf_counter()
        finalized = False
        now = time.time()

        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                async with conn.transaction():
                    await conn.fetchrow(
                        "SELECT match_id FROM matches WHERE match_id=$1 FOR UPDATE",
                        match_id,
                    )
                    prev_row = await conn.fetchrow(
                        "SELECT data FROM balls WHERE match_id=$1 ORDER BY seq DESC LIMIT 1",
                        match_id,
                    )
                    prev = _safe_json(prev_row["data"]) if prev_row else None
                    ball = build_ball_fn(prev)
                    i, o = int(ball["innings"]), int(ball["over"])
                    await conn.execute(
                        "INSERT INTO balls(match_id, seq, innings, ov, data, commentary_source, ts) "
                        "VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7)",
                        match_id,
                        int(ball["seq"]),
                        i,
                        o,
                        json.dumps(ball),
                        ball.get("commentarySource", "fallback"),
                        float(ball.get("ts", now)),
                    )
                    if ball.get("done"):
                        res = await conn.fetchval(
                            """
                            INSERT INTO over_finalizations(match_id, innings, ov, over_runs, finalized_seq, finalized_at)
                            VALUES ($1, $2, $3, $4, $5, $6)
                            ON CONFLICT (match_id, innings, ov) DO NOTHING
                            RETURNING finalized_seq
                            """,
                            match_id,
                            i,
                            o,
                            int(ball["overRuns"]),
                            int(ball["seq"]),
                            now,
                        )
                        if res is not None:
                            finalized = True
                            for k in BUCKETS:
                                pts = points(k, int(ball["overRuns"]))
                                await conn.execute(
                                    """
                                    UPDATE picks
                                    SET points=$5, actual_runs=$6, scored_at=$7
                                    WHERE match_id=$1 AND innings=$2 AND ov=$3 AND bucket=$4 AND points IS NULL
                                    """,
                                    match_id,
                                    i,
                                    o,
                                    k,
                                    pts,
                                    int(ball["overRuns"]),
                                    now,
                                )
                            if ball.get("end"):
                                await conn.execute(
                                    "DELETE FROM picks WHERE match_id=$1 AND innings=$2 AND ov>$3 AND points IS NULL",
                                    match_id,
                                    i,
                                    o,
                                )
                    await conn.execute(
                        """
                        UPDATE matches
                        SET current_seq=$2, current_innings=$3, current_over=$4, over_locked=$5, last_ball_ts=$6, updated_at=$7
                        WHERE match_id=$1
                        """,
                        match_id,
                        int(ball["seq"]),
                        i,
                        o,
                        not bool(ball.get("done")),
                        float(ball.get("ts", now)),
                        now,
                    )
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute("BEGIN IMMEDIATE")
                try:
                    async with self._sqlite.execute(
                        "SELECT data FROM balls WHERE coalesce(match_id,'demo')=? ORDER BY seq DESC LIMIT 1",
                        (match_id,),
                    ) as cur:
                        prev_row = await cur.fetchone()
                    prev = _safe_json(prev_row[0]) if prev_row else None
                    if prev and "batterStats" not in prev:
                        async with self._sqlite.execute(
                            "SELECT data FROM balls WHERE coalesce(match_id,'demo')=? AND innings=? ORDER BY seq ASC",
                            (match_id, int(prev.get("innings", 1))),
                        ) as cur:
                            hist_rows = await cur.fetchall()
                        prev = hydrate_legacy_ball(prev, [_safe_json(r[0]) for r in hist_rows])
                    ball = build_ball_fn(prev)
                    i, o = int(ball["innings"]), int(ball["over"])
                    await self._sqlite.execute(
                        "INSERT INTO balls(seq, innings, ov, data, match_id, commentary_source, ts) VALUES (?,?,?,?,?,?,?)",
                        (
                            int(ball["seq"]),
                            i,
                            o,
                            json.dumps(ball),
                            match_id,
                            ball.get("commentarySource", "fallback"),
                            float(ball.get("ts", now)),
                        ),
                    )
                    if ball.get("done"):
                        cur = await self._sqlite.execute(
                            """
                            INSERT OR IGNORE INTO over_finalizations(match_id, innings, ov, over_runs, finalized_seq, finalized_at)
                            VALUES (?,?,?,?,?,?)
                            """,
                            (match_id, i, o, int(ball["overRuns"]), int(ball["seq"]), now),
                        )
                        if cur.rowcount:
                            finalized = True
                            for k in BUCKETS:
                                pts = points(k, int(ball["overRuns"]))
                                await self._sqlite.execute(
                                    """
                                    UPDATE picks
                                    SET points=?, actual_runs=?, scored_at=?
                                    WHERE coalesce(match_id,'demo')=? AND innings=? AND ov=? AND bucket=? AND points IS NULL
                                    """,
                                    (pts, int(ball["overRuns"]), now, match_id, i, o, k),
                                )
                            if ball.get("end"):
                                await self._sqlite.execute(
                                    "DELETE FROM picks WHERE coalesce(match_id,'demo')=? AND innings=? AND ov>? AND points IS NULL",
                                    (match_id, i, o),
                                )
                    await self._sqlite.execute(
                        """
                        UPDATE matches
                        SET current_seq=?, current_innings=?, current_over=?, over_locked=?, last_ball_ts=?, updated_at=?
                        WHERE match_id=?
                        """,
                        (
                            int(ball["seq"]),
                            i,
                            o,
                            int(not bool(ball.get("done"))),
                            float(ball.get("ts", now)),
                            now,
                            match_id,
                        ),
                    )
                    await self._sqlite.commit()
                except Exception:
                    await self._sqlite.rollback()
                    raise

        self._cached_last_ball[match_id] = ball
        if self.metrics:
            self.metrics.observe("db_query_ms", (time.perf_counter() - t0) * 1000.0)
            if finalized:
                self.metrics.inc("overs_finalized")
        return ball, finalized

    async def update_ball_commentary(
        self,
        match_id: str,
        seq: int,
        commentary: str,
        source: str,
    ) -> Optional[Dict[str, Any]]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        "SELECT data FROM balls WHERE match_id=$1 AND seq=$2 FOR UPDATE",
                        match_id,
                        seq,
                    )
                    if not row:
                        return None
                    ball = _safe_json(row["data"])
                    ball["commentary"] = commentary
                    ball["commentarySource"] = source
                    await conn.execute(
                        "UPDATE balls SET data=$3::jsonb, commentary_source=$4 WHERE match_id=$1 AND seq=$2",
                        match_id,
                        seq,
                        json.dumps(ball),
                        source,
                    )
        else:
            async with self._sqlite_lock:
                async with self._sqlite.execute(
                    "SELECT data FROM balls WHERE coalesce(match_id,'demo')=? AND seq=?",
                    (match_id, seq),
                ) as cur:
                    row = await cur.fetchone()
                if not row:
                    return None
                ball = _safe_json(row[0])
                ball["commentary"] = commentary
                ball["commentarySource"] = source
                await self._sqlite.execute(
                    "UPDATE balls SET data=?, commentary_source=? WHERE seq=?",
                    (json.dumps(ball), source, seq),
                )
                await self._sqlite.commit()

        cached = self._cached_last_ball.get(match_id)
        if cached and cached.get("seq") == seq:
            cached["commentary"] = commentary
            cached["commentarySource"] = source
        return ball

    # ------------------------------------------------------------------
    # Innings summaries
    # ------------------------------------------------------------------
    async def save_innings_summary(
        self,
        match_id: str,
        innings: int,
        team: str,
        summary: Dict[str, Any],
        source: str,
    ) -> None:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO innings_summaries(match_id, innings, team, summary_json, source, created_at)
                    VALUES ($1, $2, $3, $4::jsonb, $5, $6)
                    ON CONFLICT (match_id, innings)
                    DO UPDATE SET summary_json=EXCLUDED.summary_json, source=EXCLUDED.source
                    """,
                    match_id,
                    innings,
                    team,
                    json.dumps(summary),
                    source,
                    now,
                )
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute(
                    """
                    INSERT INTO innings_summaries(match_id, innings, team, summary_json, source, created_at)
                    VALUES (?,?,?,?,?,?)
                    ON CONFLICT(match_id, innings)
                    DO UPDATE SET summary_json=excluded.summary_json, source=excluded.source
                    """,
                    (match_id, innings, team, json.dumps(summary), source, now),
                )
                await self._sqlite.commit()

    async def get_innings_summaries(self, match_id: str = "demo", limit: int = 10) -> List[Dict[str, Any]]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT innings, team, summary_json, source, created_at
                    FROM innings_summaries WHERE match_id=$1
                    ORDER BY innings DESC LIMIT $2
                    """,
                    match_id,
                    limit,
                )
                return [
                    {
                        "innings": r["innings"],
                        "team": r["team"],
                        "source": r["source"],
                        "createdAt": r["created_at"],
                        **_safe_json(r["summary_json"]),
                    }
                    for r in rows
                ]
        async with self._sqlite.execute(
            """
            SELECT innings, team, summary_json, source, created_at
            FROM innings_summaries WHERE match_id=?
            ORDER BY innings DESC LIMIT ?
            """,
            (match_id, limit),
        ) as cur:
            rows = await cur.fetchall()
            return [
                {
                    "innings": r[0],
                    "team": r[1],
                    "source": r[3],
                    "createdAt": r[4],
                    **_safe_json(r[2]),
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Predictions & Leaderboard (atomic check-and-insert!)
    # ------------------------------------------------------------------
    async def submit_prediction(
        self,
        match_id: str,
        email: str,
        innings: int,
        over: int,
        bucket: str,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Atomically verify [innings, over] == upcoming(latest_ball) and insert pick.

        Returns (ok, reason_code, payload).
        """
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                async with conn.transaction():
                    await conn.fetchrow(
                        "SELECT match_id FROM matches WHERE match_id=$1 FOR UPDATE",
                        match_id,
                    )
                    last_row = await conn.fetchrow(
                        "SELECT data FROM balls WHERE match_id=$1 ORDER BY seq DESC LIMIT 1",
                        match_id,
                    )
                    last_ball = _safe_json(last_row["data"]) if last_row else None
                    exp = upcoming(last_ball)
                    if [innings, over] != exp:
                        return False, "locked", {"expected": exp}
                    row = await conn.fetchrow(
                        """
                        INSERT INTO picks(match_id, email, innings, ov, bucket, points, created_at)
                        VALUES ($1, $2, $3, $4, $5, NULL, $6)
                        ON CONFLICT (match_id, email, innings, ov) DO NOTHING
                        RETURNING innings, ov, bucket, created_at
                        """,
                        match_id,
                        email,
                        innings,
                        over,
                        bucket,
                        now,
                    )
                    if not row:
                        return False, "duplicate", None
                    return True, "ok", {
                        "innings": row["innings"],
                        "over": row["ov"],
                        "bucket": row["bucket"],
                        "createdAt": row["created_at"],
                        "status": "locked",
                    }
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute("BEGIN IMMEDIATE")
                try:
                    async with self._sqlite.execute(
                        "SELECT data FROM balls WHERE coalesce(match_id,'demo')=? ORDER BY seq DESC LIMIT 1",
                        (match_id,),
                    ) as cur:
                        last_row = await cur.fetchone()
                    last_ball = _safe_json(last_row[0]) if last_row else None
                    exp = upcoming(last_ball)
                    if [innings, over] != exp:
                        await self._sqlite.rollback()
                        return False, "locked", {"expected": exp}
                    cur = await self._sqlite.execute(
                        """
                        INSERT OR IGNORE INTO picks(email, innings, ov, bucket, points, match_id, created_at)
                        VALUES (?,?,?,?,NULL,?,?)
                        """,
                        (email, innings, over, bucket, match_id, now),
                    )
                    if not cur.rowcount:
                        await self._sqlite.rollback()
                        return False, "duplicate", None
                    await self._sqlite.commit()
                    return True, "ok", {
                        "innings": innings,
                        "over": over,
                        "bucket": bucket,
                        "createdAt": now,
                        "status": "locked",
                    }
                except Exception:
                    await self._sqlite.rollback()
                    raise

    async def get_leaderboard(
        self,
        match_id: str = "demo",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT
                        u.user_id,
                        u.name,
                        p.email,
                        COALESCE(SUM(p.points), 0) AS total_points,
                        COUNT(p.points) AS scored_count,
                        SUM(CASE WHEN p.points = 10 THEN 1 ELSE 0 END) AS exact_count,
                        SUM(CASE WHEN p.points = 3 THEN 1 ELSE 0 END) AS adjacent_count
                    FROM picks p
                    JOIN users u ON u.email = p.email
                    WHERE p.match_id = $1
                    GROUP BY u.user_id, u.name, p.email
                    ORDER BY total_points DESC, exact_count DESC, p.email ASC
                    LIMIT $2
                    """,
                    match_id,
                    limit,
                )
        else:
            async with self._sqlite.execute(
                """
                SELECT
                    coalesce(u.user_id, '') AS user_id,
                    u.name,
                    p.email,
                    COALESCE(SUM(p.points), 0) AS total_points,
                    COUNT(p.points) AS scored_count,
                    SUM(CASE WHEN p.points = 10 THEN 1 ELSE 0 END) AS exact_count,
                    SUM(CASE WHEN p.points = 3 THEN 1 ELSE 0 END) AS adjacent_count
                FROM picks p
                JOIN users u ON u.email = p.email
                WHERE coalesce(p.match_id, 'demo') = ?
                GROUP BY p.email
                ORDER BY total_points DESC, exact_count DESC, p.email ASC
                LIMIT ?
                """,
                (match_id, limit),
            ) as cur:
                rows = await cur.fetchall()

        board = []
        for rank_idx, r in enumerate(rows, start=1):
            scored = int(r[4] or 0)
            exact = int(r[5] or 0)
            adjacent = int(r[6] or 0)
            accuracy = round(100.0 * exact / scored, 1) if scored > 0 else 0.0
            board.append(
                {
                    "rank": rank_idx,
                    "userId": r[0] or "",
                    "name": r[1],
                    "points": int(r[3] or 0),
                    "scored": scored,
                    "exact": exact,
                    "adjacent": adjacent,
                    "accuracy": accuracy,
                }
            )
        return board

    async def get_user_predictions(
        self,
        match_id: str,
        email: str,
        limit: int = 30,
    ) -> Dict[str, Any]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT innings, ov, bucket, points, actual_runs, created_at, scored_at
                    FROM picks WHERE match_id=$1 AND email=$2
                    ORDER BY innings DESC, ov DESC LIMIT $3
                    """,
                    match_id,
                    email,
                    limit,
                )
        else:
            async with self._sqlite.execute(
                """
                SELECT innings, ov, bucket, points, actual_runs, created_at, scored_at
                FROM picks WHERE coalesce(match_id,'demo')=? AND email=?
                ORDER BY innings DESC, ov DESC LIMIT ?
                """,
                (match_id, email, limit),
            ) as cur:
                rows = await cur.fetchall()

        history = [
            {
                "innings": int(r[0]),
                "over": int(r[1]),
                "bucket": r[2],
                "points": int(r[3]) if r[3] is not None else None,
                "actualRuns": int(r[4]) if r[4] is not None else None,
                "createdAt": r[5],
                "scoredAt": r[6],
            }
            for r in rows
        ]
        # Compute personal streak (consecutive exact/scored hits starting from latest scored)
        scored_rows = [h for h in history if h["points"] is not None]
        streak = 0
        for h in scored_rows:
            if h["points"] and h["points"] > 0:
                streak += 1
            else:
                break
        total_pts = sum(h["points"] or 0 for h in scored_rows)
        exact = sum(1 for h in scored_rows if h["points"] == 10)
        adjacent = sum(1 for h in scored_rows if h["points"] == 3)
        accuracy = round(100.0 * exact / len(scored_rows), 1) if scored_rows else 0.0

        # Compute personal rank across full board
        full_board = await self.get_leaderboard(match_id, limit=5000)
        user_row = await self.get_user_by_email(email)
        uid = user_row["user_id"] if user_row else ""
        my_rank = next((b["rank"] for b in full_board if uid and b["userId"] == uid), None)

        return {
            "history": history,
            "points": total_pts,
            "rank": my_rank,
            "totalPlayers": len(full_board),
            "scored": len(scored_rows),
            "exact": exact,
            "adjacent": adjacent,
            "accuracy": accuracy,
            "streak": streak,
        }

    # ------------------------------------------------------------------
    # Chat, Rate Limit fallback & Reactions
    # ------------------------------------------------------------------
    async def count_recent_chat(self, match_id: str, email: str, window_seconds: int) -> int:
        cutoff = time.time() - window_seconds
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                return int(
                    await conn.fetchval(
                        "SELECT COUNT(*) FROM chat WHERE match_id=$1 AND email=$2 AND ts>$3",
                        match_id,
                        email,
                        cutoff,
                    )
                )
        async with self._sqlite.execute(
            "SELECT COUNT(*) FROM chat WHERE coalesce(match_id,'demo')=? AND email=? AND ts>?",
            (match_id, email, cutoff),
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0

    async def insert_chat_message(
        self,
        match_id: str,
        email: str,
        name: str,
        text: str,
        *,
        client_msg_id: Optional[str] = None,
        moderation_status: str = "allow",
        moderation_source: str = "local",
        max_messages: int = 5,
        window_seconds: int = 10,
        skip_rate_limit: bool = False,
    ) -> Tuple[Optional[Dict[str, Any]], bool, bool]:
        """Insert chat message atomically.

        Returns (msg_dict_or_none, was_rate_limited, was_duplicate).
        """
        now = time.time()
        cutoff = now - window_seconds

        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                async with conn.transaction():
                    # Serialize per-user rate check cleanly via advisory xact lock
                    await conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtext($1))",
                        f"chat:{match_id}:{email}",
                    )
                    if client_msg_id:
                        existing = await conn.fetchrow(
                            "SELECT id, user_name, text, ts FROM chat WHERE match_id=$1 AND email=$2 AND client_msg_id=$3",
                            match_id,
                            email,
                            client_msg_id,
                        )
                        if existing:
                            return (
                                {
                                    "type": "chat",
                                    "id": int(existing["id"]),
                                    "matchId": match_id,
                                    "name": existing["user_name"],
                                    "text": existing["text"],
                                    "ts": float(existing["ts"]),
                                    "reactions": await self._get_reactions_for_msg_pg(conn, int(existing["id"])),
                                },
                                False,
                                True,
                            )
                    if not skip_rate_limit:
                        cnt = int(
                            await conn.fetchval(
                                "SELECT COUNT(*) FROM chat WHERE match_id=$1 AND email=$2 AND ts>$3",
                                match_id,
                                email,
                                cutoff,
                            )
                        )
                        if cnt >= max_messages:
                            return None, True, False
                    row = await conn.fetchrow(
                        """
                        INSERT INTO chat(match_id, email, user_name, text, client_msg_id, moderation_status, moderation_source, ts)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                        RETURNING id
                        """,
                        match_id,
                        email,
                        name,
                        text,
                        client_msg_id,
                        moderation_status,
                        moderation_source,
                        now,
                    )
                    return (
                        {
                            "type": "chat",
                            "id": int(row["id"]),
                            "matchId": match_id,
                            "name": name,
                            "text": text,
                            "ts": now,
                            "reactions": {},
                        },
                        False,
                        False,
                    )

        async with self._sqlite_lock:
            await self._sqlite.execute("BEGIN IMMEDIATE")
            try:
                if client_msg_id:
                    async with self._sqlite.execute(
                        "SELECT id, name, text, ts FROM chat WHERE coalesce(match_id,'demo')=? AND email=? AND client_msg_id=?",
                        (match_id, email, client_msg_id),
                    ) as cur:
                        existing = await cur.fetchone()
                    if existing:
                        await self._sqlite.rollback()
                        return (
                            {
                                "type": "chat",
                                "id": int(existing[0]),
                                "matchId": match_id,
                                "name": existing[1],
                                "text": existing[2],
                                "ts": float(existing[3]),
                                "reactions": {},
                            },
                            False,
                            True,
                        )
                if not skip_rate_limit:
                    async with self._sqlite.execute(
                        "SELECT COUNT(*) FROM chat WHERE coalesce(match_id,'demo')=? AND email=? AND ts>?",
                        (match_id, email, cutoff),
                    ) as cur:
                        cnt = int((await cur.fetchone())[0])
                    if cnt >= max_messages:
                        await self._sqlite.rollback()
                        return None, True, False
                cur = await self._sqlite.execute(
                    """
                    INSERT INTO chat(email, name, text, ts, match_id, client_msg_id, moderation_status, moderation_source)
                    VALUES (?,?,?,?,?,?,?,?)
                    """,
                    (email, name, text, now, match_id, client_msg_id, moderation_status, moderation_source),
                )
                msg_id = int(cur.lastrowid)
                await self._sqlite.commit()
                return (
                    {
                        "type": "chat",
                        "id": msg_id,
                        "matchId": match_id,
                        "name": name,
                        "text": text,
                        "ts": now,
                        "reactions": {},
                    },
                    False,
                    False,
                )
            except Exception:
                await self._sqlite.rollback()
                raise

    async def _get_reactions_for_msg_pg(self, conn: Any, msg_id: int) -> Dict[str, int]:
        rows = await conn.fetch(
            "SELECT emoji, COUNT(*) AS cnt FROM chat_reactions WHERE message_id=$1 GROUP BY emoji",
            msg_id,
        )
        return {r["emoji"]: int(r["cnt"]) for r in rows}

    async def get_chat_history(self, match_id: str = "demo", limit: int = 40) -> List[Dict[str, Any]]:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT id, user_name, text, ts
                    FROM chat WHERE match_id=$1
                    ORDER BY id DESC LIMIT $2
                    """,
                    match_id,
                    limit,
                )
                ids = [int(r["id"]) for r in rows]
                react_map: Dict[int, Dict[str, int]] = {}
                if ids:
                    rrows = await conn.fetch(
                        "SELECT message_id, emoji, COUNT(*) AS cnt FROM chat_reactions WHERE message_id = ANY($1::bigint[]) GROUP BY message_id, emoji",
                        ids,
                    )
                    for rr in rrows:
                        react_map.setdefault(int(rr["message_id"]), {})[rr["emoji"]] = int(rr["cnt"])
                return [
                    {
                        "id": int(r["id"]),
                        "matchId": match_id,
                        "name": r["user_name"],
                        "text": r["text"],
                        "ts": float(r["ts"]),
                        "reactions": react_map.get(int(r["id"]), {}),
                    }
                    for r in reversed(rows)
                ]
        async with self._sqlite.execute(
            """
            SELECT id, name, text, ts
            FROM chat WHERE coalesce(match_id,'demo')=?
            ORDER BY id DESC LIMIT ?
            """,
            (match_id, limit),
        ) as cur:
            rows = await cur.fetchall()
        ids = [int(r[0]) for r in rows]
        react_map = {}
        if ids:
            placeholders = ",".join("?" for _ in ids)
            async with self._sqlite.execute(
                f"SELECT message_id, emoji, COUNT(*) FROM chat_reactions WHERE message_id IN ({placeholders}) GROUP BY message_id, emoji",
                ids,
            ) as cur:
                for rr in await cur.fetchall():
                    react_map.setdefault(int(rr[0]), {})[rr[1]] = int(rr[2])
        return [
            {
                "id": int(r[0]),
                "matchId": match_id,
                "name": r[1],
                "text": r[2],
                "ts": float(r[3]),
                "reactions": react_map.get(int(r[0]), {}),
            }
            for r in reversed(rows)
        ]

    async def toggle_chat_reaction(
        self,
        match_id: str,
        message_id: int,
        email: str,
        emoji: str,
    ) -> Optional[Dict[str, Any]]:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                exists = await conn.fetchval(
                    "SELECT 1 FROM chat WHERE id=$1 AND match_id=$2",
                    message_id,
                    match_id,
                )
                if not exists:
                    return None
                deleted = await conn.fetchval(
                    "DELETE FROM chat_reactions WHERE message_id=$1 AND email=$2 AND emoji=$3 RETURNING 1",
                    message_id,
                    email,
                    emoji,
                )
                if not deleted:
                    await conn.execute(
                        "INSERT INTO chat_reactions(message_id, email, emoji, created_at) VALUES ($1,$2,$3,$4) ON CONFLICT DO NOTHING",
                        message_id,
                        email,
                        emoji,
                        now,
                    )
                reactions = await self._get_reactions_for_msg_pg(conn, message_id)
                return {"type": "reaction", "matchId": match_id, "messageId": message_id, "reactions": reactions}

        async with self._sqlite_lock:
            async with self._sqlite.execute(
                "SELECT 1 FROM chat WHERE id=? AND coalesce(match_id,'demo')=?",
                (message_id, match_id),
            ) as cur:
                if not await cur.fetchone():
                    return None
            cur = await self._sqlite.execute(
                "DELETE FROM chat_reactions WHERE message_id=? AND email=? AND emoji=?",
                (message_id, email, emoji),
            )
            if not cur.rowcount:
                await self._sqlite.execute(
                    "INSERT OR IGNORE INTO chat_reactions(message_id, email, emoji, created_at) VALUES (?,?,?,?)",
                    (message_id, email, emoji, now),
                )
            async with self._sqlite.execute(
                "SELECT emoji, COUNT(*) FROM chat_reactions WHERE message_id=? GROUP BY emoji",
                (message_id,),
            ) as rcur:
                reactions = {r[0]: int(r[1]) for r in await rcur.fetchall()}
            await self._sqlite.commit()
            return {"type": "reaction", "matchId": match_id, "messageId": message_id, "reactions": reactions}

    async def record_moderation_audit(
        self,
        match_id: str,
        email: Optional[str],
        decision: str,
        source: str,
        reason: str = "",
    ) -> None:
        now = time.time()
        try:
            if self.is_postgres:
                async with self._pg_pool.acquire() as conn:
                    await conn.execute(
                        "INSERT INTO moderation_audit(match_id, email, decision, source, reason, ts) VALUES ($1,$2,$3,$4,$5,$6)",
                        match_id,
                        email,
                        decision,
                        source,
                        reason[:120],
                        now,
                    )
            else:
                async with self._sqlite_lock:
                    await self._sqlite.execute(
                        "INSERT INTO moderation_audit(match_id, email, decision, source, reason, ts) VALUES (?,?,?,?,?,?)",
                        (match_id, email, decision, source, reason[:120], now),
                    )
                    await self._sqlite.commit()
        except Exception:
            logger.warning("Failed to persist moderation audit record")

    # ------------------------------------------------------------------
    # Push Subscriptions
    # ------------------------------------------------------------------
    async def upsert_push_subscription(
        self,
        endpoint: str,
        p256dh: str,
        auth: str,
        *,
        email: Optional[str] = None,
        match_id: str = "demo",
        user_agent: str = "",
        notify_wickets: bool = True,
        notify_innings: bool = True,
    ) -> None:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO push_subscriptions(endpoint, email, match_id, p256dh, auth, user_agent, notify_wickets, notify_innings, created_at, failures)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,0)
                    ON CONFLICT (endpoint) DO UPDATE SET
                        email=COALESCE(EXCLUDED.email, push_subscriptions.email),
                        match_id=EXCLUDED.match_id,
                        p256dh=EXCLUDED.p256dh,
                        auth=EXCLUDED.auth,
                        notify_wickets=EXCLUDED.notify_wickets,
                        notify_innings=EXCLUDED.notify_innings,
                        failures=0
                    """,
                    endpoint,
                    email,
                    match_id,
                    p256dh,
                    auth,
                    user_agent[:240],
                    notify_wickets,
                    notify_innings,
                    now,
                )
        else:
            async with self._sqlite_lock:
                await self._sqlite.execute(
                    """
                    INSERT INTO push_subscriptions(endpoint, email, match_id, p256dh, auth, user_agent, notify_wickets, notify_innings, created_at, failures)
                    VALUES (?,?,?,?,?,?,?,?,?,0)
                    ON CONFLICT(endpoint) DO UPDATE SET
                        email=COALESCE(excluded.email, push_subscriptions.email),
                        match_id=excluded.match_id,
                        p256dh=excluded.p256dh,
                        auth=excluded.auth,
                        notify_wickets=excluded.notify_wickets,
                        notify_innings=excluded.notify_innings,
                        failures=0
                    """,
                    (
                        endpoint,
                        email,
                        match_id,
                        p256dh,
                        auth,
                        user_agent[:240],
                        int(notify_wickets),
                        int(notify_innings),
                        now,
                    ),
                )
                await self._sqlite.commit()

    async def delete_push_subscription(self, endpoint: str) -> bool:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                res = await conn.execute("DELETE FROM push_subscriptions WHERE endpoint=$1", endpoint)
                return res.endswith("1")
        async with self._sqlite_lock:
            cur = await self._sqlite.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))
            await self._sqlite.commit()
            return cur.rowcount > 0

    async def list_push_subscriptions(
        self,
        match_id: str = "demo",
        *,
        event_kind: str = "wicket",
    ) -> List[Dict[str, Any]]:
        col = "notify_wickets" if event_kind == "wicket" else "notify_innings"
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    f"SELECT endpoint, p256dh, auth, failures FROM push_subscriptions WHERE match_id=$1 AND {col}=TRUE",
                    match_id,
                )
                return [dict(r) for r in rows]
        async with self._sqlite.execute(
            f"SELECT endpoint, p256dh, auth, failures FROM push_subscriptions WHERE match_id=? AND {col}=1",
            (match_id,),
        ) as cur:
            rows = await cur.fetchall()
            return [{"endpoint": r[0], "p256dh": r[1], "auth": r[2], "failures": int(r[3])} for r in rows]

    async def mark_push_result(self, endpoint: str, *, success: bool) -> None:
        now = time.time()
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                if success:
                    await conn.execute(
                        "UPDATE push_subscriptions SET last_success_at=$2, failures=0 WHERE endpoint=$1",
                        endpoint,
                        now,
                    )
                else:
                    await conn.execute(
                        "UPDATE push_subscriptions SET failures=failures+1 WHERE endpoint=$1",
                        endpoint,
                    )
                    await conn.execute(
                        "DELETE FROM push_subscriptions WHERE endpoint=$1 AND failures>=5",
                        endpoint,
                    )
        else:
            async with self._sqlite_lock:
                if success:
                    await self._sqlite.execute(
                        "UPDATE push_subscriptions SET last_success_at=?, failures=0 WHERE endpoint=?",
                        (now, endpoint),
                    )
                else:
                    await self._sqlite.execute(
                        "UPDATE push_subscriptions SET failures=failures+1 WHERE endpoint=?",
                        (endpoint,),
                    )
                    await self._sqlite.execute(
                        "DELETE FROM push_subscriptions WHERE endpoint=? AND failures>=5",
                        (endpoint,),
                    )
                await self._sqlite.commit()

    async def count_push_subscriptions(self, match_id: str = "demo") -> int:
        if self.is_postgres:
            async with self._pg_pool.acquire() as conn:
                return int(await conn.fetchval("SELECT COUNT(*) FROM push_subscriptions WHERE match_id=$1", match_id))
        async with self._sqlite.execute(
            "SELECT COUNT(*) FROM push_subscriptions WHERE match_id=?",
            (match_id,),
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0
