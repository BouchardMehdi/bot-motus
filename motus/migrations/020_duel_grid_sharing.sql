ALTER TABLE duel_players ADD COLUMN share_hidden_attempts INTEGER CHECK (share_hidden_attempts >= 0);
UPDATE duel_players SET share_hidden_attempts = 0;
