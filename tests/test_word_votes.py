from datetime import UTC, date, datetime, timedelta
from shutil import copyfile
from types import SimpleNamespace
from unittest.mock import Mock

import discord
import pytest
import pytest_asyncio

from motus.daily import DailyService
from motus.database import Database
from motus.duel import DuelService
from motus.game import DAILY_RULES, GameStatus, InvalidWordError
from motus.lexicon import Analysis, Entry, Lexicon
from motus.training import Difficulty, TrainingOptions, TrainingService
from motus.weekend import WeekendService, weekend_window
from motus.word_votes import WordCategory, WordVoteError, WordVotes, excluded_solution_keys, load_word_additions, retired_words
from motus.word_votes_discord import (
    PublicWordVoteButton, ReportWordButton, WordProposal, propose_word_command, publish_word_votes, word_votes_command,
)


@pytest_asyncio.fixture
async def services(tmp_path, monkeypatch):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    now = [datetime(2026, 12, 1, 21, tzinfo=UTC)]
    clock = lambda: now[0]
    lexicon = Lexicon([
        Entry(word, frequency, (Analysis(word, "NOM"),))
        for word, frequency in (("pomme", 12), ("route", 0.1), ("table", 4), ("âge", 10))
    ])
    monkeypatch.setattr("motus.daily.choice", lambda choices: choices[0])
    monkeypatch.setattr("motus.duel.choice", lambda choices: choices[0])
    monkeypatch.setattr("motus.weekend.choice", lambda choices: choices[0])
    daily = DailyService(database, lexicon, clock=clock)
    return daily, TrainingService(daily, lexicon, clock=clock), DuelService(daily, lexicon, clock=clock), lexicon, now


def public_client():
    client = Mock(spec=discord.Client)
    channel = Mock(spec=discord.PartialMessageable)
    channel.send.side_effect = [SimpleNamespace(id=number) for number in range(1000, 1010)]
    client.get_partial_messageable.return_value = channel
    return client, channel


@pytest.mark.asyncio
async def test_daily_report_waits_until_midnight_and_local_majority_retires_globally(services):
    daily, training, _, _, now = services
    votes = WordVotes(daily, clock=lambda: now[0])
    board = await daily.open(10)
    await daily.play(10, "POMME", day=board.day, attempts_seen=0)
    await daily.open(20)
    with pytest.raises(WordVoteError, match="avoir trouvé"):
        await votes.report("daily", board.number, 20, guild=2, channel=102)
    midnight = datetime(2026, 12, 1, 23, tzinfo=UTC)
    assert await votes.report("daily", board.number, 10, guild=1, channel=101) == int(midnight.timestamp())
    with pytest.raises(WordVoteError, match="déjà été signalé"):
        await votes.report("daily", board.number, 10, guild=2, channel=102)

    client, channel = public_client()
    await publish_word_votes(client, votes)
    channel.send.assert_not_awaited()
    now[0] = midnight
    await publish_word_votes(client, votes)
    poll, = await votes.open_votes(1)
    assert poll["closes_at"] == int((midnight + timedelta(hours=24)).timestamp())
    assert not await votes.open_votes(2)
    assert channel.send.await_args.kwargs["view"].is_persistent()
    with pytest.raises(WordVoteError, match="indisponible sur ce serveur"):
        await votes.vote(poll["id"], 2, 700, retire=True)
    await votes.vote(poll["id"], 1, 999, retire=False)
    await votes.vote(poll["id"], 1, 999, retire=True)

    restarted = WordVotes(DailyService(Database(daily.database.path), daily.lexicon), clock=lambda: now[0])
    now[0] = midnight + timedelta(hours=21, minutes=59)
    await publish_word_votes(client, restarted)
    channel.send.assert_awaited_once()
    now[0] += timedelta(minutes=1)
    await publish_word_votes(client, restarted)
    await publish_word_votes(client, restarted)
    assert channel.send.await_count == 2
    assert channel.send.await_args.kwargs["embed"].title == "Rappel du vote · POMME"

    now[0] += timedelta(hours=2)
    with pytest.raises(WordVoteError, match="terminé"):
        await votes.vote(poll["id"], 1, 999, retire=False)
    await publish_word_votes(client, restarted)
    await publish_word_votes(client, restarted)
    assert channel.send.await_count == 3
    assert "1** pour le retrait · **0" in channel.send.await_args.kwargs["embed"].description
    assert all(call.args == (101,) for call in client.get_partial_messageable.call_args_list)
    async with daily.database.connect() as connection:
        retired, = await retired_words(connection, offset=0, limit=1)
    assert (retired.word, retired.for_removal, retired.against_removal) == ("pomme", 1, 0)
    solo = await training.open(888)
    guess = await training.play(888, solo.number, "POMME", attempts_seen=0)
    assert guess.attempts[0].word == "POMME" and guess.status is GameStatus.IN_PROGRESS


