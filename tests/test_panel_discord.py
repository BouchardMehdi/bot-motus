from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.daily import PARIS, DailyBoard, DailyService
from motus.database import Database
from motus.duel_discord import DuelDiscord
from motus.game import DAILY_RULES, GameRules, GameStatus
from motus.history import HistoryService
from motus.panel_discord import ConsultView, MotusPanelButton, PanelDiscord, game_panel, help_command
from motus.profile import ProfileService
from motus.results import DailyRanking, RankedPlayer, ResultsPage, ResultsService
from motus.results_discord import show_daily_results
from motus.training import Difficulty, TrainingBoard, TrainingOptions, TrainingService
from motus.training_discord import training_menu


def make_panel(database=None):
    client = Mock(spec=discord.Client)
    client.user = SimpleNamespace(id=4444)
    daily = Mock(spec=DailyService)
    daily.database = database
    return PanelDiscord(client, daily, Mock(spec=TrainingService), Mock(spec=DuelDiscord),
                        Mock(spec=ProfileService), Mock(spec=ResultsService), Mock(spec=HistoryService))


@pytest.mark.asyncio
async def test_consult_menu_publishes_daily_ranking_without_pinging_players():
    ui = make_panel()
    day = date(2026, 11, 29)
    ui.results.ranking.return_value = DailyRanking(day, (RankedPlayer(456, 1, 2, timedelta(seconds=9)),))
    interaction = interaction_for()
    view = ConsultView(ui, interaction.user.id)
    view.select._values = ["ranking"]

    await view.select.callback(interaction)

    ui.results.ranking.assert_awaited_once_with(None)
    interaction.response.defer.assert_awaited_once_with(ephemeral=False, thinking=True)
    reply = interaction.edit_original_response.await_args.kwargs
    assert "view" not in reply
    field = reply["embed"].fields[0]
    assert field.inline and field.name == "#1 · 2/7 essais"
    assert field.value.startswith("<@456>\n") and field.value.endswith("\n*9 s*")
    assert reply["allowed_mentions"].users is False


def interaction_for(user=123, *, admin=False):
    interaction = Mock(spec=discord.Interaction)
    interaction.user = SimpleNamespace(id=user)
    interaction.channel_id = 9
    interaction.guild_id = 10
    interaction.permissions = discord.Permissions(manage_guild=admin)
    interaction.message = SimpleNamespace(author=SimpleNamespace(id=4444))
    interaction.edit_original_response = AsyncMock()
    interaction.response = Mock(spec=discord.InteractionResponse)
    return interaction


@pytest.mark.asyncio
async def test_persistent_button_dispatches_private_daily_game_after_reconstruction():
    ui = make_panel()
    ui.daily.open.return_value = DailyBoard(1, date(2026, 11, 28), DAILY_RULES, GameStatus.IN_PROGRESS, ())
    interaction = interaction_for()
    interaction.client = SimpleNamespace(panel_ui=ui)
    view = game_panel()
    assert view.is_persistent()
    assert [item.item.label for item in view.children] == ["Mot du jour", "Entraînement", "Duel", "Consulter"]

    match = MotusPanelButton.__discord_ui_compiled_template__.fullmatch("motus:panel:daily")
    button = await MotusPanelButton.from_custom_id(interaction, Mock(), match)
    await button.callback(interaction)

    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    ui.daily.open.assert_awaited_once_with(123)
    assert interaction.edit_original_response.await_args.kwargs["view"].owner_id == 123

    interaction.message.author.id = 999
    await button.callback(interaction)
    ui.daily.open.assert_awaited_once()
    assert interaction.response.send_message.await_args.kwargs["ephemeral"]


