from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.daily import DailyService
from motus.database import Database
from motus.lexicon import Analysis, Entry, Lexicon
from motus.ranking_discord import DailyRankingPosts
from motus.results import ResultsService


@pytest.mark.asyncio
async def test_completed_games_publish_and_refresh_a_public_ranking_in_each_active_server(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels (guild_id, channel_id, message_id) VALUES ('10', '119', '7')")
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    lexicon = Lexicon([Entry(word, 1, (Analysis(word, "NOM"),)) for word in ("pomme", "table")], exclusions=("table",))
    daily = DailyService(database, lexicon, clock=lambda: now)
    results = ResultsService(database, clock=lambda: now)
    client = Mock(spec=discord.Client)
    panel_channel = Mock(spec=discord.PartialMessageable)
    fallback_channel = Mock(spec=discord.PartialMessageable)
    panel_channel.send.return_value = SimpleNamespace(id=1122)
    fallback_channel.send.return_value = SimpleNamespace(id=3344)
    panel_channel.get_partial_message.return_value.edit = AsyncMock()
    client.get_partial_messageable.side_effect = {119: panel_channel, 205: fallback_channel}.get
    publisher = DailyRankingPosts(client, database, results)

    loser = await daily.open(11)
    for seen in range(6):
        await daily.play(11, "TABLE", day=loser.day, attempts_seen=seen, guild_id=10, channel_id=107)
    await publisher.sync()
    panel_channel.send.assert_not_awaited()

    await daily.play(11, "TABLE", day=loser.day, attempts_seen=6, guild_id=10, channel_id=107)
    await publisher.sync()
    panel_channel.send.assert_awaited_once()
    initial = panel_channel.send.await_args.kwargs
    assert "Aucun joueur" in initial["embed"].description
    assert initial["allowed_mentions"].users is False

    # Le prochain gagnant joue dans un serveur sans panneau. Les deux messages montrent le classement commun.
    winner = await daily.open(22)
    await daily.play(22, "POMME", day=winner.day, attempts_seen=0, guild_id=20, channel_id=205)
    restarted = DailyRankingPosts(client, database, results)
    await restarted.sync()
    await restarted.sync()
    panel_channel.send.assert_awaited_once()
    panel_channel.get_partial_message.assert_called_once_with(1122)
    edit = panel_channel.get_partial_message.return_value.edit
    edit.assert_awaited_once()
    fallback_channel.send.assert_awaited_once()
    for payload in (edit.await_args.kwargs, fallback_channel.send.await_args.kwargs):
        assert "**1.** <@22>" in payload["embed"].description
        assert "<@11>" not in payload["embed"].description
        assert payload["allowed_mentions"].users is False
