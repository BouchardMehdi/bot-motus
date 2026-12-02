import asyncio
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

import motus.database as database_module
from motus.daily import DailyService
from motus.database import Database
from motus.duel import DuelError, DuelOptions, DuelService, DuelStatus
from motus.game import GameRules, GameStatus, InvalidWordError
from motus.lexicon import Analysis, Entry, Lexicon
from motus.training import TrainingOptions


def noun(word):
    return Entry(word, 12, (Analysis(word, "NOM"),))


@pytest_asyncio.fixture
async def services(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    clock = [datetime(2026, 11, 27, 12, tzinfo=UTC)]
    daily = DailyService(database, Lexicon([noun("pêche")]), clock=lambda: clock[0])
    lexicon = Lexicon([noun(word) for word in ("pêche", "péché", "pomme", "table")], exclusions=("table",))
    return DuelService(daily, lexicon, clock=lambda: clock[0]), daily, lexicon, clock


@pytest.mark.asyncio
async def test_lobby_permissions_capacity_and_concurrent_membership(services):
    duels, _, _, clock = services
    lobby = await duels.create(1, 10, 100)
    assert lobby.status is DuelStatus.WAITING
    assert [player.user_id for player in lobby.players] == [100]
    with pytest.raises(DuelError, match="déjà un salon"):
        await duels.create(1, 10, 100)
    with pytest.raises(DuelError, match="deux joueurs"):
        await duels.start(1, lobby.number, 100)
    with pytest.raises(DuelError, match="n’existe pas"):
        await duels.panel(2, lobby.number)
    with pytest.raises(DuelError, match="créateur"):
        await duels.configure(1, lobby.number, 200, DuelOptions(capacity=2), revision=lobby.revision)
    with pytest.raises(DuelError, match="Aucun mot"):
        await duels.configure(1, lobby.number, 100, DuelOptions(TrainingOptions(GameRules(8, 7))), revision=lobby.revision)

    await duels.configure(1, lobby.number, 100, DuelOptions(capacity=2), revision=lobby.revision)
    clock[0] += timedelta(minutes=10)
    entries = await asyncio.gather(*(duels.join(1, lobby.number, player) for player in (200, 300)), return_exceptions=True)
    assert sum(isinstance(entry, DuelError) for entry in entries) == 1
    panel = await duels.panel(1, lobby.number)
    assert panel.expires_at == clock[0] + timedelta(minutes=15)
    member = next(player.user_id for player in panel.players if player.user_id != 100)
    await duels.join(1, lobby.number, member)
    with pytest.raises(DuelError, match="créateur"):
        await duels.start(1, lobby.number, member)
    await duels.leave(1, lobby.number, member)
    await duels.cancel(1, lobby.number, 100)
    assert (await duels.panel(1, lobby.number)).status is DuelStatus.CANCELLED


@pytest.mark.asyncio
async def test_rematch_copies_settings_and_requires_each_original_player_to_confirm(services):
    _, daily, _, clock = services
    lexicon = Lexicon([noun(word) for word in ("pêche", "pomme", "route")])
    duels = DuelService(daily, lexicon, clock=lambda: clock[0])
    lobby = await duels.create(1, 10, 100)
    options = DuelOptions(TrainingOptions(GameRules(5, None, ignore_accents=False)), minutes=8, capacity=3)
    await duels.configure(1, lobby.number, 100, options, revision=lobby.revision)
    for member in (200, 300):
        await duels.join(1, lobby.number, member)
    with pytest.raises(DuelError, match="après la fin"):
        await duels.rematch(1, lobby.number, 100)
    await duels.start(1, lobby.number, 100)
    for member in (100, 200, 300):
        await duels.abandon(1, lobby.number, member)
    finished = await duels.panel(1, lobby.number)

    with pytest.raises(DuelError, match="participants"):
        await duels.rematch(1, lobby.number, 400)
    first, duplicate = await asyncio.gather(*(duels.rematch(1, lobby.number, 200) for _ in range(2)))
    assert first.number == duplicate.number != lobby.number
    assert (first.rematch_of, first.owner_id, first.channel_id, first.options) == (lobby.number, 200, 10, options)
    assert [player.user_id for player in first.players] == [200]
    with pytest.raises(DuelError, match="deux joueurs"):
        await duels.start(1, first.number, 200)

    joined = await duels.rematch(1, lobby.number, 300)
    assert joined.number == first.number and joined.message_id is None
    await duels.attach_message(1, first.number, 200, 10, 456)
    await duels.attach_message(1, first.number, 200, 10, 456)
    restarted = DuelService(daily, lexicon, clock=lambda: clock[0])
    assert not await restarted.available_in(1, 10, 400)
    with pytest.raises(DuelError, match="participants"):
        await restarted.join(1, first.number, 400)
    joined = await restarted.rematch(1, lobby.number, 300)
    assert joined.number == first.number
    assert {player.user_id for player in joined.players} == {200, 300}
    with pytest.raises(DuelError, match="réglages du duel précédent"):
        await restarted.configure(1, first.number, 200, DuelOptions(), revision=joined.revision)
    await restarted.start(1, first.number, 200)
    with pytest.raises(DuelError, match="fermé"):
        await restarted.rematch(1, lobby.number, 100)
    for member in (200, 300):
        await restarted.abandon(1, first.number, member)
    final = await restarted.panel(1, first.number)
    assert final.solution not in (None, "pêche", finished.solution)
    assert final.options == options


@pytest.mark.asyncio
async def test_unlimited_duel_ranks_attempts_then_time_and_releases_grids(services):
    duels, _, _, clock = services
    lobby = await duels.create(1, 10, 100)
    words = TrainingOptions(GameRules(5, None, ignore_accents=False))
    options = DuelOptions(words=words, minutes=5)
    await duels.configure(1, lobby.number, 100, options, revision=lobby.revision)
    for member in (200, 300):
        await duels.join(1, lobby.number, member)
    await duels.start(1, lobby.number, 100)
    active = await duels.panel(1, lobby.number)
    assert active.started_at == clock[0]
    assert active.solution is None and active.options == options
    with pytest.raises(DuelError, match="fermé"):
        await duels.join(1, lobby.number, 400)
    with pytest.raises(DuelError, match="ne participe pas"):
        await duels.grid(1, lobby.number, 400)
    with pytest.raises(DuelError, match="après la fin"):
        await duels.grid(1, lobby.number, 100, target=200)
    with pytest.raises(InvalidWordError):
        await duels.play(1, lobby.number, 100, "ZZZZZ", seen=0)

    for ordinal in range(8):
        grid = await duels.play(1, lobby.number, 100, "TABLE", seen=ordinal)
    assert grid.last_page == 1
    assert len((await duels.grid(1, lobby.number, 100, page=1)).attempts) == 1
    clock[0] += timedelta(seconds=21)
    assert (await duels.play(1, lobby.number, 100, "POMME", seen=8)).status is DuelStatus.RUNNING
    clock[0] += timedelta(seconds=5)
    await duels.play(1, lobby.number, 300, "POMME", seen=0)
    clock[0] += timedelta(seconds=8)
    assert (await duels.play(1, lobby.number, 200, "POMME", seen=0)).status is DuelStatus.FINISHED

    final = await duels.panel(1, lobby.number)
    assert final.solution == "pomme"
    assert not final.time_elapsed
    assert [(player.user_id, player.rank) for player in final.players] == [(300, 1), (200, 2), (100, 3)]
    await duels.set_sharing_preference(100, 0)
    assert (await duels.grid(1, lobby.number, 200, target=100)).attempts[-1].word == "POMME"
    stats = await duels.stats(300)
    assert (stats.wins, stats.losses, stats.podiums) == (1, 0, 1)
    assert stats.timings[0].best == stats.timings[0].average == 26
    second = await duels.stats(200)
    assert (second.wins, second.losses, second.podiums) == (0, 1, 1)


@pytest.mark.asyncio
async def test_restart_keeps_grid_deadline_and_pending_message_updates(services):
    duels, daily, lexicon, clock = services
    lobby = await duels.create(1, 10, 100)
    await duels.attach_message(1, lobby.number, 100, 10, 456)
    await duels.join(1, lobby.number, 200)
    await duels.start(1, lobby.number, 100)
    active = await duels.panel(1, lobby.number)
    assert active.message_id == 456
    await duels.published(lobby.number, 456, lobby.revision)
    assert await duels.pending_panels() == [(1, lobby.number)]

    guesses = await asyncio.gather(*(duels.play(1, lobby.number, 100, "TABLE", seen=0) for _ in range(2)), return_exceptions=True)
    assert sum(isinstance(guess, DuelError) for guess in guesses) == 1
    await duels.abandon(1, lobby.number, 200)
    rebuilt_db = Database(daily.database.path)
    await rebuilt_db.initialize()
    rebuilt_daily = DailyService(rebuilt_db, Lexicon([noun("pêche")]), clock=lambda: clock[0])
    restarted = DuelService(rebuilt_daily, lexicon, clock=lambda: clock[0])
    assert (await restarted.grid(1, lobby.number, 100)).attempts[0].word == "TABLE"
    assert (await restarted.panel(1, lobby.number)).expires_at == active.expires_at

    clock[0] = active.expires_at
    with pytest.raises(DuelError, match="terminée"):
        await restarted.play(1, lobby.number, 100, "POMME", seen=1)
    assert await restarted.pending_panels() == [(1, lobby.number)]
    final = await restarted.panel(1, lobby.number)
    assert final.status is DuelStatus.FINISHED
    assert final.time_elapsed
    assert {player.status for player in final.players} == {GameStatus.EXPIRED, GameStatus.ABANDONED}
    assert next(player for player in final.players if player.user_id == 100).count == 1
    assert await restarted.pending_announcements() == [(1, lobby.number)]
    await restarted.mark_announced(lobby.number)
    assert await restarted.pending_announcements() == []
    await restarted.published(lobby.number, 456, final.revision)
    assert await restarted.pending_panels() == []
    await restarted.forget_message(lobby.number, 456)
    await restarted.attach_message(1, lobby.number, 100, 10, 789)
    assert (await restarted.panel(1, lobby.number)).message_id == 789


@pytest.mark.asyncio
async def test_expired_lobbies_and_parallel_duels_are_independent(services):
    duels, _, _, clock = services
    waiting = await duels.create(1, 10, 100)
    clock[0] += timedelta(minutes=15)
    left = await duels.create(1, 10, 100)
    right = await duels.create(1, 10, 200)
    assert (await duels.panel(1, waiting.number)).status is DuelStatus.EXPIRED
    await duels.join(1, left.number, 200)
    await duels.join(1, right.number, 100)
    await duels.start(1, left.number, 100)
    await duels.start(1, right.number, 200)
    await duels.play(1, left.number, 100, "POMME", seen=0)
    assert (await duels.grid(1, right.number, 100)).attempts == ()


@pytest.mark.asyncio
async def test_duel_never_releases_a_solution_that_becomes_the_daily_word(services, monkeypatch):
    _, old_daily, lexicon, clock = services
    monkeypatch.setattr("motus.daily.choice", lambda values: values[0])
    clock[0] = datetime(2026, 11, 27, 22, 59, tzinfo=UTC)
    daily = DailyService(old_daily.database, Lexicon([noun("pêche"), noun("pomme")]), clock=lambda: clock[0])
    duels = DuelService(daily, lexicon, clock=lambda: clock[0])
    lobby = await duels.create(1, 10, 100)
    await duels.attach_message(1, lobby.number, 100, 10, 456)
    await duels.join(1, lobby.number, 200)
    await duels.start(1, lobby.number, 100)
    await duels.play(1, lobby.number, 100, "TABLE", seen=0)

    clock[0] += timedelta(minutes=1)
    await daily.open(300)
    with pytest.raises(DuelError, match="momentanément indisponible"):
        await duels.grid(1, lobby.number, 100)
    await duels.abandon(1, lobby.number, 100)
    await duels.abandon(1, lobby.number, 200)
    masked = await duels.panel(1, lobby.number)
    assert masked.status is DuelStatus.FINISHED and masked.solution is None
    await duels.published(lobby.number, 456, masked.revision, reveal_later=True)
    assert not await duels.pending_panels()

    clock[0] += timedelta(days=1)
    assert await duels.pending_panels() == [(1, lobby.number)]
    assert (await duels.panel(1, lobby.number)).solution == "pomme"
    await duels.set_sharing_preference(100, 0)
    assert (await duels.grid(1, lobby.number, 200, target=100)).attempts[0].word == "TABLE"


@pytest.mark.asyncio
async def test_grid_sharing_enforces_privacy_and_masks_chronological_attempts_across_pages(services):
    duels, daily, lexicon, clock = services
    lobby = await duels.create(1, 10, 100)
    await duels.configure(1, lobby.number, 100, DuelOptions(TrainingOptions(GameRules(5, None))), revision=lobby.revision)
    await duels.join(1, lobby.number, 200)
    await duels.start(1, lobby.number, 100)
    for seen in range(8):
        await duels.play(1, lobby.number, 100, "TABLE", seen=seen)
    await duels.play(1, lobby.number, 100, "POMME", seen=8)
    await duels.abandon(1, lobby.number, 200)

    with pytest.raises(DuelError, match="grille privée"):
        await duels.grid(1, lobby.number, 200, target=100)
    assert (await duels.grid(1, lobby.number, 100, page=1, target=100)).attempts[0].word == "TABLE"

    await duels.set_sharing_preference(100, 3)
    restarted = DuelService(daily, lexicon, clock=lambda: clock[0])
    older = await restarted.grid(1, lobby.number, 200, page=1, target=100)
    recent = await restarted.grid(1, lobby.number, 200, target=100)
    assert older.attempts == (None, None)
    assert recent.attempts[0] is None and recent.attempts[-1].word == "POMME"
    assert recent.keyboard is None and older.keyboard is None

    await restarted.set_sharing_preference(100, 0)
    assert (await duels.grid(1, lobby.number, 200, page=1, target=100)).attempts[0].word == "TABLE"
    await restarted.set_sharing_preference(100, None)
    with pytest.raises(DuelError, match="grille privée"):
        await duels.grid(1, lobby.number, 200, page=1, target=100)

    await restarted.set_sharing_preference(100, 0, first_only=True)
    next_duel = await restarted.create(2, 20, 200)
    await restarted.join(2, next_duel.number, 100)
    await restarted.start(2, next_duel.number, 200)
    private_grid = await restarted.grid(2, next_duel.number, 100)
    assert private_grid.player.sharing_configured and private_grid.player.share_hidden_attempts is None


@pytest.mark.asyncio
async def test_unsolved_rank_uses_best_single_attempt_then_total_attempts(services):
    _, daily, _, clock = services
    guesses = ("table", "tombe", "mopes", "mélos", "train")
    lexicon = Lexicon([noun(word) for word in (*guesses, "pomme")], exclusions=guesses)
    service = DuelService(daily, lexicon, clock=lambda: clock[0])
    lobby = await service.create(1, 10, 100)
    for user in (200, 300, 400, 500, 600):
        await service.join(1, lobby.number, user)
    await service.start(1, lobby.number, 100)

    for user, words in {
        100: ("MÉLOS", "TOMBE"), 200: ("MOPES",), 300: ("TRAIN", "TABLE"),
        400: ("TABLE",), 600: ("TRAIN",),
    }.items():
        for index, word in enumerate(words):
            await service.play(1, lobby.number, user, word, seen=index)

    clock[0] += timedelta(minutes=5)
    panel = await service.panel(1, lobby.number)
    assert [player.user_id for player in panel.players] == [100, 200, 400, 300, 600, 500]
    assert [(player.best_correct, player.best_present) for player in panel.players[:2]] == [(3, 0), (1, 3)]


@pytest.mark.asyncio
async def test_upgrade_recalculates_archived_ranks_and_queues_the_public_panel(tmp_path, monkeypatch):
    original = tmp_path / "migrations_v3"
    original.mkdir()
    for path in database_module.MIGRATIONS_PATH.glob("00[1-3]_*.sql"):
        (original / path.name).write_bytes(path.read_bytes())
    database = Database(tmp_path / "motus.db")
    with monkeypatch.context() as patch:
        patch.setattr(database_module, "MIGRATIONS_PATH", original)
        await database.initialize()
        async with database.transaction() as connection:
            await connection.execute(
                """INSERT INTO duels (id, guild_id, channel_id, message_id, owner_id, status, options, solution,
                    solution_key, expires_at, started_at, finished_at, revision, published_revision)
                VALUES (1, '1', '10', '500', '100', 'finished', ?, 'pomme', 'POMME',
                    '2026-11-27T12:05:00+00:00', '2026-11-27T12:00:00+00:00', '2026-11-27T12:05:00+00:00', 2, 2)""",
                (json.dumps(asdict(DuelOptions())),),
            )
            await connection.execute(
                """INSERT INTO duel_players (duel_id, user_id, status, attempt_count, rank, finished_at) VALUES
                (1, '100', 'expired', 1, 2, '2026-11-27T12:05:00+00:00'),
                (1, '200', 'expired', 0, 1, '2026-11-27T12:05:00+00:00')""",
            )
            await connection.execute(
                """INSERT INTO duel_attempts (duel_id, user_id, ordinal, word, tiles, submitted_at)
                VALUES (1, '100', 1, 'TOMBE', 'absent,correct,correct,absent,correct', '2026-11-27T12:01:00+00:00')""",
            )

    await database.initialize()
    lexicon = Lexicon([noun("pêche"), noun("pomme")])
    current = datetime(2026, 11, 28, 12, tzinfo=UTC)
    daily = DailyService(database, lexicon, clock=lambda: current)
    service = DuelService(daily, lexicon, clock=lambda: current)

    panel = await service.panel(1, 1)
    assert [(player.user_id, player.rank, player.best_correct) for player in panel.players] == [(100, 1, 3), (200, 2, 0)]
    assert await service.pending_panels() == [(1, 1)]


@pytest.mark.asyncio
async def test_tied_winners_rank_by_submission_time_even_if_processed_out_of_order(services):
    duels, _, _, clock = services
    lobby = await duels.create(1, 10, 100)
    await duels.join(1, lobby.number, 200)
    await duels.start(1, lobby.number, 100)
    first = clock[0] + timedelta(seconds=10)
    second = first + timedelta(milliseconds=200)
    clock[0] += timedelta(seconds=12)
    await duels.play(1, lobby.number, 100, "POMME", seen=0, submitted_at=second)
    await duels.play(1, lobby.number, 200, "POMME", seen=0, submitted_at=first)

    final = await duels.panel(1, lobby.number)
    assert [(player.user_id, player.finished_at) for player in final.players] == [(200, first), (100, second)]


@pytest.mark.asyncio
async def test_game_menu_lists_visible_lobbies_and_the_players_active_duels(services):
    duels, _, _, _ = services
    local = await duels.create(1, 10, 100)
    other_channel = await duels.create(1, 11, 200)
    other_guild = await duels.create(2, 10, 100)
    for lobby in (local, other_channel, other_guild):
        await duels.attach_message(lobby.guild_id, lobby.number, lobby.owner_id, lobby.channel_id, 300 + lobby.number)

    assert [entry.number for entry in await duels.available_in(1, 10, 400)] == [local.number]
    await duels.join(1, other_channel.number, 400)
    await duels.start(1, other_channel.number, 200)
    assert [entry.number for entry in await duels.available_in(1, 10, 400)] == [other_channel.number, local.number]
    assert [entry.number for entry in await duels.available_in(1, 10, 500)] == [local.number]


@pytest.mark.asyncio
async def test_migration_removes_legacy_dm_delivery_and_preserves_active_grids(tmp_path, monkeypatch):
    original = tmp_path / "migrations_v5"
    original.mkdir()
    for path in database_module.MIGRATIONS_PATH.glob("00[1-5]_*.sql"):
        (original / path.name).write_bytes(path.read_bytes())
    database = Database(tmp_path / "motus.db")
    now = datetime(2026, 11, 28, 12, tzinfo=UTC)
    daily = DailyService(database, Lexicon([noun("pêche")]), clock=lambda: now)
    lexicon = Lexicon([noun("pomme"), noun("table")], exclusions=("table",))
    duels = DuelService(daily, lexicon, clock=lambda: now)
    with monkeypatch.context() as patch:
        patch.setattr(database_module, "MIGRATIONS_PATH", original)
        await database.initialize()
        legacy_options = asdict(DuelOptions())
        del legacy_options["words"]["rules"]["expand_ligatures"]
        async with database.transaction() as connection:
            await connection.execute(
                """INSERT INTO duels
                (id, guild_id, channel_id, owner_id, status, solution, solution_key, started_at, expires_at, options)
                VALUES (1, '1', '10', '100', 'running', 'pomme', 'POMME', ?, ?, ?)""",
                (now.isoformat(), (now + timedelta(minutes=5)).isoformat(), json.dumps(legacy_options)),
            )
            await connection.execute(
                """INSERT INTO duel_players (duel_id, user_id, grid_delivery, attempt_count)
                VALUES (1, '100', 'pending', 0), (1, '200', 'pending', 1)""",
            )
            await connection.execute(
                """INSERT INTO duel_attempts (duel_id, user_id, ordinal, word, tiles, submitted_at)
                VALUES (1, '200', 1, 'TABLE', 'absent,absent,absent,absent,correct', ?)""",
                (now.isoformat(),),
            )

    await database.initialize()
    grid = await duels.grid(1, 1, 200)
    assert grid.attempts[0].word == "TABLE"
    assert grid.player.share_hidden_attempts == 0
    assert not grid.player.sharing_configured
    await duels.set_sharing_preference(200, None)
    updated = (await duels.grid(1, 1, 200)).player
    assert updated.sharing_configured and updated.share_hidden_attempts is None
    assert not grid.words.rules.expand_ligatures
    async with database.connect() as connection:
        columns = await connection.execute_fetchall("PRAGMA table_info(duel_players)")
    assert all(row["name"] != "grid_delivery" for row in columns)
