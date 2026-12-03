CREATE TABLE public_word_reports (
    solution_key TEXT PRIMARY KEY NOT NULL,
    word TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    channel_id TEXT NOT NULL
);

CREATE TABLE public_word_rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    solution_key TEXT NOT NULL REFERENCES public_word_reports(solution_key),
    available_at INTEGER NOT NULL,
    message_id TEXT,
    closes_at INTEGER,
    reminded INTEGER NOT NULL DEFAULT 0,
    result TEXT CHECK (result IN ('retired', 'kept', 'tie', 'empty')),
    result_posted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX public_word_rounds_pending ON public_word_rounds(solution_key)
WHERE result IS NULL OR result_posted = 0;

CREATE TABLE public_word_ballots (
    round_id INTEGER NOT NULL REFERENCES public_word_rounds(id),
    user_id TEXT NOT NULL,
    retire INTEGER NOT NULL CHECK (retire IN (0, 1)),
    PRIMARY KEY (round_id, user_id)
);
