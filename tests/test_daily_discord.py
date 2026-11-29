from datetime import date
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.daily import DailyBoard, DailyGameError, DailyService
from motus.game import DAILY_RULES, Game, GameStatus, InvalidWordError, Tile, best_letter_tiles
from motus.daily_discord import DailyView, GuessModal, board_card, daily_command, share_text
from motus.grid_tiles import STATES, GridTiles, tile_name


def make_board(words=()):
    game = Game("POMME", DAILY_RULES)
    for word in words:
        game.play(word, is_allowed={"MEMES", "POMME", "TABLE"}.__contains__)
    return DailyBoard(1, date(2026, 11, 26), DAILY_RULES, game.status, game.attempts)


def interaction_for(user_id):
    interaction = Mock(spec=discord.Interaction)
    interaction.user = discord.Object(id=user_id)
    interaction.guild_id = 10
    interaction.channel_id = 20
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.followup = Mock(spec=discord.Webhook)
    interaction.edit_original_response = AsyncMock()
    return interaction


def test_board_shows_seven_rows_and_best_color_for_each_letter():
    board = make_board(["MEMES", "TABLE"])
    card = board_card(board)
    header, grid, keys = (item.content for item in card.children if isinstance(item, discord.ui.TextDisplay))
    keyboard = best_letter_tiles(board.attempts, ignore_accents=True)
    assert keyboard["M"] is Tile.CORRECT
    assert keyboard["E"] is Tile.CORRECT
    assert keyboard["S"] is Tile.ABSENT
    assert "5 restants" in header
    assert "`🟨 M`" in grid
    assert len(grid.splitlines()[:-1]) == 7
    assert "`🟩 M`" in keys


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
    service.play.assert_awaited_with(123, "POMME", day=initial.day, attempts_seen=0, guild_id=10, channel_id=20)
    updated = second.edit_original_response.await_args.kwargs["view"]
    assert updated.board.status is GameStatus.WON
    assert updated.guess.disabled
    assert not updated.share.disabled
    assert all("Clavier" not in item.content for item in updated.walk_children()
               if isinstance(item, discord.ui.TextDisplay))


@pytest.mark.asyncio
@pytest.mark.parametrize("custom", [False, True])
async def test_completed_grid_shares_publicly_once_from_same_view(custom):
    service = Mock(spec=DailyService)
    service.open.return_value = make_board(["MEMES", "TABLE", "TABLE", "POMME"])
    emojis = GridTiles(discord.PartialEmoji(name=tile_name(state), id=index)
                      for index, state in enumerate((*STATES.values(), "spare"), 1))
    view = DailyView(service, service.open.return_value, owner_id=123, emojis=emojis if custom else None)
    interaction = interaction_for(123)

    await view.share.callback(interaction)
    await view.share.callback(interaction_for(123))

    service.open.assert_awaited_once_with(123, expected_day=view.board.day)
    interaction.followup.send.assert_awaited_once()
    shared = interaction.followup.send.await_args.kwargs
    assert shared["ephemeral"] is False
    assert "file" not in shared and "embed" not in shared
    assert shared["view"].has_components_v2()
    title, *texts = (item.content for item in shared["view"].walk_children() if isinstance(item, discord.ui.TextDisplay))
    assert title.endswith("4/7")
    assert "POMME" not in "\n".join(texts)
    if custom:
        assert all(line.startswith("# ") for line in texts)
        rows = [line.removeprefix("# ") for line in texts]
        correct, spare = emojis.get("placed"), emojis.get("spare")
    else:
        rows = texts[0].splitlines()[:-1]
        correct, spare = "🟩", "⬛"
    assert len(rows) == 7
    assert rows[3] == " ".join([correct] * 5)
    assert rows[4:] == [" ".join([spare] * 5)] * 3


@pytest.mark.asyncio
async def test_private_grid_uses_large_tile_rows_and_shows_azerty_keyboard_below():
    board = make_board(["MEMES"])
    word_tiles = [tile_name(STATES[tile], letter) for tile, letter in zip(board.attempts[0].tiles, "MEMES", strict=True)]
    best = best_letter_tiles(board.attempts, ignore_accents=True)
    keyboard_rows = ("AZERTYUIOP", "QSDFGHJKLM", "WXCVBN")
    keyboard_tiles = [[tile_name(STATES[best[letter]] if letter in best else "key", letter) for letter in row]
                      for row in keyboard_rows]
    names = [*word_tiles, tile_name("open"), *(name for row in keyboard_tiles for name in row)]
    emojis = [discord.PartialEmoji(name=name, id=index) for index, name in enumerate(dict.fromkeys(names), 1)]
    view = DailyView(Mock(spec=DailyService), board, 123, GridTiles(emojis))
    _, *rows, keyboard = (item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay))
    assert len(rows) == 7
    by_name = {emoji.name: str(emoji) for emoji in emojis}
    assert rows[0] == "# " + " ".join(by_name[name] for name in word_tiles)
    assert rows[1] == "# " + " ".join([by_name[tile_name("open")]] * 5)
    assert keyboard.splitlines() == ["-# Clavier", *("".join(by_name[name] for name in row) for row in keyboard_tiles)]
