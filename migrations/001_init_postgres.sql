-- Krikbuzz Live — PostgreSQL Schema Migration 001 (idempotent)

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    email TEXT PRIMARY KEY,
    user_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    password_algo TEXT NOT NULL DEFAULT 'argon2id',
    salt BYTEA,
    role TEXT NOT NULL DEFAULT 'fan' CHECK (role IN ('fan', 'admin')),
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    email TEXT NOT NULL REFERENCES users(email) ON DELETE CASCADE,
    created_at DOUBLE PRECISION NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL,
    revoked_at DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS idx_sessions_email ON sessions(email);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS login_attempts (
    id BIGSERIAL PRIMARY KEY,
    bucket_key TEXT NOT NULL,
    attempted_at DOUBLE PRECISION NOT NULL,
    success BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_login_attempts_key_ts ON login_attempts(bucket_key, attempted_at);

CREATE TABLE IF NOT EXISTS matches (
    match_id TEXT PRIMARY KEY,
    format TEXT NOT NULL DEFAULT 'T20',
    title TEXT NOT NULL DEFAULT 'India vs Australia',
    status TEXT NOT NULL DEFAULT 'live',
    current_seq BIGINT NOT NULL DEFAULT 0,
    current_innings INTEGER NOT NULL DEFAULT 1,
    current_over INTEGER NOT NULL DEFAULT 1,
    over_locked BOOLEAN NOT NULL DEFAULT FALSE,
    last_ball_ts DOUBLE PRECISION,
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS balls (
    match_id TEXT NOT NULL DEFAULT 'demo',
    seq BIGINT NOT NULL,
    innings INTEGER NOT NULL,
    ov INTEGER NOT NULL,
    data JSONB NOT NULL,
    commentary_source TEXT NOT NULL DEFAULT 'fallback',
    ts DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (match_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_balls_match_innings_ov ON balls(match_id, innings, ov);
CREATE INDEX IF NOT EXISTS idx_balls_match_ts ON balls(match_id, ts);

CREATE TABLE IF NOT EXISTS innings_summaries (
    match_id TEXT NOT NULL DEFAULT 'demo',
    innings INTEGER NOT NULL,
    team TEXT NOT NULL,
    summary_json JSONB NOT NULL,
    source TEXT NOT NULL DEFAULT 'fallback',
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (match_id, innings)
);

CREATE TABLE IF NOT EXISTS over_finalizations (
    match_id TEXT NOT NULL DEFAULT 'demo',
    innings INTEGER NOT NULL,
    ov INTEGER NOT NULL,
    over_runs INTEGER NOT NULL,
    finalized_seq BIGINT NOT NULL,
    finalized_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (match_id, innings, ov)
);

CREATE TABLE IF NOT EXISTS picks (
    match_id TEXT NOT NULL DEFAULT 'demo',
    email TEXT NOT NULL REFERENCES users(email) ON DELETE CASCADE,
    innings INTEGER NOT NULL,
    ov INTEGER NOT NULL,
    bucket TEXT NOT NULL CHECK (bucket IN ('0-5', '6-10', '11+')),
    points INTEGER,
    actual_runs INTEGER,
    created_at DOUBLE PRECISION NOT NULL,
    scored_at DOUBLE PRECISION,
    PRIMARY KEY (match_id, email, innings, ov)
);
CREATE INDEX IF NOT EXISTS idx_picks_match_innings_ov ON picks(match_id, innings, ov);
CREATE INDEX IF NOT EXISTS idx_picks_email ON picks(email, created_at DESC);

CREATE TABLE IF NOT EXISTS chat (
    id BIGSERIAL PRIMARY KEY,
    match_id TEXT NOT NULL DEFAULT 'demo',
    email TEXT NOT NULL REFERENCES users(email) ON DELETE CASCADE,
    user_name TEXT NOT NULL,
    text TEXT NOT NULL,
    client_msg_id TEXT,
    moderation_status TEXT NOT NULL DEFAULT 'allow',
    moderation_source TEXT NOT NULL DEFAULT 'local',
    ts DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_match_id ON chat(match_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_chat_email_ts ON chat(email, ts);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_dedup ON chat(match_id, email, client_msg_id)
    WHERE client_msg_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS chat_reactions (
    message_id BIGINT NOT NULL REFERENCES chat(id) ON DELETE CASCADE,
    email TEXT NOT NULL REFERENCES users(email) ON DELETE CASCADE,
    emoji TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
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
    notify_wickets BOOLEAN NOT NULL DEFAULT TRUE,
    notify_innings BOOLEAN NOT NULL DEFAULT TRUE,
    created_at DOUBLE PRECISION NOT NULL,
    last_success_at DOUBLE PRECISION,
    failures INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_push_match ON push_subscriptions(match_id);

CREATE TABLE IF NOT EXISTS moderation_audit (
    id BIGSERIAL PRIMARY KEY,
    match_id TEXT NOT NULL DEFAULT 'demo',
    email TEXT,
    decision TEXT NOT NULL,
    source TEXT NOT NULL,
    reason TEXT,
    ts DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mod_audit_ts ON moderation_audit(ts DESC);
