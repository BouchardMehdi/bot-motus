from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from string import ascii_lowercase
from types import SimpleNamespace
from unittest.mock import Mock

import discord
import pytest
import pytest_asyncio

from motus.daily import DailyService
from motus.database import Database
from motus.game import Attempt, GameRules, GameStatus, Tile
from motus.grid_tiles import LETTERS, RANKING_TILES, STATES, GridTiles, tile_name
from motus.lexicon import Analysis, Entry, Lexicon
from motus.results import ResultsService
from motus.weekend import (
    WeekendBoard, WeekendError, WeekendRanking, WeekendRankingEntry, WeekendRules, WeekendService,
    weekend_ranking, weekend_window,
)
from motus.weekend_discord import WeekendGrid, announce_weekend, weekend_command
from motus.weekend_ranking_discord import WeekendRankingPosts, weekend_ranking_embeds
from motus.weekly import ModeSummary, WeeklySummaryService, summary_release
from motus.weekly_summary_discord import send_weekly_summaries


WEEK = date(2026, 11, 30)


@pytest_asyncio.fixture
async def services(tmp_path, monkeypatch):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    clock = [weekend_window(WEEK)[0] - timedelta(seconds=1)]
    daily = DailyService(database, Lexicon([Entry("pomme", 12, (Analysis("pomme", "NOM"),))]),
                         clock=lambda: clock[0])
    lexicon = Lexicon([
        Entry("âge", 10, (Analysis("âge", "NOM"),)),
        Entry("mur", 10, (Analysis("mur", "NOM"),)),
        Entry("extraordinaire", 0.5, (Analysis("extraordinaire", "ADJ"),)),
    ])
    flags = iter((True, False, True, False))
    monkeypatch.setattr("motus.weekend.choice", lambda items: next(flags) if items == (False, True) else items[0])
    monkeypatch.setattr("motus.weekend._MIN_PROPOSALS", 1)
    weekend = WeekendService(daily, lexicon, clock=lambda: clock[0])
    summaries = WeeklySummaryService(database, clock=lambda: clock[0])
    return daily, weekend, summaries, clock


@pytest.mark.asyncio
async def test_weekend_is_shared_resumable_and_adds_points_to_the_ranking(services):
    daily, weekend, _, clock = services
    with pytest.raises(WeekendError, match="samedi à 14 h"):
        await weekend.open(10)
    clock[0] += timedelta(seconds=1)
    first = await weekend.open(10)
    other = await weekend.open(20)
    assert first == other and first.week == WEEK
    assert (first.rules.plurals, first.rules.feminine, first.rules.proper, first.rules.conjugated) == (True, False, True, False)
    assert first.rules.length == 3 and first.rules.game.max_attempts == 4
    assert first.solution is None

    pending = await weekend.play(20, other.week, "MUR", seen=0)
    assert await weekend.open(20) == pending
    with pytest.raises(WeekendError, match="grille a changé"):
        await weekend.play(20, other.week, "AGE", seen=0)
    won = await weekend.play(10, first.week, "age", seen=0)
    assert (won.status, won.score, won.solution) == (GameStatus.WON, 15, "ÂGE")
    assert won.score_provisional

    board = await daily.open(10)
    await daily.play(10, "POMME", day=board.day, attempts_seen=0)
    results = ResultsService(daily, clock=lambda: clock[0])
    ranking = await results.weekly_ranking()
    assert [(entry.player_id, entry.total, entry.weekend_score) for entry in ranking.entries] == [(10, 25, 15)]

    clock[0] = first.closes_at
    with pytest.raises(WeekendError, match="terminé"):
        await weekend.play(20, other.week, "AGE", seen=1)
    final = await results.weekly_ranking(WEEK)
    assert final.closed
    assert [(entry.player_id, entry.total) for entry in final.entries] == [(10, 25), (20, 0)]
    past = await weekend.open(20, previous=True)
    assert (past.status, past.score, past.solution) == (GameStatus.EXPIRED, 0, "ÂGE")
    assert await weekend.board(20, past.week) == past


