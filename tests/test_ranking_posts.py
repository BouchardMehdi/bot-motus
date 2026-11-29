from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import discord
import pytest

from motus.daily import DailyService
from motus.database import Database
from motus.game import Tile
from motus.grid_tiles import GridTiles, RANKING_TILES
from motus.lexicon import Analysis, Entry, Lexicon
from motus.ranking_phrases import DAILY_PHRASES, RankingPhrases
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
        name, *rows, duration = field.value.splitlines()
        assert name.startswith("<@") and duration == "*19 s*"
        assert len(rows) == 7
        assert rows[0].count("<:") == 5
        assert rows[1] == emojis.compact("placed") * 5
        assert rows[2:] == [emojis.compact("spare") * 5] * 5


@pytest.mark.asyncio
async def test_wins_publish_new_rankings_and_midnight_publishes_a_single_final(tmp_path, monkeypatch):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels (guild_id, channel_id, message_id) VALUES ('10', '119', '7')")
    now = datetime(2026, 11, 29, 22, 59, tzinfo=UTC)
    lexicon = Lexicon([Entry(word, 1, (Analysis(word, "NOM"),)) for word in ("pomme", "table")], exclusions=("table",))
    daily = DailyService(database, lexicon, clock=lambda: now)
    results = ResultsService(database, clock=lambda: now)
    client = Mock(spec=discord.Client)
    panel_channel = Mock(spec=discord.PartialMessageable)
    fallback_channel = Mock(spec=discord.PartialMessageable)
    panel_channel.send.return_value = SimpleNamespace(id=1122)
    fallback_channel.send.return_value = SimpleNamespace(id=3344)
    client.get_partial_messageable.side_effect = {119: panel_channel, 205: fallback_channel}.get
    publisher = DailyRankingPosts(client, database, results)

    loser = await daily.open(11)
    for seen in range(7):
        await daily.play(11, "TABLE", day=loser.day, attempts_seen=seen, guild_id=10, channel_id=107)
    await publisher.sync(now)
    panel_channel.send.assert_not_awaited()

    monkeypatch.setitem(DAILY_PHRASES, 22, RankingPhrases(first="En tête !"))
    monkeypatch.setitem(DAILY_PHRASES, 33, RankingPhrases(last="À demain !"))
    winner = await daily.open(22)
    await daily.play(22, "POMME", day=winner.day, attempts_seen=0, guild_id=20, channel_id=205)
    await publisher.sync(now)
    panel_channel.send.assert_awaited_once()
    initial = panel_channel.send.await_args.kwargs
    assert initial["embed"].description is None
    assert initial["allowed_mentions"].users is False
    fallback_channel.send.assert_awaited_once()

    winner = await daily.open(33)
    await daily.play(33, "TABLE", day=winner.day, attempts_seen=0, guild_id=10, channel_id=107)
    await daily.play(33, "POMME", day=winner.day, attempts_seen=1, guild_id=10, channel_id=107)
    restarted = DailyRankingPosts(client, database, results)
    await restarted.sync(now)
    await restarted.sync(now)
    assert panel_channel.send.await_count == fallback_channel.send.await_count == 2
    for channel in (panel_channel, fallback_channel):
        payload = channel.send.await_args.kwargs
        field, second = payload["embed"].fields
        assert field.name == "#1 · 1/7 essais"
        assert field.value.startswith("<@22>\n🟩🟩🟩🟩🟩\n")
        assert second.value.startswith("<@33>")
        assert "<@11>" not in field.value and "POMME" not in field.value
        assert payload["embed"].description is None
        assert payload["allowed_mentions"].users is False

    now += timedelta(minutes=1)
    failure = discord.HTTPException(SimpleNamespace(status=503, reason="Indisponible"), "")
    fallback_channel.send.side_effect = [failure, SimpleNamespace(id=3345)]
    await restarted.sync(now)
    await DailyRankingPosts(client, database, results).sync(now)
    await DailyRankingPosts(client, database, results).sync(now)
    assert panel_channel.send.await_count == 3 and fallback_channel.send.await_count == 4
    assert fallback_channel.send.await_args_list[-2].kwargs["nonce"] == fallback_channel.send.await_args.kwargs["nonce"]
    for channel in (panel_channel, fallback_channel):
        payload = channel.send.await_args.kwargs
        assert payload["embed"].title.endswith("· Final")
        assert payload["embed"].description == "**Première place ·** <@22>\nEn tête !\n\n**Dernière place ·** <@33>\nÀ demain !"
        assert len({call.kwargs["nonce"] for call in channel.send.await_args_list}) == 3
    assert ranking_embed(await results.ranking(winner.day)).description == panel_channel.send.await_args.kwargs["embed"].description
