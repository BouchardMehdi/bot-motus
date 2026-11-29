from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.daily import DailyService
from motus.database import Database
from motus.game import Tile
from motus.grid_tiles import GridTiles, RANKING_TILES
from motus.lexicon import Analysis, Entry, Lexicon
from motus.ranking_discord import DailyRankingPosts, ranking_embed
from motus.results import RankedPlayer, RankingPage, ResultsService


def test_ranking_card_renders_four_color_only_grids_within_discord_limits():
    emojis = GridTiles(discord.PartialEmoji(name=name, id=18_300_000_000_000_000_000 + index)
                      for index, name in enumerate(RANKING_TILES.values()))
    played = ((Tile.PRESENT, Tile.ABSENT, Tile.ABSENT, Tile.CORRECT, Tile.ABSENT), (Tile.CORRECT,) * 5)
    page = RankingPage(date(2026, 11, 29), 0, tuple(
        RankedPlayer(18_000_000_000_000_000_000 + index, index + 1, 2, timedelta(seconds=19, microseconds=123456), played)
        for index in range(4)
    ), True)

    card = ranking_embed(page, emojis)

    assert len(card.fields) == 4 and len(card) <= 6000
    for field in card.fields:
        assert field.inline and len(field.value) <= 1024
        above_name, name, below_name, *rows, duration = field.value.splitlines()
        assert above_name == below_name == "\u200b"
        assert name.startswith("<@") and duration == "*19 s*"
        assert len(rows) == 7
        assert rows[0].count("<:") == 5
        assert rows[1] == emojis.compact("placed") * 5
        assert rows[2:] == [emojis.compact("spare") * 5] * 5


@pytest.mark.asyncio
async def test_completed_games_publish_and_refresh_a_public_ranking_in_each_active_server(tmp_path, monkeypatch):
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
        field, = payload["embed"].fields
        assert field.name == "#1 · 1/7 essais"
        assert field.value.startswith("\u200b\n<@22>\n\u200b\n🟩🟩🟩🟩🟩\n")
        assert "<@11>" not in field.value and "POMME" not in field.value
        assert payload["allowed_mentions"].users is False

    # Un redémarrage actualise aussi la présentation du jour quand aucun résultat n’est en attente.
    monkeypatch.setattr("motus.ranking_discord.datetime", SimpleNamespace(now=lambda _: now))
    other_edit = fallback_channel.get_partial_message.return_value.edit = AsyncMock()
    await DailyRankingPosts(client, database, results).sync()
    assert edit.await_count == 2
    other_edit.assert_awaited_once()
