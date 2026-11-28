import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

import motus.database as database_module
from motus.daily import DailyService
from motus.database import Database
from motus.game import GameRules, GameStatus, InvalidWordError
from motus.lexicon import Analysis, Entry, Lexicon
from motus.profile import ProfileService
from motus.training import Difficulty, TrainingCounts, TrainingError, TrainingOptions, TrainingService


def noun(word, frequency):
    return Entry(word, frequency, (Analysis(word, "NOM"),))


@pytest_asyncio.fixture
async def services(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    clock = [datetime(2026, 11, 27, 12, tzinfo=UTC)]
    daily = DailyService(database, Lexicon([noun("pêche", 20)]), clock=lambda: clock[0])
    lexicon = Lexicon([
        noun("pomme", 12), noun("pêche", 20), noun("péché", 25), noun("table", 0.2), noun("mûres", 6),
        noun("orange", 15), Entry("mures", 6, (Analysis("murer", "VER", verb_forms=("ind:pre:2",)),)),
    ])
    training = TrainingService(daily, lexicon, clock=lambda: clock[0])
    return daily, training, lexicon, clock


@pytest.mark.asyncio
async def test_training_can_enable_prefixes_and_preserves_the_setting(services):
    daily, _, _, clock = services
    training = TrainingService(daily, Lexicon([noun("nippo", 1)], prefixes=("nippo",)), clock=lambda: clock[0])
    with pytest.raises(TrainingError, match="Aucun mot"):
        await training.open(123)

    options = TrainingOptions(allow_prefixes=True)
    board = await training.open(123, options)
    assert (await training.resume(123)).options == options
    assert (await training.play(123, board.number, "NIPPO", attempts_seen=0)).status is GameStatus.WON
    assert (await training.replay(123, board.number)).options == options


@pytest.mark.asyncio
async def test_unlimited_training_paginates_resumes_and_keeps_daily_scores_separate(services):
    daily, training, lexicon, clock = services
    profile = ProfileService(daily.database, clock=lambda: clock[0])
    before = await profile.get(123)
    options = TrainingOptions(GameRules(5, None, ignore_accents=False), Difficulty.COMMON)
    board = await training.open(123, options)
    assert board.options == options

    with pytest.raises(InvalidWordError):
        await training.play(123, board.number, "ZZZZZ", attempts_seen=0)
    assert (await training.open(123)).count == 0

    for index in range(12):
        board = await training.play(123, board.number, "TABLE", attempts_seen=index)
    assert board.status is GameStatus.IN_PROGRESS
    assert board.count == 12 and len(board.attempts) == 7
    assert len((await training.board(123, board.number, page=1)).attempts) == 5

    database = Database(daily.database.path)
    await database.initialize()
    restarted_daily = DailyService(database, Lexicon([noun("pêche", 20)]), clock=lambda: clock[0])
    restarted = TrainingService(restarted_daily, lexicon, clock=lambda: clock[0])
    assert await restarted.open(123) == board
    finished = await restarted.play(123, board.number, "POMME", attempts_seen=12)
    assert finished.status is GameStatus.WON
    stats = await restarted.stats(123)
    assert stats.all_games == stats.unlimited == TrainingCounts(wins=1, attempts=13)
    assert await profile.get(123) == before
    async with database.connect() as connection:
        assert (await connection.execute_fetchall("SELECT COUNT(*) FROM daily_games"))[0][0] == 0


@pytest.mark.asyncio
async def test_accent_mode_difficulty_replay_abandon_and_limited_loss(services):
    _, training, _, _ = services
    options = TrainingOptions(GameRules(5, 1, ignore_accents=False), Difficulty.INTERMEDIATE)
    board = await training.open(123, options)
    lost = await training.play(123, board.number, "MURES", attempts_seen=0)
    assert lost.status is GameStatus.LOST
    next_game = await training.replay(123, board.number)
    assert next_game.number != board.number
    assert next_game.options == options
    assert next_game.count == 0
    with pytest.raises(TrainingError, match="déjà en cours"):
        await training.replay(123, board.number)
    with pytest.raises(TrainingError, match="partie est en cours"):
        await training.open(123, TrainingOptions(GameRules(6, 3)))

    won = await training.play(123, next_game.number, "MÛRES", attempts_seen=0)
    assert won.status is GameStatus.WON
    another = await training.open(123, TrainingOptions(GameRules(6, None)))
    abandoned = await training.abandon(123, another.number, attempts_seen=0)
    assert abandoned.status is GameStatus.ABANDONED
    stats = await training.stats(123)
    assert stats.all_games == TrainingCounts(1, 1, 1, 2)
    assert stats.unlimited == TrainingCounts(abandoned=1)
    assert stats.all_games.win_rate == 1 / 3
    assert stats.all_games.average_attempts == 2 / 3


@pytest.mark.asyncio
async def test_active_word_is_excluded_even_with_strict_accents(services):
    daily, _, _, clock = services
    training = TrainingService(daily, Lexicon([noun("pêche", 20), noun("péché", 25)]), clock=lambda: clock[0])

    with pytest.raises(TrainingError, match="Aucun mot disponible"):
        await training.open(123, TrainingOptions(GameRules(5, 7, ignore_accents=False)))


@pytest.mark.asyncio
async def test_rollover_preserves_live_training_and_masks_unavoidable_overlap(services, monkeypatch):
    old_daily, _, _, clock = services
    monkeypatch.setattr("motus.daily.choice", lambda values: values[0])
    daily = DailyService(old_daily.database, Lexicon([noun(word, 20) for word in ("pêche", "pomme", "route")]),
                         clock=lambda: clock[0])
    training = TrainingService(daily, Lexicon([noun("pomme", 12), noun("table", 0.2)]), clock=lambda: clock[0])
    board = await training.open(123, TrainingOptions(GameRules(5, None), Difficulty.COMMON))
    board = await training.play(123, board.number, "TABLE", attempts_seen=0)
    clock[0] += timedelta(days=1)
    assert await training.open(123) == board
    clock[0] += timedelta(days=1)
    masked = await training.open(123)
    assert masked.protected and masked.attempts == () and masked.count == 1
    with pytest.raises(TrainingError, match="momentanément indisponible"):
        await training.play(123, board.number, "POMME", attempts_seen=1)
    ended = await training.abandon(123, board.number, attempts_seen=1)
    assert ended.protected and ended.status is GameStatus.ABANDONED


@pytest.mark.asyncio
async def test_concurrent_calls_and_other_players_cannot_change_game(services):
    _, training, _, _ = services
    options = TrainingOptions(difficulty=Difficulty.COMMON)
    first, second = await asyncio.gather(training.open(123, options), training.open(123, options))
    assert first == second
    with pytest.raises(TrainingError, match="pas disponible"):
        await training.abandon(456, first.number, attempts_seen=0)

    results = await asyncio.gather(*(
        training.play(123, first.number, "TABLE", attempts_seen=0) for _ in range(2)
    ), return_exceptions=True)
    assert sum(isinstance(result, TrainingError) for result in results) == 1
    assert (await training.open(123)).count == 1


@pytest.mark.asyncio
async def test_training_migration_preserves_a_daily_game_from_version_one(tmp_path, monkeypatch):
    old_migrations = tmp_path / "migrations_v1"
    old_migrations.mkdir()
    initial = database_module.MIGRATIONS_PATH / "001_daily.sql"
    (old_migrations / initial.name).write_bytes(initial.read_bytes())
    database = Database(tmp_path / "motus.db")
    with monkeypatch.context() as patch:
        patch.setattr(database_module, "MIGRATIONS_PATH", old_migrations)
        await database.initialize()
        async with database.transaction() as connection:
            await connection.execute(
                """INSERT INTO daily_words (day, solution, solution_key, cycle, word_length, max_attempts,
                    ignore_accents, expires_at) VALUES ('2026-11-27', 'pomme', 'POMME', 1, 5, 7, 1, '2026-11-27T23:00:00+00:00')""",
            )
            await connection.execute(
                """INSERT INTO daily_games (day_id, user_id, status, started_at)
                VALUES (1, '123', 'in_progress', '2026-11-27T12:00:00+00:00')""",
            )

    await database.initialize()
    lexicon = Lexicon([noun("pomme", 20), noun("arbre", 10)])
    current = datetime(2026, 11, 27, 13, tzinfo=UTC)
    daily = DailyService(database, lexicon, clock=lambda: current)
    assert (await daily.open(123)).number == 1
    training = TrainingService(daily, lexicon, clock=lambda: current)
    board = await training.open(123)
    assert (await training.play(123, board.number, "ARBRE", attempts_seen=0)).status is GameStatus.WON
