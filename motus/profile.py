"""Statistiques personnelles du mot du jour."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from .daily import PARIS
from .database import Database
from .game import DAILY_RULES, GameStatus
from .scoring import daily_points


@dataclass(frozen=True, slots=True)
class ProfileStats:
    wins_by_attempt: tuple[int, ...]
    losses: int
    points: int
    current_streak: int
    best_streak: int

    @property
    def wins(self) -> int:
        return sum(self.wins_by_attempt)

    @property
    def games_played(self) -> int:
        return self.wins + self.losses

    @property
    def win_rate(self) -> float | None:
        games = self.games_played
        return self.wins / games if games else None

    @property
    def average_attempts(self) -> float | None:
        wins = self.wins
        attempts = sum(count * number for number, count in enumerate(self.wins_by_attempt, start=1))
        return attempts / wins if wins else None


class ProfileService:
    def __init__(self, database: Database, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._database = database
        self._clock = clock

    async def get(self, user_id: int) -> ProfileStats:
        today = self._clock().astimezone(PARIS).date()
        async with self._database.connect() as connection:
            results = await connection.execute_fetchall(
                """SELECT daily_words.day, daily_games.status, (
                    SELECT COUNT(*) FROM daily_attempts
                    WHERE day_id = daily_games.day_id AND user_id = daily_games.user_id
                ) AS attempts
                FROM daily_games JOIN daily_words ON daily_words.id = daily_games.day_id
                WHERE daily_games.user_id = ? AND daily_words.day <= ? AND daily_games.status IN ('won', 'lost')
                ORDER BY daily_words.day""",
                (str(user_id), today.isoformat()),
            )

        limit = DAILY_RULES.max_attempts
        assert limit is not None
        wins_by_attempt = [0] * limit
        losses = points = streak = best_streak = 0
        lost_today = False
        last_win = None
        one_day = timedelta(days=1)

        for result in results:
            day = date.fromisoformat(result["day"])
            status = GameStatus(result["status"])
            if status is GameStatus.LOST:
                losses += 1
                lost_today = day == today
                continue

            attempts = result["attempts"]
            points += daily_points(status, attempts)
            wins_by_attempt[attempts - 1] += 1
            streak = streak + 1 if last_win == day - one_day else 1
            best_streak = max(best_streak, streak)
            last_win = day

        current_streak = streak if not lost_today and last_win in (today, today - one_day) else 0
        return ProfileStats(tuple(wins_by_attempt), losses, points, current_streak, best_streak)
