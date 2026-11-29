CREATE TABLE daily_ranking_posts (
    day TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    message_id TEXT,
    revision INTEGER NOT NULL DEFAULT 0,
    published_revision INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, guild_id)
);

CREATE INDEX daily_ranking_posts_pending ON daily_ranking_posts (day, guild_id)
WHERE published_revision < revision;
