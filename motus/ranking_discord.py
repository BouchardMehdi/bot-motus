"""Classement Discord du mot du jour."""

import logging
from datetime import datetime, timedelta

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily_discord import check_owner
from .results import RankingPage, ResultsError, ResultsService

logger = logging.getLogger(__name__)
_DATABASE_ERROR = "Le classement est momentanément indisponible. Réessaie dans un instant."


def _duration_text(duration: timedelta) -> str:
    whole_seconds, fraction = divmod(duration // timedelta(microseconds=1), 1_000_000)
    minutes, seconds = divmod(whole_seconds, 60)
    decimal = f",{fraction:06d}".rstrip("0") if fraction else ""
    return f"{minutes} min {seconds:02d}{decimal} s" if minutes else f"{seconds}{decimal} s"


def ranking_embed(page: RankingPage) -> discord.Embed:
    lines = [
        f"**{entry.rank}.** <@{entry.player_id}> · {entry.attempts} "
        f"{'essai' if entry.attempts == 1 else 'essais'} · {_duration_text(entry.duration)}"
        for entry in page.entries
    ]
    embed = discord.Embed(
        title=f"Classement du mot du jour · {page.day:%d/%m/%Y}",
        description="\n".join(lines) or "Aucun joueur n’a encore trouvé le mot.",
    )
    if page.index or page.has_next:
        embed.set_footer(text=f"Page {page.index + 1}")
    return embed


class RankingView(discord.ui.View):
    def __init__(self, service: ResultsService, page: RankingPage, owner: int) -> None:
        super().__init__(timeout=900)
        self.service = service
        self.page = page
        self.owner = owner
        self.previous.disabled = page.index == 0
        self.next.disabled = not page.has_next

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @discord.ui.button(label="Page précédente")
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, max(0, self.page.index - 1))

    @discord.ui.button(label="Page suivante")
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, self.page.index + 1 if self.page.has_next else self.page.index)

    async def _navigate(self, interaction: discord.Interaction, index: int) -> None:
        await interaction.response.defer()
        try:
            page = await self.service.ranking(self.page.day, page=index)
        except ResultsError as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except OperationalError:
            logger.exception("Lecture SQLite impossible pour le classement quotidien.")
            await interaction.followup.send(_DATABASE_ERROR, ephemeral=True)
        else:
            await _edit_page(interaction, self.service, page)
            self.stop()


async def _edit_page(interaction: discord.Interaction, service: ResultsService, page: RankingPage) -> None:
    view = RankingView(service, page, interaction.user.id) if page.index or page.has_next else None
    await interaction.edit_original_response(embed=ranking_embed(page), view=view, allowed_mentions=discord.AllowedMentions.none())


async def show_ranking(interaction: discord.Interaction, service: ResultsService, *, jour: str | None = None) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        day = datetime.strptime(jour.strip(), "%d/%m/%Y").date() if jour is not None else None
    except ValueError:
        await interaction.edit_original_response(content="Saisis la date au format JJ/MM/AAAA.")
        return

    try:
        page = await service.ranking(day)
    except ResultsError as error:
        await interaction.edit_original_response(content=str(error))
    except OperationalError:
        logger.exception("Lecture SQLite impossible pour le classement quotidien.")
        await interaction.edit_original_response(content=_DATABASE_ERROR)
    else:
        await _edit_page(interaction, service, page)


def ranking_command(service: ResultsService) -> app_commands.Command:
    @app_commands.command(name="classement", description="Consulte le classement du mot du jour.")
    @app_commands.guild_only()
    @app_commands.describe(jour="Date au format JJ/MM/AAAA. Par défaut, aujourd’hui à Paris.")
    async def classement(interaction: discord.Interaction, jour: str | None = None) -> None:
        await show_ranking(interaction, service, jour=jour)

    return classement