@pytest.mark.asyncio
async def test_publisher_requires_permission_and_reuses_existing_panel(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    ui = make_panel(database)
    channel = ui.client.get_partial_messageable.return_value
    channel.send = AsyncMock(return_value=SimpleNamespace(id=20))
    channel.fetch_message = AsyncMock()
    regular = interaction_for()
    admin = interaction_for(admin=True)

    await help_command(ui).callback(regular)
    assert not isinstance(regular.response.send_message.await_args.kwargs.get("view"), discord.ui.View)
    await ui.publish(regular)
    channel.send.assert_not_called()

    await help_command(ui).callback(admin)
    assert admin.response.send_message.await_args.kwargs["view"].publish.label == "Publier le panneau"
    await ui.publish(admin)
    await ui.publish(admin)
    channel.send.assert_awaited_once()
    assert channel.send.await_args.kwargs["view"].is_persistent()
    channel.fetch_message.assert_awaited_once_with(20)
    link = admin.edit_original_response.await_args.kwargs["view"].children[0]
    assert link.url == "https://discord.com/channels/10/9/20"


@pytest.mark.asyncio
@pytest.mark.parametrize("midnight", [datetime(2026, 3, 29, 22, tzinfo=UTC), datetime(2026, 10, 25, 23, tzinfo=UTC)])
async def test_daily_announcement_changes_at_paris_midnight_and_is_sent_once(tmp_path, midnight):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    before_midnight = midnight - timedelta(seconds=1)
    previous_day = before_midnight.astimezone(PARIS).date().isoformat()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels VALUES ('10', '9', '20', ?)", (previous_day,))

    ui = make_panel(database)
    send = AsyncMock()
    ui.client.get_partial_messageable.return_value.send = send

    await ui.sync_daily_announcements(before_midnight)
    send.assert_not_called()
    await ui.sync_daily_announcements(midnight)

    ui.client.get_partial_messageable.assert_called_once_with(9)
    send.assert_awaited_once()
    announcement = send.await_args.kwargs
    assert announcement["embed"].title == f"Mot du jour · {midnight.astimezone(PARIS):%d/%m/%Y}"
    assert announcement["view"].is_persistent()
    assert [item.custom_id for item in announcement["view"].children] == ["motus:panel:daily"]

    restarted = make_panel(database)
    await restarted.sync_daily_announcements(midnight + timedelta(hours=8))
    restarted.client.get_partial_messageable.assert_not_called()


@pytest.mark.asyncio
async def test_daily_announcement_catches_up_after_downtime_and_retries_a_failed_send(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels VALUES ('10', '9', '20', NULL)")
        await connection.execute("INSERT INTO motus_panels VALUES ('11', '8', '21', '2026-11-24')")
    ui = make_panel(database)
    unavailable = discord.HTTPException(SimpleNamespace(status=503, reason="Indisponible"), "")
    first_channel = AsyncMock(side_effect=[unavailable, None])
    other_channel = AsyncMock()
    ui.client.get_partial_messageable.side_effect = lambda channel: SimpleNamespace(
        send={9: first_channel, 8: other_channel}[channel],
    )
    now = datetime(2026, 11, 28, 15, tzinfo=UTC)

    await ui.sync_daily_announcements(now)
    await ui.sync_daily_announcements(now + timedelta(minutes=1))

    assert first_channel.await_count == 2
    assert first_channel.await_args_list[0].kwargs["nonce"] == first_channel.await_args_list[1].kwargs["nonce"]
    other_channel.assert_awaited_once()
    assert other_channel.await_args.kwargs["embed"].title == "Mot du jour · 28/11/2026"


@pytest.mark.asyncio
async def test_training_menu_can_start_a_configured_unlimited_game():
    training = Mock(spec=TrainingService)
    training.resume.return_value = None
    options = TrainingOptions(GameRules(6, None, False), Difficulty.COMMON, allow_feminines=False)
    training.open.return_value = TrainingBoard(1, options, GameStatus.IN_PROGRESS, 0, (), 0)
    interaction = interaction_for()
    await training_menu(interaction, training)
    setup = interaction.edit_original_response.await_args.kwargs["view"]

    button_click = interaction_for()
    await setup.customize.callback(button_click)
    modal = button_click.response.send_modal.await_args.args[0]
    selects = [item["component"] for item in modal.to_dict()["components"] if item["component"]["type"] == 3]
    assert len(selects) == 2 and all("disabled" not in item for item in selects)
    modal.length = SimpleNamespace(value="6")
    modal.limit = SimpleNamespace(value="0")
    modal.difficulty = SimpleNamespace(values=["courants"])
    modal.traits = SimpleNamespace(values=["plurals", "accents"])

    submit = interaction_for()
    await modal.on_submit(submit)

    training.open.assert_awaited_once_with(123, options)
    assert submit.edit_original_response.await_args.kwargs["view"].board.options == options


@pytest.mark.asyncio
async def test_consultation_opens_archived_results_without_a_command():
    results = Mock(spec=ResultsService)
    day = date(2026, 11, 28)
    results.results.return_value = ResultsPage(day, 0, (), False)
    awaiter = interaction_for()
    await show_daily_results(awaiter, results)
    view = awaiter.edit_original_response.await_args.kwargs["view"]
    select_date = interaction_for()
    await view.choose_date.callback(select_date)
    modal = select_date.response.send_modal.await_args.args[0]
    modal.day = SimpleNamespace(value="27/11/2026")

    await modal.on_submit(interaction_for())

    results.results.assert_awaited_with(date(2026, 11, 27))
