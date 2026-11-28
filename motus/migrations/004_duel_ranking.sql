ALTER TABLE duel_players ADD COLUMN best_correct INTEGER NOT NULL DEFAULT 0;
ALTER TABLE duel_players ADD COLUMN best_present INTEGER NOT NULL DEFAULT 0;

WITH scores AS (
    SELECT duel_id, user_id, ordinal,
        (length(tiles) - length(replace(tiles, 'correct', ''))) / length('correct') AS correct,
        (length(tiles) - length(replace(tiles, 'present', ''))) / length('present') AS present
    FROM duel_attempts
), best AS (
    SELECT duel_id, user_id, correct, present, ROW_NUMBER() OVER (
        PARTITION BY duel_id, user_id ORDER BY correct DESC, present DESC, ordinal
    ) AS position
    FROM scores
)
UPDATE duel_players AS player
SET best_correct = best.correct, best_present = best.present
FROM best
WHERE player.duel_id = best.duel_id AND player.user_id = best.user_id AND best.position = 1;

CREATE VIEW duel_ranks AS
SELECT duel_id, user_id, ROW_NUMBER() OVER (
    PARTITION BY duel_id
    ORDER BY
        (status <> 'won'),
        CASE WHEN status <> 'won' THEN best_correct END DESC,
        CASE WHEN status <> 'won' THEN best_present END DESC,
        (attempt_count = 0),
        attempt_count, finished_at, length(user_id), user_id
) AS position
FROM duel_players;

UPDATE duel_players AS player
SET rank = ranking.position
FROM duel_ranks AS ranking JOIN duels AS duel ON duel.id = ranking.duel_id
WHERE duel.status = 'finished' AND player.duel_id = ranking.duel_id AND player.user_id = ranking.user_id;

UPDATE duels SET revision = revision + 1
WHERE status = 'finished' AND EXISTS (
    SELECT 1 FROM duel_players WHERE duel_id = duels.id AND status <> 'won'
);
