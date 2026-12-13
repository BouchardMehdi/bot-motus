import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from motus.daily import DailyGameError, DailyService
from motus.database import Database
from motus.game import DAILY_RULES, GameFinishedError, GameStatus, InvalidWordError
from motus.lexicon import Analysis, Entry, Lexicon
from motus.results import ResultsService


def lexicon_with(*solutions: str) -> Lexicon:
    entries = [Entry(word, 1, (Analysis(word, "NOM"),)) for word in (*solutions, "table")]
    return Lexicon(entries, exclusions=("table",))


@pytest_asyncio.fixture
async def daily(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    clock = [datetime(2026, 11, 26, 10, tzinfo=UTC)]
    service = DailyService(database, lexicon_with("pêche"), clock=lambda: clock[0])
    return service, clock


@pytest.mark.asyncio
async def test_same_puzzle_for_every_player_and_after_restart(daily):
    service, clock = daily
    first, second = await asyncio.gather(service.open(123), service.open(456))

    assert first.number == second.number == 1
    assert first.rules == second.rules == DAILY_RULES
    assert "pêche" not in repr(first)
    opened_at = clock[0].isoformat()
    clock[0] += timedelta(seconds=10)
    board = await service.play(123, "table", day=first.day, attempts_seen=0)

    restarted = Database(service.database.path)
    await restarted.initialize()
    # Le lexique peut changer entre deux exécutions du bot.
    changed_lexicon = Lexicon([Entry("arbre", 1, (Analysis("arbre", "NOM"),))])
    restarted_service = DailyService(restarted, changed_lexicon, clock=lambda: clock[0])

    started_at = clock[0].isoformat()
    clock[0] += timedelta(minutes=3)
    assert await restarted_service.open(123) == board
    assert (await restarted_service.open(456)).attempts == ()
    win = await restarted_service.play(123, "PECHE", day=board.day, attempts_seen=1)
    assert win.status is GameStatus.WON
    assert win.solution == "PÊCHE"
    assert await restarted_service.open(123) == win
    async with restarted.transaction() as connection:
        games = await connection.execute_fetchall(
            "SELECT user_id, started_at, first_attempt_at, finished_at FROM daily_games ORDER BY user_id",
        )
        assert [tuple(row) for row in games] == [
            ("123", opened_at, started_at, clock[0].isoformat()), ("456", opened_at, None, None),
        ]


@pytest.mark.asyncio
async def test_legacy_daily_board_recovers_then_new_day_expands_ligatures(daily):
    service, clock = daily
    service = DailyService(service.database, lexicon_with("cœur"), clock=lambda: clock[0])
    async with service.database.transaction() as connection:
        await connection.execute(
            """INSERT INTO daily_words (day, solution, solution_key, cycle, word_length, max_attempts, ignore_accents, expires_at)
            VALUES ('2026-11-26', 'cœurs', 'CŒURS', 1, 5, 7, 1, '2026-11-26T23:00:00+00:00')""",
        )

    legacy = await service.open(123)
    assert not legacy.rules.expand_ligatures
    won = await service.play(123, "CŒURS", day=legacy.day, attempts_seen=0)
    assert won.status is GameStatus.WON and won.attempts[0].word == "CŒURS"

    clock[0] += timedelta(days=1)
    results = ResultsService(service, clock=lambda: clock[0])
    assert (await results.history_grid(123, legacy.day)).words == ("CŒURS",)
    current = await service.open(123)
    assert current.rules == DAILY_RULES
    won = await service.play(123, "CŒUR", day=current.day, attempts_seen=0)
    assert won.status is GameStatus.WON and won.attempts[0].word == "COEUR"


@pytest.mark.asyncio
async def test_invalid_word_does_not_count_and_loss_stays_final(daily):
    service, _ = daily
    board = await service.open(123)

    with pytest.raises(InvalidWordError):
        await service.play(123, "ZZZZZ", day=board.day, attempts_seen=0)
    assert await service.open(123) == board
    async with service.database.connect() as connection:
        row, = await connection.execute_fetchall("SELECT first_attempt_at FROM daily_games")
        assert row[0] is None

    for ordinal in range(7):
        board = await service.play(123, "TABLE", day=board.day, attempts_seen=ordinal)
    assert board.status is GameStatus.LOST
    assert board.solution is None

    with pytest.raises(GameFinishedError):
        await service.play(123, "PECHE", day=board.day, attempts_seen=7)
    assert await service.open(123) == board


@pytest.mark.asyncio
async def test_daily_rejects_lexicon_entries_disallowed_by_the_rules_without_spending_attempts(daily):
    service, clock = daily
    lexicon = Lexicon([
        Entry("école", 1, (Analysis("école", "NOM"),)),
        Entry("mange", 1, (Analysis("manger", "VER", verb_forms=("ind:pre:1",)),)),
        Entry("Tokyo", 1, (Analysis("Tokyo", "NOM:pro"),)),
        Entry("abcde", 1, (Analysis("abcde", "SIG"),)),
        Entry("radar", 1, (Analysis("radar", "NOM"),)),
        Entry("porte", 1, (Analysis("porte", "NOM"), Analysis("porter", "VER", verb_forms=("ind:pre:1",)))),
    ], exclusions=("porte",), daily_exclusions=("radar",))
    service = DailyService(service.database, lexicon, clock=lambda: clock[0])
    board = await service.open(123)

    for word in ("MANGE", "TOKYO", "ABCDE", "RADAR"):
        assert lexicon.validator(DAILY_RULES)(word)
        with pytest.raises(InvalidWordError):
            await service.play(123, word, day=board.day, attempts_seen=0)
    assert (await service.open(123)).attempts == ()

    await service.play(123, "PORTE", day=board.day, attempts_seen=0)
    win = await service.play(123, "ECOLE", day=board.day, attempts_seen=1)
    assert win.solution == "ÉCOLE"
    assert win.status is GameStatus.WON


@pytest.mark.asyncio
async def test_two_simultaneous_submissions_from_same_grid_count_once(daily):
    service, _ = daily
    board = await service.open(123)

    results = await asyncio.gather(
        service.play(123, "TABLE", day=board.day, attempts_seen=0),
        service.play(123, "PECHE", day=board.day, attempts_seen=0),
        return_exceptions=True,
    )

    assert sum(isinstance(result, DailyGameError) for result in results) == 1
    assert len((await service.open(123)).attempts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("midnight_utc", [datetime(2026, 3, 29, 22, tzinfo=UTC), datetime(2026, 10, 25, 23, tzinfo=UTC)])
async def test_paris_midnight_rejects_old_grid_and_expires_at_correct_utc_time(daily, midnight_utc):
    service, clock = daily
    clock[0] = midnight_utc - timedelta(seconds=1)
    first = await service.open(123)
    await service.play(123, "TABLE", day=first.day, attempts_seen=0)
    clock[0] = midnight_utc

    with pytest.raises(DailyGameError, match="mot du jour a changé"):
        await service.play(123, "PECHE", day=first.day, attempts_seen=1)
    with pytest.raises(DailyGameError, match="mot du jour a changé"):
        await service.open(123, expected_day=first.day)

    new = await service.open(123)
    assert new.day == first.day + timedelta(days=1)
    assert new.number == first.number + 1
    assert new.attempts == ()
    async with service.database.transaction() as connection:
        expired = (await connection.execute_fetchall(
            "SELECT status, finished_at FROM daily_games WHERE day_id = ?", (first.number,)
        ))[0]
        assert tuple(expired) == ("expired", midnight_utc.isoformat())


@pytest.mark.asyncio
async def test_solution_is_only_reused_after_pool_is_exhausted(daily):
    previous, clock = daily
    service = DailyService(previous.database, lexicon_with("arbre", "pêche"), clock=lambda: clock[0])
    for _ in range(3):
        await service.open(123)
        clock[0] += timedelta(days=1)

    async with service.database.transaction() as connection:
        puzzles = await connection.execute_fetchall("SELECT cycle, solution_key FROM daily_words ORDER BY id")

    assert [puzzle["cycle"] for puzzle in puzzles] == [1, 1, 2]
    assert puzzles[0]["solution_key"] != puzzles[1]["solution_key"]
    assert puzzles[2]["solution_key"] in {puzzle["solution_key"] for puzzle in puzzles[:2]}
