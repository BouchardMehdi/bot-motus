CREATE TABLE duels (
    id INTEGER PRIMARY KEY,
    guild_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    message_id TEXT,
    owner_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('waiting', 'running', 'finished', 'cancelled', 'expired')),
    options TEXT NOT NULL,
    solution TEXT,
    solution_key TEXT,
    expires_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    reveal_after TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    published_revision INTEGER NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX duels_one_lobby_per_owner ON duels (guild_id, owner_id) WHERE status = 'waiting';
CREATE INDEX duels_active_deadline ON duels (expires_at) WHERE status IN ('waiting', 'running');
CREATE INDEX duels_active_solution ON duels (solution_key) WHERE status = 'running';

CREATE TABLE duel_players (
    duel_id INTEGER NOT NULL REFERENCES duels (id),
    user_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress', 'won', 'lost', 'abandoned', 'expired')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    finished_at TEXT,
    rank INTEGER,
    PRIMARY KEY (duel_id, user_id)
);

CREATE INDEX duel_players_user ON duel_players (user_id);

CREATE TABLE duel_attempts (
    duel_id INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL CHECK (ordinal > 0),
    word TEXT NOT NULL,
    tiles TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    PRIMARY KEY (duel_id, user_id, ordinal),
    FOREIGN KEY (duel_id, user_id) REFERENCES duel_players (duel_id, user_id)
);
