-- OpenFlow PostgreSQL schema (idempotent; applied automatically on startup).

CREATE TABLE IF NOT EXISTS players (
    id            BIGSERIAL PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    display_name  TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin      BOOLEAN NOT NULL DEFAULT FALSE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    player_id  BIGINT NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS packs (
    pack_id      TEXT PRIMARY KEY,
    pack_version INT NOT NULL DEFAULT 1,
    sha256       TEXT NOT NULL,
    channel      TEXT NOT NULL DEFAULT 'live',
    level_count  INT NOT NULL DEFAULT 0,
    published_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS level_progress (
    player_id    BIGINT NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    pack_id      TEXT NOT NULL,
    level_idx    INT NOT NULL,
    best_moves   INT NOT NULL,
    best_strokes INT,
    is_perfect   BOOLEAN NOT NULL DEFAULT FALSE,
    solved_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (player_id, pack_id, level_idx)
);
CREATE INDEX IF NOT EXISTS idx_progress_player ON level_progress(player_id);

CREATE TABLE IF NOT EXISTS daily_state (
    player_id   BIGINT PRIMARY KEY REFERENCES players(id) ON DELETE CASCADE,
    streak      INT NOT NULL DEFAULT 0,
    best_streak INT NOT NULL DEFAULT 0,
    last_date   TEXT
);

CREATE TABLE IF NOT EXISTS weekly_completions (
    player_id    BIGINT NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    week_key     TEXT NOT NULL,
    completed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (player_id, week_key)
);

CREATE TABLE IF NOT EXISTS time_trial_runs (
    id         BIGSERIAL PRIMARY KEY,
    player_id  BIGINT NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    pack_id    TEXT NOT NULL,
    score      INT NOT NULL CHECK (score >= 0 AND score <= 200),
    duration_s INT NOT NULL CHECK (duration_s >= 30 AND duration_s <= 600),
    played_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_trial_score ON time_trial_runs(score DESC, played_at ASC);

CREATE TABLE IF NOT EXISTS achievements (
    player_id   BIGINT NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    code        TEXT NOT NULL,
    unlocked_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (player_id, code)
);

CREATE TABLE IF NOT EXISTS player_settings (
    player_id     BIGINT PRIMARY KEY REFERENCES players(id) ON DELETE CASCADE,
    settings_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS site_metrics_daily (
    day          TEXT PRIMARY KEY,
    guest_visits INT NOT NULL DEFAULT 0,
    user_visits  INT NOT NULL DEFAULT 0,
    guest_solves INT NOT NULL DEFAULT 0,
    user_solves  INT NOT NULL DEFAULT 0,
    guest_trials INT NOT NULL DEFAULT 0,
    user_trials  INT NOT NULL DEFAULT 0
);
