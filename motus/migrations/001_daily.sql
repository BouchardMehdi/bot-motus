CREATE TABLE daily_words (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL UNIQUE,
    solution TEXT NOT NULL,
    solution_key TEXT NOT NULL,
    cycle INTEGER NOT NULL CHECK (cycle > 0),
    word_length INTEGER NOT NULL CHECK (word_length > 0),
    max_attempts INTEGER NOT NULL CHECK (max_attempts > 0),
    ignore_accents INTEGER NOT NULL CHECK (ignore_accents IN (0, 1)),
    expires_at TEXT NOT NULL,
    UNIQUE (cycle, solution_key)
);

CREATE TABLE daily_games (
    day_id INTEGER NOT NULL REFERENCES daily_words (id),
    user_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('in_progress', 'won', 'lost', 'expired')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    rank INTEGER NOT NULL, 
    gameDuration TEXT NOT NULL 
    PRIMARY KEY (day_id, user_id),
    CHECK ((status = 'in_progress') = (finished_at IS NULL))
);

CREATE INDEX daily_games_active ON daily_games (day_id) WHERE status = 'in_progress';

CREATE TABLE daily_attempts (
    day_id INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL CHECK (ordinal > 0),
    word TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    PRIMARY KEY (day_id, user_id, ordinal),
    FOREIGN KEY (day_id, user_id) REFERENCES daily_games (day_id, user_id)
);
