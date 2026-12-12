"""Statistiques hebdomadaires du quotidien et du défi du week-end."""

from collections.abc import Callable
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from sqlite3 import Row

from aiosqlite import Connection

from .database import Database
from .game import GameStatus
from .scoring import POSITION_SCORING_FROM, WEEKLY_DAILY_POINTS, daily_points, daily_standings, position_points
from .weekend import PARIS, week_start, weekend_points, weekend_results


@dataclass(frozen=True, slots=True)
class WeeklyGame:
    user_id: int
    day: str | None
    status: GameStatus
    attempts: int
    points: int


async def weekly_games(
    connection: Connection, week: date, today: date, *, user: int | None = None,
) -> list[WeeklyGame]:
    next_week = week + timedelta(days=7)
    by_place = week >= POSITION_SCORING_FROM
    daily = await connection.execute_fetchall(
        """SELECT game.user_id, puzzle.day, game.status, game.finished_at,
            COALESCE(game.first_attempt_at, game.started_at) AS timer_started_at,
            (SELECT count(*) FROM daily_attempts WHERE day_id=game.day_id AND user_id=game.user_id) AS attempts
        FROM daily_games AS game JOIN daily_words AS puzzle ON puzzle.id=game.day_id
        WHERE puzzle.day >= :week AND puzzle.day < :end AND game.status IN ('won','lost')
            AND (:user IS NULL OR game.user_id=:user OR (:by_place AND game.status='won'))""",
        {"week": week.isoformat(), "end": min(next_week, today + timedelta(days=1)).isoformat(),
         "by_place": by_place, "user": str(user) if user is not None else None},
    )
    winners: dict[str, list[Row]] = defaultdict(list)
    if by_place:
        for row in daily:
            if row["status"] == GameStatus.WON:
                winners[row["day"]].append(row)
    ranks = {
        (day, player): rank
        for day, rows in winners.items()
        for player, rank, _, _ in daily_standings(rows)
    }
    weekly = []
    for row in daily:
        player = int(row["user_id"])
        if user is not None and player != user:
            continue
        day, status, attempts = row["day"], GameStatus(row["status"]), row["attempts"]
        if by_place:
            points = position_points(ranks.get((day, player)), WEEKLY_DAILY_POINTS)
        else:
            points = daily_points(status, attempts)
        weekly.append(WeeklyGame(player, day, status, attempts, points))
    weekend = await weekend_results(connection, week, closed=today >= next_week, user=user)
    weekly.extend(
        WeeklyGame(int(row["user_id"]), None, GameStatus(row["status"]), row["attempts"], weekend_points(week, row))
        for row in weekend
    )
    return weekly


@dataclass(frozen=True, slots=True)
class ModeSummary:
    games: int
    wins: int
    points: int
    average: float | None

    @property
    def rate(self) -> float | None:
        return self.wins / self.games if self.games else None


def _summarize(rows: list[WeeklyGame]) -> ModeSummary:
    wins = [row for row in rows if row.status is GameStatus.WON]
    return ModeSummary(len(rows), len(wins), sum(row.points for row in rows),
                       sum(row.attempts for row in wins) / len(wins) if wins else None)


@dataclass(frozen=True, slots=True)
class WeeklySummary:
    week: date
    daily: ModeSummary
    weekend: ModeSummary
    previous_daily: ModeSummary
    previous_weekend: ModeSummary


def summary_release(week: date) -> datetime:
    return datetime.combine(week + timedelta(days=7), time(8), PARIS).astimezone(UTC)


class WeeklySummaryService:
    def __init__(self, database: Database, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.database = database
        self._clock = clock

    def latest_week(self, now: datetime | None = None) -> date:
        now = self._clock() if now is None else now
        monday = week_start(now.astimezone(PARIS).date())
        previous = monday - timedelta(days=7)
        return previous if now >= summary_release(previous) else previous - timedelta(days=7)

    async def get(self, user: int, week: date | None = None) -> WeeklySummary:
        week = self.latest_week() if week is None else week
        today = self._clock().astimezone(PARIS).date()
        async with self.database.connect() as connection:
            await connection.execute("BEGIN")
            current = await weekly_games(connection, week, today, user=user)
            prior = await weekly_games(connection, week - timedelta(days=7), today, user=user)
        return WeeklySummary(
            week, _summarize([row for row in current if row.day is not None]),
            _summarize([row for row in current if row.day is None]),
            _summarize([row for row in prior if row.day is not None]),
            _summarize([row for row in prior if row.day is None]),
        )

    async def subscribed(self, user: int) -> bool:
        async with self.database.connect() as connection:
            rows = await connection.execute_fetchall("SELECT 1 FROM weekly_summary_subscribers WHERE user_id=?", (str(user),))
        return bool(rows)

    async def set_subscription(self, user: int, enabled: bool) -> None:
        async with self.database.transaction() as connection:
            if enabled:
                await connection.execute("INSERT OR IGNORE INTO weekly_summary_subscribers VALUES (?,?)",
                                         (str(user), self._clock().astimezone(UTC).isoformat()))
            else:
                await connection.execute("DELETE FROM weekly_summary_subscribers WHERE user_id=?", (str(user),))

    async def pending(self, week: date) -> tuple[int, ...]:
        until = week + timedelta(days=7)
        async with self.database.transaction() as connection:
            await connection.execute(
                """INSERT OR IGNORE INTO weekly_summary_deliveries (week,user_id)
                SELECT :week, subscriber.user_id FROM weekly_summary_subscribers AS subscriber
                WHERE subscribed_at <= :released AND (EXISTS (
                    SELECT 1 FROM daily_games AS game JOIN daily_words AS puzzle ON game.day_id=puzzle.id
                    WHERE game.user_id=subscriber.user_id AND puzzle.day>=:week AND puzzle.day<:end
                        AND game.status IN ('won','lost')
                ) OR EXISTS (
                    SELECT 1 FROM weekend_attempts WHERE user_id=subscriber.user_id AND week=:week
                ))""",
                {"week": week.isoformat(), "end": until.isoformat(), "released": summary_release(week).isoformat()},
            )
            rows = await connection.execute_fetchall(
                """SELECT delivery.user_id FROM weekly_summary_deliveries AS delivery
                JOIN weekly_summary_subscribers AS subscriber USING (user_id)
                WHERE delivery.week=? AND delivery.delivered=0 AND subscriber.subscribed_at<=?
                ORDER BY delivery.user_id LIMIT 25""", (week.isoformat(), summary_release(week).isoformat()),
            )
        return tuple(int(row[0]) for row in rows)

    async def mark_delivered(self, week: date, user: int) -> None:
        async with self.database.transaction() as connection:
            await connection.execute("UPDATE weekly_summary_deliveries SET delivered=1 WHERE week=? AND user_id=?",
                                     (week.isoformat(), str(user)))
