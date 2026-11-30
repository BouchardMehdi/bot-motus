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
from motus.ranking_discord import DailyRankingPosts, ranking_embeds
from motus.results import DailyRanking, RankedPlayer, ResultsService


def test_ranking_card_renders_four_color_only_grids_within_discord_limits():
    emojis = GridTiles(discord.PartialEmoji(name=name, id=18_300_000_000_000_000_000 + index)
                      for index, name in enumerate(RANKING_TILES.values()))
    played = ((Tile.PRESENT, Tile.ABSENT, Tile.ABSENT, Tile.CORRECT, Tile.ABSENT), (Tile.CORRECT,) * 5)
    ranking = DailyRanking(date(2026, 11, 29), tuple(
        RankedPlayer(18_000_000_000_000_000_000 + index, index + 1, 2, timedelta(seconds=19, microseconds=123456), played)
        for index in range(4)
    ))

    card, = ranking_embeds(ranking, emojis)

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
async def test_finished_games_publish_new_rankings_and_midnight_publishes_a_single_final(tmp_path, monkeypatch):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels (guild_id, channel_id, message_id) VALUES ('10', '119', '7')")
    now = datetime(2026, 11, 29, 22, 59, tzinfo=UTC)
    lexicon = Lexicon([Entry(word, 1, (Analysis(word, "NOM"),)) for word in ("pomme", "table")], exclusions=("table",))
    daily = DailyService(database, lexicon, clock=lambda: now)
    results = ResultsService(daily, clock=lambda: now)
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
    panel_channel.send.assert_awaited_once()
    loss = panel_channel.send.await_args.kwargs["embed"].fields[0]
    assert loss.name == "#1 · 7/7 essais · Non trouvé" and loss.value.startswith("<@11>\n")

    monkeypatch.setitem(DAILY_PHRASES, 22, RankingPhrases(first="En tête !"))
    monkeypatch.setitem(DAILY_PHRASES, 11, RankingPhrases(last="À demain !"))
    winner = await daily.open(22)
    await daily.play(22, "POMME", day=winner.day, attempts_seen=0, guild_id=20, channel_id=205)
    await publisher.sync(now)
    assert panel_channel.send.await_count == 2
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
    assert panel_channel.send.await_count == 3 and fallback_channel.send.await_count == 2
    for channel in (panel_channel, fallback_channel):
        payload = channel.send.await_args.kwargs
        field, second, last = payload["embed"].fields
        assert field.name == "#1 · 1/7 essais"
        assert field.value.startswith("<@22>\n🟩🟩🟩🟩🟩\n")
        assert second.value.startswith("<@33>")
        assert last.name == "#3 · 7/7 essais · Non trouvé" and last.value.startswith("<@11>")
        assert "<@11>" not in field.value and "POMME" not in field.value
        assert payload["embed"].description is None
        assert payload["allowed_mentions"].users is False

    now += timedelta(minutes=1)
    failure = discord.HTTPException(SimpleNamespace(status=503, reason="Indisponible"), "")
    fallback_channel.send.side_effect = [failure, SimpleNamespace(id=3345)]
    await restarted.sync(now)
    await DailyRankingPosts(client, database, results).sync(now)
    await DailyRankingPosts(client, database, results).sync(now)
    assert panel_channel.send.await_count == fallback_channel.send.await_count == 4
    assert fallback_channel.send.await_args_list[-2].kwargs["nonce"] == fallback_channel.send.await_args.kwargs["nonce"]
    for channel, nonce_count in ((panel_channel, 4), (fallback_channel, 3)):
        payload = channel.send.await_args.kwargs
        assert payload["embed"].title.endswith("· Final")
        assert payload["embed"].description == "**Première place ·** <@22>\nEn tête !\n\n**Dernière place ·** <@11>\nÀ demain !"
        assert len({call.kwargs["nonce"] for call in channel.send.await_args_list}) == nonce_count
    assert ranking_embeds(await results.ranking(winner.day))[0].description == panel_channel.send.await_args.kwargs["embed"].description


