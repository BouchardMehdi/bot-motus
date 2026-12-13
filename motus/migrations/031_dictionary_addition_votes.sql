CREATE TABLE public_word_additions (
    id INTEGER PRIMARY KEY,
    solution_key TEXT NOT NULL,
    word TEXT NOT NULL,
    category TEXT NOT NULL,
    lemma TEXT NOT NULL,
    gender TEXT NOT NULL CHECK (gender IN ('', 'm', 'f')),
    grammatical_number TEXT NOT NULL CHECK (grammatical_number IN ('', 's', 'p')),
    guild_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    accepted_at TEXT
);
CREATE INDEX public_word_additions_key ON public_word_additions(solution_key);

ALTER TABLE public_word_ballots RENAME TO old_public_word_ballots;
ALTER TABLE public_word_rounds RENAME TO old_public_word_rounds;

CREATE TABLE public_word_rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    solution_key TEXT REFERENCES public_word_reports(solution_key),
    addition_id INTEGER UNIQUE REFERENCES public_word_additions(id),
    available_at INTEGER NOT NULL,
    message_id TEXT,
    closes_at INTEGER,
    reminded INTEGER NOT NULL DEFAULT 0,
    result TEXT CHECK (result IN ('retired', 'kept', 'tie', 'empty', 'added', 'rejected')),
    result_posted INTEGER NOT NULL DEFAULT 0,
    CHECK ((solution_key IS NULL) != (addition_id IS NULL))
);

INSERT INTO public_word_rounds (id, solution_key, available_at, message_id, closes_at, reminded, result, result_posted)
SELECT id, solution_key, available_at, message_id, closes_at, reminded, result, result_posted
FROM old_public_word_rounds;

CREATE TABLE public_word_ballots (
    round_id INTEGER NOT NULL REFERENCES public_word_rounds(id),
    user_id TEXT NOT NULL,
    support INTEGER NOT NULL CHECK (support IN (0, 1)),
    PRIMARY KEY (round_id, user_id)
);

INSERT INTO public_word_ballots (round_id, user_id, support)
SELECT round_id, user_id, retire FROM old_public_word_ballots;
DROP TABLE old_public_word_ballots;
DROP TABLE old_public_word_rounds;

CREATE INDEX public_word_rounds_pending ON public_word_rounds(solution_key)
WHERE result IS NULL OR result_posted = 0;
