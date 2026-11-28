DROP INDEX duel_pending_grids;

ALTER TABLE duel_players DROP COLUMN grid_delivery;

UPDATE duels SET revision = revision + 1 WHERE status IN ('waiting', 'running');
