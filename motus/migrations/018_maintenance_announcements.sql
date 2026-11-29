ALTER TABLE maintenance ADD COLUMN fallback_channel_id TEXT;

CREATE TABLE maintenance_announcements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id TEXT NOT NULL,
    active INTEGER NOT NULL CHECK (active IN (0, 1)),
    ends_at INTEGER
);
