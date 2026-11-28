"""Commandes et navigation Discord des résultats et de l’historique."""

import logging
from datetime import datetime

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily import PARIS
from .daily_discord import check_owner, tiles_text
from .game import GameStatus
from .results import Result, ResultGrid, ResultsError, ResultsPage, ResultsService

logger = logging.getLogger(__name__)
_DATABASE_ERROR = "Les grilles sont momentanément indisponibles. Réessaie dans un instant."


def _result_label(result: Result) -> str:
    if result.status is GameStatus.WON:
        return "Réussie"
    if result.status is GameStatus.LOST:
        return "Échec"
    return "Expirée"


def _summary(result: Result) -> str:
    return f"{_result_label(result)} · {result.attempts}/{result.limit} essais"


def page_embed(page: ResultsPage) -> discord.Embed:
    if page.day is None:
        title = "Historique de tes parties"
        empty = "Tu n’as encore aucune partie d’une journée passée."
    else:
        title = f"Résultats du {page.day:%d/%m/%Y}"
        empty = "Aucune partie terminée pour cette journée."

    lines = []
    for position, result in enumerate(page.entries, start=1):
        player = f"<@{result.player_id}>" if page.day is not None else f"{result.day:%d/%m/%Y}"
        lines.append(f"**{position}.** {player} · Motus #{result.number} · {_summary(result)}")

    embed = discord.Embed(title=title, description="\n".join(lines) or empty)
    if lines:
        embed.set_footer(text=f"Page {page.index + 1} · Sélectionne une partie pour afficher sa grille.")
    return embed


def grid_embed(grid: ResultGrid, player_name: str) -> discord.Embed:
    result = grid.result
    description = _summary(result)
    if result.status is GameStatus.WON and result.finished_at is not None:
        description += f"\nRéussite à {result.finished_at.astimezone(PARIS):%H:%M:%S} (Paris)"

    embed = discord.Embed(title=f"Motus #{result.number} · {result.day:%d/%m/%Y}", description=description)
    embed.set_author(name=player_name)
    rows = []
    for index, tiles in enumerate(grid.tiles):
        row = tiles_text(tiles)
        if grid.words is not None:
            row += f"  **{grid.words[index]}**"
        rows.append(row)
    embed.add_field(name="Grille", value="\n".join(rows) or "Aucun essai enregistré.", inline=False)
    if grid.words is None:
        embed.set_footer(text="Trouve le mot du jour ou attends minuit à Paris pour voir les propositions.")
    return embed


class GridSelect(discord.ui.Select):
    def __init__(self, view: "ResultsView") -> None:
        self.results_view = view
        options = [
            discord.SelectOption(
                label=f"Partie {index + 1}", value=str(index), description=_summary(result),
            )
            for index, result in enumerate(view.page.entries)
        ]
        super().__init__(placeholder="Afficher la grille d’une partie", options=options, row=0)

    async def callback(self, interaction: discord.Interaction) -> None:
        choices = {str(index): result for index, result in enumerate(self.results_view.page.entries)}
        result = choices.get(self.values[0]) if self.values else None
        if result is None:
            await interaction.response.send_message("Cette partie n’est pas dans la liste.", ephemeral=True)
            return
        await self.results_view.show_grid(interaction, result)


