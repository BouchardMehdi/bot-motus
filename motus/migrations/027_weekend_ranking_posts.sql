CREATE TABLE weekend_ranking_posts (
    week TEXT NOT NULL REFERENCES weekend_words(week),
    guild_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    published_revision INTEGER NOT NULL DEFAULT 0,
    final_message_id TEXT,
    PRIMARY KEY (week, guild_id)
);

CREATE INDEX weekend_ranking_posts_pending ON weekend_ranking_posts(week)
WHERE final_message_id IS NULL;
