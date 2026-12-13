from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.daily import PARIS, DailyBoard, DailyService
from motus.database import Database
from motus.dictionary_discord import DictionaryMode, DictionarySearch, dictionary_command
from motus.duel_discord import DuelDiscord
from motus.game import DAILY_RULES, GameRules, GameStatus
from motus.history import HistoryService
from motus.lexicon import Analysis, Entry, Lexicon
from motus.panel_discord import ConsultView, MotusPanelButton, PanelDiscord, game_panel, help_command, rules_command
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
async def test_consult_opens_private_dictionary_search_with_filters():
    ui = make_panel()
    ui.daily.lexicon = Lexicon([
        Entry("règle", 1, (Analysis("règle", "NOM"),)),
        Entry("réglé", 1, (Analysis("régler", "VER", verb_forms=("par:pas:",)),)),
        Entry("réagi", 1, (Analysis("réagir", "VER", verb_forms=("par:pas:",)),)),
        Entry("regret", 1, (Analysis("regret", "NOM"),)),
    ])
    interaction = interaction_for()
    view = ConsultView(ui, interaction.user.id)
    view.select._values = ["dictionary"]

    await view.select.callback(interaction)

    modal, = interaction.response.send_modal.await_args.args
    assert isinstance(modal, DictionarySearch)
    assert "disabled" not in modal.to_components()[1]["component"]
    modal.prefix._value = "ré"
    modal.length._value = "5"
    modal.mode._values = ["daily"]
    await modal.on_submit(interaction)
    reply = interaction.response.send_message.await_args.kwargs
    assert reply["ephemeral"]
    assert reply["view"].words == ("règle", "réglé")


@pytest.mark.asyncio
async def test_dictionary_command_paginates_and_completes_only_words_matching_filters():
    words = [f"re{letter}ba" for letter in "abcdefghijklmnopqrstuvwxyz"]
    lexicon = Lexicon([
        *(Entry(word, 1, (Analysis(word, "NOM"),)) for word in words),
        Entry("réagi", 1, (Analysis("réagir", "VER", verb_forms=("par:pas:",)),)),
        Entry("regret", 1, (Analysis("regret", "NOM"),)),
    ])
    interaction = interaction_for()
    interaction.response.is_done.return_value = False
    interaction.namespace = SimpleNamespace(mode="daily", longueur=5, mot="ré")
    command = dictionary_command(lexicon)
    await command._invoke_autocomplete(interaction, "mot", interaction.namespace)
    choices, = interaction.response.autocomplete.await_args.args
    assert [choice.value for choice in choices] == words[:25]
    interaction.namespace = SimpleNamespace(mode=None, longueur=None, mot="ré")
    await command._invoke_autocomplete(interaction, "mot", interaction.namespace)
    choices, = interaction.response.autocomplete.await_args.args
    assert "réagi" in [choice.value for choice in choices]

    await command.callback(interaction, "ré", DictionaryMode.DAILY, 5)
    view = interaction.response.send_message.await_args.kwargs["view"]
    assert view.previous.disabled and not view.next_page.disabled
    assert view.words == tuple(words)
    await view.next_page.callback(interaction)
    reply = interaction.response.edit_message.await_args.kwargs
    assert words[-1] in reply["embed"].description
    assert view.next_page.disabled and not view.previous.disabled


