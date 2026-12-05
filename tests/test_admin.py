from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus import database as database_module, maintenance
from motus.admin_discord import admin_commands, publish_maintenance_announcements
from motus.backup import save_backup
from motus.daily import DailyGameError, DailyService
from motus.database import Database
from motus.duel import DuelError, DuelService
from motus.game import GameStatus
from motus.lexicon import Analysis, Entry, Lexicon
from motus.training import TrainingError, TrainingService
from motus.weekend import WeekendError, WeekendService


def interaction(guild_id=10, user_id=100, channel_id=11):
    request = Mock(spec=discord.Interaction)
    request.guild_id = guild_id
    request.channel_id = channel_id
    request.user = discord.Object(id=user_id)
    request.response = Mock(spec=discord.InteractionResponse)
    return request


@pytest.mark.asyncio
async def test_shutdown_needs_the_admin_guild_account_and_confirmation(tmp_path):
    shutdown = AsyncMock()
    group = admin_commands(Database(tmp_path / "motus.db"), 10, 100, shutdown)
    stop = group.get_command("arret").callback

    for request in (interaction(guild_id=20), interaction(user_id=200), interaction(guild_id=None)):
        await stop(request, confirmer=True)
        request.response.send_message.assert_awaited_once_with(
            "Cette commande est réservée au compte d’administration.", ephemeral=True,
        )
    await stop(interaction(), confirmer=False)
    shutdown.assert_not_awaited()

    request = interaction()
    shutdown.side_effect = lambda: request.response.send_message.assert_awaited_once()
    await stop(request, confirmer=True)
    shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_maintenance_persists_and_only_blocks_new_games(tmp_path):
    path = tmp_path / "motus.db"
    database = Database(path)
    await database.initialize()
    clock = lambda: datetime(2026, 11, 29, 12, tzinfo=UTC)
    lexicon = Lexicon(
        [Entry(word, 1, (Analysis(word, "NOM"),)) for word in ("pomme", "table")],
        daily_exclusions=("table",),
    )
    daily = DailyService(database, lexicon, clock=clock)
    training = TrainingService(daily, lexicon, clock=clock)
    duels = DuelService(daily, lexicon, clock=clock)
    daily_board = await daily.open(1)
    training_board = await training.open(1)
    running = await duels.create(10, 11, 1)
    await duels.join(10, running.number, 2)
    await duels.start(10, running.number, 1)
    lobby = await duels.create(10, 11, 3)
    await duels.join(10, lobby.number, 4)

    commands = admin_commands(database, 10, 100, AsyncMock()).get_command("maintenance")
    denied = interaction(user_id=200)
    await commands.get_command("activer").callback(denied)
    assert (await daily.open(5)).status is GameStatus.IN_PROGRESS
    await commands.get_command("activer").callback(interaction())

    restarted = Database(path)
    await restarted.initialize()
    daily = DailyService(restarted, lexicon, clock=clock)
    training = TrainingService(daily, lexicon, clock=clock)
    duels = DuelService(daily, lexicon, clock=clock)
    commands = admin_commands(restarted, 10, 100, AsyncMock()).get_command("maintenance")
    request = interaction()
    await commands.get_command("statut").callback(request)
    assert "Maintenance active" in request.edit_original_response.await_args.kwargs["content"]

    with pytest.raises(DailyGameError, match="maintenance"):
        await daily.open(2)
    with pytest.raises(TrainingError, match="maintenance"):
        await training.open(2)
    with pytest.raises(DuelError, match="maintenance"):
        await duels.create(20, 22, 5)
    with pytest.raises(DuelError, match="maintenance"):
        await duels.start(10, lobby.number, 3)

    assert await daily.open(1) == daily_board
    assert (await daily.play(1, "POMME", day=daily_board.day, attempts_seen=0)).status is GameStatus.WON
    assert await training.open(1) == training_board
    assert (await training.play(1, training_board.number, "TABLE", attempts_seen=0)).status is GameStatus.WON
    with pytest.raises(TrainingError, match="maintenance"):
        await training.replay(1, training_board.number)
    assert (await duels.play(10, running.number, 1, "TABLE", seen=0)).player.status is GameStatus.WON

    await commands.get_command("desactiver").callback(interaction())
    assert (await daily.open(2)).status is GameStatus.IN_PROGRESS


