CREATE TABLE weekly_ranking_posts (
    week_start TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    message_id TEXT,
    PRIMARY KEY (week_start, guild_id)
);

CREATE INDEX weekly_ranking_posts_pending ON weekly_ranking_posts (week_start, guild_id) WHERE message_id IS NULL;
