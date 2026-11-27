from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.duel import DuelGrid, DuelOptions, DuelPanel, DuelPlayer, DuelService, DuelStatus
from motus.duel_discord import DuelButton, DuelDiscord, _config_values, panel_embed, panel_view, parse_options
from motus.game import GameStatus

NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)


def panel(status=DuelStatus.WAITING):
    return DuelPanel(1, 10, 100, 1234, 111, status, DuelOptions(), (DuelPlayer(111, GameStatus.IN_PROGRESS, 0, None, None),), NOW, None, 2)


def interaction_for(user):
    interaction = Mock(spec=discord.Interaction)
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.response.is_done.return_value = True
    interaction.edit_original_response = AsyncMock()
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
    assert reply["embed"].title == "Grille du duel #1"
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
        assert updated["embed"].title == "Grille du duel #1"
        assert updated["view"].owner == interaction.user.id
        assert updated["view"].grid.player.user_id == interaction.user.id
    expired.edit_original_response.assert_awaited_once()
    left.edit_original_response.assert_awaited_once()
    client.create_dm.assert_not_called()

    await ui.sync_grids()
    assert service.grid.await_count == 2