@pytest.mark.asyncio
async def test_maintenance_announces_start_and_timed_end_after_restart(tmp_path, monkeypatch):
    path = tmp_path / "motus.db"
    database = Database(path)
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels (guild_id, channel_id, message_id) VALUES ('20', '22', '7')")

    now = 1_800_000_000
    monkeypatch.setattr(maintenance, "time", lambda: now)
    client = Mock(spec=discord.Client)
    channels = {channel_id: Mock(spec=discord.PartialMessageable) for channel_id in (11, 22)}
    client.get_partial_messageable.side_effect = channels.__getitem__
    group = admin_commands(database, 10, 100, AsyncMock()).get_command("maintenance")
    enable = group.get_command("activer")
    await enable.callback(interaction(), duree_minutes=1)
    await publish_maintenance_announcements(client, database)
    for channel in channels.values():
        channel.send.assert_awaited_once()
        assert "est en maintenance" in channel.send.await_args.args[0]
        assert f"<t:{now + 60}:R>" in channel.send.await_args.args[0]
        assert channel.send.await_args.kwargs["allowed_mentions"].everyone is False

    now += 60
    restarted = Database(path)
    await restarted.initialize()
    unavailable = discord.HTTPException(SimpleNamespace(status=503, reason="Indisponible"), "")
    channels[22].send.side_effect = [unavailable, None]
    await publish_maintenance_announcements(client, restarted)
    await publish_maintenance_announcements(client, restarted)
    await publish_maintenance_announcements(client, restarted)
    assert channels[11].send.await_count == 2
    assert channels[22].send.await_count == 3
    assert channels[22].send.await_args_list[-2].kwargs["nonce"] == channels[22].send.await_args.kwargs["nonce"]
    for channel in channels.values():
        assert "de nouveau disponible" in channel.send.await_args.args[0]


