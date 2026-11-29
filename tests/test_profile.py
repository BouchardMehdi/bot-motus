from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from motus.daily import DailyService
from motus.database import Database
from motus.game import GameStatus
from motus.lexicon import Analysis, Entry, Lexicon
from motus.profile import ProfileService, ProfileStats
from motus.scoring import daily_points


@pytest_asyncio.fixture
async def services(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    lexicon = Lexicon(
        [Entry(word, 1, (Analysis(word, "NOM"),)) for word in ("pêche", "table")],
        exclusions=("table",),
    )
    clock = [datetime(2026, 11, 22, 12, tzinfo=UTC)]
    daily = DailyService(database, lexicon, clock=lambda: clock[0])
    profile = ProfileService(database, clock=lambda: clock[0])
    return daily, profile, clock


async def play_all(daily, *words, user_id=123):
    board = await daily.open(user_id)
    for ordinal, word in enumerate(words):
        board = await daily.play(user_id, word, day=board.day, attempts_seen=ordinal)


@pytest.mark.asyncio
async def test_profile_reads_only_completed_games_for_the_requested_player(services):
    daily, profile, clock = services
    await play_all(daily, "PECHE")
    clock[0] += timedelta(days=1)
    await play_all(daily, "TABLE", "TABLE", "TABLE", "PECHE")
    clock[0] += timedelta(days=1)
    await play_all(daily, *(["TABLE"] * 7))
    clock[0] += timedelta(days=1)
    await play_all(daily, "TABLE")
    clock[0] += timedelta(days=1)
    await play_all(daily, *(["TABLE"] * 6), "PECHE")
    await play_all(daily, "PECHE", user_id=456)

    stats = await profile.get(123)

    assert stats == ProfileStats((1, 0, 0, 1, 0, 0, 1), 1, 12, 1, 2)
    assert stats.games_played == 4
    assert stats.wins == 3
    assert stats.win_rate == 0.75
    assert stats.average_attempts == 4.0


@pytest.mark.asyncio
async def test_streak_survives_current_day_until_loss_or_next_paris_midnight(services):
    daily, profile, clock = services
    clock[0] = datetime(2026, 10, 24, 20, tzinfo=UTC)
    await play_all(daily, "PECHE")
    clock[0] = datetime(2026, 10, 25, 22, 59, tzinfo=UTC)

    assert (await profile.get(123)).current_streak == 1
    await play_all(daily, "TABLE")
    assert (await profile.get(123)).current_streak == 1
    await play_all(daily, "PECHE", user_id=456)
    assert (await profile.get(456)).current_streak == 1

    board = await daily.open(123)
    for ordinal in range(1, 7):
        await daily.play(123, "TABLE", day=board.day, attempts_seen=ordinal)
    lost = await profile.get(123)
    assert lost.current_streak == 0
    assert lost.best_streak == 1

    clock[0] += timedelta(minutes=1)
    assert (await profile.get(456)).current_streak == 1
    clock[0] += timedelta(days=1)
    assert (await profile.get(456)).current_streak == 0
    assert (await profile.get(456)).best_streak == 1


@pytest.mark.asyncio
async def test_empty_profile_does_not_start_a_game(services):
    daily, profile, _ = services

    stats = await profile.get(123)

    assert stats.games_played == stats.points == stats.current_streak == stats.best_streak == 0
    assert stats.average_attempts is None
    assert stats.win_rate is None
    assert stats.wins_by_attempt == (0,) * 7
    async with daily.database.connect() as connection:
        assert (await connection.execute_fetchall("SELECT COUNT(*) FROM daily_words"))[0][0] == 0


def test_shared_points_scale():
    assert tuple(daily_points(GameStatus.WON, attempts) for attempts in range(1, 8)) == (7, 6, 5, 4, 3, 2, 1)
    assert daily_points(GameStatus.LOST, 7) == 0
    assert daily_points(GameStatus.WON, 1, scale=(8, 6, 5, 4, 3, 2, 1)) == 8
    with pytest.raises(ValueError):
        daily_points(GameStatus.WON, 0)
