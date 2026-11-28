ALTER TABLE daily_words ADD COLUMN expand_ligatures INTEGER NOT NULL DEFAULT 0 CHECK (expand_ligatures IN (0, 1));
ALTER TABLE training_games ADD COLUMN expand_ligatures INTEGER NOT NULL DEFAULT 0 CHECK (expand_ligatures IN (0, 1));
