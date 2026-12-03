"""Filtres et navigation de l’historique dans Discord."""

import logging
from collections.abc import Awaitable
from datetime import datetime

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily_discord import check_owner
from .duel import DuelError, DuelGrid
from .duel_discord import grid_card
from .game import GameStatus
from .grid_discord import NEWER_ATTEMPTS, OLDER_ATTEMPTS, GameView, game_card
from .grid_tiles import tiles_for
from .history import HistoryDetail, HistoryEntry, HistoryMode, HistoryPage, HistoryRef, HistoryService
from .results import ResultGrid, ResultsError
from .results_discord import result_card
from .training import TrainingBoard, TrainingError
from .training_discord import training_card
from .word_votes_discord import ReportWordButton

logger = logging.getLogger(__name__)
_MODE_LABELS = {HistoryMode.DAILY: "Mot du jour", HistoryMode.TRAINING: "Entraînement", HistoryMode.DUEL: "Duel"}
_STATUS = {GameStatus.WON: "Gagné", GameStatus.LOST: "Perdu", GameStatus.ABANDONED: "Abandonné", GameStatus.EXPIRED: "Expiré"}


def _name(entry: HistoryEntry) -> str:
    return f"{_MODE_LABELS[entry.ref.mode]} #{entry.ref.number}"


def _summary(entry: HistoryEntry) -> str:
    attempts = f"{entry.attempts}/{entry.limit}" if entry.limit is not None else str(entry.attempts)
    status = "Mot trouvé" if entry.ref.mode is HistoryMode.DUEL and entry.status is GameStatus.WON else _STATUS[entry.status]
    return f"{status} · {attempts} essais"


class HistoryView(GameView):
    def __init__(self, service: HistoryService, owner: int) -> None:
        super().__init__(timeout=900)
        self.service = service
        self.owner = owner

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    async def replace(self, interaction: discord.Interaction, view: Awaitable["HistoryView"]) -> None:
        if await _display(interaction, view):
            self.stop()


