CREATE TABLE training_games (
    id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL,
    solution TEXT NOT NULL,
    solution_key TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('in_progress', 'won', 'lost', 'abandoned')),
    word_length INTEGER NOT NULL CHECK (word_length BETWEEN 4 AND 10),
    max_attempts INTEGER CHECK (max_attempts BETWEEN 1 AND 30),
    ignore_accents INTEGER NOT NULL CHECK (ignore_accents IN (0, 1)),
    difficulty TEXT NOT NULL CHECK (difficulty IN ('tous', 'courants', 'intermediaires')),
    allow_conjugated INTEGER NOT NULL CHECK (allow_conjugated IN (0, 1)),
    allow_plurals INTEGER NOT NULL CHECK (allow_plurals IN (0, 1)),
    allow_feminines INTEGER NOT NULL CHECK (allow_feminines IN (0, 1)),
    allow_proper_nouns INTEGER NOT NULL CHECK (allow_proper_nouns IN (0, 1)),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    CHECK ((status = 'in_progress') = (finished_at IS NULL))
);

CREATE UNIQUE INDEX training_one_active_game ON training_games (user_id) WHERE status = 'in_progress';
CREATE INDEX training_active_solutions ON training_games (word_length, solution_key) WHERE status = 'in_progress';
CREATE INDEX training_games_user ON training_games (user_id);

CREATE TABLE training_attempts (
    game_id INTEGER NOT NULL REFERENCES training_games (id),
    ordinal INTEGER NOT NULL CHECK (ordinal > 0),
    word TEXT NOT NULL,
    tiles TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    PRIMARY KEY (game_id, ordinal)
);
