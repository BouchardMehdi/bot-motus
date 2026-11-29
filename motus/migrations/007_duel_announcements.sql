ALTER TABLE duels ADD COLUMN announcement_pending INTEGER NOT NULL DEFAULT 0 CHECK (announcement_pending IN (0, 1));