class HistoryListView(HistoryView):
    filters = discord.ui.ActionRow()
    entries = discord.ui.ActionRow()
    actions = discord.ui.ActionRow()
    dates = discord.ui.ActionRow()

    def __init__(self, service: HistoryService, owner: int, page: HistoryPage) -> None:
        super().__init__(service, owner)
        self.page = page
        self.mode.options = [discord.SelectOption(label="Tous les modes", value="all", default=page.mode is None)]
        self.mode.options.extend(discord.SelectOption(label=label, value=mode.value, default=page.mode is mode)
                                 for mode, label in _MODE_LABELS.items())
        self.partie.options = [
            discord.SelectOption(label=f"{_name(entry)} · {entry.day:%d/%m/%Y}", value=str(index), description=_summary(entry))
            for index, entry in enumerate(page.entries)
        ]
        if not page.entries:
            self.remove_item(self.entries)
        self.previous.disabled = page.index == 0
        self.next.disabled = not page.has_next
        if page.mode not in (None, HistoryMode.DAILY):
            self.remove_item(self.dates)
        if self.previous.disabled and self.next.disabled:
            self.remove_item(self.actions)
        lines = [f"**{_name(entry)}** · {entry.day:%d/%m/%Y} · {_summary(entry)}" for entry in page.entries]
        footer = f"Page {page.index + 1}" if page.index or page.has_next else ""
        self.add_card(game_card("Historique des parties", "\n".join(lines) or "Aucune partie dans ce filtre.", footer=footer))

    @filters.select(placeholder="Filtrer par mode")
    async def mode(self, interaction: discord.Interaction, menu: discord.ui.Select) -> None:
        choice = menu.values[0]
        await self._navigate(interaction, None if choice == "all" else HistoryMode(choice), 0)

    @entries.select(placeholder="Ouvrir la grille d’une partie")
    async def partie(self, interaction: discord.Interaction, menu: discord.ui.Select) -> None:
        refs = {str(index): entry.ref for index, entry in enumerate(self.page.entries)}
        ref = refs.get(menu.values[0]) if menu.values else None
        if ref is None:
            await interaction.response.send_message("Choisis une partie dans la liste.", ephemeral=True)
            return
        await interaction.response.defer()
        await self.replace(interaction, _detail_view(interaction, self.service, ref, self.page.mode, self.page.index))

    @actions.button(label="← Page de la liste")
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, self.page.mode, self.page.index - 1)

    @actions.button(label="Page de la liste →")
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, self.page.mode, self.page.index + 1)

    @dates.button(label="Choisir une date")
    async def choose_date(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(HistoryDateModal(self.service, self.owner, self.page.mode, self.page.index))

    async def _navigate(self, interaction: discord.Interaction, mode: HistoryMode | None, index: int) -> None:
        await interaction.response.defer()
        await self.replace(interaction, _list_view(interaction, self.service, mode, max(0, index)))


class HistoryGridView(HistoryView):
    games = discord.ui.ActionRow()
    attempts = discord.ui.ActionRow()
    actions = discord.ui.ActionRow()

    def __init__(
        self, service: HistoryService, owner: int, detail: HistoryDetail, mode: HistoryMode | None,
        list_page: int, card: discord.ui.Container,
    ) -> None:
        super().__init__(service, owner)
        self.detail = detail
        self.mode = mode
        self.list_page = list_page
        self.older_game.disabled = detail.older is None
        self.newer_game.disabled = detail.newer is None

        grid = detail.grid
        if isinstance(grid, (TrainingBoard, DuelGrid)) and grid.last_page and not getattr(grid, "protected", False):
            self.attempts_page = grid.page
            self.older_attempts.disabled = grid.page >= grid.last_page
            self.newer_attempts.disabled = grid.page == 0
        else:
            self.attempts_page = 0
            self.remove_item(self.attempts)
        if grid is not None and detail.entry.status is GameStatus.WON and not getattr(grid, "protected", False):
            self.actions.add_item(ReportWordButton(detail.entry.ref.mode.value, detail.entry.ref.number))
        self.add_card(card)

    @games.button(label="Partie plus ancienne")
    async def older_game(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, self.detail.older)

    @games.button(label="Partie plus récente")
    async def newer_game(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, self.detail.newer)

    @attempts.button(label=OLDER_ATTEMPTS)
    async def older_attempts(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, self.detail.entry.ref, self.attempts_page + 1)

    @attempts.button(label=NEWER_ATTEMPTS)
    async def newer_attempts(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, self.detail.entry.ref, self.attempts_page - 1)

    @actions.button(label="Retour à la liste")
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        await self.replace(interaction, _list_view(interaction, self.service, self.mode, self.list_page))

    async def _navigate(self, interaction: discord.Interaction, ref: HistoryRef | None, attempts_page: int = 0) -> None:
        await interaction.response.defer()
        if ref is not None:
            await self.replace(interaction, _detail_view(interaction, self.service, ref, self.mode, self.list_page, attempts_page))


class HistoryDateModal(discord.ui.Modal):
    def __init__(self, service: HistoryService, owner: int, mode: HistoryMode | None, list_page: int) -> None:
        super().__init__(title="Retrouver un mot du jour", timeout=900)
        self.service = service
        self.owner = owner
        self.mode = mode
        self.list_page = list_page
        self.day = discord.ui.TextInput(placeholder="JJ/MM/AAAA", max_length=10)
        self.add_item(discord.ui.Label(text="Date", component=self.day))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            day = datetime.strptime(self.day.value.strip(), "%d/%m/%Y").date()
        except ValueError:
            await interaction.response.send_message("Saisis la date au format JJ/MM/AAAA.", ephemeral=True)
            return

        async def open_day() -> HistoryGridView:
            ref = await self.service.daily_ref(interaction.user.id, day)
            return await _detail_view(interaction, self.service, ref, self.mode, self.list_page)

        await interaction.response.defer(ephemeral=True, thinking=True)
        await _display(interaction, open_day())


async def _list_view(interaction: discord.Interaction, service: HistoryService, mode: HistoryMode | None, index: int) -> HistoryListView:
    page = await service.page(interaction.user.id, mode=mode, index=index)
    return HistoryListView(service, interaction.user.id, page)


async def _detail_view(
    interaction: discord.Interaction, service: HistoryService, ref: HistoryRef,
    mode: HistoryMode | None, list_page: int, attempts_page: int = 0,
) -> HistoryGridView:
    detail = await service.detail(interaction.user.id, ref, mode=mode, attempts_page=attempts_page)
    grid = detail.grid
    emojis = tiles_for(interaction)
    if isinstance(grid, ResultGrid):
        card = result_card(grid, interaction.user.display_name, emojis)
    elif isinstance(grid, TrainingBoard):
        card = training_card(grid, emojis, played_on=detail.entry.day)
    elif isinstance(grid, DuelGrid):
        card = grid_card(grid, active=False, emojis=emojis, played_on=detail.entry.day)
    else:
        card = game_card(f"{_name(detail.entry)} · {detail.entry.day:%d/%m/%Y}", "Grille momentanément indisponible.")
    return HistoryGridView(service, interaction.user.id, detail, mode, list_page, card)


async def _display(interaction: discord.Interaction, pending: Awaitable[HistoryView]) -> bool:
    try:
        view = await pending
    except (ResultsError, TrainingError, DuelError) as error:
        await interaction.followup.send(str(error), ephemeral=True)
        return False
    except OperationalError:
        logger.exception("Lecture SQLite impossible pour l’historique.")
        await interaction.followup.send("L’historique est momentanément indisponible.", ephemeral=True)
        return False
    await interaction.edit_original_response(
        content=None, embeds=[], attachments=[], view=view, allowed_mentions=discord.AllowedMentions.none(),
    )
    return True


async def show_history(interaction: discord.Interaction, service: HistoryService) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    await _display(interaction, _list_view(interaction, service, None, 0))


def history_command(service: HistoryService) -> app_commands.Command:
    @app_commands.command(name="historique", description="Retrouve tes parties de Mot du jour, d’entraînement et de duel.")
    @app_commands.guild_only()
    async def historique(interaction: discord.Interaction) -> None:
        await show_history(interaction, service)

    return historique
