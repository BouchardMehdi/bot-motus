CREATE TABLE daily_ranking_finals (
    day TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    message_id TEXT,
    PRIMARY KEY (day, guild_id)
);

CREATE INDEX daily_ranking_finals_pending ON daily_ranking_finals (day, guild_id)
WHERE message_id IS NULL;

UPDATE daily_ranking_posts
SET published_revision = revision - 1
WHERE published_revision < revision - 1;