@pytest.mark.asyncio
async def test_long_rare_weekend_challenge_gets_a_larger_budget(services, monkeypatch):
    _, weekend, _, clock = services
    monkeypatch.setattr("motus.weekend.choice", lambda items: items[-1])
    clock[0] += timedelta(seconds=1)
    board = await weekend.open(10)
    assert (board.rules.length, board.rules.difficulty, board.rules.game.max_attempts) == (14, 2, 9)
    board = await weekend.play(10, board.week, "extraordinaire", seen=0)
    assert (board.status, board.score) == (GameStatus.WON, 15)


@pytest.mark.asyncio
@pytest.mark.parametrize(("extra_long_proposal", "selected_length"), [(False, 3), (True, 24)])
async def test_weekend_requires_25_distinct_playable_proposals(tmp_path, monkeypatch, extra_long_proposal, selected_length):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    now = weekend_window(WEEK)[0]
    daily = DailyService(database, Lexicon([Entry("pomme", 12, (Analysis("pomme", "NOM"),))]), clock=lambda: now)
    long_words = [f"a{letter}{'b' * 22}" for letter in ascii_lowercase[:25 if extra_long_proposal else 24]]
    # Cette graphie accentuée ne crée aucun essai supplémentaire.
    long_words.append("à" + long_words[0][1:])
    lexicon = Lexicon([
        Entry("bac", 12, (Analysis("bac", "NOM"),)),
        *(Entry(f"b{letter}c", 1, (Analysis(f"b{letter}c", "SIG"),)) for letter in ascii_lowercase[1:25]),
        *(Entry(word, 12, (Analysis(word, "NOM"),)) for word in long_words),
    ])
    weekend = WeekendService(daily, lexicon, clock=lambda: now)
    monkeypatch.setattr("motus.weekend.choice", lambda items: items[-1])

    board = await weekend.open(10)
    assert board.rules.length == selected_length
    if not extra_long_proposal:
        played = await weekend.play(10, WEEK, "BYC", seen=0)
        assert played.attempts[0].word == "BYC"


@pytest.mark.parametrize(("width", "attempts", "cards_per_player"), [(5, 7, 0), (18, 9, 1), (25, 9, 2)])
def test_weekend_ranking_uses_daily_tiles_in_compact_and_wide_cards(width, attempts, cards_per_player):
    emojis = GridTiles(
        discord.PartialEmoji(name=name, id=18_000_000_000_000_000_000 + index)
        for index, name in enumerate(RANKING_TILES.values())
    )
    tried = (Tile.PRESENT, Tile.ABSENT) + (Tile.CORRECT,) * (width - 2)
    entries = tuple(
        WeekendRankingEntry(player, rank, True, (tried, (Tile.CORRECT,) * width), timedelta(seconds=61 + rank))
        for rank, player in enumerate((10, 20), start=1)
    )
    cards = weekend_ranking_embeds(WeekendRanking(WEEK, GameRules(width, attempts), False, entries), emojis)

    if cards_per_player:
        assert len(cards) == 2 * cards_per_player
        player_values = []
        for index, entry in enumerate(entries):
            player_cards = cards[index * cards_per_player:(index + 1) * cards_per_player]
            assert all(f"<@{entry.player_id}>" in card.description for card in player_cards)
            assert all(not field.inline for card in player_cards for field in card.fields)
            player_values.append("\n".join(
                "\n".join([card.description, *(field.value for field in card.fields)]) for card in player_cards
            ))
    else:
        card, = cards
        assert len(card.fields) == 2 and all(field.inline for field in card.fields)
        player_values = [field.value for field in card.fields]

    for value, entry in zip(player_values, entries, strict=True):
        assert f"<@{entry.player_id}>" in value and f"*1 min 0{1 + entry.rank} s*" in value
        rows = [line for line in value.splitlines() if line.startswith("<:")]
        assert len(rows) == attempts and all(row.count("<:") == width for row in rows)
        assert rows[0].count("<:mty:") == rows[0].count("<:mta:") == 1
        assert rows[1].count("<:mtg:") == width
        assert all(row.count("<:mts:") == width for row in rows[2:])
    assert all(len(card) <= 6000 and len(card.description or "") <= 4096 for card in cards)
    assert all(len(field.value) <= 1024 for card in cards for field in card.fields)


