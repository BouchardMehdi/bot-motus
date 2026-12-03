"""Parties d’entraînement et statistiques propres au mode solo."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from secrets import choice
from sqlite3 import Row

from aiosqlite import Connection

from .daily import PARIS, DailyService
from .game import DAILY_RULES, Attempt, Game, GameRules, GameStatus, Tile, best_letter_tiles, normalize_word, status_after_attempt
from .lexicon import Lexicon, SolutionFilters
from .word_votes import excluded_solution_keys
from .weekend import weekend_keys
from . import maintenance

PAGE_SIZE = 7
MIN_LETTERS, MAX_LETTERS, MAX_ATTEMPTS = 4, 10, 30


class Difficulty(StrEnum):
    ALL = "tous"
    COMMON = "courants"
    INTERMEDIATE = "intermediaires"


_FREQUENCIES = {
    Difficulty.ALL: (None, None),
    Difficulty.COMMON: (10, None),
    Difficulty.INTERMEDIATE: (1, 9.999),
}


class TrainingError(ValueError):
    """Une action est impossible pour cette partie d’entraînement."""


@dataclass(frozen=True, slots=True)
class TrainingOptions:
    rules: GameRules = GameRules(5, 7)
    difficulty: Difficulty = Difficulty.ALL
    allow_conjugated: bool = False
    allow_plurals: bool = True
    allow_feminines: bool = True
    allow_proper_nouns: bool = False

    def __post_init__(self) -> None:
        if not MIN_LETTERS <= self.rules.word_length <= MAX_LETTERS:
            raise TrainingError(f"Choisis entre {MIN_LETTERS} et {MAX_LETTERS} lettres.")
        if self.rules.max_attempts is not None and self.rules.max_attempts > MAX_ATTEMPTS:
            raise TrainingError(f"Choisis au plus {MAX_ATTEMPTS} essais ou les essais illimités.")

    def filters(self) -> SolutionFilters:
        minimum, maximum = _FREQUENCIES[self.difficulty]
        return SolutionFilters(
            allow_conjugated=self.allow_conjugated, allow_plurals=self.allow_plurals,
            allow_feminines=self.allow_feminines, allow_proper_nouns=self.allow_proper_nouns,
            min_frequency=minimum, max_frequency=maximum,
        )


@dataclass(frozen=True, slots=True)
class TrainingBoard:
    number: int
    options: TrainingOptions
    status: GameStatus
    count: int
    attempts: tuple[Attempt, ...]
    page: int
    protected: bool = False
    keyboard: dict[str, Tile] | None = None
    solution: str | None = None

    @property
    def last_page(self) -> int:
        return max(0, (self.count - 1) // PAGE_SIZE)


@dataclass(frozen=True, slots=True)
class TrainingCounts:
    wins: int = 0
    losses: int = 0
    abandoned: int = 0
    attempts: int = 0

    @property
    def games(self) -> int:
        return self.wins + self.losses + self.abandoned

    @property
    def win_rate(self) -> float | None:
        return self.wins / self.games if self.games else None

    @property
    def average_attempts(self) -> float | None:
        return self.attempts / self.games if self.games else None


@dataclass(frozen=True, slots=True)
class TrainingStats:
    all_games: TrainingCounts
    unlimited: TrainingCounts


class TrainingService:
    def __init__(
        self, daily: DailyService, lexicon: Lexicon, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._daily = daily
        self._database = daily.database
        self._lexicon = lexicon
        self._clock = clock

    async def open(self, user_id: int, options: TrainingOptions | None = None) -> TrainingBoard:
        async with self._database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            active = await self._active(connection, user_id)
            if active is not None:
                if options is not None and options != _options(active):
                    raise TrainingError("Une partie est en cours. Reprends-la avec `/entrainement`, puis termine-la ou abandonne-la.")
                return await self._board(connection, active, now)
            return await self._create(connection, user_id, options or TrainingOptions(), now)

    async def resume(self, user_id: int) -> TrainingBoard | None:
        async with self._database.transaction() as connection:
            row = await self._active(connection, user_id)
            return await self._board(connection, row, self._clock().astimezone(UTC)) if row is not None else None

    async def board(self, user_id: int, number: int, *, page: int = 0) -> TrainingBoard:
        async with self._database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            row = await self._owned(connection, user_id, number)
            return await self._board(connection, row, now, page=page)

    async def play(self, user_id: int, number: int, word: str, *, attempts_seen: int) -> TrainingBoard:
        async with self._database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            row = await self._owned(connection, user_id, number)
            _require_active(row, attempts_seen)
            if await self._protected(connection, row, now):
                raise TrainingError("Cette grille est momentanément indisponible. Relance `/entrainement` pour reprendre ou abandonner.")

            rules = _options(row).rules
            validator = self._lexicon.validator(rules)
            solution = rules.key(row["solution"])
            game = Game(row["solution"], rules)
            attempt = game.evaluate(word, is_allowed=lambda key: key == solution or validator(key))
            count = attempts_seen + 1
            status = status_after_attempt(rules, attempt, count)
            await connection.execute(
                "INSERT INTO training_attempts (game_id, ordinal, word, tiles, submitted_at) VALUES (?, ?, ?, ?, ?)",
                (number, count, attempt.word, ",".join(attempt.tiles), now.isoformat()),
            )
            updated = (await connection.execute_fetchall(
                "UPDATE training_games SET attempt_count = ?, status = ?, finished_at = ? WHERE id = ? RETURNING *",
                (count, status.value, None if status is GameStatus.IN_PROGRESS else now.isoformat(), number),
            ))[0]
            return await self._board(connection, updated, now)

    async def abandon(self, user_id: int, number: int, *, attempts_seen: int) -> TrainingBoard:
        async with self._database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            row = await self._owned(connection, user_id, number)
            _require_active(row, attempts_seen)
            updated = (await connection.execute_fetchall(
                "UPDATE training_games SET status = 'abandoned', finished_at = ? WHERE id = ? RETURNING *",
                (now.isoformat(), number),
            ))[0]
            return await self._board(connection, updated, now)

    async def replay(self, user_id: int, number: int) -> TrainingBoard:
        async with self._database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            previous = await self._owned(connection, user_id, number)
            if previous["status"] == GameStatus.IN_PROGRESS or await self._active(connection, user_id) is not None:
                raise TrainingError("Une partie est déjà en cours. Relance `/entrainement` pour la reprendre.")
            options = _options(previous)
            options = replace(options, rules=replace(options.rules, expand_ligatures=True))
            previous_key = normalize_word(previous["solution_key"], ignore_accents=True)
            return await self._create(connection, user_id, options, now, previous_key=previous_key)

    async def stats(self, user_id: int) -> TrainingStats:
        async with self._database.connect() as connection:
            rows = await connection.execute_fetchall(
                """SELECT max_attempts IS NULL AS unlimited, SUM(status = 'won') AS wins, SUM(status = 'lost') AS losses,
                    SUM(status = 'abandoned') AS abandoned, SUM(attempt_count) AS attempts
                FROM training_games WHERE user_id = ? AND status <> 'in_progress' GROUP BY unlimited""",
                (str(user_id),),
            )
        by_limit = {bool(row["unlimited"]): TrainingCounts(*tuple(row)[1:]) for row in rows}
        total = TrainingCounts(*(sum(row[key] for row in rows) for key in ("wins", "losses", "abandoned", "attempts")))
        return TrainingStats(total, by_limit.get(True, TrainingCounts()))

    async def _create(
        self, connection: Connection, user_id: int, options: TrainingOptions, now: datetime,
        *, previous_key: str | None = None,
    ) -> TrainingBoard:
        if await maintenance.is_active(connection, maintenance.Mode.TRAINING):
            raise TrainingError(maintenance.message(maintenance.Mode.TRAINING))
        daily_key = await self._daily.current_solution_key(connection, now=now)
        excluded = await excluded_solution_keys(connection)
        excluded.add(daily_key)
        excluded.update(await weekend_keys(connection, now.astimezone(PARIS).date()))
        rules = options.rules
        candidates = [
            (word, key) for word in self._lexicon.solutions(rules, options.filters())
            if (key := normalize_word(word, ignore_accents=True)) not in excluded
        ]
        if not candidates:
            raise TrainingError("Aucun mot disponible avec ces réglages. Essaie une autre longueur ou difficulté.")

        alternatives = [candidate for candidate in candidates if candidate[1] != previous_key]
        solution, key = choice(alternatives or candidates)
        row = (await connection.execute_fetchall(
            """INSERT INTO training_games (user_id, solution, solution_key, status, word_length, max_attempts,
                ignore_accents, difficulty, allow_conjugated, allow_plurals, allow_feminines, allow_proper_nouns, started_at,
                expand_ligatures)
            VALUES (?, ?, ?, 'in_progress', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
            (str(user_id), solution, key, rules.word_length, rules.max_attempts, rules.ignore_accents,
             options.difficulty.value, options.allow_conjugated, options.allow_plurals,
             options.allow_feminines, options.allow_proper_nouns, now.isoformat(), rules.expand_ligatures),
        ))[0]
        return TrainingBoard(row["id"], options, GameStatus.IN_PROGRESS, 0, (), 0)

    async def _protected(self, connection: Connection, row: Row, now: datetime) -> bool:
        key = normalize_word(row["solution_key"], ignore_accents=True)
        if key in await weekend_keys(connection, now.astimezone(PARIS).date()):
            return True
        if len(key) != DAILY_RULES.word_length:
            return False
        return key == await self._daily.current_solution_key(connection, now=now)

    async def _board(self, connection: Connection, row: Row, now: datetime, *, page: int = 0) -> TrainingBoard:
        count = row["attempt_count"]
        page = max(0, min(page, (count - 1) // PAGE_SIZE))
        protected = await self._protected(connection, row, now)
        status = GameStatus(row["status"])
        attempts = ()
        keyboard = None
        options = _options(row)
        if not protected:
            history = await connection.execute_fetchall(
                "SELECT word, tiles FROM training_attempts WHERE game_id = ? ORDER BY ordinal DESC LIMIT ? OFFSET ?",
                (row["id"], PAGE_SIZE, page * PAGE_SIZE),
            )
            attempts = tuple(Attempt(item["word"], tuple(map(Tile, item["tiles"].split(",")))) for item in reversed(history))
            if count > PAGE_SIZE:
                played = await connection.execute_fetchall(
                    "SELECT DISTINCT word, tiles FROM training_attempts WHERE game_id = ?", (row["id"],),
                )
                keyboard = best_letter_tiles(
                    (Attempt(item["word"], tuple(map(Tile, item["tiles"].split(",")))) for item in played),
                    ignore_accents=options.rules.ignore_accents,
                )
        solution = row["solution"].upper() if not protected and status in (GameStatus.LOST, GameStatus.ABANDONED) else None
        return TrainingBoard(row["id"], options, status, count, attempts, page, protected, keyboard, solution)

    @staticmethod
    async def _active(connection: Connection, user_id: int) -> Row | None:
        rows = await connection.execute_fetchall(
            "SELECT * FROM training_games WHERE user_id = ? AND status = 'in_progress'", (str(user_id),),
        )
        return rows[0] if rows else None

    @staticmethod
    async def _owned(connection: Connection, user_id: int, number: int) -> Row:
        rows = await connection.execute_fetchall(
            "SELECT * FROM training_games WHERE id = ? AND user_id = ?", (number, str(user_id)),
        )
        if not rows:
            raise TrainingError("Cette partie n’est pas disponible.")
        return rows[0]


def _require_active(row: Row, attempts_seen: int) -> None:
    if row["status"] != GameStatus.IN_PROGRESS or row["attempt_count"] != attempts_seen:
        raise TrainingError("Ta grille a changé. Relance `/entrainement` pour la retrouver.")


def _options(row: Row) -> TrainingOptions:
    rules = GameRules(row["word_length"], row["max_attempts"], bool(row["ignore_accents"]), bool(row["expand_ligatures"]))
    return TrainingOptions(
        rules=rules, difficulty=Difficulty(row["difficulty"]), allow_conjugated=bool(row["allow_conjugated"]),
        allow_plurals=bool(row["allow_plurals"]), allow_feminines=bool(row["allow_feminines"]),
        allow_proper_nouns=bool(row["allow_proper_nouns"]),
    )
