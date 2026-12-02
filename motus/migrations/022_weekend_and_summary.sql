CREATE TABLE weekend_words (
    week TEXT PRIMARY KEY,
    solution TEXT NOT NULL,
    solution_key TEXT NOT NULL,
    rules TEXT NOT NULL,
    opens_at TEXT NOT NULL,
    closes_at TEXT NOT NULL
);
CREATE TABLE weekend_games (
    week TEXT NOT NULL REFERENCES weekend_words(week),
    user_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('in_progress','won','lost','expired')),
    score INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (week, user_id)
);
CREATE INDEX weekend_games_user ON weekend_games(user_id, week);
CREATE TABLE weekend_attempts (
    week TEXT NOT NULL,
    user_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    word TEXT NOT NULL,
    PRIMARY KEY (week, user_id, ordinal),
    FOREIGN KEY (week, user_id) REFERENCES weekend_games(week, user_id)
);
CREATE TABLE weekend_announcements (
    week TEXT NOT NULL REFERENCES weekend_words(week),
    guild_id TEXT NOT NULL,
    PRIMARY KEY (week, guild_id)
);
CREATE TABLE weekly_summary_subscribers (
    user_id TEXT PRIMARY KEY,
    subscribed_at TEXT NOT NULL
);
CREATE TABLE weekly_summary_deliveries (
    week TEXT NOT NULL,
    user_id TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0 CHECK (delivered IN (0, 1)),
    PRIMARY KEY (week, user_id)
);
