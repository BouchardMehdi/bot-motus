from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.duel import DuelGrid, DuelOptions, DuelPanel, DuelPlayer, DuelService, DuelStatus
from motus.duel_discord import DuelButton, DuelDiscord, DuelGridView, _config_values, duel_commands, panel_embed, panel_view, parse_options
from motus.game import Attempt, GameStatus, Tile

NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)


def panel(status=DuelStatus.WAITING):
    return DuelPanel(1, 10, 100, 1234, 111, status, DuelOptions(), (DuelPlayer(111, GameStatus.IN_PROGRESS, 0, None, None),), NOW, None, 2)


def interaction_for(user):
    interaction = Mock(spec=discord.Interaction)
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.response.is_done.return_value = True
    interaction.edit_original_response = AsyncMock(return_value=SimpleNamespace(id=100000 + user))
    interaction.message = SimpleNamespace(id=1234)
    interaction.guild_id = 10
    interaction.channel_id = 100
    interaction.user = SimpleNamespace(id=user)
    interaction.is_expired.return_value = False
    return interaction


@pytest.mark.asyncio
async def test_configuration_and_persistent_public_controls():
    text = "\n".join(f"{key}={value}" for key, value in _config_values(DuelOptions()).items())
    assert parse_options(text) == DuelOptions()
    assert parse_options(text.replace("essais=7", "essais=0")).words.rules.max_attempts is None
    view = panel_view(panel())
    assert view.is_persistent()
    assert {item.custom_id.rsplit(":", 1)[1] for item in view.children} == {"join", "leave", "config", "start", "cancel"}
    assert "1/10 joueurs" in panel_embed(panel()).description
    assert panel_view(panel(DuelStatus.EXPIRED)) is None


@pytest.mark.asyncio
async def test_reconstructed_button_uses_verified_message_and_ephemeral_acknowledgment():
    service = Mock(spec=DuelService)
    service.panel.return_value = panel()
    ui = DuelDiscord(Mock(spec=discord.Client), service)
    button = await DuelButton.from_custom_id(Mock(), Mock(), DuelButton.__discord_ui_compiled_template__.fullmatch("motus:duel:1:join"))
    interaction = interaction_for(222)
    interaction.client = SimpleNamespace(duel_ui=ui)

    await button.callback(interaction)

    service.join.assert_awaited_once_with(10, 1, 222)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    interaction.message.id = 9876
    await button.callback(interaction)
    service.join.assert_awaited_once()
    assert "ne correspond plus" in interaction.edit_original_response.await_args.kwargs["content"]


@pytest.mark.asyncio
async def test_start_button_opens_the_creators_grid_directly_in_private():
    service = Mock(spec=DuelService)
    lobby = panel()
    service.panel.return_value = lobby
    service.grid.return_value = DuelGrid(1, 10, lobby.players[0], lobby.options.words, DuelStatus.RUNNING, NOW, (), 0)
    interaction = interaction_for(111)

    await DuelDiscord(Mock(spec=discord.Client), service).public_action(interaction, 1, "start")

    service.start.assert_awaited_once_with(10, 1, 111)
    service.grid.assert_awaited_once_with(10, 1, 111)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    reply = interaction.edit_original_response.await_args.kwargs
    assert reply["view"].children[0].children[0].content.startswith("### Grille du duel #1")
    assert reply["view"].has_components_v2()
    assert reply["attachments"] == []
    assert not reply["view"].guess.disabled


@pytest.mark.asyncio
async def test_public_sync_edits_stored_message_and_marks_revision():
    service = Mock(spec=DuelService)
    service.pending_panels.return_value = [(10, 1)]
    service.panel.return_value = panel(DuelStatus.RUNNING)
    client = Mock(spec=discord.Client)
    message = client.get_partial_messageable.return_value.get_partial_message.return_value
    message.edit = AsyncMock()

    await DuelDiscord(client, service).sync_panels()

    client.get_partial_messageable.assert_called_once_with(100)
    client.get_partial_messageable.return_value.get_partial_message.assert_called_once_with(1234)
    assert "En cours" in message.edit.await_args.kwargs["embed"].description
    assert message.edit.await_args.kwargs["allowed_mentions"].users is False
    service.published.assert_awaited_once_with(1, 1234, 2, reveal_later=False)


