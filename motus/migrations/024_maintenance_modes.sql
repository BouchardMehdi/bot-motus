CREATE TABLE maintenance_modes (
    mode TEXT PRIMARY KEY NOT NULL CHECK (mode IN ('quotidien', 'entrainement', 'duel', 'weekend')),
    ends_at INTEGER,
    fallback_channel_id TEXT
);

INSERT INTO maintenance_modes (mode, ends_at, fallback_channel_id)
SELECT modes.mode, maintenance.ends_at, maintenance.fallback_channel_id
FROM maintenance
CROSS JOIN (
    SELECT 'quotidien' AS mode UNION ALL SELECT 'entrainement' UNION ALL SELECT 'duel' UNION ALL SELECT 'weekend'
) AS modes
WHERE maintenance.active = 1;

DROP TABLE maintenance;

ALTER TABLE maintenance_announcements
ADD COLUMN modes TEXT NOT NULL DEFAULT '["quotidien","entrainement","duel","weekend"]';