@pytest.mark.asyncio
async def test_long_weekend_grid_keeps_emojis_and_navigates_attempt_pages():
    names = [tile_name("open"), tile_name("spare")]
    names.extend(tile_name(state, letter) for state in (*STATES.values(), "key") for letter in LETTERS)
    emojis = GridTiles(
        discord.PartialEmoji(name=name, id=18_000_000_000_000_000_000 + index) for index, name in enumerate(names)
    )
    attempts = tuple(Attempt(letter * 25, (Tile.PRESENT,) * 25) for letter in "ABCDEF")
    board = WeekendBoard(WEEK, WeekendRules(25, 2, True, True, True, True), GameStatus.IN_PROGRESS,
                         attempts, weekend_window(WEEK)[1])
    service = Mock(spec=WeekendService)
    service.board.return_value = board

    empty_board = replace(board, rules=replace(board.rules, length=13), attempts=())
    empty = WeekendGrid(service, empty_board, 10, emojis)
    display = [item.content for item in empty.walk_children() if isinstance(item, discord.ui.TextDisplay)]
    empty_row, = [line for content in display if content.startswith("-# Essai ") for line in content.splitlines()[1:]]
    assert len(empty_row.split()) == 13 and empty_row.count("<:motus1_open:") == 13
    assert all("Essai 2" not in content for content in display)

    latest = WeekendGrid(service, board, 10, emojis)
    display = [item.content for item in latest.walk_children() if isinstance(item, discord.ui.TextDisplay)]
    assert latest.page == 2 and latest.newer.disabled and not latest.older.disabled
    assert any("Essais de cette partie · 5 à 6 · Page 3/3" in content for content in display)
    keyboard, = [content for content in display if content.startswith("-# Clavier")]
    assert "<:motus1_present_0041:" in keyboard
    assert [line.count("<:") for line in keyboard.splitlines()[1:]] == [10, 10, 6]
    rows = [line for content in display if content.startswith("-# Essai ") for line in content.splitlines()[1:]]
    assert len(rows) == 2 and all(line.count("<:motus1_present_") == 25 for line in rows)
    assert all(len(line.split()) == 25 for line in rows)
    assert latest.content_length() <= 4000 and latest.total_children_count <= 40

    interaction = Mock(spec=discord.Interaction)
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.user = discord.Object(id=10)
    interaction.client = Mock(grid_tiles=emojis)
    await latest.older.callback(interaction)
    service.board.assert_awaited_once_with(10, WEEK)
    previous = interaction.edit_original_response.await_args.kwargs["view"]
    display = [item.content for item in previous.walk_children() if isinstance(item, discord.ui.TextDisplay)]
    assert previous.page == 1 and not previous.newer.disabled
    assert any("Essais de cette partie · 3 à 4 · Page 2/3" in content for content in display)


@pytest.mark.asyncio
async def test_weekend_points_follow_place_with_ties(services):
    daily, weekend, _, clock = services
    clock[0] += timedelta(seconds=1)
    for player, tries in ((10, 4), (20, 2), (30, 2), (40, 1), (50, 3)):
        board = await weekend.open(player)
        for seen in range(tries - 1):
            board = await weekend.play(player, board.week, "MUR", seen=seen)
        board = await weekend.play(player, board.week, "AGE", seen=tries - 1)
        if player == 10:
            assert board.score == 15
        if player == 30:
            assert (await weekend.open(10)).score == 9
    assert (await weekend.open(10)).score == 6
    clock[0] = board.closes_at
    results = ResultsService(daily, clock=lambda: clock[0])
    ranking = await results.weekly_ranking(WEEK)
    assert [(entry.player_id, entry.rank, entry.weekend_score) for entry in ranking.entries] == [
        (40, 1, 15), (20, 2, 12), (30, 2, 12), (10, 4, 6), (50, 4, 6),
    ]
    assert not (await weekend.open(30)).score_provisional


