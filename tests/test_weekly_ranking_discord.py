from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.database import Database
from motus.results import ResultsService, WeeklyPlayer, WeeklyRankingPage
from motus.weekly_ranking_discord import WeeklyRankingPosts, weekly_ranking_command


@pytest.mark.asyncio
async def test_weekly_command_displays_a_selected_week_publicly():
    service = Mock(spec=ResultsService)
    monday = date(2026, 11, 23)
    service.weekly_ranking.return_value = WeeklyRankingPage(monday, 0, (WeeklyPlayer(456, 1, (1, 2, None)),), False)
    interaction = Mock(spec=discord.Interaction)
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.user = discord.Object(id=123)
    interaction.edit_original_response = AsyncMock()

    await weekly_ranking_command(service).callback(interaction, jour="29/11/2026")

    service.weekly_ranking.assert_awaited_once_with(date(2026, 11, 29))
    interaction.response.defer.assert_awaited_once_with(ephemeral=False, thinking=True)
    response = interaction.edit_original_response.await_args.kwargs
    assert "Du 23/11/2026 au 29/11/2026" in response["embed"].description
    assert "🥇 <@456>\nLun.\u00a0`1er` · Mar.\u00a0`2e` · Mer.\u00a0`—` · Jeu.\u00a0`…`\nVen." in response["embed"].description
    assert response["embed"].footer.text == "— Pas classé · … À venir"
    assert response["allowed_mentions"].users is False


@pytest.mark.asyncio
async def test_weekly_publication_uses_paris_midnight_and_retries_durably(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels (guild_id, channel_id, message_id) VALUES ('10', '119', '7')")
        await connection.executemany(
            "INSERT INTO daily_ranking_posts (day, guild_id, channel_id) VALUES (?, ?, ?)",
            [("2026-11-29", "10", "111"), ("2026-11-23", "20", "200"), ("2026-11-29", "20", "205"),
             ("2026-11-30", "20", "209"), ("2026-11-22", "30", "300")],
        )
    client = Mock(spec=discord.Client)
    panel = Mock(spec=discord.PartialMessageable)
    panel.send.return_value = SimpleNamespace(id=1111)
    fallback = Mock(spec=discord.PartialMessageable)
    error = discord.HTTPException(SimpleNamespace(status=503, reason="Indisponible"), "")
    fallback.send.side_effect = [error, SimpleNamespace(id=2222)]
    client.get_partial_messageable.side_effect = {119: panel, 205: fallback}.__getitem__
    service = Mock(spec=ResultsService)
    start = date(2026, 11, 23)
    service.weekly_ranking.return_value = WeeklyRankingPage(
        start, 0, (WeeklyPlayer(456, 1, (1, 2, None, None, None, None, None)),), True,
    )
    publisher = WeeklyRankingPosts(client, database, service)
    midnight = datetime(2026, 11, 29, 23, tzinfo=UTC)

    await publisher.sync(midnight - timedelta(seconds=1))
    client.get_partial_messageable.assert_not_called()
    await publisher.sync(midnight)
    panel.send.assert_awaited_once()
    fallback.send.assert_awaited_once()
    service.weekly_ranking.assert_awaited_once_with(start)
    message = panel.send.await_args.kwargs
    assert "Dim.\u00a0`—`" in message["embed"].description
    assert message["embed"].footer.text == "Page 1 · — Pas classé"
    assert message["view"].is_persistent()
    assert message["view"].children[0].custom_id == "motus:weekly:2026-11-23"

    restarted = WeeklyRankingPosts(client, database, service)
    await restarted.sync(midnight + timedelta(days=1))
    await restarted.sync(midnight + timedelta(days=1, minutes=1))
    panel.send.assert_awaited_once()
    assert fallback.send.await_count == 2
    assert fallback.send.await_args_list[0].kwargs["nonce"] == fallback.send.await_args_list[1].kwargs["nonce"]
