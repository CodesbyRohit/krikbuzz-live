-- Krikbuzz Live — SQLite Schema Migration 002 (idempotent, WAL mode)
-- Preserves compatibility with legacy baseline match.db tables.

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    email TEXT PRIMARY KEY,
    name TEXT,
    salt BLOB,
    password BLOB,
    role TEXT NOT NULL DEFAULT 'fan'
);

CREATE TABLE IF NOT EXISTS sessions (
    hash TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    expires REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS login_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket_key TEXT NOT NULL,
    attempted_at REAL NOT NULL,
    success INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_login_attempts_key_ts ON login_attempts(bucket_key, attempted_at);

CREATE TABLE IF NOT EXISTS matches (
    match_id TEXT PRIMARY KEY,
    format TEXT NOT NULL DEFAULT 'T20',
    title TEXT NOT NULL DEFAULT 'India vs Australia',
    status TEXT NOT NULL DEFAULT 'live',
    current_seq INTEGER NOT NULL DEFAULT 0,
    current_innings INTEGER NOT NULL DEFAULT 1,
    current_over INTEGER NOT NULL DEFAULT 1,
    over_locked INTEGER NOT NULL DEFAULT 0,
    last_ball_ts REAL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS balls (
    seq INTEGER PRIMARY KEY,
    innings INTEGER,
    ov INTEGER,
    data TEXT
);
CREATE INDEX IF NOT EXISTS by_over ON balls(innings, ov);

CREATE TABLE IF NOT EXISTS innings_summaries (
    match_id TEXT NOT NULL DEFAULT 'demo',
    innings INTEGER NOT NULL,
    team TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'fallback',
    created_at REAL NOT NULL,
    PRIMARY KEY (match_id, innings)
);

CREATE TABLE IF NOT EXISTS over_finalizations (
    match_id TEXT NOT NULL DEFAULT 'demo',
    innings INTEGER NOT NULL,
    ov INTEGER NOT NULL,
    over_runs INTEGER NOT NULL,
    finalized_seq INTEGER NOT NULL,
    finalized_at REAL NOT NULL,
    PRIMARY KEY (match_id, innings, ov)
);

CREATE TABLE IF NOT EXISTS picks (
    email TEXT,
    innings INTEGER,
    ov INTEGER,
    bucket TEXT,
    points INTEGER,
    PRIMARY KEY (email, innings, ov)
);

CREATE TABLE IF NOT EXISTS chat (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT,
    name TEXT,
    text TEXT,
    ts REAL
);
CREATE INDEX IF NOT EXISTS recent ON chat(email, ts);

CREATE TABLE IF NOT EXISTS chat_reactions (
    message_id INTEGER NOT NULL,
    email TEXT NOT NULL,
    emoji TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (message_id, email, emoji)
);
CREATE INDEX IF NOT EXISTS idx_reactions_msg ON chat_reactions(message_id);

CREATE TABLE IF NOT EXISTS push_subscriptions (
    endpoint TEXT PRIMARY KEY,
    email TEXT,
    match_id TEXT NOT NULL DEFAULT 'demo',
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    user_agent TEXT,
    notify_wickets INTEGER NOT NULL DEFAULT 1,
    notify_innings INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    last_success_at REAL,
    failures INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_push_match ON push_subscriptions(match_id);

CREATE TABLE IF NOT EXISTS moderation_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id TEXT NOT NULL DEFAULT 'demo',
    email TEXT,
    decision TEXT NOT NULL,
    source TEXT NOT NULL,
    reason TEXT,
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mod_audit_ts ON moderation_audit(ts DESC);
