"""Historique privé des trois modes et navigation entre les parties."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from sqlite3 import Row

from .daily import PARIS
from .database import Database
from .duel import DuelGrid, DuelGridProtected, DuelService
from .game import GameStatus
from .results import ResultGrid, ResultsError, ResultsService
from .training import TrainingBoard, TrainingService

_PAGE_SIZE = 5
_ENTRIES = """WITH games AS (
    SELECT 'daily' AS mode, puzzle.id AS number, game.started_at, puzzle.day, NULL AS guild_id,
        game.status, puzzle.max_attempts,
        (SELECT COUNT(*) FROM daily_attempts WHERE day_id = game.day_id AND user_id = game.user_id) AS attempts
    FROM daily_games AS game JOIN daily_words AS puzzle ON puzzle.id = game.day_id
    WHERE game.user_id = :player AND puzzle.day < :today AND (:mode IS NULL OR :mode = 'daily')
    UNION ALL
    SELECT 'training', id, started_at, NULL, NULL, status, max_attempts, attempt_count
    FROM training_games
    WHERE user_id = :player AND status <> 'in_progress' AND (:mode IS NULL OR :mode = 'training')
    UNION ALL
    SELECT 'duel', duel.id, duel.started_at, NULL, duel.guild_id, player.status,
        json_extract(duel.options, '$.words.rules.max_attempts'), player.attempt_count
    FROM duel_players AS player JOIN duels AS duel ON duel.id = player.duel_id
    WHERE player.user_id = :player AND duel.status = 'finished' AND (:mode IS NULL OR :mode = 'duel')
)"""
_ORDER = "started_at DESC, mode, number DESC"


class HistoryMode(StrEnum):
    DAILY = "daily"
    TRAINING = "training"
    DUEL = "duel"


@dataclass(frozen=True, slots=True)
class HistoryRef:
    mode: HistoryMode
    number: int


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    ref: HistoryRef
    day: date
    status: GameStatus
    attempts: int
    limit: int | None


@dataclass(frozen=True, slots=True)
class HistoryPage:
    mode: HistoryMode | None
    index: int
    entries: tuple[HistoryEntry, ...]
    has_next: bool


@dataclass(frozen=True, slots=True)
class HistoryDetail:
    entry: HistoryEntry
    grid: ResultGrid | TrainingBoard | DuelGrid | None
    older: HistoryRef | None
    newer: HistoryRef | None


class HistoryService:
    def __init__(
        self, database: Database, results: ResultsService, training: TrainingService, duels: DuelService,
        *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._database = database
        self._results = results
        self._training = training
        self._duels = duels
        self._clock = clock

    def _scope(self, player: int, mode: HistoryMode | None) -> dict[str, str | None]:
        return {"player": str(player), "today": self._today().isoformat(), "mode": mode}

    def _today(self) -> date:
        return self._clock().astimezone(PARIS).date()

    async def page(self, player: int, *, mode: HistoryMode | None = None, index: int = 0) -> HistoryPage:
        async with self._database.connect() as connection:
            rows = await connection.execute_fetchall(
                f"{_ENTRIES} SELECT * FROM games ORDER BY {_ORDER} LIMIT :limit OFFSET :offset",
                {**self._scope(player, mode), "limit": _PAGE_SIZE + 1, "offset": index * _PAGE_SIZE},
            )
        return HistoryPage(mode, index, tuple(_entry(row) for row in rows[:_PAGE_SIZE]), len(rows) > _PAGE_SIZE)

    async def daily_ref(self, player: int, day: date) -> HistoryRef:
        if day >= self._today():
            raise ResultsError("Le mot du jour en cours est disponible avec `/motus`.")
        scope = self._scope(player, HistoryMode.DAILY)
        async with self._database.connect() as connection:
            rows = await connection.execute_fetchall(
                f"{_ENTRIES} SELECT number FROM games WHERE day = :day", {**scope, "day": day.isoformat()},
            )
        if not rows:
            raise ResultsError("Tu n’as pas joué de partie ce jour-là.")
        return HistoryRef(HistoryMode.DAILY, rows[0]["number"])

    async def detail(
        self, player: int, ref: HistoryRef, *, mode: HistoryMode | None, attempts_page: int = 0,
    ) -> HistoryDetail:
        async with self._database.connect() as connection:
            rows = await connection.execute_fetchall(
                f"""{_ENTRIES}, neighbors AS (
                    SELECT *, lag(mode) OVER chronology AS newer_mode, lag(number) OVER chronology AS newer_number,
                        lead(mode) OVER chronology AS older_mode, lead(number) OVER chronology AS older_number
                    FROM games WINDOW chronology AS (ORDER BY {_ORDER})
                ) SELECT * FROM neighbors WHERE mode = :entry_mode AND number = :number""",
                {**self._scope(player, mode), "entry_mode": ref.mode, "number": ref.number},
            )
        if not rows:
            raise ResultsError("Cette partie ne figure pas dans ton historique.")

        row = rows[0]
        entry = _entry(row)
        grid: ResultGrid | TrainingBoard | DuelGrid | None
        if ref.mode is HistoryMode.DAILY:
            grid = await self._results.history_grid(player, entry.day)
        elif ref.mode is HistoryMode.TRAINING:
            grid = await self._training.board(player, ref.number, page=attempts_page)
        else:
            try:
                grid = await self._duels.grid(int(row["guild_id"]), ref.number, player, page=attempts_page)
            except DuelGridProtected:
                grid = None
        return HistoryDetail(entry, grid, _neighbor(row, "older"), _neighbor(row, "newer"))


def _entry(row: Row) -> HistoryEntry:
    day = date.fromisoformat(row["day"]) if row["day"] else datetime.fromisoformat(row["started_at"]).astimezone(PARIS).date()
    status = GameStatus(row["status"])
    if status is GameStatus.IN_PROGRESS:
        status = GameStatus.EXPIRED
    return HistoryEntry(HistoryRef(HistoryMode(row["mode"]), row["number"]), day, status, row["attempts"], row["max_attempts"])


def _neighbor(row: Row, direction: str) -> HistoryRef | None:
    mode = row[f"{direction}_mode"]
    return HistoryRef(HistoryMode(mode), row[f"{direction}_number"]) if mode else None
