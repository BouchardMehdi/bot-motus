"""Votes privés sur le retrait d’une solution du dictionnaire Motus."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from aiosqlite import Connection

from . import admin_journal
from .game import normalize_word

if TYPE_CHECKING:
    from .daily import DailyService

MIN_RETIRE_VOTES = 3
_PARIS = ZoneInfo("Europe/Paris")

_REFERENCES = {
    "daily": """SELECT puzzle.solution AS word FROM daily_words AS puzzle
        JOIN daily_games AS game ON game.day_id = puzzle.id
        WHERE puzzle.id = :number AND game.user_id = :user AND puzzle.day < :today
            AND EXISTS (SELECT 1 FROM daily_attempts WHERE day_id = puzzle.id AND user_id = game.user_id)""",
    "training": """SELECT solution AS word FROM training_games
        WHERE id = :number AND user_id = :user AND status <> 'in_progress' AND attempt_count > 0""",
    "duel": """SELECT duel.solution AS word FROM duels AS duel
        JOIN duel_players AS game ON game.duel_id = duel.id
        WHERE duel.id = :number AND game.user_id = :user AND duel.status = 'finished' AND game.attempt_count > 0""",
}

# Les premières versions pouvaient garder les ligatures dans les clés déjà désaccentuées.
_PLAYED = """WITH played AS (
    SELECT game.user_id, puzzle.solution AS word, puzzle.solution_key
    FROM daily_games AS game JOIN daily_words AS puzzle ON puzzle.id = game.day_id
    WHERE puzzle.day < :today AND EXISTS (
        SELECT 1 FROM daily_attempts WHERE day_id = puzzle.id AND user_id = game.user_id
    )
    UNION ALL
    SELECT user_id, solution, solution_key FROM training_games
    WHERE status <> 'in_progress' AND attempt_count > 0
    UNION ALL
    SELECT game.user_id, duel.solution, duel.solution_key
    FROM duel_players AS game JOIN duels AS duel ON duel.id = game.duel_id
    WHERE duel.status = 'finished' AND game.attempt_count > 0
), eligible AS (
    SELECT user_id, word, replace(replace(solution_key, 'Œ', 'OE'), 'Æ', 'AE') AS key FROM played
)
"""


class WordVoteError(ValueError):
    """Un joueur ou un mot ne peut pas participer au vote demandé."""


@dataclass(frozen=True, slots=True)
class WordBallot:
    key: str
    word: str
    eligible: int
    for_removal: int
    against_removal: int
    retired: bool

    @property
    def threshold(self) -> int:
        return max(MIN_RETIRE_VOTES, self.eligible // 2 + 1)


@dataclass(frozen=True, slots=True)
class RetiredWord:
    word: str
    retired_at: datetime
    for_removal: int
    against_removal: int


_RETIRED_VOTES = """
SELECT poll.word, poll.retired_at, count(vote.user_id) FILTER (WHERE vote.retire = 1) AS proponents,
    count(vote.user_id) FILTER (WHERE vote.retire = 0) AS opponents