@pytest.mark.asyncio
async def test_public_weekend_ranking_updates_and_publishes_final_once(services):
    daily, weekend, _, clock = services
    clock[0] += timedelta(seconds=1)
    async with daily.database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels (guild_id,channel_id,message_id) VALUES ('1','10','100')")
    client = Mock(spec=discord.Client)
    channels = {number: Mock(spec=discord.PartialMessageable) for number in (10, 20)}
    for channel in channels.values():
        channel.send.return_value = SimpleNamespace(id=500)
    client.get_partial_messageable.side_effect = channels.__getitem__
    publisher = WeekendRankingPosts(client, daily.database)

    await weekend.open(40)
    await weekend.play(40, WEEK, "MUR", seen=0, guild_id=2, channel_id=20)
    await publisher.sync(clock[0])
    assert all(channel.send.await_count == 0 for channel in channels.values())

    for player, seconds in ((10, 65), (20, 8)):
        await weekend.open(player)
        clock[0] += timedelta(seconds=10)
        await weekend.play(player, WEEK, "MUR", seen=0, guild_id=1, channel_id=11)
        clock[0] += timedelta(seconds=3)
        await weekend.open(player)
        clock[0] += timedelta(seconds=seconds - 3)
        await weekend.play(player, WEEK, "AGE", seen=1, guild_id=1, channel_id=11)
    await weekend.open(30)
    for seen in range(4):
        await weekend.play(30, WEEK, "MUR", seen=seen, guild_id=2, channel_id=21)
    await publisher.sync(clock[0])
    await publisher.sync(clock[0])
    for channel in channels.values():
        channel.send.assert_awaited_once()
        payload = channel.send.await_args.kwargs
        card = payload["embed"]
        assert card.title == "Classement du week-end · 05/12/2026"
        assert [field.name for field in card.fields] == ["#1 · 2/4 essais", "#2 · 2/4 essais", "#3 · 4/4 essais · Non trouvé"]
        assert card.fields[0].value.startswith("<@20>\n") and card.fields[0].value.endswith("\n*8 s*")
        assert card.fields[1].value.startswith("<@10>\n") and card.fields[1].value.endswith("\n*1 min 05 s*")
        assert all("AGE" not in field.value and "MUR" not in field.value for field in card.fields)
        assert payload["allowed_mentions"].users is False

    clock[0] = weekend_window(WEEK)[1]
    restarted = WeekendRankingPosts(client, daily.database)
    await restarted.sync(clock[0])
    await restarted.sync(clock[0] + timedelta(seconds=3))
    for channel in channels.values():
        assert channel.send.await_count == 2
        card = channel.send.await_args.kwargs["embed"]
        assert card.title.endswith("· Final")
        assert card.fields[0].value.endswith("\n*8 s*")
        assert card.fields[-1].name == "#3 · 1/4 essais · Non trouvé"
        assert card.fields[-1].value.startswith("<@40>\n")

    weekly = await ResultsService(daily, clock=lambda: clock[0]).weekly_ranking(WEEK)
    assert [(entry.player_id, entry.weekend_score) for entry in weekly.entries[:2]] == [(20, 15), (10, 12)]

    # Un défi clôturé avant la mise à jour conserve son classement par essais.
    async with daily.database.transaction() as connection:
        await connection.execute("UPDATE weekend_words SET rank_by_time = 0 WHERE week = ?", (WEEK.isoformat(),))
        old = await weekend_ranking(connection, clock[0], WEEK)
    assert [(entry.player_id, entry.rank) for entry in old.entries[:2]] == [(10, 1), (20, 1)]


@pytest.mark.asyncio
async def test_weekend_victory_without_a_saved_start_still_appears_without_a_duration(services):
    daily, weekend, _, clock = services
    clock[0] += timedelta(seconds=1)
    await weekend.open(10)
    await weekend.play(10, WEEK, "MUR", seen=0)
    async with daily.database.transaction() as connection:
        await connection.execute(
            "UPDATE weekend_games SET started_at = NULL, first_attempt_at = NULL WHERE week = ? AND user_id = '10'",
            (WEEK.isoformat(),),
        )
    clock[0] += timedelta(minutes=5)
    await weekend.play(10, WEEK, "AGE", seen=1)

    async with daily.database.connect() as connection:
        ranking = await weekend_ranking(connection, clock[0], WEEK)
    entry, = ranking.entries
    assert entry.won and entry.duration is None
    card, = weekend_ranking_embeds(ranking)
    assert card.fields[0].value.endswith("\n*Temps non enregistré*")


