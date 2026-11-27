from datetime import UTC, datetime
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.duel import DuelGrid, DuelOptions, DuelPanel, DuelPlayer, DuelService, DuelStatus
from motus.duel_discord import DuelButton, DuelDiscord, DuelGuessModal, _config_values, panel_embed, panel_view, parse_options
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
async def test_auto_delivers_a_playable_dm_and_handles_a_player_with_closed_dms():
    service = Mock(spec=DuelService)
    service.pending_grids.return_value = [(10, 1, 222), (10, 1, 333)]
    lobby = panel()

    async def grid_for(guild, number, user):
        return DuelGrid(number, guild, replace(lobby.players[0], user_id=user), lobby.options.words, DuelStatus.RUNNING, NOW, (), 0)

    service.grid.side_effect = grid_for
    client = Mock(spec=discord.Client)
    delivered = SimpleNamespace(send=AsyncMock())
    blocked = SimpleNamespace(send=AsyncMock(side_effect=discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "closed")))

    async def channel_for(user):
        return delivered if user.id == 222 else blocked

    client.create_dm.side_effect = channel_for
    await DuelDiscord(client, service).sync_grids()

    assert delivered.send.await_args.kwargs["embed"].title == "Grille du duel #1"
    acknowledgments = {(call.args, call.kwargs["sent"]) for call in service.mark_grid_delivery.await_args_list}
    assert acknowledgments == {((1, 222), True), ((1, 333), False)}
    view = delivered.send.await_args.kwargs["view"]
    modal = DuelGuessModal(view)
    modal.word = Mock(value="POMME")
    interaction = interaction_for(222)
    interaction.guild_id = None
    interaction.created_at = NOW
    service.play.return_value = view.grid

    assert await modal.interaction_check(interaction)
    await modal.on_submit(interaction)

    service.play.assert_awaited_once_with(10, 1, 222, "POMME", seen=0, submitted_at=NOW)
