CREATE TABLE admin_journal (
    id INTEGER PRIMARY KEY,
    created_at INTEGER NOT NULL,
    guild_id TEXT,
    actor_id TEXT,
    action TEXT NOT NULL,
    detail TEXT NOT NULL
);

CREATE TABLE maintenance_schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    starts_at INTEGER NOT NULL,
    ends_at INTEGER NOT NULL CHECK (ends_at > starts_at),
    modes TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    author_id TEXT NOT NULL
);
CREATE INDEX maintenance_schedules_by_start ON maintenance_schedules(starts_at, id);

CREATE TABLE announcement_failures (
    kind TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    event TEXT NOT NULL,
    status INTEGER NOT NULL,
    failed_at INTEGER NOT NULL,
    PRIMARY KEY (kind, channel_id, event)
);