@pytest.mark.asyncio
async def test_tied_round_reopens_once_with_fresh_votes_and_empty_round_keeps_word(services):
    daily, training, _, _, now = services
    votes = WordVotes(daily, clock=lambda: now[0])
    solo = await training.open(10, TrainingOptions(difficulty=Difficulty.INTERMEDIATE))
    await training.play(10, solo.number, "TABLE", attempts_seen=0)
    await votes.report("training", solo.number, 10, guild=1, channel=101)
    client, channel = public_client()
    await publish_word_votes(client, votes)
    first, = await votes.open_votes(1)
    await votes.vote(first["id"], 1, 90, retire=True)
    await votes.vote(first["id"], 1, 91, retire=False)
    now[0] += timedelta(hours=24)
    await publish_word_votes(client, votes)
    assert "Égalité" in channel.send.await_args.kwargs["embed"].description
    await publish_word_votes(client, votes)
    second, = await votes.open_votes(1)
    assert second["id"] != first["id"]
    assert second["closes_at"] == int((now[0] + timedelta(hours=24)).timestamp())
    with pytest.raises(WordVoteError, match="terminé"):
        await votes.vote(first["id"], 1, 90, retire=False)
    now[0] += timedelta(hours=24)
    await publish_word_votes(client, votes)
    await publish_word_votes(client, votes)
    assert channel.send.await_count == 4
    assert "Aucun bulletin" in channel.send.await_args.kwargs["embed"].description
    assert not await votes.open_votes(1)
    async with daily.database.connect() as connection:
        assert "TABLE" not in await excluded_solution_keys(connection)
    with pytest.raises(WordVoteError, match="déjà été signalé"):
        await votes.report("training", solo.number, 10, guild=2, channel=102)


@pytest.mark.asyncio
async def test_won_duel_and_weekend_can_be_reported_with_weekend_embargo(services, monkeypatch):
    monkeypatch.setattr("motus.weekend._MIN_PROPOSALS", 1)
    daily, _, duels, lexicon, now = services
    votes = WordVotes(daily, clock=lambda: now[0])
    lobby = await duels.create(1, 101, 10)
    await duels.join(1, lobby.number, 20)
    await duels.start(1, lobby.number, 10)
    await duels.play(1, lobby.number, 10, "ROUTE", seen=0)
    with pytest.raises(WordVoteError, match="duel"):
        await votes.report("duel", lobby.number, 10, guild=1, channel=101)
    await duels.abandon(1, lobby.number, 20)
    assert await votes.report("duel", lobby.number, 10, guild=1, channel=101) == int(now[0].timestamp())

    week = date(2026, 11, 30)
    now[0], close = weekend_window(week)
    weekend = WeekendService(daily, lexicon, clock=lambda: now[0])
    await weekend.open(30)
    await weekend.play(30, week, "AGE", seen=0)
    assert await votes.report("weekend", week, 30, guild=1, channel=101) == int(close.timestamp())
    pending = await votes.pending()
    assert [row["word"] for row in pending.opening] == ["route"]
    assert not await votes.open_votes(1)
    now[0] = close
    assert {row["word"] for row in (await votes.pending()).opening} == {"route", "âge"}


