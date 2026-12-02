"""Accès privé aux votes du dictionnaire depuis Discord."""

import logging
from collections.abc import Awaitable

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily import DailyGameError
from .word_votes import WordBallot, WordVoteError, WordVotes

logger = logging.getLogger(__name__)


async def _show_ballot(interaction: discord.Interaction, pending: Awaitable[WordBallot]) -> None:
    try:
        ballot = await pending
    except (WordVoteError, DailyGameError) as error:
        await interaction.edit_original_response(content=str(error), embed=None, view=None)
    except OperationalError:
        logger.exception("Lecture ou écriture SQLite impossible pour un vote du dictionnaire.")
        await interaction.edit_original_response(content="Le vote est momentanément indisponible.", embed=None, view=None)
    else:
        description = (
            f"Retirer du tirage · **{ballot.for_removal}**\n"
            f"Conserver · **{ballot.against_removal}**\n"
            f"Joueurs éligibles · **{ballot.eligible}**"
        )
        if ballot.retired:
            description += "\n\nCe mot a été retiré des futurs tirages."
        else:
            description += f"\nVotes pour le retrait requis · **{ballot.threshold}**"
        embed = discord.Embed(title=f"Vote du dictionnaire · {ballot.word.upper()}", description=description)
        view = None if ballot.retired else WordBallotView(interaction.user.id, ballot)
        await interaction.edit_original_response(content=None, embed=embed, view=view)


class VoteView(discord.ui.View):
    def __init__(self, owner: int) -> None:
        super().__init__(timeout=900)
        self.owner = owner

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner:
            return True
        await interaction.response.send_message("Ouvre ton propre menu de vote.", ephemeral=True)
        return False


class WordBallotView(VoteView):
    def __init__(self, owner: int, ballot: WordBallot) -> None:
        super().__init__(owner)
        self.key = ballot.key

    async def _vote(self, interaction: discord.Interaction, retire: bool) -> None:
        await interaction.response.defer()
        await _show_ballot(interaction, interaction.client.word_votes.ballot(self.key, interaction.user.id, retire=retire))
        self.stop()

    @discord.ui.button(label="Retirer du tirage", style=discord.ButtonStyle.danger)
    async def retire(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._vote(interaction, True)

    @discord.ui.button(label="Conserver")
    async def keep(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._vote(interaction, False)


class ReportWordButton(discord.ui.Button):
    def __init__(self, mode: str, number: int) -> None:
        super().__init__(label="Signaler ce mot")
        self.mode = mode
        self.number = number

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await _show_ballot(interaction, interaction.client.word_votes.from_game(self.mode, self.number, interaction.user.id))


class OpenWordVotesView(VoteView):
    def __init__(self, owner: int, votes: tuple[tuple[str, str], ...], service: WordVotes) -> None:
        super().__init__(owner)
        self.service = service
        self.keys = {key for key, _ in votes}
        self.choose.options = [discord.SelectOption(label=word.upper(), value=key) for key, word in votes]

    @discord.ui.select(placeholder="Choisir un mot à examiner")
    async def choose(self, interaction: discord.Interaction, menu: discord.ui.Select) -> None:
        if not menu.values or menu.values[0] not in self.keys:
            await interaction.response.send_message("Choisis un mot de la liste.", ephemeral=True)
            return
        await interaction.response.defer()
        await _show_ballot(interaction, self.service.ballot(menu.values[0], interaction.user.id))
        self.stop()


def word_votes_command(service: WordVotes) -> app_commands.Command:
    @app_commands.command(name="votes_mots", description="Consulte les votes du dictionnaire auxquels tu peux participer.")
    @app_commands.guild_only()
    async def votes_mots(interaction: discord.Interaction, page: app_commands.Range[int, 1, 100000] = 1) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            votes = await service.open_votes(interaction.user.id, page=page - 1)
        except DailyGameError as error:
            await interaction.edit_original_response(content=str(error))
        except OperationalError:
            logger.exception("Lecture SQLite impossible pour les votes du dictionnaire.")
            await interaction.edit_original_response(content="Les votes sont momentanément indisponibles.")
        else:
            if not votes:
                await interaction.edit_original_response(content="Aucun vote accessible sur cette page.")
                return
            text = f"Votes du dictionnaire · Page {page}"
            if len(votes) == 25:
                text += f"\nTu peux consulter la suite avec `/votes_mots page:{page + 1}`."
            await interaction.edit_original_response(
                content=text, view=OpenWordVotesView(interaction.user.id, votes, service),
            )

    return votes_mots