@pytest.mark.asyncio
async def test_persistent_button_dispatches_private_daily_game_after_reconstruction():
    ui = make_panel()
    ui.daily.open.return_value = DailyBoard(1, date(2026, 11, 28), DAILY_RULES, GameStatus.IN_PROGRESS, ())
    interaction = interaction_for()
    interaction.client = SimpleNamespace(panel_ui=ui)
    view = game_panel()
    assert view.is_persistent()
    assert [item.item.label for item in view.children] == ["Mot du jour", "Défi du week-end", "Entraînement", "Duel", "Consulter"]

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
async def test_publisher_requires_permission_and_replaces_the_panel_across_channels(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    ui = make_panel(database)
    panel = SimpleNamespace(id=20, delete=AsyncMock())
    old_channel = SimpleNamespace(send=AsyncMock(return_value=panel), get_partial_message=Mock(return_value=panel))
    new_channel = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=21)))
    ui.client.get_partial_messageable.side_effect = {9: old_channel, 11: new_channel}.__getitem__
    regular = interaction_for()
    admin = interaction_for(admin=True)

    await help_command(ui).callback(regular)
    assert not isinstance(regular.response.send_message.await_args.kwargs.get("view"), discord.ui.View)
    assert "`/duel partage`" in regular.response.send_message.await_args.args[0]
    await ui.publish(regular)
    old_channel.send.assert_not_called()

    await help_command(ui).callback(admin)
    assert admin.response.send_message.await_args.kwargs["view"].publish.label == "Publier le panneau"
    await ui.publish(admin)
    async with database.transaction() as connection:
        await connection.execute("UPDATE motus_panels SET last_daily_date = '2026-11-28'")
    admin.channel_id = 11
    await ui.publish(admin)
    old_channel.send.assert_awaited_once()
    new_channel.send.assert_awaited_once()
    assert new_channel.send.await_args.kwargs["view"].is_persistent()
    old_channel.get_partial_message.assert_called_once_with(20)
    panel.delete.assert_awaited_once()
    link = admin.edit_original_response.await_args.kwargs["view"].children[0]
    assert link.url == "https://discord.com/channels/10/11/21"
    async with database.connect() as connection:
        assert [tuple(row) for row in await connection.execute_fetchall("SELECT * FROM motus_panels")] == [
            ("10", "11", "21", "2026-11-28"),
        ]
        assert not await connection.execute_fetchall("SELECT * FROM motus_panel_replacements")
        journal = await connection.execute_fetchall("SELECT action, detail, actor_id FROM admin_journal ORDER BY id")
        assert [tuple(row) for row in journal] == [
            ("Panneau publié", "<#9>", "123"),
            ("Panneau déplacé", "<#9> → <#11>", "123"),
        ]


@pytest.mark.asyncio
async def test_panel_retries_old_message_removal_without_sending_a_duplicate(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels VALUES ('10', '9', '20', '2026-11-28')")

    unavailable = discord.Forbidden(SimpleNamespace(status=403, reason="Accès refusé"), "")
    missing = discord.NotFound(SimpleNamespace(status=404, reason="Message supprimé"), "")
    old = SimpleNamespace(delete=AsyncMock(side_effect=[unavailable, missing]))
    channel = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=21)), get_partial_message=Mock(return_value=old))
    ui = make_panel(database)
    ui.client.get_partial_messageable.return_value = channel
    admin = interaction_for(admin=True)

    await ui.publish(admin)
    assert "Pour terminer le remplacement" in admin.edit_original_response.await_args.kwargs["content"]
    ui = make_panel(database)
    ui.client.get_partial_messageable.return_value = channel
    await ui.publish(admin)
    assert "Panneau remplacé" in admin.edit_original_response.await_args.kwargs["content"]
    channel.send.assert_awaited_once()
    assert old.delete.await_count == 2


@pytest.mark.asyncio
async def test_panel_weekend_button_and_rules_cover_the_new_modes(monkeypatch):
    ui = make_panel()
    interaction = interaction_for()
    interaction.client = SimpleNamespace(weekend=object())
    open_weekend = AsyncMock()
    monkeypatch.setattr("motus.panel_discord.open_weekend", open_weekend)
    await ui.handle(interaction, "weekend")
    open_weekend.assert_awaited_once_with(interaction, interaction.client.weekend)

    await rules_command.callback(interaction)
    args, kwargs = interaction.response.send_message.await_args
    assert kwargs["ephemeral"] is True
    assert len(args[0]) <= 2000
    for text in ("samedi à 14 h", "4 à 9 essais", "`/duel partage`", "Classement hebdomadaire"):
        assert text in args[0]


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
