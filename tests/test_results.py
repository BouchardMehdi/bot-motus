from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from motus.daily import DailyService
from motus.database import Database
from motus.game import GameStatus, Tile
from motus.lexicon import Analysis, Entry, Lexicon
from motus.results import ResultsError, ResultsService


@pytest_asyncio.fixture
async def services(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    clock = [datetime(2026, 11, 27, 22, 59, tzinfo=UTC)]
    lexicon = Lexicon([Entry(word, 1, (Analysis(word, "NOM"),)) for word in ("pomme", "table")], exclusions=("table",))
    daily = DailyService(database, lexicon, clock=lambda: clock[0])
    results = ResultsService(database, clock=lambda: clock[0])
    return daily, results, clock


async def play(daily, player, *words):
    board = await daily.open(player)
    for number, word in enumerate(words):
        board = await daily.play(player, word, day=board.day, attempts_seen=number)
    return board


@pytest.mark.asyncio
async def test_current_day_permissions_and_release_at_midnight(services):
    daily, results, clock = services
    winner = await play(daily, 123, "TABLE", "POMME")
    await play(daily, 234, *(["TABLE"] * 7))
    await play(daily, 345, "TABLE")
    await play(daily, 456, "POMME")

    page = await results.results()
    assert {entry.player_id for entry in page.entries} == {123, 234, 456}
    assert page.entries[0].finished_at == clock[0]
    for viewer in (234, 345, 567):
        grid = await results.result_grid(viewer, 123, winner.day)
        assert grid.words is None
        assert grid.solution is None
        assert grid.result.status is GameStatus.WON
        assert grid.result.attempts == 2
        assert grid.tiles[-1] == (Tile.CORRECT,) * 5

    assert (await results.result_grid(456, 123, winner.day)).words == ("TABLE", "POMME")
    assert (await results.result_grid(123, 234, winner.day)).words == ("TABLE",) * 7
    with pytest.raises(ResultsError, match="pas de partie terminée"):
        await results.result_grid(123, 345, winner.day)
    with pytest.raises(ResultsError, match="n’a pas encore commencé"):
        await results.results(winner.day + timedelta(days=1))

    clock[0] += timedelta(minutes=1)
    revealed = await results.result_grid(234, 123, winner.day)
    assert revealed.words == ("TABLE", "POMME")
    assert revealed.solution == "POMME"
    today = await play(daily, 890, "POMME")
    assert (await results.result_grid(123, 890, today.day)).words is None


@pytest.mark.asyncio
async def test_history_contains_only_older_personal_games_before_expiry_is_saved(services):
    daily, results, clock = services
    previous = await play(daily, 123, "TABLE")
    await play(daily, 234, "POMME")
    assert (await results.history(123)).entries == ()
    with pytest.raises(ResultsError, match="mot du jour en cours"):
        await results.history_grid(123, previous.day)

    clock[0] += timedelta(minutes=1)
    page = await results.history(123)
    assert [entry.player_id for entry in page.entries] == [123]
    assert page.entries[0].status is GameStatus.EXPIRED
    assert (await results.history_grid(123, previous.day)).words == ("TABLE",)
    assert (await results.history_grid(234, previous.day)).words == ("POMME",)
    with pytest.raises(ResultsError, match="pas joué"):
        await results.history_grid(456, previous.day)

    async with daily.database.connect() as connection:
        statuses = await connection.execute_fetchall("SELECT status FROM daily_games WHERE user_id = '123'")
        assert [row["status"] for row in statuses] == ["in_progress"]


@pytest.mark.asyncio
async def test_paginated_results_and_history_have_no_duplicates(services):
    daily, results, clock = services
    for player in range(10, 20):
        await play(daily, player, "POMME")
    first = await results.results()
    second = await results.results(page=1)
    assert first.has_next and not second.has_next
    assert [entry.player_id for entry in (*first.entries, *second.entries)] == list(range(10, 20))

    for _ in range(9):
        clock[0] += timedelta(days=1)
        await play(daily, 10, "POMME")
    first = await results.history(10)
    second = await results.history(10, page=1)
    assert first.has_next and not second.has_next
    assert len(first.entries) == 5
    assert [entry.number for entry in (*first.entries, *second.entries)] == list(range(9, 0, -1))
