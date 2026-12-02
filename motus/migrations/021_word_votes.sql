CREATE TABLE word_polls (
    solution_key TEXT PRIMARY KEY,
    word TEXT NOT NULL,
    retired_at TEXT
);
CREATE TABLE word_votes (
    solution_key TEXT NOT NULL REFERENCES word_polls(solution_key),
    user_id TEXT NOT NULL,
    retire INTEGER NOT NULL CHECK (retire IN (0, 1)),
    PRIMARY KEY (solution_key, user_id)
);
