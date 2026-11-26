"""Barème du mot du jour pour les profils et les classements."""

from .game import GameStatus

DAILY_POINTS = (7, 6, 5, 4, 3, 2, 1)


def daily_points(status: GameStatus, attempts: int, *, scale: tuple[int, ...] = DAILY_POINTS) -> int:
    if status is not GameStatus.WON:
        return 0
    if not 1 <= attempts <= len(scale):
        raise ValueError("Le nombre d’essais de la victoire est hors barème.")
    return scale[attempts - 1]
