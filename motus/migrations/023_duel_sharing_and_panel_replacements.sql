CREATE TABLE duel_sharing_preferences (
    user_id TEXT PRIMARY KEY NOT NULL,
    hidden_attempts INTEGER CHECK (hidden_attempts >= 0)
);

CREATE TABLE motus_panel_replacements (
    guild_id TEXT PRIMARY KEY NOT NULL REFERENCES motus_panels (guild_id) ON DELETE CASCADE,
    channel_id TEXT NOT NULL,
    message_id TEXT NOT NULL
);
