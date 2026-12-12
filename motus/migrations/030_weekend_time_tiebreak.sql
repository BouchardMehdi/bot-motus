ALTER TABLE weekend_words ADD COLUMN rank_by_time INTEGER NOT NULL DEFAULT 1 CHECK (rank_by_time IN (0, 1));

UPDATE weekend_words SET rank_by_time = 0 WHERE julianday(closes_at) <= julianday('now');

UPDATE weekend_ranking_posts SET revision = revision + 1
WHERE week IN (SELECT week FROM weekend_words WHERE rank_by_time = 1)
  AND EXISTS (
    SELECT 1 FROM weekend_games WHERE week = weekend_ranking_posts.week AND status = 'won'
  );
