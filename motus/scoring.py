"""Barèmes et classement des victoires du Mot du jour."""

from collections.abc import Iterable, Iterator
from datetime import date, datetime, timedelta
from sqlite3 import Row

from .game import GameStatus

DAILY_POINTS = (7, 6, 5, 4, 3, 2, 1)
POSITION_SCORING_FROM = date(2026, 11, 30)
WEEKLY_DAILY_POINTS = (10, 8, 6, 4)
WEEKLY_WEEKEND_POINTS = (15, 12, 9, 6)


def daily_points(status: GameStatus, attempts: int, *, scale: tuple[int, ...] = DAILY_POINTS) -> int:
    if status is not GameStatus.WON:
        return 0
    if not 1 <= attempts <= len(scale):
        raise ValueError("Le nombre d’essais de la victoire est hors barème.")
    return scale[attempts - 1]


def position_points(rank: int | None, scale: tuple[int, ...]) -> int:
    return 0 if rank is None else scale[min(rank, len(scale)) - 1]


def daily_standings(rows: Iterable[Row]) -> Iterator[tuple[int, int, int, timedelta]]:
    return ranked_standings((
        row["attempts"], datetime.fromisoformat(row["finished_at"]) - datetime.fromisoformat(row["timer_started_at"]),
        int(row["user_id"]),
    ) for row in rows)


def ranked_standings(scores: Iterable[tuple[int, timedelta, int]]) -> Iterator[tuple[int, int, int, timedelta]]:
    previous_score = None
    rank = 0
    for position, (attempts, duration, player_id) in enumerate(sorted(scores), 1):
        score = attempts, duration
        if score != previous_score:
            rank = position
            previous_score = score
        yield player_id, rank, attempts, duration
