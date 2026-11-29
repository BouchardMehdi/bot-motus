ALTER TABLE duel_players ADD COLUMN grid_delivery TEXT NOT NULL DEFAULT 'none'
    CHECK (grid_delivery IN ('none', 'subscribed', 'pending', 'sent', 'unavailable'));

CREATE INDEX duel_pending_grids ON duel_players (duel_id, user_id) WHERE grid_delivery = 'pending';

UPDATE duels SET revision = revision + 1 WHERE status = 'waiting';