class ResultsView(discord.ui.View):
    def __init__(self, service: ResultsService, page: ResultsPage, owner_id: int) -> None:
        super().__init__(timeout=900)
        self.service = service
        self.page = page
        self.owner_id = owner_id
        self.previous.disabled = page.index == 0
        self.next.disabled = not page.has_next
        if page.day is None:
            self.remove_item(self.choose_date)
        if page.entries:
            self.add_item(GridSelect(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner_id)

    @discord.ui.button(label="Précédent", style=discord.ButtonStyle.secondary, row=1)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, max(0, self.page.index - 1))

    @discord.ui.button(label="Suivant", style=discord.ButtonStyle.secondary, row=1)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, self.page.index + 1 if self.page.has_next else self.page.index)

    @discord.ui.button(label="Autre date", style=discord.ButtonStyle.secondary, row=1)
    async def choose_date(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ResultsDateModal(self.service, self.owner_id))

    async def _navigate(self, interaction: discord.Interaction, index: int) -> None:
        await interaction.response.defer()
        try:
            if self.page.day is None:
                page = await self.service.history(interaction.user.id, page=index)
            else:
                page = await self.service.results(self.page.day, page=index)
        except ResultsError as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except OperationalError:
            logger.exception("Lecture SQLite impossible lors de la navigation des résultats.")
            await interaction.followup.send(_DATABASE_ERROR, ephemeral=True)
        else:
            await _edit_page(interaction, self.service, page)
            self.stop()

    async def show_grid(self, interaction: discord.Interaction, result: Result) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if self.page.day is None:
                grid = await self.service.history_grid(interaction.user.id, result.day)
            else:
                grid = await self.service.result_grid(interaction.user.id, result.player_id, result.day)
        except ResultsError as error:
            await interaction.edit_original_response(content=str(error))
        except OperationalError:
            logger.exception("Lecture SQLite impossible pour la grille demandée.")
            await interaction.edit_original_response(content=_DATABASE_ERROR)
        else:
            name = await _player_name(interaction, grid.result.player_id)
            await interaction.edit_original_response(embed=grid_embed(grid, name), allowed_mentions=discord.AllowedMentions.none())


async def _player_name(interaction: discord.Interaction, user_id: int) -> str:
    if interaction.user.id == user_id:
        return interaction.user.display_name

    user = interaction.client.get_user(user_id)
    if user is None:
        try:
            user = await interaction.client.fetch_user(user_id)
        except discord.HTTPException:
            return f"Joueur {user_id}"
    return user.display_name


async def _edit_page(interaction: discord.Interaction, service: ResultsService, page: ResultsPage) -> None:
    view = ResultsView(service, page, interaction.user.id) if page.day is not None or page.entries or page.index else None
    await interaction.edit_original_response(
        embed=page_embed(page), view=view, allowed_mentions=discord.AllowedMentions.none(),
    )


class ResultsDateModal(discord.ui.Modal):
    def __init__(self, service: ResultsService, owner_id: int) -> None:
        super().__init__(title="Voir les résultats d’une autre journée", timeout=900)
        self.service = service
        self.owner_id = owner_id
        self.day = discord.ui.TextInput(placeholder="JJ/MM/AAAA", max_length=10)
        self.add_item(discord.ui.Label(text="Date", component=self.day))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner_id)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await show_daily_results(interaction, self.service, jour=self.day.value)


async def show_daily_results(interaction: discord.Interaction, service: ResultsService, *, jour: str | None = None) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        day = datetime.strptime(jour, "%d/%m/%Y").date() if jour is not None else None
    except ValueError:
        await interaction.edit_original_response(content="Saisis la date au format JJ/MM/AAAA.")
        return

    try:
        page = await service.results(day)
    except ResultsError as error:
        await interaction.edit_original_response(content=str(error))
    except OperationalError:
        logger.exception("Lecture SQLite impossible pour les résultats.")
        await interaction.edit_original_response(content=_DATABASE_ERROR)
    else:
        await _edit_page(interaction, service, page)


def results_command(service: ResultsService) -> app_commands.Command:
    @app_commands.command(name="resultats", description="Consulte les grilles terminées du mot du jour.")
    @app_commands.guild_only()
    @app_commands.describe(jour="Date au format JJ/MM/AAAA. Par défaut, aujourd’hui à Paris.")
    async def resultats(interaction: discord.Interaction, jour: str | None = None) -> None:
        await show_daily_results(interaction, service, jour=jour)

    return resultats


async def show_history(interaction: discord.Interaction, service: ResultsService) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        page = await service.history(interaction.user.id)
    except OperationalError:
        logger.exception("Lecture SQLite impossible pour l’historique.")
        await interaction.edit_original_response(content=_DATABASE_ERROR)
    else:
        await _edit_page(interaction, service, page)


def history_command(service: ResultsService) -> app_commands.Command:
    @app_commands.command(name="historique", description="Retrouve tes anciennes parties du mot du jour.")
    @app_commands.guild_only()
    async def historique(interaction: discord.Interaction) -> None:
        await show_history(interaction, service)

    return historique