@pytest.mark.asyncio
async def test_failed_publication_is_retried_before_the_vote_clock_starts(services):
    daily, training, _, _, now = services
    votes = WordVotes(daily, clock=lambda: now[0])
    solo = await training.open(10, TrainingOptions(difficulty=Difficulty.INTERMEDIATE))
    await training.play(10, solo.number, "TABLE", attempts_seen=0)
    await votes.report("training", solo.number, 10, guild=1, channel=101)
    client, channel = public_client()
    unavailable = discord.HTTPException(SimpleNamespace(status=503, reason="Indisponible"), "")
    channel.send.side_effect = [unavailable, SimpleNamespace(id=1000)]
    await publish_word_votes(client, votes)
    assert not await votes.open_votes(1)
    now[0] += timedelta(hours=1)
    await publish_word_votes(client, votes)
    poll, = await votes.open_votes(1)
    assert poll["closes_at"] == int((now[0] + timedelta(hours=24)).timestamp())
    assert channel.send.await_args_list[0].kwargs["nonce"] == channel.send.await_args_list[1].kwargs["nonce"]


@pytest.mark.asyncio
async def test_discord_report_requires_a_public_channel_and_vote_confirmation_is_private():
    service = Mock(spec=WordVotes)
    interaction = Mock(spec=discord.Interaction)
    interaction.guild_id = 1
    interaction.guild = SimpleNamespace(id=1, default_role=object())
    interaction.user = SimpleNamespace(id=12, bot=False)
    interaction.client = SimpleNamespace(word_votes=service)
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.channel = Mock(spec=discord.TextChannel)
    interaction.channel.id = 101
    interaction.app_permissions = discord.Permissions(view_channel=True, send_messages=True, embed_links=True)

    button = ReportWordButton("duel", 123)
    interaction.channel.permissions_for.return_value = discord.Permissions.none()
    await button.callback(interaction)
    service.report.assert_not_awaited()
    interaction.channel.permissions_for.return_value = discord.Permissions(view_channel=True, read_message_history=True)
    service.report.return_value = 0
    await button.callback(interaction)
    service.report.assert_awaited_once_with("duel", 123, 12, guild=1, channel=101)
    assert "Mot signalé" in interaction.edit_original_response.await_args.kwargs["content"]

    await PublicWordVoteButton(7, True).callback(interaction)
    service.vote.assert_awaited_once_with(7, 1, 12, retire=True)
    assert "Vote enregistré" in interaction.edit_original_response.await_args.kwargs["content"]
    service.open_votes.return_value = [
        {"word": "pomme", "guild_id": "1", "channel_id": "101", "message_id": "1000", "closes_at": 1},
    ]
    await word_votes_command(service).callback(interaction, page=1)
    service.open_votes.assert_awaited_once_with(1, page=0)
    assert "https://discord.com/channels/1/101/1000" in interaction.edit_original_response.await_args.kwargs["embed"].description
    assert interaction.response.defer.await_args.kwargs == {"ephemeral": True, "thinking": True}