@pytest.mark.asyncio
async def test_manual_reopening_announces_once_in_the_admin_guild_panel(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels (guild_id, channel_id, message_id) VALUES ('10', '22', '7')")
    client = Mock(spec=discord.Client)
    channel = Mock(spec=discord.PartialMessageable)
    client.get_partial_messageable.return_value = channel
    commands = admin_commands(database, 10, 100, AsyncMock()).get_command("maintenance")

    await commands.get_command("activer").callback(interaction())
    await commands.get_command("activer").callback(interaction())
    await commands.get_command("desactiver").callback(interaction(channel_id=33))
    await commands.get_command("desactiver").callback(interaction(channel_id=33))
    await publish_maintenance_announcements(client, database)

    assert [call.args[0] for call in client.get_partial_messageable.call_args_list] == [22, 22]
    first, second = channel.send.await_args_list
    assert "est en maintenance" in first.args[0]
    assert "de nouveau disponible" in second.args[0]


@pytest.mark.asyncio
async def test_timed_maintenance_reopens_games_at_the_saved_deadline(tmp_path, monkeypatch):
    path = tmp_path / "motus.db"
    database = Database(path)
    await database.initialize()
    now = 1_800_000_000
    monkeypatch.setattr(maintenance, "time", lambda: now)
    commands = admin_commands(database, 10, 100, AsyncMock()).get_command("maintenance")
    enable = commands.get_command("activer")
    parameter = next(parameter for parameter in enable.parameters if parameter.name == "duree_minutes")
    assert parameter.name == "duree_minutes" and not parameter.required and parameter.min_value == 1
    for name in ("activer", "desactiver", "statut"):
        mode = next(parameter for parameter in commands.get_command(name).parameters if parameter.name == "mode")
        assert not mode.required and mode.default == "tout"
        assert {choice.value for choice in mode.choices} == {"tout", "quotidien", "entrainement", "duel", "weekend"}
    request = interaction()
    await enable.callback(request, duree_minutes=30)
    deadline = now + 30 * 60
    assert f"<t:{deadline}:f>" in request.edit_original_response.await_args.kwargs["content"]

    restarted = Database(path)
    await restarted.initialize()
    daily = DailyService(restarted, Lexicon([Entry("pomme", 1, (Analysis("pomme", "NOM"),))]))
    commands = admin_commands(restarted, 10, 100, AsyncMock()).get_command("maintenance")
    now = deadline - 1
    request = interaction()
    await commands.get_command("statut").callback(request)
    assert f"<t:{deadline}:R>" in request.edit_original_response.await_args.kwargs["content"]
    with pytest.raises(DailyGameError, match="maintenance"):
        await daily.open(1)

    now = deadline
    assert (await daily.open(1)).status is GameStatus.IN_PROGRESS
    request = interaction()
    await commands.get_command("statut").callback(request)
    assert "Maintenance inactive" in request.edit_original_response.await_args.kwargs["content"]

    await enable.callback(interaction(), duree_minutes=5)
    await enable.callback(interaction())
    now += 5 * 60
    with pytest.raises(DailyGameError, match="maintenance"):
        await daily.open(2)


@pytest.mark.asyncio
async def test_maintenance_modes_have_independent_deadlines_and_allow_resuming_weekend_games(tmp_path, monkeypatch):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    now = 1_800_000_000
    monkeypatch.setattr(maintenance, "time", lambda: now)
    monkeypatch.setattr("motus.weekend.choice", lambda choices: choices[0])
    monkeypatch.setattr("motus.weekend._MIN_PROPOSALS", 1)
    clock = lambda: datetime(2026, 12, 5, 15, tzinfo=UTC)
    lexicon = Lexicon([
        Entry(word, 12, (Analysis(word, "NOM"),)) for word in ("pomme", "table", "mur")
    ], daily_exclusions=("table",))
    daily = DailyService(database, lexicon, clock=clock)
    training = TrainingService(daily, lexicon, clock=clock)
    duels = DuelService(daily, lexicon, clock=clock)
    weekend = WeekendService(daily, lexicon, clock=clock)
    initial = await weekend.open(1)
    commands = admin_commands(database, 10, 100, AsyncMock()).get_command("maintenance")
    enable = commands.get_command("activer").callback
    disable = commands.get_command("desactiver").callback

    await enable(interaction(channel_id=11), mode="weekend", duree_minutes=1)
    await enable(interaction(channel_id=12), mode="duel", duree_minutes=5)
    assert await weekend.open(1) == initial
    with pytest.raises(WeekendError, match="Défi du week-end en maintenance"):
        await weekend.open(2)
    with pytest.raises(DuelError, match="Duel en maintenance"):
        await duels.create(10, 11, 1)
    assert (await daily.open(2)).status is GameStatus.IN_PROGRESS
    assert (await training.open(2)).status is GameStatus.IN_PROGRESS

    request = interaction()
    await commands.get_command("statut").callback(request, mode="duel")
    assert f"<t:{now + 300}:R>" in request.edit_original_response.await_args.kwargs["content"]
    assert "Défi du week-end" not in request.edit_original_response.await_args.kwargs["content"]

    now += 60
    assert (await weekend.open(2)).status is GameStatus.IN_PROGRESS
    with pytest.raises(DuelError, match="maintenance"):
        await duels.create(10, 11, 1)

    await enable(interaction(), mode="tout")
    await disable(interaction(), mode="duel")
    await duels.create(10, 11, 1)
    with pytest.raises(TrainingError, match="maintenance"):
        await training.open(3)


@pytest.mark.asyncio
async def test_migration_preserves_global_state_and_targeted_announcements(tmp_path, monkeypatch):
    database = Database(tmp_path / "motus.db")
    old_migrations = tmp_path / "migrations"
    old_migrations.mkdir()
    for path in database_module.MIGRATIONS_PATH.glob("[0-9][0-9][0-9]_*.sql"):
        if int(path.name[:3]) < 24:
            (old_migrations / path.name).write_bytes(path.read_bytes())

    now = 1_800_000_000
    monkeypatch.setattr(maintenance, "time", lambda: now)
    with monkeypatch.context() as old:
        old.setattr(database_module, "MIGRATIONS_PATH", old_migrations)
        await database.initialize()
        async with database.transaction() as connection:
            await connection.execute(
                "UPDATE maintenance SET active=1, ends_at=?, fallback_channel_id='11'", (now + 60,),
            )
            await connection.execute(
                "INSERT INTO maintenance_announcements (channel_id,active,ends_at) VALUES ('11',1,?)", (now + 60,),
            )
    await database.initialize()
    async with database.connect() as connection:
        assert await maintenance.status(connection) == dict.fromkeys(maintenance.Mode, now + 60)

    commands = admin_commands(database, 10, 100, AsyncMock()).get_command("maintenance")
    await commands.get_command("desactiver").callback(interaction(channel_id=99), mode="duel")
    client = Mock(spec=discord.Client)
    channel = Mock(spec=discord.PartialMessageable)
    client.get_partial_messageable.return_value = channel
    await publish_maintenance_announcements(client, database)
    assert [call.args[0] for call in client.get_partial_messageable.call_args_list] == [11, 11]
    legacy, partial = channel.send.await_args_list
    assert "Motus est en maintenance" in legacy.args[0]
    assert "Maintenance terminée · Duel**" in partial.args[0]

    now += 60
    await publish_maintenance_announcements(client, database)
    end = channel.send.await_args.args[0]
    assert "Maintenance terminée · Mot du jour, Entraînement, Défi du week-end" in end


@pytest.mark.asyncio
async def test_scheduled_maintenance_starts_and_ends_on_time_and_can_be_cancelled(tmp_path, monkeypatch):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    start = int(datetime(2026, 12, 6, 21, tzinfo=UTC).timestamp())
    now = start - 60
    monkeypatch.setattr(maintenance, "time", lambda: now)
    admin = admin_commands(database, 10, 100, AsyncMock())
    commands = admin.get_command("maintenance")
    enable = commands.get_command("activer").callback
    request = interaction()
    await enable(request, mode="duel", debut="06/12/2026 22:00", duree_minutes=30)
    expected_end = start + 30 * 60
    assert f"<t:{start}:f> au <t:{expected_end}:f>" in request.edit_original_response.await_args.kwargs["content"]

    request = interaction()
    await enable(request, mode="duel", debut="06/12/2026 22:10", duree_minutes=10)
    assert "déjà planifié" in request.edit_original_response.await_args.kwargs["content"]
    await enable(interaction(), mode="weekend", debut="06/12/2026 22:10", duree_minutes=10)
    await commands.get_command("annuler").callback(interaction(), numero=2)
    request = interaction()
    await commands.get_command("statut").callback(request)
    status_text = request.edit_original_response.await_args.kwargs["content"]
    assert "#1 · Duel" in status_text and "#2" not in status_text

    restarted = Database(database.path)
    await restarted.initialize()
    async with restarted.connect() as connection:
        assert not await maintenance.is_active(connection, maintenance.Mode.DUEL)
        now = start
        assert await maintenance.is_active(connection, maintenance.Mode.DUEL)
        assert not await maintenance.is_active(connection, maintenance.Mode.DAILY)

    client = Mock(spec=discord.Client)
    channel = Mock(spec=discord.PartialMessageable)
    client.get_partial_messageable.return_value = channel
    await publish_maintenance_announcements(client, restarted)
    assert f"Réouverture prévue <t:{expected_end}:R>" in channel.send.await_args.args[0]
    now = expected_end
    await publish_maintenance_announcements(client, restarted)
    assert "Maintenance terminée · Duel" in channel.send.await_args.args[0]

    request = interaction()
    await admin.get_command("journal").callback(request)
    fields = request.edit_original_response.await_args.kwargs["embed"].fields
    assert [field.name for field in fields] == [
        "Fin automatique de la maintenance", "Maintenance planifiée démarrée",
        "Maintenance planifiée annulée", "Maintenance planifiée", "Maintenance planifiée",
    ]
    assert "Motus" in fields[0].value and "<@100>" in fields[2].value


@pytest.mark.asyncio
async def test_admin_can_inspect_and_restore_a_retired_word_with_audit(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO word_polls VALUES ('PECHE', 'pêche', '2026-12-01T10:00:00+00:00')")
        await connection.executemany("INSERT INTO word_votes VALUES ('PECHE', ?, ?)", (("1", 1), ("2", 1), ("3", 1), ("4", 0)))

    admin = admin_commands(database, 10, 100, AsyncMock())
    dictionary = admin.get_command("dictionnaire")
    request = interaction()
    await dictionary.get_command("retires").callback(request)
    field, = request.edit_original_response.await_args.kwargs["embed"].fields
    assert field.name == "PÊCHE" and "3 pour le retrait · 1 contre" in field.value

    restore = dictionary.get_command("reintegrer").callback
    denied = interaction(user_id=200)
    await restore(denied, mot="pêche", motif="Sans autorisation")
    denied.response.send_message.assert_awaited_once()
    await restore(interaction(), mot="PECHE", motif="  Graphie confirmée  ")
    async with database.connect() as connection:
        assert not await connection.execute_fetchall("SELECT * FROM word_polls")
        assert not await connection.execute_fetchall("SELECT * FROM word_votes")
        row, = await connection.execute_fetchall("SELECT * FROM admin_journal")
        assert row["actor_id"] == "100" and row["action"] == "Mot réintégré"
        assert "3 pour le retrait, 1 contre · Motif — Graphie confirmée" in row["detail"]


@pytest.mark.asyncio
async def test_diagnostic_reads_backup_and_tracks_a_failed_publication_through_retry(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute(
            "INSERT INTO motus_panels (guild_id, channel_id, message_id, last_daily_date) VALUES ('10','11','12','2099-12-31')",
        )
    save_backup(database.path, tmp_path / "copie.sqlite3")

    admin = admin_commands(database, 10, 100, AsyncMock())
    await admin.get_command("maintenance").get_command("activer").callback(interaction(), mode="duel")
    client = Mock(spec=discord.Client)
    channel = Mock(spec=discord.PartialMessageable)
    channel.send.side_effect = [discord.HTTPException(SimpleNamespace(status=503, reason="Indisponible"), ""), None]
    client.get_partial_messageable.return_value = channel
    await publish_maintenance_announcements(client, database)

    request = interaction()
    request.client = client
    await admin.get_command("diagnostic").callback(request)
    request.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    embed = request.edit_original_response.await_args.kwargs["embed"]
    assert "SQLite accessible" in embed.description and "<t:" in embed.description
    assert "Maintenance · **1**" in embed.fields[0].value
    assert "Panneau accessible" in embed.fields[1].value
    assert "Maintenance · <#11> · HTTP 503" in embed.fields[2].value
    channel.fetch_message.assert_awaited_once_with(12)

    await publish_maintenance_announcements(client, database)
    await admin.get_command("diagnostic").callback(request)
    embed = request.edit_original_response.await_args.kwargs["embed"]
    assert "Maintenance" not in embed.fields[0].value
    assert all("Incidents" not in field.name for field in embed.fields)
