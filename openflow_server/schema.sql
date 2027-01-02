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
CREATE INDEX IF NOT EXISTS idx_sessions_player ON sessions(player_id);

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
    level_hash   TEXT,
    best_moves   INT NOT NULL,
    best_strokes INT,
    is_perfect   BOOLEAN NOT NULL DEFAULT FALSE,
    solved_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (player_id, pack_id, level_idx)
);
ALTER TABLE level_progress ADD COLUMN IF NOT EXISTS level_hash TEXT;
DROP INDEX IF EXISTS idx_progress_player;

CREATE TABLE IF NOT EXISTS archived_solves (
    player_id    BIGINT NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    pack_id      TEXT NOT NULL,
    level_hash   TEXT NOT NULL,
    best_moves   INT NOT NULL,
    best_strokes INT,
    is_perfect   BOOLEAN NOT NULL DEFAULT FALSE,
    solved_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (player_id, pack_id, level_hash)
);
CREATE INDEX IF NOT EXISTS idx_archived_solves_player ON archived_solves(player_id);

CREATE TABLE IF NOT EXISTS player_stats (
    player_id     BIGINT PRIMARY KEY REFERENCES players(id) ON DELETE CASCADE,
    total_solved  INT NOT NULL DEFAULT 0,
    packs_touched INT NOT NULL DEFAULT 0,
    perfect_count INT NOT NULL DEFAULT 0,
    ach_count     INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_player_stats_rank
    ON player_stats(total_solved DESC, perfect_count DESC, player_id ASC);

CREATE TABLE IF NOT EXISTS daily_state (
    player_id   BIGINT PRIMARY KEY REFERENCES players(id) ON DELETE CASCADE,
    streak      INT NOT NULL DEFAULT 0,
    best_streak INT NOT NULL DEFAULT 0,
    last_date   TEXT
);
CREATE INDEX IF NOT EXISTS idx_daily_best_streak
    ON daily_state(best_streak DESC, streak DESC, player_id ASC)
    WHERE best_streak > 0;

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
CREATE INDEX IF NOT EXISTS idx_trial_player_score ON time_trial_runs(player_id, score DESC, played_at ASC);
CREATE INDEX IF NOT EXISTS idx_trial_pack_score ON time_trial_runs(pack_id, score DESC, played_at ASC);
CREATE INDEX IF NOT EXISTS idx_trial_played_at ON time_trial_runs(played_at DESC);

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

CREATE TABLE IF NOT EXISTS passkey_credentials (
    credential_id TEXT PRIMARY KEY,
    player_id     BIGINT NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    public_key    BYTEA NOT NULL,
    sign_count    INT NOT NULL DEFAULT 0,
    transports    TEXT[] NOT NULL DEFAULT '{}',
    nickname      TEXT NOT NULL DEFAULT 'Passkey',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_used_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_passkeys_player ON passkey_credentials(player_id);

CREATE TABLE IF NOT EXISTS webauthn_challenges (
    challenge_id TEXT PRIMARY KEY,
    player_id    BIGINT REFERENCES players(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,
    challenge    BYTEA NOT NULL,
    expires_at   TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_webauthn_challenges_expires ON webauthn_challenges(expires_at);
