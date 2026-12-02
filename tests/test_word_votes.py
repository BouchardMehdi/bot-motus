from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.daily import DailyService
from motus.database import Database
from motus.duel import DuelService
from motus.lexicon import Analysis, Entry, Lexicon
from motus.training import Difficulty, TrainingOptions, TrainingService
from motus.word_votes import WordBallot, WordVoteError, WordVotes
from motus.word_votes_discord import ReportWordButton, word_votes_command


@pytest.mark.asyncio
async def test_vote_requires_a_majority_of_distinct_players_and_retires_only_the_solution(tmp_path, monkeypatch):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    now = datetime(2026, 12, 1, 21, tzinfo=UTC)
    clock = lambda: now
    lexicon = Lexicon([
        Entry(word, frequency, (Analysis(word, "NOM"),))
        for word, frequency in (("pomme", 12), ("route", 0.1), ("table", 4))
    ])
    daily = DailyService(database, lexicon, clock=clock)
    training = TrainingService(daily, lexicon, clock=clock)
    duels = DuelService(daily, lexicon, clock=clock)
    votes = WordVotes(daily, clock=clock)

    monkeypatch.setattr("motus.daily.choice", lambda choices: choices[0])
    for user in (10, 20, 30, 40):
        board = await daily.open(user)
        await daily.play(user, "POMME", day=board.day, attempts_seen=0)
    with pytest.raises(WordVoteError, match="Après minuit"):
        await votes.from_game("daily", board.number, 10)
    with pytest.raises(WordVoteError, match="joueurs"):
        await votes.ballot("POMME", 10, retire=True)

    now += timedelta(days=1)
    # Les quatre joueurs du premier jour peuvent voter. La même personne rejoue en entraînement.
    solo = await training.open(10, TrainingOptions(difficulty=Difficulty.COMMON))
    await training.play(10, solo.number, "POMME", attempts_seen=0)
    assert (await votes.from_game("training", solo.number, 10)).eligible == 4
    lobby = await duels.create(1, 101, 50)
    await duels.join(1, lobby.number, 60)
    monkeypatch.setattr("motus.duel.choice", lambda choices: choices[0])
    await duels.start(1, lobby.number, 50)
    for player in (50, 60):
        await duels.play(1, lobby.number, player, "POMME", seen=0)

    assert (await votes.from_game("duel", lobby.number, 50)).eligible == 6
    ballot = await votes.from_game("daily", board.number, 10)
    assert ballot.key == "POMME" and ballot.threshold == 4
    with pytest.raises(WordVoteError, match="joueurs"):
        await votes.ballot("POMME", 999, retire=True)

    await votes.ballot("POMME", 10, retire=False)
    for user in (10, 20, 50):
        ballot = await votes.ballot("POMME", user, retire=True)
    assert (ballot.for_removal, ballot.against_removal, ballot.retired) == (3, 0, False)
    assert await votes.open_votes(60) == (("POMME", "pomme"),)
    assert await votes.open_votes(999) == ()

    already_started = await training.open(777, TrainingOptions(difficulty=Difficulty.COMMON))
    ballot = await votes.ballot("POMME", 60, retire=True)
    assert ballot.retired and ballot.for_removal == 4
    assert not await votes.open_votes(60)
    assert (await training.play(777, already_started.number, "POMME", attempts_seen=0)).solution is None
    started_after_vote = await training.open(888)
    guess = await training.play(888, started_after_vote.number, "POMME", attempts_seen=0)
    assert guess.attempts[0].word == "POMME" and guess.status.value == "in_progress"

    next_duel = await duels.create(1, 101, 50)
    await duels.join(1, next_duel.number, 60)
    await duels.start(1, next_duel.number, 50)
    await duels.abandon(1, next_duel.number, 50)
    await duels.abandon(1, next_duel.number, 60)
    assert (await duels.panel(1, next_duel.number)).solution == "table"

    now += timedelta(days=1)
    await daily.open(10)
    async with database.connect() as connection:
        rows = await connection.execute_fetchall("SELECT solution_key FROM daily_words ORDER BY day")
    assert [row[0] for row in rows] == ["POMME", "ROUTE", "TABLE"]


@pytest.mark.asyncio
async def test_previous_vote_is_hidden_when_its_word_is_the_current_daily_solution(tmp_path):
    database = Database(tmp_path / "motus.db")
    await database.initialize()
    now = datetime(2026, 12, 1, 21, tzinfo=UTC)
    lexicon = Lexicon([Entry("pomme", 12, (Analysis("pomme", "NOM"),))])
    daily = DailyService(database, lexicon, clock=lambda: now)
    votes = WordVotes(daily, clock=lambda: now)
    board = await daily.open(10)
    await daily.play(10, "POMME", day=board.day, attempts_seen=0)
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO word_polls (solution_key, word) VALUES ('POMME', 'pomme')")

    now += timedelta(days=1)
    assert await votes.open_votes(10) == ()
    with pytest.raises(WordVoteError, match="momentanément indisponible"):
        await votes.from_game("daily", board.number, 10)
    with pytest.raises(WordVoteError, match="momentanément indisponible"):
        await votes.ballot("POMME", 10, retire=True)


@pytest.mark.asyncio
async def test_discord_report_and_vote_listing_are_private():
    service = Mock(spec=WordVotes)
    service.open_votes.return_value = (("POMME", "pomme"),)
    service.from_game.return_value = WordBallot("POMME", "pomme", 4, 0, 0, False)
    interaction = Mock(spec=discord.Interaction)
    interaction.user = SimpleNamespace(id=12)
    interaction.client = SimpleNamespace(word_votes=service)
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.edit_original_response = AsyncMock()

    await ReportWordButton("duel", 123).callback(interaction)
    service.from_game.assert_awaited_once_with("duel", 123, 12)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    assert interaction.edit_original_response.await_args.kwargs["embed"].title.endswith("POMME")

    await word_votes_command(service).callback(interaction, page=1)
    service.open_votes.assert_awaited_once_with(12, page=0)
    assert interaction.response.defer.await_args.kwargs == {"ephemeral": True, "thinking": True}
