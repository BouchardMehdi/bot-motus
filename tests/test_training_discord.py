from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.game import Attempt, GameRules, GameStatus, Tile
from motus.training import Difficulty, TrainingBoard, TrainingOptions, TrainingService
from motus.training_discord import TrainingModal, TrainingView, training_command


def interaction_for(user_id):
    interaction = Mock(spec=discord.Interaction)
    interaction.user = discord.Object(id=user_id)
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.edit_original_response = AsyncMock()
    return interaction


@pytest.mark.asyncio
async def test_command_translates_options_and_responds_privately():
    service = Mock(spec=TrainingService)
    options = TrainingOptions(GameRules(6, None, False), Difficulty.COMMON, True, False, False, True)
    service.open.return_value = TrainingBoard(1, options, GameStatus.IN_PROGRESS, 0, (), 0)
    interaction = interaction_for(123)

    await training_command(service).callback(
        interaction, lettres=6, illimite=True, difficulte="courants", conjugaisons=True,
        pluriels=False, feminins=False, noms_propres=True, accents_stricts=True,
    )

    service.open.assert_awaited_once_with(123, options)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    view = interaction.edit_original_response.await_args.kwargs["view"]
    assert view.owner_id == 123 and not view.guess.disabled and view.replay.disabled
    other = interaction_for(456)
    assert not await view.interaction_check(other)
    assert not await TrainingModal(view).interaction_check(other)


@pytest.mark.asyncio
async def test_replay_button_opens_a_fresh_grid():
    service = Mock(spec=TrainingService)
    options = TrainingOptions()
    service.replay.return_value = TrainingBoard(2, options, GameStatus.IN_PROGRESS, 0, (), 0)
    previous = TrainingBoard(1, options, GameStatus.ABANDONED, 0, (), 0)
    view = TrainingView(service, previous, 123)
    interaction = interaction_for(123)

    assert not view.replay.disabled
    await view.replay.callback(interaction)

    service.replay.assert_awaited_once_with(123, 1)
    assert interaction.edit_original_response.await_args.kwargs["view"].board.number == 2


@pytest.mark.asyncio
async def test_unlimited_history_keeps_global_attempt_numbers():
    options = TrainingOptions(GameRules(5, None))
    guess = Attempt("TABLE", (Tile.ABSENT,) * 5)
    current = TrainingBoard(1, options, GameStatus.IN_PROGRESS, 12, (guess,) * 7, 0)
    older = TrainingBoard(1, options, GameStatus.IN_PROGRESS, 12, (guess,) * 5, 1)
    service = Mock(spec=TrainingService)
    service.open.return_value = current
    service.board.return_value = older
    interaction = interaction_for(123)

    await training_command(service).callback(interaction)
    reply = interaction.edit_original_response.await_args.kwargs
    assert reply["attachments"] == []
    assert reply["view"].has_components_v2()
    texts = [item.content for item in reply["view"].walk_children() if isinstance(item, discord.ui.TextDisplay)]
    assert texts[1].startswith("`06` `◾ T`")
    assert "Illimités" in texts[0]

    await reply["view"].older.callback(interaction)
    reply = interaction.edit_original_response.await_args.kwargs
    texts = [item.content for item in reply["view"].walk_children() if isinstance(item, discord.ui.TextDisplay)]
    assert texts[1].startswith("`01` `◾ T`")


@pytest.mark.asyncio
async def test_last_failed_guess_displays_the_solution_on_the_training_grid():
    options = TrainingOptions(GameRules(5, 1))
    service = Mock(spec=TrainingService)
    service.play.return_value = TrainingBoard(
        1, options, GameStatus.LOST, 1, (Attempt("TABLE", (Tile.ABSENT,) * 5),), 0, solution="MÛRES",
    )
    view = TrainingView(service, TrainingBoard(1, options, GameStatus.IN_PROGRESS, 0, (), 0), 123)
    modal = TrainingModal(view)
    modal.word._value = "TABLE"
    interaction = interaction_for(123)

    await modal.on_submit(interaction)

    service.play.assert_awaited_once_with(123, 1, "TABLE", attempts_seen=0)
    updated = interaction.edit_original_response.await_args.kwargs["view"]
    header = updated.children[0].children[0].content
    assert "Essais épuisés" in header and "Mot à trouver · **MÛRES**" in header
    assert updated.guess.disabled and not updated.replay.disabled