FROM word_polls AS poll LEFT JOIN word_votes AS vote USING (solution_key)
WHERE poll.retired_at IS NOT NULL
"""


async def retired_words(connection: Connection, *, offset: int, limit: int) -> list[RetiredWord]:
    rows = await connection.execute_fetchall(
        _RETIRED_VOTES + " GROUP BY poll.solution_key ORDER BY poll.retired_at DESC, poll.solution_key LIMIT ? OFFSET ?",
        (limit, offset),
    )
    return [RetiredWord(row["word"], datetime.fromisoformat(row["retired_at"]), row["proponents"], row["opponents"])
            for row in rows]


async def restore_word(connection: Connection, word: str, reason: str, *, actor_id: int, guild_id: int) -> str:
    key = normalize_word(word, ignore_accents=True)
    reason = " ".join(reason.split())
    if not reason or len(reason) > 250:
        raise WordVoteError("Indique un motif de 1 à 250 caractères.")
    rows = await connection.execute_fetchall(
        _RETIRED_VOTES + " AND poll.solution_key = ? GROUP BY poll.solution_key", (key,),
    )
    if not rows:
        raise WordVoteError("Ce mot ne figure pas parmi les solutions retirées par vote.")
    vote = rows[0]
    await connection.execute("DELETE FROM word_votes WHERE solution_key = ?", (key,))
    await connection.execute("DELETE FROM word_polls WHERE solution_key = ?", (key,))
    await admin_journal.record(
        connection, "Mot réintégré",
        f"{vote['word'].upper()} · Vote précédent {vote['proponents']} pour le retrait, {vote['opponents']} contre · Motif — {reason}",
        actor_id=actor_id, guild_id=guild_id,
    )
    return vote["word"]


async def retired_solution_keys(connection: Connection) -> set[str]:
    rows = await connection.execute_fetchall("SELECT solution_key FROM word_polls WHERE retired_at IS NOT NULL")
    return {row[0] for row in rows}


class WordVotes:
    def __init__(self, daily: "DailyService", *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._daily = daily
        self._database = daily.database
        self._clock = clock

    async def from_game(self, mode: str, number: int, user: int) -> WordBallot:
        async with self._database.transaction() as connection:
            now = self._clock()
            rows = await connection.execute_fetchall(
                _REFERENCES[mode], {"number": number, "user": str(user), "today": now.astimezone(_PARIS).date().isoformat()},
            )
            if not rows:
                hint = " Après minuit à Paris, retrouve la partie dans `/historique`." if mode == "daily" else ""
                raise WordVoteError(f"Le vote est réservé aux joueurs ayant proposé un essai dans une partie terminée.{hint}")
            word = rows[0]["word"]
            return await self._ballot(connection, normalize_word(word, ignore_accents=True), word, now)

    async def open_votes(self, user: int, *, page: int = 0) -> tuple[tuple[str, str], ...]:
        async with self._database.transaction() as connection:
            now = self._clock()
            current = await self._daily.current_solution_key(connection, now=now)
            rows = await connection.execute_fetchall(
                _PLAYED + """SELECT DISTINCT poll.solution_key, poll.word FROM word_polls AS poll
                JOIN eligible ON eligible.key = poll.solution_key
                WHERE eligible.user_id = :user AND poll.retired_at IS NULL AND poll.solution_key <> :current
                    AND NOT EXISTS (
                        SELECT 1 FROM weekend_words AS weekend WHERE weekend.solution_key = poll.solution_key
                        AND weekend.opens_at <= :now AND weekend.closes_at > :now
                    )
                ORDER BY poll.word COLLATE NOCASE, poll.solution_key LIMIT 25 OFFSET :offset""",
                {"today": now.astimezone(_PARIS).date().isoformat(), "user": str(user),
                 "current": current, "now": now.astimezone(UTC).isoformat(), "offset": page * 25},
            )
            return tuple((row["solution_key"], row["word"]) for row in rows)

    async def ballot(self, key: str, user: int, *, retire: bool | None = None) -> WordBallot:
        async with self._database.transaction() as connection:
            now = self._clock()
            rows = await connection.execute_fetchall(
                _PLAYED + "SELECT min(word) AS word FROM eligible WHERE key = :key AND user_id = :user",
                {"today": now.astimezone(_PARIS).date().isoformat(), "key": key, "user": str(user)},
            )
            word = rows[0]["word"]
            if word is None:
                raise WordVoteError("Seuls les joueurs ayant joué ce mot peuvent voter.")
            current = await self._daily.current_solution_key(connection, now=now)
            if key == current:
                raise WordVoteError("Ce vote est momentanément indisponible.")
            if retire is not None:
                await connection.execute(
                    "INSERT OR IGNORE INTO word_polls (solution_key, word) VALUES (?, ?)", (key, word),
                )
                await connection.execute(
                    """INSERT INTO word_votes (solution_key, user_id, retire)
                    SELECT ?, ?, ? WHERE EXISTS (
                        SELECT 1 FROM word_polls WHERE solution_key = ? AND retired_at IS NULL
                    ) ON CONFLICT (solution_key, user_id) DO UPDATE SET retire = excluded.retire""",
                    (key, str(user), retire, key),
                )
            ballot = await self._ballot(connection, key, word, now, protected_key=current)
            if retire is not None and not ballot.retired and ballot.for_removal >= ballot.threshold:
                await connection.execute("UPDATE word_polls SET retired_at = ? WHERE solution_key = ?", (now.isoformat(), key))
                await admin_journal.record(
                    connection, "Mot retiré par vote",
                    f"{ballot.word.upper()} · {ballot.for_removal} pour le retrait, {ballot.against_removal} contre "
                    f"sur {ballot.eligible} joueurs éligibles",
                )
                return WordBallot(key, ballot.word, ballot.eligible, ballot.for_removal, ballot.against_removal, True)
            return ballot

    async def _ballot(
        self, connection: Connection, key: str, word: str, now: datetime, *, protected_key: str | None = None,
    ) -> WordBallot:
        if protected_key is None:
            protected_key = await self._daily.current_solution_key(connection, now=now)
        if key == protected_key:
            raise WordVoteError("Ce vote est momentanément indisponible.")
        timestamp = now.astimezone(UTC).isoformat()
        if await connection.execute_fetchall(
            "SELECT 1 FROM weekend_words WHERE solution_key=? AND opens_at<=? AND closes_at>?",
            (key, timestamp, timestamp),
        ):
            raise WordVoteError("Ce vote est momentanément indisponible.")
        row, = await connection.execute_fetchall(
            _PLAYED + """SELECT COALESCE(poll.word, :word) AS word, poll.retired_at,
                (SELECT count(DISTINCT user_id) FROM eligible WHERE key = :key) AS electorate,
                count(vote.user_id) FILTER (WHERE vote.retire = 1) AS proponents,
                count(vote.user_id) FILTER (WHERE vote.retire = 0) AS opponents
            FROM (SELECT :key AS key) AS requested
            LEFT JOIN word_polls AS poll ON poll.solution_key = requested.key
            LEFT JOIN word_votes AS vote ON vote.solution_key = requested.key""",
            {"today": now.astimezone(_PARIS).date().isoformat(), "key": key, "word": word},
        )
        return WordBallot(key, row["word"], row["electorate"], row["proponents"], row["opponents"], row["retired_at"] is not None)
