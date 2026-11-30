from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.duel import DuelService, DuelStats
from motus.grid_tiles import RANKING_TILES, GridTiles
from motus.profile import ProfileService, ProfileStats
from motus.profile_discord import profile_command, profile_embed
from motus.training import TrainingCounts, TrainingService, TrainingStats


def player(user_id, name):
    return SimpleNamespace(id=user_id, display_name=name, display_avatar=SimpleNamespace(url="https://example.com/avatar.png"))


@pytest.mark.asyncio
@pytest.mark.parametrize("other_member", [None, player(456, "Camille")])
async def test_profile_command_reads_selected_player_and_replies_privately(other_member):
    caller = player(123, "Alix")
    service = Mock(spec=ProfileService)
    service.get.return_value = ProfileStats((1, 0, 1, 0, 0, 0, 0), 1, 12, 1, 2)
    training = Mock(spec=TrainingService)
    training.stats.return_value = TrainingStats(TrainingCounts(2, 1, 1, 8), TrainingCounts(1, 0, 1, 6))
    duels = Mock(spec=DuelService)
    duels.stats.return_value = DuelStats(wins=1, losses=1, podiums=2, average_attempts=3.0)
    interaction = Mock(spec=discord.Interaction)
    interaction.user = caller
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.edit_original_response = AsyncMock()

    await profile_command(service, training, duels).callback(interaction, joueur=other_member)

    target = other_member if other_member is not None else caller
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    service.get.assert_awaited_once_with(target.id)
    training.stats.assert_not_awaited()
    duels.stats.assert_not_awaited()
    reply = interaction.edit_original_response.await_args.kwargs
    embed = reply["embed"]
    assert embed.author.name == target.display_name
    assert "66,67 %" in embed.fields[0].value
    assert "2,00" in embed.fields[1].value
    assert embed.fields[2].name == "Victoires par nombre d’essais"
    assert embed.fields[2].value.count("🟩") == 6
    assert embed.image.url is None and "attachments" not in reply

    view = reply["view"]
    assert view.daily.disabled
    await view.training.callback(interaction)
    training.stats.assert_awaited_once_with(target.id)
    assert view.training.disabled and not view.daily.disabled
    fields = interaction.edit_original_response.await_args.kwargs["embed"].fields
    assert "Réussites · **2**" in fields[0].value
    assert "Parties terminées · **2**" in fields[1].value

    await view.duels.callback(interaction)
    duels.stats.assert_awaited_once_with(target.id)
    assert view.duels.disabled and not view.training.disabled
    assert "Podiums · **2**" in interaction.edit_original_response.await_args.kwargs["embed"].fields[0].value

    await view.daily.callback(interaction)
    reply = interaction.edit_original_response.await_args.kwargs
    assert reply["embed"].fields[2].name == "Victoires par nombre d’essais"


def test_empty_profile_explains_missing_statistics():
    embed = profile_embed(player(123, "Alix"), ProfileStats((0,) * 7, 0, 0, 0, 0))

    assert embed.description == "Aucune partie quotidienne terminée."
    assert "Taux de réussite · **—**" in embed.fields[0].value


def test_single_victory_renders_one_highlighted_bar_in_the_fifth_column():
    embed = profile_embed(player(123, "Alix"), ProfileStats((0, 0, 0, 0, 1, 0, 0), 0, 3, 1, 1))
    lines = embed.fields[2].value.splitlines()
    assert lines[0].split() == ["⬛", "⬛", "⬛", "⬛", "1️⃣", "⬛", "⬛"]
    assert [line.split().index("🟩") for line in lines[1:4]] == [4, 4, 4]
    assert lines[-1].split() == ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣"]


def test_histogram_keeps_large_counts_visible_and_only_highlights_the_maximum():
    embed = profile_embed(player(123, "Alix"), ProfileStats((0, 23, 0, 456, 12, 0, 2), 0, 3, 1, 1))
    graph = embed.fields[2].value
    assert graph.splitlines()[0] == "**0** · **23** · **0** · **456** · **12** · **0** · **2**"
    assert graph.count("🟩") == 4 and graph.count("🟦") == 3
    assert len(graph) <= 1024


def test_histogram_reuses_the_application_tiles_within_the_field_limit():
    tiles = GridTiles(
        discord.PartialEmoji(name=name, id=18_300_000_000_000_000_000 + index)
        for index, name in enumerate(RANKING_TILES.values())
    )
    stats = ProfileStats((0, 1, 5, 10, 0, 0, 2), 0, 3, 1, 1)
    graph = profile_embed(player(123, "Alix"), stats, tiles).fields[2].value
    assert graph.splitlines()[0].split()[3] == "🔟"
    assert all(graph.count(tiles.compact(state)) for state in ("absent", "placed", "spare"))
    assert len(graph) <= 1024
