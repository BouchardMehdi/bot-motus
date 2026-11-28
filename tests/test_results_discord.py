from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.game import GameStatus, Tile
from motus.results import Result, ResultGrid, ResultsPage, ResultsService
from motus.results_discord import GridSelect, ResultsView, history_command, result_card, results_command

DAY = date(2026, 11, 27)
ENTRY = Result(1, DAY, 456, GameStatus.WON, 1, 7, datetime(2026, 11, 27, 10, tzinfo=UTC))


def interaction_for(player_id):
    interaction = Mock(spec=discord.Interaction)
    interaction.user = SimpleNamespace(id=player_id, display_name="Alix")
    interaction.client = Mock(spec=discord.Client)
    interaction.client.get_user.return_value = SimpleNamespace(display_name="Camille")
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.edit_original_response = AsyncMock()
    return interaction


def test_colors_only_payload_has_no_words_and_displays_paris_time():
    grid = ResultGrid(ENTRY, ((Tile.CORRECT,) * 5,), None)
    card = result_card(grid, "Camille")
    header, rows, footer = (item.content for item in card.children if isinstance(item, discord.ui.TextDisplay))
    assert "POMME" not in header + rows
    assert "Camille" in header
    assert "11:00:00 (Paris)" in header
    assert "minuit" in footer
    revealed = result_card(ResultGrid(ENTRY, grid.tiles, ("POMME",), solution="POMME"), "Camille")
    assert revealed.children[0].content.endswith("**POMME**")


@pytest.mark.asyncio
async def test_results_and_history_commands_keep_responses_private():
    service = Mock(spec=ResultsService)
    service.results.return_value = ResultsPage(DAY, 0, (ENTRY,), False)
    service.history.return_value = ResultsPage(None, 0, (), False)
    results = interaction_for(123)
    history = interaction_for(123)

    await results_command(service).callback(results, jour="27/11/2026")
    await history_command(service).callback(history)

    service.results.assert_awaited_once_with(DAY)
    service.history.assert_awaited_once_with(123)
    for interaction in (results, history):
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    assert results.edit_original_response.await_args.kwargs["allowed_mentions"].users is False
    assert history.edit_original_response.await_args.kwargs["view"] is None


@pytest.mark.asyncio
async def test_view_checks_owner_and_loads_grid_again_for_the_viewer():
    service = Mock(spec=ResultsService)
    service.result_grid.return_value = ResultGrid(ENTRY, ((Tile.CORRECT,) * 5,), None)
    view = ResultsView(service, ResultsPage(DAY, 0, (ENTRY,), False), 123)
    other = interaction_for(999)
    owner = interaction_for(123)

    assert not await view.interaction_check(other)
    other.response.send_message.assert_awaited_once()
    service.result_grid.assert_not_called()
    select = next(item for item in view.children if isinstance(item, GridSelect))
    select._values = ["999"]
    await select.callback(owner)
    service.result_grid.assert_not_called()
    owner.response.send_message.assert_awaited_once_with("Cette partie n’est pas dans la liste.", ephemeral=True)

    owner = interaction_for(123)
    select._values = ["0"]
    await select.callback(owner)
    service.result_grid.assert_awaited_once_with(123, 456, DAY)
    owner.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    reply = owner.edit_original_response.await_args.kwargs
    assert reply["attachments"] == []
    assert reply["view"].has_components_v2()
    payload = str(reply["view"].to_components())
    assert "🟩 🟩 🟩 🟩 🟩" in payload
    assert "POMME" not in payload


@pytest.mark.asyncio
async def test_history_date_opens_the_callers_grid_with_its_revealed_words():
    service = Mock(spec=ResultsService)
    service.history_grid.return_value = ResultGrid(ENTRY, ((Tile.CORRECT,) * 5,), ("POMME",), solution="POMME")
    view = ResultsView(service, ResultsPage(None, 0, (ENTRY,), False), 456)
    interaction = interaction_for(456)
    await view.choose_date.callback(interaction)
    modal = interaction.response.send_modal.await_args.args[0]
    modal.day = SimpleNamespace(value="27/11/2026")
    submitted = interaction_for(456)

    await modal.on_submit(submitted)

    service.history_grid.assert_awaited_once_with(456, DAY)
    reply = submitted.edit_original_response.await_args.kwargs
    texts = [item.content for item in reply["view"].walk_children() if isinstance(item, discord.ui.TextDisplay)]
    assert "POMME" in texts[0]
    assert "`🟩 P` `🟩 O` `🟩 M` `🟩 M` `🟩 E`" in texts[1]


@pytest.mark.asyncio
async def test_next_button_reloads_page_with_same_date_and_owner():
    service = Mock(spec=ResultsService)
    service.results.return_value = ResultsPage(DAY, 1, (ENTRY,), False)
    view = ResultsView(service, ResultsPage(DAY, 0, (ENTRY,), True), 123)
    interaction = interaction_for(123)

    await view.next.callback(interaction)

    service.results.assert_awaited_once_with(DAY, page=1)
    new_view = interaction.edit_original_response.await_args.kwargs["view"]
    assert new_view.owner_id == 123
    assert new_view.page.index == 1
    assert not new_view.previous.disabled
    assert new_view.next.disabled
