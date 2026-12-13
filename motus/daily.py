"""Parties du mot du jour, communes à tous les serveurs Discord."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from secrets import choice
from sqlite3 import Row
from zoneinfo import ZoneInfo

from aiosqlite import Connection

from .database import Database
from .game import DAILY_RULES, Attempt, Game, GameRules, GameStatus, normalize_word
from .lexicon import Lexicon
from .weekend import weekend_keys
from .word_votes import excluded_solution_keys
from . import maintenance

PARIS = ZoneInfo("Europe/Paris")


class DailyGameError(ValueError):
    """Une interaction ne correspond plus à la partie quotidienne."""


@dataclass(frozen=True, slots=True)
class DailyBoard:
    number: int
    day: date
    rules: GameRules
    status: GameStatus
    attempts: tuple[Attempt, ...]
    solution: str | None = None


class DailyService:
    def __init__(
        self,
        database: Database,
        lexicon: Lexicon,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.database = database
        self.lexicon = lexicon
        self._validators = {expand: lexicon.daily_validator(expand_ligatures=expand) for expand in (False, True)}
        self._clock = clock
        self._solutions = {
            normalize_word(word, ignore_accents=DAILY_RULES.ignore_accents): word
            for word in lexicon.daily_solutions()
        }
        if not self._solutions:
            raise ValueError("Le lexique ne contient aucune solution quotidienne.")

    async def open(self, user_id: int, *, expected_day: date | None = None) -> DailyBoard:
        async with self.database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            day = self._day(now, expected_day)
            puzzle = await self._puzzle(connection, day)
            player = str(user_id)
            if await maintenance.is_active(connection, maintenance.Mode.DAILY):
                existing = await connection.execute_fetchall(
                    "SELECT 1 FROM daily_games WHERE day_id = ? AND user_id = ?", (puzzle["id"], player),
                )
                if not existing:
                    raise DailyGameError(maintenance.message(maintenance.Mode.DAILY))
            await connection.execute(
                """INSERT INTO daily_games (day_id, user_id, status, started_at)
                VALUES (?, ?, 'in_progress', ?) ON CONFLICT (day_id, user_id) DO NOTHING""",
                (puzzle["id"], player, now.isoformat()),
            )
            game = await self._game(connection, puzzle, player)
            return self._board(puzzle, day, game)

    async def play(
        self, user_id: int, word: str, *, day: date, attempts_seen: int,
        guild_id: int | None = None, channel_id: int | None = None,
    ) -> DailyBoard:
        async with self.database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            self._day(now, day)
            puzzle = await self._puzzle(connection, day)
            player = str(user_id)
            game = await self._game(connection, puzzle, player)
            if len(game.attempts) != attempts_seen:
                raise DailyGameError("Ta grille a changé. Relance `/motus` pour la reprendre.")

            # Une solution déjà réservée reste jouable après une mise à jour du lexique.
            validator = self._validators[game.rules.expand_ligatures]
            attempt = game.play(word, is_allowed=lambda key: key == puzzle["solution_key"] or validator(key))
            timestamp = now.isoformat()
            await connection.execute(
                """INSERT INTO daily_attempts (day_id, user_id, ordinal, word, submitted_at)
                VALUES (?, ?, ?, ?, ?)""",
                (puzzle["id"], player, attempts_seen + 1, attempt.word, timestamp),
            )
            finished = game.status is not GameStatus.IN_PROGRESS
            if attempts_seen == 0 or finished:
                await connection.execute(
                    """UPDATE daily_games SET status = ?, finished_at = ?, first_attempt_at = COALESCE(first_attempt_at, ?)
                    WHERE day_id = ? AND user_id = ?""",
                    (
                        game.status.value, timestamp if finished else None, timestamp if attempts_seen == 0 else None,
                        puzzle["id"], player,
                    ),
                )
            if attempts_seen == 0 or finished:
                await connection.execute(
                    """INSERT OR IGNORE INTO daily_ranking_posts (day, guild_id, channel_id)
                    SELECT ?, guild_id, channel_id FROM motus_panels""",
                    (day.isoformat(),),
                )
                if guild_id is not None and channel_id is not None:
                    guild = str(guild_id)
                    await connection.execute(
                        """INSERT INTO daily_ranking_posts (day, guild_id, channel_id)
                        VALUES (?, ?, COALESCE((SELECT channel_id FROM motus_panels WHERE guild_id = ?), ?))
                        ON CONFLICT (day, guild_id) DO NOTHING""",
                        (day.isoformat(), guild, guild, str(channel_id)),
                    )
            if finished:
                await connection.execute(
                    "UPDATE daily_ranking_posts SET revision = revision + 1 WHERE day = ?", (day.isoformat(),),
                )
            return self._board(puzzle, day, game)

    def _day(self, now: datetime, expected_day: date | None) -> date:
        day = now.astimezone(PARIS).date()
        if expected_day is not None and day != expected_day:
            raise DailyGameError("Le mot du jour a changé. Relance `/motus` pour jouer.")
        return day

    async def current_solution_key(self, connection: Connection, *, now: datetime) -> str:
        """Réserve le mot du jour dans la transaction qui prépare un autre mode."""
        puzzle = await self._puzzle(connection, self._day(now, None))
        return normalize_word(puzzle["solution_key"], ignore_accents=True)

    async def _puzzle(self, connection: Connection, day: date) -> Row:
        rows = await connection.execute_fetchall("SELECT * FROM daily_words WHERE day = ?", (day.isoformat(),))
        if rows:
            return rows[0]

        await connection.execute(
            """UPDATE daily_games SET status = 'expired', finished_at = (
                SELECT expires_at FROM daily_words WHERE id = daily_games.day_id
            ) WHERE status = 'in_progress' AND day_id IN (SELECT id FROM daily_words WHERE day < ?)""",
            (day.isoformat(),),
        )

        cycle = (await connection.execute_fetchall("SELECT COALESCE(MAX(cycle), 1) FROM daily_words"))[0][0]
        used = await connection.execute_fetchall("SELECT solution_key FROM daily_words WHERE cycle = ?", (cycle,))
        candidates = self._solutions.keys() - await excluded_solution_keys(connection) - await weekend_keys(connection, day)
        if not candidates:
            raise DailyGameError("Le lexique ne contient plus de solution pour le mot du jour.")
        available = candidates - {normalize_word(row["solution_key"], ignore_accents=True) for row in used}
        if not available:
            cycle += 1
            available = candidates

        reserved_solutions = await connection.execute_fetchall(
            """SELECT solution_key FROM training_games WHERE status = 'in_progress'
            UNION SELECT solution_key FROM duels WHERE expires_at > ? AND status IN ('running', 'finished')""",
            (datetime.combine(day, time.min, PARIS).astimezone(UTC).isoformat(),),
        )
        unreserved = available - {normalize_word(row["solution_key"], ignore_accents=True) for row in reserved_solutions}
        key = choice(sorted(unreserved or available))
        expires = datetime.combine(day + timedelta(days=1), time.min, PARIS).astimezone(UTC)
        return (await connection.execute_fetchall(
            """INSERT INTO daily_words (day, solution, solution_key, cycle, word_length, max_attempts,
                ignore_accents, expires_at, expand_ligatures) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
            (day.isoformat(), self._solutions[key], key, cycle, DAILY_RULES.word_length,
             DAILY_RULES.max_attempts, int(DAILY_RULES.ignore_accents), expires.isoformat(), DAILY_RULES.expand_ligatures),
        ))[0]

    async def _game(self, connection: Connection, puzzle: Row, player: str) -> Game:
        keys = (puzzle["id"], player)
        rows = await connection.execute_fetchall(
            "SELECT status FROM daily_games WHERE day_id = ? AND user_id = ?", keys,
        )
        if not rows:
            raise DailyGameError("Ouvre ta partie avec `/motus` avant de proposer un mot.")

        attempts = await connection.execute_fetchall(
            "SELECT word FROM daily_attempts WHERE day_id = ? AND user_id = ? ORDER BY ordinal", keys,
        )
        rules = GameRules(puzzle["word_length"], puzzle["max_attempts"], bool(puzzle["ignore_accents"]),
                          bool(puzzle["expand_ligatures"]))
        return Game.restore(
            puzzle["solution"], rules, (row["word"] for row in attempts), status=GameStatus(rows[0]["status"]),
        )

    @staticmethod
    def _board(puzzle: Row, day: date, game: Game) -> DailyBoard:
        solution = puzzle["solution"].upper() if game.status is GameStatus.WON else None
        return DailyBoard(puzzle["id"], day, game.rules, game.status, game.attempts, solution)
