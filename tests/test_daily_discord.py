from datetime import date
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.daily import DailyBoard, DailyGameError, DailyService
from motus.game import DAILY_RULES, Game, GameStatus, InvalidWordError, Tile, best_letter_tiles
from motus.daily_discord import DailyView, GuessModal, board_card, daily_command, share_text


def make_board(words=()):
    game = Game("POMME", DAILY_RULES)
    for word in words:
        game.play(word, is_allowed={"MEMES", "POMME", "TABLE"}.__contains__)
    return DailyBoard(1, date(2026, 11, 26), DAILY_RULES, game.status, game.attempts)


def interaction_for(user_id):
    interaction = Mock(spec=discord.Interaction)
    interaction.user = discord.Object(id=user_id)
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.followup = Mock(spec=discord.Webhook)
    interaction.edit_original_response = AsyncMock()
    return interaction


def test_board_shows_seven_rows_and_best_color_for_each_letter():
    board = make_board(["MEMES", "TABLE"])
    card = board_card(board)
    header, grid, keyboard_text = (item.content for item in card.children if isinstance(item, discord.ui.TextDisplay))
    keyboard = best_letter_tiles(board.attempts, ignore_accents=True)
    assert keyboard["M"] is Tile.CORRECT
    assert keyboard["E"] is Tile.CORRECT
    assert keyboard["S"] is Tile.ABSENT
    assert "5 restants" in header
    assert "`🟨 M`" in grid
    assert len(grid.splitlines()[:-1]) == 7
    assert "`🟩 M`" in keyboard_text


def test_share_contains_only_colored_tiles_and_result():
    with pytest.raises(DailyGameError):
        share_text(make_board(["MEMES"]))

    win = share_text(make_board(["MEMES", "POMME"]))
    assert win == "🧩 Motus #1 · 2/7"
    assert "X/7" in share_text(make_board(["TABLE"] * 7))


@pytest.mark.asyncio
async def test_slash_command_creates_private_grid_for_invoking_player():
    service = Mock(spec=DailyService)
    service.open.return_value = make_board()
    interaction = interaction_for(123)

    await daily_command(service).callback(interaction)

    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    service.open.assert_awaited_once_with(123)
    response = interaction.edit_original_response.await_args.kwargs
    view = response["view"]
    assert view.has_components_v2()
    assert response["attachments"] == []
    assert [item.label for item in view.walk_children() if isinstance(item, discord.ui.Button)] == ["Proposer un mot"]
    assert view.owner_id == 123
    assert not view.guess.disabled
    assert view.share.disabled


@pytest.mark.asyncio
async def test_grid_and_modal_reject_other_players():
    view = DailyView(Mock(spec=DailyService), make_board(), owner_id=123)
    modal = GuessModal(view)
    outsider = interaction_for(456)

    assert not await view.interaction_check(outsider)
    assert not await modal.interaction_check(outsider)
    assert outsider.response.send_message.await_count == 2
    assert outsider.response.send_message.await_args.kwargs["ephemeral"] is True
    view.service.play.assert_not_called()


@pytest.mark.asyncio
async def test_modal_handles_invalid_word_before_updating_same_grid():
    service = Mock(spec=DailyService)
    initial = make_board()
    won = make_board(["POMME"])
    service.play.side_effect = [InvalidWordError("Mot inconnu."), won]
    view = DailyView(service, initial, owner_id=123)

    first = interaction_for(123)
    await view.guess.callback(first)
    invalid_modal = first.response.send_modal.await_args.args[0]
    await invalid_modal.on_submit(first)
    first.followup.send.assert_awaited_once_with("Mot inconnu.", ephemeral=True)
    first.edit_original_response.assert_not_called()

    second = interaction_for(123)
    modal = GuessModal(view)
    modal.word = Mock(value="POMME")
    await modal.on_submit(second)
    service.play.assert_awaited_with(123, "POMME", day=initial.day, attempts_seen=0)
    updated = second.edit_original_response.await_args.kwargs["view"]
    assert updated.board.status is GameStatus.WON
    assert updated.guess.disabled
    assert not updated.share.disabled


@pytest.mark.asyncio
async def test_completed_grid_shares_publicly_once_from_same_view():
    service = Mock(spec=DailyService)
    service.open.return_value = make_board(["MEMES", "TABLE", "TABLE", "POMME"])
    view = DailyView(service, service.open.return_value, owner_id=123)
    interaction = interaction_for(123)

    await view.share.callback(interaction)
    await view.share.callback(interaction_for(123))

    service.open.assert_awaited_once_with(123, expected_day=view.board.day)
    interaction.followup.send.assert_awaited_once()
    shared = interaction.followup.send.await_args.kwargs
    assert shared["ephemeral"] is False
    assert "file" not in shared and "embed" not in shared
    assert shared["view"].has_components_v2()
    title, grid = (item.content for item in shared["view"].walk_children() if isinstance(item, discord.ui.TextDisplay))
    assert title.endswith("4/7")
    assert "POMME" not in grid
    rows = grid.splitlines()[:-1]
    assert len(rows) == 7
    assert rows[3] == "🟩 🟩 🟩 🟩 🟩"
    assert rows[4:] == ["⬛ ⬛ ⬛ ⬛ ⬛"] * 3
