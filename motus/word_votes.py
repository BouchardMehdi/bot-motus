"""Signalements et votes publics sur les solutions du dictionnaire Motus."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from math import ceil
from sqlite3 import Row
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from aiosqlite import Connection

from . import admin_journal
from .game import normalize_word

if TYPE_CHECKING:
    from .daily import DailyService

_PARIS = ZoneInfo("Europe/Paris")
VOTE_DURATION = 24 * 60 * 60
REMINDER_BEFORE = 2 * 60 * 60

_REFERENCES = {
    "daily": """SELECT puzzle.solution AS word FROM daily_words AS puzzle
        JOIN daily_games AS game ON game.day_id = puzzle.id
        WHERE puzzle.id = :number AND game.user_id = :user AND game.status='won'""",
    "training": """SELECT solution AS word FROM training_games
        WHERE id = :number AND user_id = :user AND status='won'""",
    "duel": """SELECT duel.solution AS word FROM duels AS duel
        JOIN duel_players AS game ON game.duel_id = duel.id
        WHERE duel.id = :number AND game.user_id = :user AND duel.status='finished' AND game.status='won'""",
    "weekend": """SELECT puzzle.solution AS word FROM weekend_words AS puzzle
        JOIN weekend_games AS game USING (week)
        WHERE puzzle.week=:number AND game.user_id=:user AND game.status='won'""",
}

_ROUNDS = """SELECT round.*, report.word, report.guild_id, report.channel_id
FROM public_word_rounds AS round JOIN public_word_reports AS report USING (solution_key)"""


class WordVoteError(ValueError):
    """Un joueur ou un mot ne peut pas participer au vote demandé."""


@dataclass(frozen=True, slots=True)
class VotePublications:
    opening: list[Row]
    reminder: list[Row]
    result: list[Row]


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


async def excluded_solution_keys(connection: Connection) -> set[str]:
    rows = await connection.execute_fetchall(
        """SELECT solution_key FROM word_polls WHERE retired_at IS NOT NULL
        UNION SELECT solution_key FROM public_word_rounds WHERE result IS NULL OR result_posted = 0""",
    )
    return {row[0] for row in rows}


class WordVotes:
    def __init__(self, daily: "DailyService", *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.database = daily.database
        self._clock = clock

    async def report(self, mode: str, number: int | date, user: int, *, guild: int, channel: int) -> int:
        async with self.database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            rows = await connection.execute_fetchall(
                _REFERENCES[mode], {"number": number.isoformat() if isinstance(number, date) else number, "user": str(user)},
            )
            if not rows:
                raise WordVoteError("Tu dois avoir trouvé le mot. Pour un duel, attends aussi la fin de la partie.")
            word = rows[0]["word"]
            key = normalize_word(word, ignore_accents=True)
            if await connection.execute_fetchall(
                """SELECT 1 FROM public_word_reports WHERE solution_key=?
                UNION SELECT 1 FROM word_polls WHERE solution_key=? AND retired_at IS NOT NULL""", (key, key),
            ):
                raise WordVoteError("Ce mot a déjà été signalé.")
            today = now.astimezone(_PARIS).date()
            protected = await connection.execute_fetchall(
                """SELECT 1 FROM daily_words WHERE day=?
                    AND replace(replace(solution_key, 'Œ', 'OE'), 'Æ', 'AE')=?""", (today.isoformat(), key),
            )
            available_at = datetime.combine(today + timedelta(days=1), time.min, _PARIS) if protected else now
            deadlines = await connection.execute_fetchall(
                """SELECT closes_at AS deadline FROM weekend_words WHERE solution_key=:key AND closes_at>:now
                UNION ALL SELECT expires_at FROM duels WHERE status='running' AND expires_at>:now
                    AND replace(replace(solution_key, 'Œ', 'OE'), 'Æ', 'AE')=:key""",
                {"key": key, "now": now.isoformat()},
            )
            for row in deadlines:
                available_at = max(available_at, datetime.fromisoformat(row["deadline"]))
            available = ceil(available_at.timestamp()) if available_at > now else int(now.timestamp())
            await connection.execute(
                "INSERT INTO public_word_reports VALUES (?, ?, ?, ?)", (key, word, str(guild), str(channel)),
            )
            await connection.execute(
                "INSERT INTO public_word_rounds (solution_key, available_at) VALUES (?, ?)", (key, available),
            )
            return available

    def deadline(self) -> int:
        return int(self._clock().timestamp()) + VOTE_DURATION

    async def open_votes(self, guild: int, *, page: int = 0) -> list[Row]:
        async with self.database.connect() as connection:
            return await connection.execute_fetchall(
                _ROUNDS + """ WHERE report.guild_id=? AND round.closes_at>? AND round.result IS NULL
                ORDER BY round.closes_at, round.id LIMIT 15 OFFSET ?""",
                (str(guild), int(self._clock().timestamp()), page * 15),
            )

    async def vote(self, number: int, guild: int, user: int, *, retire: bool) -> None:
        async with self.database.transaction() as connection:
            rows = await connection.execute_fetchall(
                _ROUNDS + " WHERE round.id=? AND report.guild_id=? AND round.closes_at>? AND round.result IS NULL",
                (number, str(guild), int(self._clock().timestamp())),
            )
            if not rows:
                raise WordVoteError("Ce vote est terminé ou indisponible sur ce serveur.")
            await connection.execute(
                """INSERT INTO public_word_ballots VALUES (?, ?, ?)
                ON CONFLICT(round_id, user_id) DO UPDATE SET retire=excluded.retire""", (number, str(user), retire),
            )

    async def pending(self) -> VotePublications:
        async with self.database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            timestamp = int(now.timestamp())
            closing = await connection.execute_fetchall(
                _ROUNDS + " WHERE round.result IS NULL AND round.closes_at<=? ORDER BY round.id", (timestamp,),
            )
            for row in closing:
                await self._close(connection, row, now)
            results = await connection.execute_fetchall(
                """SELECT round.*, report.word, report.guild_id, report.channel_id,
                    count(ballot.user_id) FILTER (WHERE ballot.retire=1) AS proponents,
                    count(ballot.user_id) FILTER (WHERE ballot.retire=0) AS opponents
                FROM public_word_rounds AS round JOIN public_word_reports AS report USING (solution_key)
                LEFT JOIN public_word_ballots AS ballot ON ballot.round_id=round.id
                WHERE round.result IS NOT NULL AND round.result_posted=0 GROUP BY round.id ORDER BY round.id LIMIT 25""",
            )
            reminders = await connection.execute_fetchall(
                _ROUNDS + """ WHERE round.result IS NULL AND round.reminded=0
                AND round.closes_at>? AND round.closes_at<=? ORDER BY round.closes_at, round.id LIMIT 25""",
                (timestamp, timestamp + REMINDER_BEFORE),
            )
            openings = await connection.execute_fetchall(
                _ROUNDS + """ WHERE round.message_id IS NULL AND round.result IS NULL AND round.available_at<=?
                AND NOT EXISTS (
                    SELECT 1 FROM public_word_rounds AS previous WHERE previous.solution_key=round.solution_key
                        AND previous.id<round.id AND previous.result_posted=0
                ) ORDER BY round.available_at, round.id LIMIT 25""", (timestamp,),
            )
        return VotePublications(openings, reminders, results)

    async def _close(self, connection: Connection, row: Row, now: datetime) -> None:
        counts, = await connection.execute_fetchall(
            """SELECT count(*) FILTER (WHERE retire=1), count(*) FILTER (WHERE retire=0)
            FROM public_word_ballots WHERE round_id=?""", (row["id"],),
        )
        supporters, opponents = counts
        if supporters > opponents:
            result = "retired"
            key = row["solution_key"]
            await connection.execute(
                """INSERT INTO word_polls (solution_key, word, retired_at) VALUES (?, ?, ?)
                ON CONFLICT(solution_key) DO UPDATE SET retired_at=excluded.retired_at""",
                (key, row["word"], now.isoformat()),
            )
            await connection.execute("DELETE FROM word_votes WHERE solution_key=?", (key,))
            await connection.execute(
                """INSERT INTO word_votes (solution_key, user_id, retire)
                SELECT ?, user_id, retire FROM public_word_ballots WHERE round_id=?""", (key, row["id"]),
            )
            await admin_journal.record(
                connection, "Mot retiré par vote",
                f"{row['word'].upper()} · {supporters} pour le retrait, {opponents} contre", guild_id=row["guild_id"],
            )
        elif supporters < opponents:
            result = "kept"
        elif supporters:
            result = "tie"
            await connection.execute(
                "INSERT INTO public_word_rounds (solution_key, available_at) VALUES (?, ?)",
                (row["solution_key"], int(now.timestamp())),
            )
        else:
            result = "empty"
        await connection.execute("UPDATE public_word_rounds SET result=? WHERE id=?", (result, row["id"]))

    async def mark_open(self, number: int, message: int, deadline: int) -> None:
        async with self.database.transaction() as connection:
            await connection.execute(
                "UPDATE public_word_rounds SET message_id=?, closes_at=? WHERE id=? AND message_id IS NULL",
                (str(message), deadline, number),
            )

    async def mark_reminded(self, number: int) -> None:
        async with self.database.transaction() as connection:
            await connection.execute("UPDATE public_word_rounds SET reminded=1 WHERE id=?", (number,))

    async def mark_result(self, number: int) -> None:
        async with self.database.transaction() as connection:
            await connection.execute("UPDATE public_word_rounds SET result_posted=1 WHERE id=?", (number,))