@pytest.mark.asyncio
async def test_addition_vote_reminds_and_updates_play_and_search_after_closing(services):
    daily, _, _, lexicon, now = services
    votes = WordVotes(daily, clock=lambda: now[0])
    game = await daily.open(10)
    assert tuple(lexicon.prefix_words("lam", daily=True)) == ()
    with pytest.raises(InvalidWordError):
        await daily.play(10, "LAMPE", day=game.day, attempts_seen=0)

    await votes.propose("Lampe", WordCategory.COMMON_NOUN, guild=1, channel=101, gender="f")
    with pytest.raises(WordVoteError, match="vote est déjà"):
        await votes.propose("lâmpe", WordCategory.COMMON_NOUN, guild=2, channel=102)
    client, channel = public_client()
    await publish_word_votes(client, votes)
    poll, = await votes.open_votes(1)
    assert poll["closes_at"] == int((now[0] + timedelta(hours=24)).timestamp())
    opening = channel.send.await_args.kwargs
    assert "Nom commun · Féminin" in opening["embed"].description
    button = opening["view"].children[0]
    match = PublicWordVoteButton.__discord_ui_compiled_template__.fullmatch(button.custom_id)
    rebuilt = await PublicWordVoteButton.from_custom_id(Mock(), button.item, match)
    assert rebuilt.addition and rebuilt.support

    with pytest.raises(WordVoteError, match="indisponible"):
        await votes.vote_addition(poll["id"], 2, 20, add=True)
    await votes.vote_addition(poll["id"], 1, 20, add=False)
    await votes.vote_addition(poll["id"], 1, 20, add=True)
    restarted = WordVotes(daily, clock=lambda: now[0])
    now[0] += timedelta(hours=22)
    await publish_word_votes(client, restarted)
    await publish_word_votes(client, restarted)
    assert channel.send.await_count == 2 and "Rappel" in channel.send.await_args.kwargs["embed"].title
    assert not lexicon.contains("lampe")
    game = await daily.open(10)

    now[0] += timedelta(hours=2)
    await publish_word_votes(client, restarted)
    await publish_word_votes(client, restarted)
    assert channel.send.await_count == 3 and "ajouté" in channel.send.await_args.kwargs["embed"].description
    assert tuple(lexicon.prefix_words("lam", daily=True)) == ("lampe",)
    board = await daily.play(10, "LAMPE", day=game.day, attempts_seen=0)
    assert board.attempts[0].word == "LAMPE"
    with pytest.raises(WordVoteError, match="déjà dans le dictionnaire"):
        await votes.propose("lampe", WordCategory.COMMON_NOUN, guild=1, channel=101)

    loaded = Lexicon([])
    async with daily.database.connect() as connection:
        await load_word_additions(connection, loaded)
    assert loaded.daily_validator()(DAILY_RULES.key("lampe"))


@pytest.mark.asyncio
async def test_addition_requires_a_majority_and_respects_proper_nouns(services):
    daily, _, _, lexicon, now = services
    votes = WordVotes(daily, clock=lambda: now[0])
    for word in ("Paris", "Milan"):
        await votes.propose(word, WordCategory.PROPER_NOUN, guild=1, channel=101)
    client, channel = public_client()
    await publish_word_votes(client, votes)
    paris, milan = await votes.open_votes(1)
    await votes.vote_addition(paris["id"], 1, 20, add=True)
    await votes.vote_addition(milan["id"], 1, 20, add=True)
    await votes.vote_addition(milan["id"], 1, 30, add=False)
    now[0] += timedelta(hours=24)
    await publish_word_votes(client, votes)
    assert lexicon.contains("paris") and not lexicon.daily_validator()("PARIS")
    assert not lexicon.contains("milan")
    assert "Égalité" in channel.send.await_args.kwargs["embed"].description
    assert not await votes.open_votes(1)

    interaction = Mock(spec=discord.Interaction)
    interaction.response = Mock(spec=discord.InteractionResponse)
    command = propose_word_command(votes)
    assert not command.parameters
    await command.callback(interaction)
    modal, = interaction.response.send_modal.await_args.args
    assert isinstance(modal, WordProposal)
    modal.word._value = "Pâris"
    modal.category._values = [WordCategory.PROPER_NOUN.value]
    await modal.on_submit(interaction)
    interaction.response.send_message.assert_awaited_once_with(
        "Ce mot est déjà dans le dictionnaire avec cet usage.", ephemeral=True,
    )


@pytest.mark.asyncio
async def test_word_proposal_modal_submits_with_only_the_two_required_fields(services):
    daily, _, _, _, now = services
    votes = WordVotes(daily, clock=lambda: now[0])
    interaction = Mock(spec=discord.Interaction)
    interaction.guild = SimpleNamespace(id=1, default_role=object())
    interaction.channel = Mock(spec=discord.TextChannel)
    interaction.channel.id = 101
    interaction.channel.permissions_for.return_value = discord.Permissions(view_channel=True, read_message_history=True)
    interaction.app_permissions = discord.Permissions(view_channel=True, send_messages=True, embed_links=True)
    interaction.response = Mock(spec=discord.InteractionResponse)
    modal = WordProposal(votes)
    assert all("disabled" not in label["component"] for label in modal.to_components())
    modal.word._value = "lampe"
    modal.category._values = [WordCategory.COMMON_NOUN.value]

    await modal.on_submit(interaction)

    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    proposal, = (await votes.pending()).opening
    assert (proposal["word"], proposal["lemma"], proposal["category"]) == ("lampe", "", "NOM")
    assert proposal["gender"] == proposal["grammatical_number"] == ""


