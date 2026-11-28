ALTER TABLE training_games ADD COLUMN allow_prefixes INTEGER NOT NULL DEFAULT 0 CHECK (allow_prefixes IN (0, 1));