@pytest.mark.asyncio
async def test_launch_replaces_each_join_response_with_its_owners_grid_in_the_lobby():
    service = Mock(spec=DuelService)
    lobby = panel()
    joined = tuple(replace(lobby.players[0], user_id=user) for user in (222, 333, 444, 555))
    lobby = replace(lobby, players=(*lobby.players, *joined))
    service.panel.return_value = lobby

    async def grid_for(guild, number, user):
        return DuelGrid(number, guild, replace(lobby.players[0], user_id=user), lobby.options.words, DuelStatus.RUNNING, NOW, (), 0)

    service.grid.side_effect = grid_for
    client = Mock(spec=discord.Client)
    ui = DuelDiscord(client, service)
    first, second, expired, left = (interaction_for(user) for user in (222, 333, 444, 555))
    for interaction in (first, second, expired, left):
        await ui.public_action(interaction, 1, "join")
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        assert "ici au lancement" in interaction.edit_original_response.await_args.kwargs["content"]

    await ui.sync_grids()
    service.grid.assert_not_called()
    await ui.public_action(interaction_for(555), 1, "leave")
    expired.is_expired.return_value = True
    service.panel.return_value = replace(lobby, status=DuelStatus.RUNNING, players=lobby.players[:-1])
    await ui.sync_grids()

    assert {call.args for call in service.grid.await_args_list} == {(10, 1, 222), (10, 1, 333)}
    for interaction in (first, second):
        updated = interaction.edit_original_response.await_args.kwargs
        assert updated["content"] is None
        assert updated["view"].children[0].children[0].content.startswith("### Grille du duel #1")
        assert updated["view"].owner == interaction.user.id
        assert updated["view"].grid.player.user_id == interaction.user.id
    expired.edit_original_response.assert_awaited_once()
    left.edit_original_response.assert_awaited_once()
    client.create_dm.assert_not_called()

    await ui.sync_grids()
    assert service.grid.await_count == 2


@pytest.mark.asyncio
async def test_deadline_refreshes_open_grids_and_old_button_cannot_open_guess_modal(monkeypatch):
    monkeypatch.setattr(discord.utils, "utcnow", lambda: NOW)
    service = Mock(spec=DuelService)
    lobby = panel()
    player = lobby.players[0]
    running = DuelGrid(1, 10, player, lobby.options.words, DuelStatus.RUNNING, NOW, (), 0)
    timed_out = replace(player, status=GameStatus.EXPIRED, rank=1)
    finished = replace(running, status=DuelStatus.FINISHED, player=timed_out)
    service.grid.side_effect = [running, finished, finished]
    service.panel.return_value = replace(lobby, status=DuelStatus.FINISHED, time_elapsed=True)
    ui = DuelDiscord(Mock(spec=discord.Client), service)
    original = interaction_for(111)

    await ui.show_grid(original, 1)
    old_view = original.edit_original_response.await_args.kwargs["view"]
    await ui.sync_grids()

    ended = original.edit_original_response.await_args.kwargs
    assert ended["view"].guess.disabled
    assert "Temps écoulé" in ended["view"].children[0].children[0].content
    reply = interaction_for(111)
    await old_view.guess.callback(reply)
    reply.response.send_modal.assert_not_called()
    assert reply.edit_original_response.await_args.kwargs["view"].guess.disabled


@pytest.mark.asyncio
async def test_end_announcement_and_results_command_publish_in_the_duel_channel():
    service = Mock(spec=DuelService)
    finished = replace(panel(DuelStatus.FINISHED), solution="pomme", time_elapsed=True)
    service.panel.return_value = finished
    service.pending_announcements.side_effect = [[(10, 1)], []]
    client = Mock(spec=discord.Client)
    channel = client.get_partial_messageable.return_value
    channel.send = AsyncMock()
    ui = DuelDiscord(client, service)

    await ui.sync_announcements()
    await ui.sync_announcements()
    channel.send.assert_awaited_once()
    payload = channel.send.await_args.kwargs
    assert "Temps écoulé" in payload["content"]
    assert "POMME" in payload["embed"].description
    client.get_partial_messageable.assert_called_once_with(100)
    service.mark_announced.assert_awaited_once_with(1)

    interaction = interaction_for(999)
    await duel_commands(ui).get_command("resultats").callback(interaction, numero=1)
    interaction.response.defer.assert_awaited_once_with(ephemeral=False, thinking=True)
    assert "POMME" in interaction.edit_original_response.await_args.kwargs["embed"].description

    other_channel = interaction_for(999)
    other_channel.channel_id = 200
    await duel_commands(ui).get_command("resultats").callback(other_channel, numero=1)
    assert "embed" not in other_channel.edit_original_response.await_args.kwargs


@pytest.mark.asyncio
async def test_any_reader_can_open_private_details_from_the_public_result_card():
    service = Mock(spec=DuelService)
    player = DuelPlayer(111, GameStatus.WON, 3, NOW, 1)
    service.panel.return_value = replace(panel(DuelStatus.FINISHED), players=(player,), solution="pomme")
    client = Mock(spec=discord.Client)
    client.user = SimpleNamespace(id=1111)
    ui = DuelDiscord(client, service)
    reader = interaction_for(999)
    reader.message = SimpleNamespace(id=4321, author=SimpleNamespace(id=1111), webhook_id=None)

    await ui.public_action(reader, 1, "results")

    reader.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    assert reader.edit_original_response.await_args.kwargs["view"].owner == 999


