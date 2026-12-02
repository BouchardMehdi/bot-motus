"""Résultats du mot du jour et historique personnel."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from sqlite3 import Row

from aiosqlite import Connection

from .daily import PARIS, DailyService
from .game import DAILY_RULES, Game, GameRules, GameStatus, Tile, normalize_word
from .weekend import week_start, weekend_keys
from .weekly import game_points, weekly_games

_PAGE_SIZE = 8
_WEEKLY_PAGE_SIZE = 8
_HISTORY_PAGE_SIZE = 5


class ResultsError(ValueError):
    """La grille demandée est indisponible ou protégée."""


@dataclass(frozen=True, slots=True)
class Result:
    number: int
    day: date
    player_id: int
    status: GameStatus
    attempts: int
    limit: int
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class ResultsPage:
    day: date | None
    index: int
    entries: tuple[Result, ...]
    has_next: bool


@dataclass(frozen=True, slots=True)
class ResultGrid:
    result: Result
    tiles: tuple[tuple[Tile, ...], ...]
    words: tuple[str, ...] | None
    word_length: int = DAILY_RULES.word_length
    solution: str | None = None
    protected: bool = False


@dataclass(frozen=True, slots=True)
class RankedPlayer:
    player_id: int
    rank: int
    attempts: int
    duration: timedelta | None
    tiles: tuple[tuple[Tile, ...], ...] = ()
    status: GameStatus = GameStatus.WON


@dataclass(frozen=True, slots=True)
class DailyRanking:
    day: date
    entries: tuple[RankedPlayer, ...]
    columns: int = DAILY_RULES.word_length
    rows: int = 7
    closed: bool = False
    first_player_id: int | None = None
    last_player_id: int | None = None


@dataclass(frozen=True, slots=True)
class WeeklyPlayer:
    player_id: int
    rank: int
    daily_scores: tuple[int | None, ...]
    weekend_score: int = 0

    @property
    def total(self) -> int:
        return sum(score or 0 for score in self.daily_scores) + self.weekend_score


@dataclass(frozen=True, slots=True)
class WeeklyRankingPage:
    monday: date
    index: int
    entries: tuple[WeeklyPlayer, ...]
    has_next: bool
    closed: bool = False
    first_player_id: int | None = None
    last_player_id: int | None = None


class ResultsService:
    def __init__(self, daily: DailyService, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._daily = daily
        self._database = daily.database
        self._clock = clock

    def _today(self) -> date:
        return self._clock().astimezone(PARIS).date()

    async def ranking(self, day: date | None = None, *, snapshot: Connection | None = None) -> DailyRanking:
        today = self._today()
        day = today if day is None else day
        if day > today:
            raise ResultsError("Cette journée n’a pas encore commencé.")
        closed = day < today

        async with (nullcontext(snapshot) if snapshot is not None else self._database.connect()) as connection:
            rows = await connection.execute_fetchall(
                """SELECT puzzle.id, puzzle.solution, puzzle.word_length, puzzle.max_attempts,
                     puzzle.ignore_accents, puzzle.expand_ligatures, game.user_id, game.started_at, game.finished_at, game.status,
                    (SELECT COUNT(*) FROM daily_attempts WHERE day_id = game.day_id AND user_id = game.user_id) AS attempts
                FROM daily_words AS puzzle JOIN daily_games AS game ON game.day_id = puzzle.id
                 WHERE puzzle.day = ? AND (
                    game.status IN ('won', 'lost')
                    OR (? AND game.status IN ('expired', 'in_progress') AND EXISTS (
                        SELECT 1 FROM daily_attempts WHERE day_id = game.day_id AND user_id = game.user_id
                    ))
                 )""",
                (day.isoformat(), closed),
            )
            if not rows:
                return DailyRanking(day, (), closed=closed)
            ranked = list(_daily_ranks(row for row in rows if row["status"] == GameStatus.WON))
            last_rank = len(ranked) + 1
            ranked.extend(
                RankedPlayer(
                    int(row["user_id"]), last_rank, row["attempts"], None,
                    status=GameStatus.LOST if row["status"] == GameStatus.LOST else GameStatus.EXPIRED,
                )
                for row in sorted(rows, key=lambda row: int(row["user_id"])) if row["status"] != GameStatus.WON
            )
            puzzle = rows[0]
            rules = _puzzle_rules(puzzle)
            words_by_player: dict[int, list[str]] = defaultdict(list)
            attempts = await connection.execute_fetchall(
                """SELECT attempt.user_id, attempt.word
                FROM daily_attempts AS attempt JOIN daily_games AS game USING (day_id, user_id)
                WHERE attempt.day_id = ? AND (
                    game.status IN ('won', 'lost') OR (? AND game.status IN ('expired', 'in_progress'))
                )
                ORDER BY attempt.user_id, attempt.ordinal""",
                (puzzle["id"], closed),
            )
            for attempt in attempts:
                words_by_player[int(attempt["user_id"])].append(attempt["word"])

        for index, entry in enumerate(ranked):
            game = Game.restore(puzzle["solution"], rules, words_by_player[entry.player_id], status=entry.status)
            ranked[index] = replace(entry, tiles=tuple(attempt.tiles for attempt in game.attempts))
        first = last = None
        if closed:
            if ranked[0].duration is not None and (len(ranked) == 1 or ranked[0].rank != ranked[1].rank):
                first = ranked[0].player_id
            if len(ranked) > 1 and ranked[-1].rank != ranked[-2].rank:
                last = ranked[-1].player_id
        return DailyRanking(day, tuple(ranked), rules.word_length, puzzle["max_attempts"], closed, first, last)

    async def weekly_ranking(self, day: date | None = None, *, page: int = 0) -> WeeklyRankingPage:
        today = self._today()
        monday = week_start(today if day is None else day)
        if monday > today:
            raise ResultsError("Cette semaine n’a pas encore commencé.")

        next_monday = monday + timedelta(days=7)
        closed = today >= next_monday
        end = min(next_monday, today + timedelta(days=1))
        async with self._database.connect() as connection:
            rows = await weekly_games(connection, monday, today)
        day_keys = [(monday + timedelta(days=index)).isoformat() for index in range((end - monday).days)]
        scores: dict[int, dict[str | None, int]] = defaultdict(dict)
        for row in rows:
            scores[int(row["user_id"])][row["day"]] = game_points(row)
        players = [WeeklyPlayer(player, 0, tuple(values.get(day) for day in day_keys), values.get(None, 0))
                   for player, values in scores.items()]
        players.sort(key=lambda entry: (-entry.total, entry.player_id))
        offset = page * _WEEKLY_PAGE_SIZE
        entries = []
        previous_total = None
        rank = 0
        for position, entry in enumerate(players[:offset + _WEEKLY_PAGE_SIZE], 1):
            if entry.total != previous_total:
                rank = position
                previous_total = entry.total
            if position > offset:
                entries.append(replace(entry, rank=rank))
        first = last = None
        if closed and page == 0 and players:
            if len(players) == 1 or players[0].total != players[1].total:
                first = players[0].player_id
            if len(players) > 1 and players[-1].total != players[-2].total:
                last = players[-1].player_id
        return WeeklyRankingPage(monday, page, tuple(entries), len(players) > offset + _WEEKLY_PAGE_SIZE,
                                 closed, first, last)

    async def results(self, day: date | None = None, *, page: int = 0) -> ResultsPage:
        today = self._today()
        day = today if day is None else day
        if day > today:
            raise ResultsError("Cette journée n’a pas encore commencé.")

        async with self._database.connect() as connection:
            rows = await connection.execute_fetchall(
                """SELECT puzzle.id, puzzle.day, puzzle.max_attempts, game.user_id, game.status, game.finished_at,
                    (SELECT COUNT(*) FROM daily_attempts WHERE day_id = game.day_id AND user_id = game.user_id) AS attempts
                FROM daily_words AS puzzle JOIN daily_games AS game ON game.day_id = puzzle.id
                WHERE puzzle.day = ? AND game.status IN ('won', 'lost')
                ORDER BY game.finished_at DESC, game.user_id
                LIMIT ? OFFSET ?""",
                (day.isoformat(), _PAGE_SIZE + 1, page * _PAGE_SIZE),
            )
        return self._page(day, page, rows, _PAGE_SIZE)

    async def history(self, player_id: int, *, page: int = 0) -> ResultsPage:
        async with self._database.connect() as connection:
            rows = await connection.execute_fetchall(
                """SELECT puzzle.id, puzzle.day, puzzle.max_attempts, game.user_id, game.status, game.finished_at,
                    (SELECT COUNT(*) FROM daily_attempts WHERE day_id = game.day_id AND user_id = game.user_id) AS attempts
                FROM daily_words AS puzzle JOIN daily_games AS game ON game.day_id = puzzle.id
                WHERE game.user_id = ? AND puzzle.day < ?
                ORDER BY puzzle.day DESC
                LIMIT ? OFFSET ?""",
                (str(player_id), self._today().isoformat(), _HISTORY_PAGE_SIZE + 1, page * _HISTORY_PAGE_SIZE),
            )
        return self._page(None, page, rows, _HISTORY_PAGE_SIZE)

    async def result_grid(self, viewer_id: int, player_id: int, day: date) -> ResultGrid:
        now = self._clock()
        today = now.astimezone(PARIS).date()
        if day > today:
            raise ResultsError("Cette journée n’a pas encore commencé.")

        historical = day < today
        async with (self._database.transaction() if historical else self._database.connect()) as connection:
            rows = await connection.execute_fetchall(
                """SELECT puzzle.*, game.user_id, game.status, game.finished_at, viewer.status AS viewer_status,
                    attempt.word AS attempt_word
                FROM daily_words AS puzzle JOIN daily_games AS game ON game.day_id = puzzle.id
                LEFT JOIN daily_games AS viewer ON viewer.day_id = puzzle.id AND viewer.user_id = ?
                LEFT JOIN daily_attempts AS attempt ON attempt.day_id = game.day_id AND attempt.user_id = game.user_id
                WHERE puzzle.day = ? AND game.user_id = ? AND game.status IN ('won', 'lost')
                ORDER BY attempt.ordinal""",
                (str(viewer_id), day.isoformat(), str(player_id)),
            )
            if not rows:
                raise ResultsError("Ce joueur n’a pas de partie terminée pour cette journée.")
            if historical:
                return await self._historical_grid(connection, rows, now)
            return self._grid(rows, reveal_words=rows[0]["viewer_status"] == GameStatus.WON)

    async def history_grid(self, player_id: int, day: date) -> ResultGrid:
        now = self._clock()
        if day >= now.astimezone(PARIS).date():
            raise ResultsError("Le mot du jour en cours est disponible avec `/motus`.")

        async with self._database.transaction() as connection:
            rows = await connection.execute_fetchall(
                """SELECT puzzle.*, game.user_id, game.status, game.finished_at, attempt.word AS attempt_word
                FROM daily_words AS puzzle JOIN daily_games AS game ON game.day_id = puzzle.id
                LEFT JOIN daily_attempts AS attempt ON attempt.day_id = game.day_id AND attempt.user_id = game.user_id
                WHERE puzzle.day = ? AND game.user_id = ?
                ORDER BY attempt.ordinal""",
                (day.isoformat(), str(player_id)),
            )
            if not rows:
                raise ResultsError("Tu n’as pas joué de partie ce jour-là.")
            return await self._historical_grid(connection, rows, now)

    async def _historical_grid(self, connection: Connection, rows: list[Row], now: datetime) -> ResultGrid:
        # Réserve le mot avant de révéler une ancienne solution, même avant la première partie du jour.
        current_key = await self._daily.current_solution_key(connection, now=now)
        keys = await weekend_keys(connection, now.astimezone(PARIS).date())
        keys.add(current_key)
        protected = normalize_word(rows[0]["solution_key"], ignore_accents=True) in keys
        return replace(self._grid(rows, reveal_words=not protected), protected=protected)

    @staticmethod
    def _page(day: date | None, index: int, rows: list[Row], size: int) -> ResultsPage:
        entries = tuple(_result(row, row["attempts"]) for row in rows[:size])
        return ResultsPage(day, index, entries, len(rows) > size)

    @staticmethod
    def _grid(rows: list[Row], *, reveal_words: bool) -> ResultGrid:
        row = rows[0]
        words = tuple(attempt["attempt_word"] for attempt in rows if attempt["attempt_word"] is not None)
        result = _result(row, len(words))
        rules = _puzzle_rules(row)
        game = Game.restore(row["solution"], rules, words, status=result.status)
        tiles = tuple(attempt.tiles for attempt in game.attempts)
        solution = row["solution"].upper() if reveal_words else None
        display_words = tuple(attempt.word for attempt in game.attempts) if reveal_words else None
        return ResultGrid(result, tiles, display_words, rules.word_length, solution)


def _result(row: Row, attempts: int) -> Result:
    status = GameStatus(row["status"])
    if status is GameStatus.IN_PROGRESS:
        status = GameStatus.EXPIRED
    finished_at = datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None
    return Result(
        number=row["id"], day=date.fromisoformat(row["day"]), player_id=int(row["user_id"]),
        status=status, attempts=attempts, limit=row["max_attempts"], finished_at=finished_at,
    )


def _puzzle_rules(row: Row) -> GameRules:
    return GameRules(row["word_length"], row["max_attempts"], bool(row["ignore_accents"]), bool(row["expand_ligatures"]))


def _daily_ranks(rows: Iterable[Row]) -> Iterator[RankedPlayer]:
    scores = sorted((
        row["attempts"], datetime.fromisoformat(row["finished_at"]) - datetime.fromisoformat(row["started_at"]),
        int(row["user_id"]),
    ) for row in rows)
    previous_score = None
    rank = 0
    for position, (attempts, duration, player_id) in enumerate(scores, 1):
        score = attempts, duration
        if score != previous_score:
            rank = position
            previous_score = score
        yield RankedPlayer(player_id, rank, attempts, duration)
