from datetime import UTC, date, datetime, timedelta

import pytest
import pytest_asyncio

from motus.daily import DailyService
from motus.database import Database
from motus.duel import DuelService
from motus.game import GameRules, GameStatus, Tile
from motus.history import HistoryMode, HistoryRef, HistoryService
from motus.lexicon import Analysis, Entry, Lexicon
from motus.results import ResultsError, ResultsService
from motus.training import TrainingOptions, TrainingService


@pytest_asyncio.fixture
async def services(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    clock = [datetime(2026, 11, 27, 22, 59, tzinfo=UTC)]
    lexicon = Lexicon([Entry(word, 1, (Analysis(word, "NOM"),)) for word in ("pomme", "table")], exclusions=("table",))
    daily = DailyService(database, lexicon, clock=lambda: clock[0])
    results = ResultsService(daily, clock=lambda: clock[0])
    return daily, results, clock


async def play(daily, player, *words):
    board = await daily.open(player)
    for number, word in enumerate(words):
        board = await daily.play(player, word, day=board.day, attempts_seen=number)
    return board


@pytest.mark.asyncio
async def test_daily_ranking_orders_by_attempts_then_elapsed_time_and_ignores_unfinished_games(services):
    daily, results, clock = services
    clock[0] = clock[0].replace(hour=12, minute=0)
    started = clock[0]
    slow = await daily.open(101)
    pending = await daily.open(999)
    clock[0] = started + timedelta(seconds=40)
    fast = await daily.open(202)
    await daily.open(303)
    for player in (101, 202, 303):
        await daily.play(player, "TABLE", day=fast.day, attempts_seen=0)
    clock[0] += timedelta(seconds=9)
    assert (await daily.play(202, "POMME", day=fast.day, attempts_seen=1)).status is GameStatus.WON
    assert (await daily.play(303, "POMME", day=fast.day, attempts_seen=1)).status is GameStatus.WON
    await play(daily, 404, "TABLE", "TABLE", "POMME")
    await play(daily, 505, *("TABLE",) * 7)
    clock[0] = started + timedelta(seconds=140)
    await daily.open(101)
    assert (await daily.play(101, "POMME", day=slow.day, attempts_seen=1)).status is GameStatus.WON
    assert await daily.open(999) == pending

    page = await results.ranking()
    assert [(entry.player_id, entry.rank, entry.attempts, entry.duration) for entry in page.entries] == [
        (202, 1, 2, timedelta(seconds=9)), (303, 1, 2, timedelta(seconds=9)),
        (101, 3, 2, timedelta(seconds=100)), (404, 4, 3, timedelta(0)), (505, 5, 7, None),
    ]
    assert page.columns == 5 and page.rows == 7
    assert page.entries[0].tiles == ((Tile.ABSENT,) * 4 + (Tile.CORRECT,), (Tile.CORRECT,) * 5)
    assert page.entries[3].tiles == ((Tile.ABSENT,) * 4 + (Tile.CORRECT,),) * 2 + ((Tile.CORRECT,) * 5,)
    assert page.entries[4].tiles == ((Tile.ABSENT,) * 4 + (Tile.CORRECT,),) * 7
    assert (await results.ranking(slow.day)).entries == page.entries
    with pytest.raises(ResultsError, match="pas encore commencé"):
        await results.ranking(slow.day + timedelta(days=1))
    clock[0] += timedelta(days=1)
    final = await results.ranking(slow.day)
    assert final.closed and final.first_player_id is None and final.last_player_id == 505


@pytest.mark.asyncio
async def test_daily_ranking_returns_all_players_and_ties_the_unsolved_games(services):
    daily, results, clock = services
    for player in range(101, 110):
        await play(daily, player, "POMME")
    for player in (110, 111):
        await play(daily, player, *(["TABLE"] * 7))
    pending = await play(daily, 112, "TABLE")
    await daily.open(113)
    current = await results.ranking()
    assert [(entry.player_id, entry.rank) for entry in current.entries] == [
        *((player, 1) for player in range(101, 110)), (110, 10), (111, 10),
    ]
    assert [len(entry.tiles) for entry in current.entries] == [1] * 9 + [7, 7]
    clock[0] += timedelta(minutes=1)
    final = await results.ranking(pending.day)
    assert final.entries[:-1] == current.entries
    assert (final.entries[-1].player_id, final.entries[-1].rank, final.entries[-1].status) == (112, 10, GameStatus.EXPIRED)
    assert final.entries[-1].tiles == ((Tile.ABSENT,) * 4 + (Tile.CORRECT,),)
    assert final.last_player_id is None


@pytest.mark.asyncio
async def test_daily_ranking_with_no_winners(services):
    daily, results, _ = services
    for player in (101, 202):
        await play(daily, player, *(["TABLE"] * 7))
    ranking = await results.ranking()
    assert [(entry.rank, entry.status, len(entry.tiles)) for entry in ranking.entries] == [
        (1, GameStatus.LOST, 7), (1, GameStatus.LOST, 7),
    ]


@pytest.mark.asyncio
async def test_weekly_ranking_sums_daily_points(services):
    daily, results, clock = services
    clock[0] = datetime(2026, 11, 23, 12, tzinfo=UTC)
    await play(daily, 101, "POMME")
    await play(daily, 202, "TABLE", "POMME")
    await play(daily, 303, "TABLE", "TABLE", "POMME")
    clock[0] += timedelta(days=1)
    await play(daily, 202, "POMME")
    await play(daily, 404, "TABLE", "POMME")
    await play(daily, 101, *(["TABLE"] * 7))
    clock[0] += timedelta(days=1)
    await play(daily, 505, *(["TABLE"] * 7))

    ranking = await results.weekly_ranking()
    assert ranking.monday == date(2026, 11, 23)
    assert [(entry.player_id, entry.rank, entry.daily_scores) for entry in ranking.entries] == [
        (202, 1, (6, 7, None)), (101, 2, (7, 0, None)), (404, 3, (None, 6, None)),
        (303, 4, (5, None, None)), (505, 5, (None, None, 0)),
    ]

    clock[0] = datetime(2026, 11, 30, 0, tzinfo=UTC)
    await play(daily, 505, "POMME")
    assert [entry.player_id for entry in (await results.weekly_ranking()).entries] == [505]
    previous = await results.weekly_ranking(date(2026, 11, 29))
    assert previous.closed and (previous.first_player_id, previous.last_player_id) == (202, 505)
    assert [(entry.player_id, entry.rank, entry.daily_scores) for entry in previous.entries] == [
        (entry.player_id, entry.rank, entry.daily_scores + (None,) * 4) for entry in ranking.entries
    ]
    with pytest.raises(ResultsError, match="pas encore commencé"):
        await results.weekly_ranking(date(2026, 12, 7))


@pytest.mark.asyncio
async def test_weekly_daily_points_use_attempts_then_exact_duration_and_share_ties(services):
    daily, results, clock = services
    clock[0] = datetime(2026, 11, 30, 12, tzinfo=UTC)
    for player, elapsed, guesses in (
        (404, 5, ("TABLE", "TABLE", "POMME")), (303, 4, ("TABLE", "POMME")), (202, 2, ("TABLE", "POMME")),
        (101, 2, ("TABLE", "POMME")), (505, 6, ("TABLE",) * 7),
    ):
        board = await daily.open(player)
        clock[0] += timedelta(seconds=10)
        for seen, word in enumerate(guesses):
            if seen == 1:
                clock[0] += timedelta(seconds=elapsed)
            await daily.play(player, word, day=board.day, attempts_seen=seen)
        if player == 202:
            ranking = await results.weekly_ranking()
            assert [(entry.player_id, entry.total) for entry in ranking.entries] == [(202, 10), (303, 8), (404, 6)]

    ranking = await results.weekly_ranking()
    assert [(entry.player_id, entry.rank, entry.daily_scores) for entry in ranking.entries] == [
        (101, 1, (10,)), (202, 1, (10,)), (303, 3, (6,)), (404, 4, (4,)), (505, 5, (0,)),
    ]


@pytest.mark.asyncio
async def test_closed_rankings_find_last_player_beyond_the_first_page(services):
    daily, results, clock = services
    clock[0] = datetime(2026, 11, 29, 22, 50, tzinfo=UTC)
    for player in range(1, 10):
        board = await daily.open(player)
        await daily.play(player, "TABLE", day=board.day, attempts_seen=0)
        clock[0] += timedelta(seconds=player)
        await daily.play(player, "POMME", day=board.day, attempts_seen=1)

    for current in (await results.ranking(), await results.weekly_ranking()):
        assert not current.closed and current.first_player_id is None and current.last_player_id is None

    clock[0] = datetime(2026, 11, 29, 23, tzinfo=UTC)
    daily_final = await results.ranking(board.day)
    weekly_final = await results.weekly_ranking(board.day)
    assert daily_final.entries[-1].player_id == 9
    assert weekly_final.has_next and weekly_final.entries[-1].player_id != 9
    assert daily_final.closed and (daily_final.first_player_id, daily_final.last_player_id) == (1, 9)
    assert weekly_final.closed and weekly_final.first_player_id is None and weekly_final.last_player_id is None
    assert all(entry.rank == 1 for entry in weekly_final.entries)


@pytest.mark.asyncio
async def test_current_day_permissions_and_protection_when_a_solution_repeats(services):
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
    for grid in (
        await results.result_grid(234, 123, winner.day),
        await results.history_grid(123, winner.day),
    ):
        assert grid.protected and grid.words is None and grid.solution is None
        assert grid.tiles[-1] == (Tile.CORRECT,) * 5
    today = await play(daily, 890, "POMME")
    assert (await results.result_grid(123, 890, today.day)).words is None

    lexicon = Lexicon([Entry("route", 1, (Analysis("route", "NOM"),))])
    clock[0] += timedelta(days=1)
    updated_daily = DailyService(daily.database, lexicon, clock=lambda: clock[0])
    updated_results = ResultsService(updated_daily, clock=lambda: clock[0])
    for grid in (
        await updated_results.result_grid(234, 123, winner.day),
        await updated_results.history_grid(123, winner.day),
    ):
        assert not grid.protected and grid.words == ("TABLE", "POMME") and grid.solution == "POMME"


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
    async with daily.database.connect() as connection:
        statuses = await connection.execute_fetchall("SELECT status FROM daily_games WHERE user_id = '123'")
        assert [row["status"] for row in statuses] == ["in_progress"]

    assert (await results.history_grid(123, previous.day)).protected
    assert (await results.history_grid(234, previous.day)).protected
    with pytest.raises(ResultsError, match="pas joué"):
        await results.history_grid(456, previous.day)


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


@pytest.mark.asyncio
async def test_history_lists_own_games_and_navigates_across_modes_and_attempt_pages(services):
    daily, results, clock = services
    lexicon = Lexicon([Entry(word, 1, (Analysis(word, "NOM"),)) for word in ("arbre", "table")], exclusions=("table",))
    training = TrainingService(daily, lexicon, clock=lambda: clock[0])
    duels = DuelService(daily, lexicon, clock=lambda: clock[0])
    history = HistoryService(daily.database, results, training, duels, clock=lambda: clock[0])
    old_daily = await play(daily, 123, "POMME")
    clock[0] += timedelta(minutes=2)
    await play(daily, 123, "POMME")
    board = await training.open(123, TrainingOptions(GameRules(5, None)))
    for seen in range(8):
        await training.play(123, board.number, "TABLE", attempts_seen=seen)
    await training.play(123, board.number, "ARBRE", attempts_seen=8)
    clock[0] += timedelta(minutes=1)
    await training.open(123)
    duel = await duels.create(444, 55, 123)
    await duels.join(444, duel.number, 456)
    await duels.start(444, duel.number, 123)

    assert not (await history.page(123, mode=HistoryMode.DUEL)).entries
    await duels.play(444, duel.number, 123, "ARBRE", seen=0)
    await duels.play(444, duel.number, 456, "ARBRE", seen=0)
    daily_ref = HistoryRef(HistoryMode.DAILY, old_daily.number)
    training_ref = HistoryRef(HistoryMode.TRAINING, board.number)
    duel_ref = HistoryRef(HistoryMode.DUEL, duel.number)

    assert [entry.ref for entry in (await history.page(123)).entries] == [duel_ref, training_ref, daily_ref]
    assert [entry.ref for entry in (await history.page(456)).entries] == [duel_ref]
    assert [entry.ref for entry in (await history.page(123, mode=HistoryMode.TRAINING)).entries] == [training_ref]
    assert await history.daily_ref(123, old_daily.day) == daily_ref

    detail = await history.detail(123, training_ref, mode=None)
    assert (detail.older, detail.newer) == (daily_ref, duel_ref)
    assert (detail.grid.count, len(detail.grid.attempts)) == (9, 7)
    detail = await history.detail(123, training_ref, mode=HistoryMode.TRAINING, attempts_page=1)
    assert (detail.older, detail.newer) == (None, None)
    assert (detail.grid.page, len(detail.grid.attempts)) == (1, 2)
    assert (await history.detail(123, duel_ref, mode=HistoryMode.DUEL)).grid.player.user_id == 123
    with pytest.raises(ResultsError):
        await history.detail(456, training_ref, mode=None)