@pytest.mark.asyncio
async def test_word_addition_checks_grammatical_usage_instead_of_spelling_alone(services):
    daily, _, _, lexicon, now = services
    lexicon.add_entries([
        Entry("niche", 1, (Analysis("nicher", "VER", verb_forms=("ind:pre:3",)),)),
        Entry("porte", 1, (Analysis("porte", "NOM", "f", "s"),)),
        Entry("souris", 1, (Analysis("souris", "NOM", "f", "i"),)),
        Entry("artiste", 1, (Analysis("artiste", "NOM", "e", "s"),)),
    ])
    votes = WordVotes(daily, clock=lambda: now[0])
    assert lexicon.contains("niche") and not lexicon.daily_validator()("NICHE")
    with pytest.raises(WordVoteError, match="avec cet usage"):
        await votes.propose("niche", WordCategory.CONJUGATED, guild=1, channel=101, lemma="nicher")
    with pytest.raises(WordVoteError, match="avec cet usage"):
        await votes.propose("porte", WordCategory.COMMON_NOUN, guild=1, channel=101, gender="f")
    assert not votes.usage_exists("porte", WordCategory.COMMON_NOUN, gender="m")
    assert votes.usage_exists("souris", WordCategory.COMMON_NOUN, grammatical_number="p")
    assert votes.usage_exists("artiste", WordCategory.COMMON_NOUN, gender="f")

    await votes.propose("niche", WordCategory.COMMON_NOUN, guild=1, channel=101, gender="f")
    await votes.propose("niche", WordCategory.ADJECTIVE, guild=1, channel=101)
    with pytest.raises(WordVoteError, match="en cours pour cet usage"):
        await votes.propose("NICHE", WordCategory.COMMON_NOUN, guild=2, channel=102, lemma="niche")

    client, _ = public_client()
    await publish_word_votes(client, votes)
    noun, adjective = await votes.open_votes(1)
    assert (noun["category"], adjective["category"]) == ("NOM", "ADJ")
    await votes.vote_addition(noun["id"], 1, 10, add=True)
    now[0] += timedelta(hours=24)
    await publish_word_votes(client, votes)
    assert lexicon.daily_validator()("NICHE")
    with pytest.raises(WordVoteError, match="avec cet usage"):
        await votes.propose("niche", WordCategory.COMMON_NOUN, guild=1, channel=101, lemma="niche")
    await votes.propose("niche", WordCategory.ADJECTIVE, guild=1, channel=101)


@pytest.mark.asyncio
async def test_addition_migration_preserves_existing_vote_and_ballot(tmp_path, monkeypatch):
    from motus import database as storage

    original = storage.MIGRATIONS_PATH
    migrations = tmp_path / "old_migrations"
    migrations.mkdir()
    for migration in original.glob("0*.sql"):
        if int(migration.name[:3]) <= 30:
            copyfile(migration, migrations / migration.name)
    database = Database(tmp_path / "motus.db")
    monkeypatch.setattr(storage, "MIGRATIONS_PATH", migrations)
    await database.initialize()
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO public_word_reports VALUES ('TABLE', 'table', '1', '101')")
        await connection.execute(
            "INSERT INTO public_word_rounds (id, solution_key, available_at, message_id, closes_at) VALUES (19, 'TABLE', 1, '500', 100)",
        )
        await connection.execute("INSERT INTO public_word_ballots VALUES (19, '20', 1)")
    monkeypatch.setattr(storage, "MIGRATIONS_PATH", original)
    await database.initialize()
    async with database.connect() as connection:
        row, = await connection.execute_fetchall("SELECT message_id, closes_at FROM public_word_rounds WHERE id=19")
        ballot, = await connection.execute_fetchall("SELECT support FROM public_word_ballots WHERE round_id=19 AND user_id='20'")
        assert tuple(row) == ("500", 100) and ballot["support"] == 1
        assert not await connection.execute_fetchall("PRAGMA foreign_key_check")