@pytest.mark.asyncio
async def test_final_is_published_when_only_an_unfinished_player_made_a_guess(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    now = datetime(2026, 11, 29, 22, 59, tzinfo=UTC)
    lexicon = Lexicon([Entry(word, 1, (Analysis(word, "NOM"),)) for word in ("pomme", "table")], exclusions=("table",))
    daily = DailyService(database, lexicon, clock=lambda: now)
    client = Mock(spec=discord.Client)
    channel = Mock(spec=discord.PartialMessageable)
    channel.send.return_value = SimpleNamespace(id=1122)
    client.get_partial_messageable.return_value = channel
    publisher = DailyRankingPosts(client, database, ResultsService(daily, clock=lambda: now))

    board = await daily.open(11)
    await daily.play(11, "TABLE", day=board.day, attempts_seen=0, guild_id=10, channel_id=107)
    await publisher.sync(now)
    channel.send.assert_not_awaited()

    now += timedelta(minutes=1)
    await publisher.sync(now)
    channel.send.assert_awaited_once()
    card = channel.send.await_args.kwargs["embed"]
    assert card.title.endswith("· Final") and card.fields[0].name == "#1 · 1/7 essais · Non trouvé"


@pytest.mark.parametrize("with_emojis", [False, True])
def test_long_daily_ranking_displays_every_grid_in_rank_order(with_emojis):
    ids = range(18_000_000_000_000_000_000, 18_000_000_000_000_000_180)
    played = ((Tile.ABSENT,) * 5,) * 6
    winners = tuple(RankedPlayer(
        player, rank, 7, timedelta(minutes=10), (*played, (Tile.CORRECT,) * 5),
    ) for rank, player in enumerate(ids[:90], 1))
    losers = tuple(RankedPlayer(player, 91, 7, None, (*played, (Tile.PRESENT,) * 5)) for player in ids[90:])
    ranking = DailyRanking(date(2026, 11, 29), winners + losers)
    emojis = GridTiles(discord.PartialEmoji(name=name, id=18_300_000_000_000_000_000 + index)
                      for index, name in enumerate(RANKING_TILES.values())) if with_emojis else None

    cards = ranking_embeds(ranking, emojis)

    assert len(cards) > 1
    assert all(len(card) <= 6000 and len(card.fields) <= 25 and card.description is None for card in cards)
    fields = [field for card in cards for field in card.fields]
    assert [field.value.splitlines()[0] for field in fields] == [f"<@{player}>" for player in ids]
    assert all(len(field.value) <= 1024 for field in fields)
    assert fields[4].name == "#5 · 7/7 essais" and len(fields[4].value.splitlines()) == 9
    assert all(field.name == "#91 · 7/7 essais · Non trouvé" for field in fields[-90:])
    last_row = fields[-1].value.splitlines()[-1]
    assert last_row == (emojis.compact("present") if emojis else "🟨") * 5


@pytest.mark.asyncio
async def test_pending_revisions_are_combined_and_a_new_win_remains_pending(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    now = datetime(2026, 11, 29, 22, 59, tzinfo=UTC)
    lexicon = Lexicon([Entry("pomme", 1, (Analysis("pomme", "NOM"),))])
    daily = DailyService(database, lexicon, clock=lambda: now)
    client = Mock(spec=discord.Client)
    channel = Mock(spec=discord.PartialMessageable)
    client.get_partial_messageable.return_value = channel
    publisher = DailyRankingPosts(client, database, ResultsService(daily, clock=lambda: now))

    async def win(player):
        board = await daily.open(player)
        await daily.play(player, "POMME", day=board.day, attempts_seen=0, guild_id=10, channel_id=107)

    for player in (11, 22, 33):
        await win(player)

    async def send_with_new_result(**kwargs):
        await win(44)
        return SimpleNamespace(id=1122)

    channel.send.side_effect = send_with_new_result
    await publisher.sync(now)
    channel.send.assert_awaited_once()
    assert len(channel.send.await_args.kwargs["embed"].fields) == 3
    async with database.connect() as connection:
        state, = await connection.execute_fetchall("SELECT published_revision, revision FROM daily_ranking_posts")
        assert tuple(state) == (3, 4)

    channel.send.side_effect = None
    channel.send.return_value = SimpleNamespace(id=1123)
    await publisher.sync(now)
    await publisher.sync(now)
    assert channel.send.await_count == 2
    assert len(channel.send.await_args.kwargs["embed"].fields) == 4