@pytest.mark.asyncio
async def test_past_weekend_keeps_its_original_points(services):
    daily, weekend, _, clock = services
    previous_week = WEEK - timedelta(days=7)
    clock[0] = weekend_window(previous_week)[0]
    board = await weekend.open(10)
    await weekend.play(10, board.week, "AGE", seen=0)
    clock[0] = board.closes_at
    assert (await weekend.open(10)).score == 3
    results = ResultsService(daily, clock=lambda: clock[0])
    assert (await results.weekly_ranking(previous_week)).entries[0].weekend_score == 3


@pytest.mark.asyncio
async def test_summary_is_released_monday_at_eight_and_sent_privately_once(services):
    daily, weekend, summaries, clock = services
    await summaries.set_subscription(10, True)
    clock[0] += timedelta(seconds=1)
    board = await weekend.open(10)
    await weekend.play(10, board.week, "MUR", seen=0)
    await weekend.play(10, board.week, "AGE", seen=1)
    await weekend.open(20)
    await weekend.play(20, board.week, "AGE", seen=0)
    day = await daily.open(20)
    await daily.play(20, "POMME", day=day.day, attempts_seen=0)

    client = Mock(spec=discord.Client)
    member = Mock(spec=discord.User)
    client.get_user.return_value = None
    client.fetch_user.return_value = member
    clock[0] = summary_release(WEEK) - timedelta(seconds=1)
    assert clock[0] == datetime(2026, 12, 7, 6, 59, 59, tzinfo=UTC)
    assert summaries.latest_week() == WEEK - timedelta(days=7)
    await send_weekly_summaries(client, summaries, clock[0])
    member.send.assert_not_awaited()

    clock[0] += timedelta(seconds=1)
    summary = await summaries.get(10)
    assert summary.week == WEEK
    assert summary.daily == ModeSummary(0, 0, 0, None)
    assert summary.weekend == ModeSummary(1, 1, 12, 2)
    assert summary.previous_weekend == ModeSummary(0, 0, 0, None)
    await send_weekly_summaries(client, summaries, clock[0])
    await send_weekly_summaries(client, WeeklySummaryService(daily.database, clock=lambda: clock[0]), clock[0])
    client.fetch_user.assert_awaited_once_with(10)
    member.send.assert_awaited_once()
    embed = member.send.await_args.kwargs["embed"]
    assert embed.description == "Du **lundi 30/11/2026** au **dimanche 06/12/2026**"
    assert embed.footer.text == "Total hebdomadaire · 12 points · Nouveau barème cette semaine"


@pytest.mark.asyncio
async def test_weekend_announcement_is_public_once_and_command_replies_privately(services):
    daily, weekend, _, clock = services
    async with daily.database.transaction() as connection:
        await connection.execute("INSERT INTO motus_panels (guild_id,channel_id,message_id) VALUES ('1','2','3')")
    client = Mock(spec=discord.Client)
    channel = Mock(spec=discord.PartialMessageable)
    client.get_partial_messageable.return_value = channel
    await announce_weekend(client, daily.database, weekend)
    channel.send.assert_not_awaited()

    clock[0] += timedelta(seconds=1)
    await announce_weekend(client, daily.database, weekend)
    await announce_weekend(client, daily.database, weekend)
    channel.send.assert_awaited_once()
    assert "15, 12, 9 points" in channel.send.await_args.kwargs["embed"].description
    view = channel.send.await_args.kwargs["view"]
    assert view.is_persistent() and view.children[0].custom_id == "motus:weekend:2026-11-30"

    interaction = Mock(spec=discord.Interaction)
    interaction.user = discord.Object(id=10)
    interaction.response = Mock(spec=discord.InteractionResponse)
    await weekend_command(weekend).callback(interaction)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    interaction.edit_original_response.assert_awaited_once()
