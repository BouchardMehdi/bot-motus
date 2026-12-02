ALTER TABLE duels ADD COLUMN rematch_of INTEGER REFERENCES duels(id);
CREATE UNIQUE INDEX duels_one_active_rematch ON duels(rematch_of)
WHERE rematch_of IS NOT NULL AND status IN ('waiting', 'running');