@pytest.mark.asyncio
async def test_rematch_button_publishes_once_and_confirms_other_players_privately():
    service = Mock(spec=DuelService)
    original = panel(DuelStatus.FINISHED)
    rematch = replace(panel(), number=2, message_id=None, rematch_of=1)
    service.panel.return_value = original
    service.rematch.side_effect = [rematch, replace(rematch, message_id=2000)]
    client = Mock(spec=discord.Client)
    client.user = SimpleNamespace(id=555)
    ui = DuelDiscord(client, service)
    button = next(item for item in panel_view(original).children if item.item.label == "Revanche")
    match = DuelButton.__discord_ui_compiled_template__.fullmatch(button.custom_id)
    button = await DuelButton.from_custom_id(Mock(), Mock(), match)

    initiator = interaction_for(111)
    initiator.client = SimpleNamespace(duel_ui=ui)
    initiator.channel = Mock(spec=discord.TextChannel)
    initiator.channel.id = 100
    initiator.channel.send.return_value = SimpleNamespace(id=2000)
    await button.callback(initiator)

    payload = initiator.channel.send.await_args.kwargs
    assert "Revanche du duel #1" in payload["embed"].description
    assert [item.item.label for item in payload["view"].children] == [
        "Confirmer ma place", "Quitter", "Lancer la partie", "Annuler",
    ]
    assert payload["nonce"] == "dr:2"
    service.attach_message.assert_awaited_once_with(10, 2, 111, 100, 2000)

    player = interaction_for(222)
    player.client = initiator.client
    player.message = SimpleNamespace(id=9876, author=client.user)
    await button.callback(player)
    service.rematch.assert_awaited_with(10, 1, 222)
    player.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    assert player.edit_original_response.await_args.kwargs["content"] == "Ta place est confirmée pour la revanche #2."
    assert ui._waiting_grids[2, 222] is player
    service.attach_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_grid_owner_can_configure_sharing_and_a_reader_sees_masked_rows():
    service = Mock(spec=DuelService)
    ui = DuelDiscord(Mock(spec=discord.Client), service)
    owner = DuelPlayer(111, GameStatus.WON, 2, NOW, 1)
    grid = DuelGrid(1, 10, owner, DuelOptions().words, DuelStatus.FINISHED, NOW, (), 0)
    service.grid.return_value = replace(grid, player=replace(owner, share_hidden_attempts=2, sharing_configured=True))
    view = DuelGridView(ui, grid, 111, None)
    interaction = interaction_for(111)

    await view.sharing.callback(interaction)
    sharing = interaction.response.edit_message.await_args.kwargs["view"]
    sharing.visibility._values = ["partial"]
    choose = interaction_for(111)
    await sharing.visibility.callback(choose)
    modal, = choose.response.send_modal.await_args.args
    fields = modal.to_dict()["components"]
    assert [field["label"] for field in fields] == ["Nombre d’essais à masquer"]
    assert modal.count.default == "2"
    service.set_sharing_preference.assert_not_awaited()

    submit = interaction_for(111)
    modal.count = SimpleNamespace(value="2")
    await modal.on_submit(submit)
    service.set_sharing_preference.assert_awaited_once_with(111, 2, first_only=True)
    card = submit.edit_original_response.await_args.kwargs["view"].children[0]
    assert "2 premiers essais masqués" in card.children[0].content
    assert all(button.label != "Partage de ma grille" for row in card.children if isinstance(row, discord.ui.ActionRow)
               for button in row.children)

    shared = replace(grid, attempts=(None, Attempt("POMME", (Tile.CORRECT,) * 5)))
    reader = DuelGridView(ui, shared, 222, 111)
    contents = "\n".join(
        item.content for item in reader.children[0].children if isinstance(item, discord.ui.TextDisplay)
    )
    assert "⬛ ⬛ ⬛ ⬛ ⬛" in contents
    assert "premiers essais" in contents and "🟩 P" in contents
    assert not any(isinstance(item, discord.ui.ActionRow) for item in reader.children[0].children)


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "hidden", "label"), [
    ("private", None, "Grille privée"),
    ("full", 0, "Grille complète"),
])
async def test_sharing_command_saves_simple_choices_without_a_modal(mode, hidden, label):
    service = Mock(spec=DuelService)
    service.sharing_preference.return_value = 4
    ui = DuelDiscord(Mock(spec=discord.Client), service)
    interaction = interaction_for(111)

    await duel_commands(ui).get_command("partage").callback(interaction)
    service.sharing_preference.assert_awaited_once_with(111)
    reply = interaction.response.send_message.await_args.kwargs
    assert reply["ephemeral"]
    sharing = reply["view"]
    sharing.visibility._values = [mode]

    submit = interaction_for(111)
    await sharing.visibility.callback(submit)
    submit.response.send_modal.assert_not_awaited()
    submit.response.defer.assert_awaited_once_with()
    service.set_sharing_preference.assert_awaited_once_with(111, hidden)
    card = submit.edit_original_response.await_args.kwargs["view"].children[0]
    assert label in card.children[0].content
