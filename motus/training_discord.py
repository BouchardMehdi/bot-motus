"""Interface Discord des parties d’entraînement."""

import logging
from collections.abc import Awaitable, Callable
from datetime import date

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily_discord import check_owner
from .game import GameRules, GameStatus, InvalidWordError
from .grid_discord import NEWER_ATTEMPTS, OLDER_ATTEMPTS, GameView, attempt_page_footer, attempt_text, game_card, keyboard_text
from .grid_tiles import GridTiles, tiles_for
from .word_votes_discord import ReportWordButton
from .training import (
    MAX_ATTEMPTS, MAX_LETTERS, MIN_LETTERS, PAGE_SIZE, Difficulty, TrainingBoard, TrainingError, TrainingOptions,
    TrainingService,
)

logger = logging.getLogger(__name__)
_STATUS = {
    GameStatus.IN_PROGRESS: "En cours", GameStatus.WON: "Mot trouvé !",
    GameStatus.LOST: "Essais épuisés", GameStatus.ABANDONED: "Partie abandonnée",
}
_DIFFICULTY = {Difficulty.ALL: "Tous niveaux", Difficulty.COMMON: "Courants", Difficulty.INTERMEDIATE: "Intermédiaires"}
_DATABASE_ERROR = "L’entraînement est momentanément indisponible. Réessaie dans un instant."


def training_card(board: TrainingBoard, emojis: GridTiles | None = None, *, played_on: date | None = None) -> discord.ui.Container:
    rules = board.options.rules
    limit = rules.max_attempts
    progress = f"{board.count} essais · Illimités" if limit is None else f"{board.count}/{limit} essais"
    accents = "stricts" if not rules.ignore_accents else "ignorés"
    title = f"Entraînement #{board.number}"
    if played_on is not None:
        title += f" · {played_on:%d/%m/%Y}"
    description = (f"**{_STATUS[board.status]}** · {progress}\n"
                   f"-# {rules.word_length} lettres · {_DIFFICULTY[board.options.difficulty]} · Accents {accents}")
    if board.protected:
        return game_card(title, f"{description}\nGrille momentanément indisponible.")
    if board.solution is not None:
        description += f"\nMot à trouver · **{board.solution}**"

    row_count = len(board.attempts) if board.page else min(PAGE_SIZE, limit or PAGE_SIZE)
    first = board.count - board.page * PAGE_SIZE - len(board.attempts) + 1
    return game_card(
        title, description, grid=attempt_text(
            board.attempts, rules, row_count=row_count, first=first, active=board.status is GameStatus.IN_PROGRESS, emojis=emojis,
        ),
        keyboard=keyboard_text(board.attempts, rules, board.keyboard, emojis=emojis) if board.status is GameStatus.IN_PROGRESS else None,
        won=board.status is GameStatus.WON,
        footer=attempt_page_footer(board.page, board.last_page, first, len(board.attempts)),
    )


class TrainingView(GameView):
    actions = discord.ui.ActionRow()
    navigation = discord.ui.ActionRow()

    def __init__(self, service: TrainingService, board: TrainingBoard, owner_id: int, emojis: GridTiles | None = None) -> None:
        super().__init__(timeout=900)
        self.service = service
        self.board = board
        self.owner_id = owner_id
        active = board.status is GameStatus.IN_PROGRESS
        self.guess.disabled = not active or board.protected
        self.abandon.disabled = not active
        self.replay.disabled = active
        self.older.disabled = board.page == board.last_page or board.protected
        self.newer.disabled = board.page == 0 or board.protected
        for button in (self.guess, self.abandon, self.replay):
            if button.disabled:
                self.actions.remove_item(button)
        if board.status is GameStatus.WON and not board.protected:
            self.actions.add_item(ReportWordButton("training", board.number))
        if board.last_page == 0 or board.protected:
            self.remove_item(self.navigation)
        self.add_card(training_card(board, emojis))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner_id)

    @actions.button(label="Proposer un mot", style=discord.ButtonStyle.primary)
    async def guess(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(TrainingModal(self))

    @actions.button(label="Abandonner")
    async def abandon(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.update(interaction, lambda: self.service.abandon(
            interaction.user.id, self.board.number, attempts_seen=self.board.count,
        ))

    @actions.button(label="Rejouer", style=discord.ButtonStyle.success)
    async def replay(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.update(interaction, lambda: self.service.replay(interaction.user.id, self.board.number))

    @navigation.button(label=OLDER_ATTEMPTS)
    async def older(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.update(interaction, lambda: self.service.board(
            interaction.user.id, self.board.number, page=self.board.page + 1,
        ))

    @navigation.button(label=NEWER_ATTEMPTS)
    async def newer(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.update(interaction, lambda: self.service.board(
            interaction.user.id, self.board.number, page=self.board.page - 1,
        ))

    async def update(
        self, interaction: discord.Interaction, action: Callable[[], Awaitable[TrainingBoard]],
    ) -> None:
        await interaction.response.defer()
        try:
            board = await action()
        except (TrainingError, InvalidWordError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except OperationalError:
            logger.exception("Lecture ou écriture SQLite impossible pendant un entraînement.")
            await interaction.followup.send(_DATABASE_ERROR, ephemeral=True)
        else:
            await _edit_board(interaction, self.service, board)
            self.stop()


class TrainingModal(discord.ui.Modal):
    def __init__(self, view: TrainingView) -> None:
        super().__init__(title="Proposer un mot", timeout=900)
        self.training_view = view
        self.word = discord.ui.TextInput(max_length=32)
        self.add_item(discord.ui.Label(text=f"Ton mot de {view.board.options.rules.word_length} lettres", component=self.word))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.training_view.owner_id)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        view = self.training_view
        await view.update(interaction, lambda: view.service.play(
            interaction.user.id, view.board.number, self.word.value, attempts_seen=view.board.count,
        ))


async def _edit_board(interaction: discord.Interaction, service: TrainingService, board: TrainingBoard) -> None:
    await interaction.edit_original_response(
        content=None, embeds=[], attachments=[], view=TrainingView(service, board, interaction.user.id, tiles_for(interaction)),
    )


async def _open_training(
    interaction: discord.Interaction, service: TrainingService, options: TrainingOptions | None = None,
) -> None:
    try:
        board = await service.open(interaction.user.id, options)
    except TrainingError as error:
        await interaction.edit_original_response(content=str(error))
    except OperationalError:
        logger.exception("Lecture SQLite impossible à l’ouverture de l’entraînement.")
        await interaction.edit_original_response(content=_DATABASE_ERROR)
    else:
        await _edit_board(interaction, service, board)


async def training_menu(interaction: discord.Interaction, service: TrainingService) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        board = await service.resume(interaction.user.id)
    except OperationalError:
        logger.exception("Lecture SQLite impossible à la reprise de l’entraînement.")
        await interaction.edit_original_response(content=_DATABASE_ERROR)
        return
    if board is not None:
        await _edit_board(interaction, service, board)
    else:
        await interaction.edit_original_response(
            content="**Entraînement** · Joue avec 5 lettres et 7 essais ou choisis tes réglages.",
            view=TrainingSetupView(service, interaction.user.id),
        )


class TrainingSetupView(discord.ui.View):
    def __init__(self, service: TrainingService, owner: int) -> None:
        super().__init__(timeout=900)
        self.service = service
        self.owner = owner

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @discord.ui.button(label="Jouer", style=discord.ButtonStyle.primary)
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await _open_training(interaction, self.service)

    @discord.ui.button(label="Personnaliser")
    async def customize(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(TrainingSetupModal(self.service, self.owner))


class _ModalSelect(discord.ui.Select):
    def to_component_dict(self) -> dict:
        payload = super().to_component_dict()
        payload.pop("disabled", None)
        return payload


class TrainingSetupModal(discord.ui.Modal):
    def __init__(self, service: TrainingService, owner: int) -> None:
        super().__init__(title="Nouvel entraînement", timeout=900)
        self.service = service
        self.owner = owner
        self.length = discord.ui.TextInput(default="5", max_length=2)
        self.limit = discord.ui.TextInput(default="7", max_length=2)
        self.difficulty = _ModalSelect(options=[
            discord.SelectOption(label=label, value=difficulty.value, default=difficulty is Difficulty.ALL)
            for difficulty, label in _DIFFICULTY.items()
        ])
        self.traits = _ModalSelect(min_values=0, max_values=5, required=False, options=[
            discord.SelectOption(label=label, value=value, default=default)
            for label, value, default in (
                ("Conjugaisons", "conjugated", False), ("Pluriels", "plurals", True),
                ("Formes féminines", "feminines", True), ("Noms propres", "proper", False),
                ("Accents stricts", "accents", False),
            )
        ])
        self.add_item(discord.ui.Label(text="Nombre de lettres (4 à 10)", component=self.length))
        self.add_item(discord.ui.Label(text="Nombre d’essais (0 pour illimités)", component=self.limit))
        self.add_item(discord.ui.Label(text="Difficulté", component=self.difficulty))
        self.add_item(discord.ui.Label(text="Formes autorisées et accents", component=self.traits))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            length = int(self.length.value)
            limit = int(self.limit.value)
            if not MIN_LETTERS <= length <= MAX_LETTERS or not 0 <= limit <= MAX_ATTEMPTS:
                raise ValueError
            difficulty = Difficulty(next(iter(self.difficulty.values), Difficulty.ALL))
        except ValueError:
            await interaction.edit_original_response(content="Choisis 4 à 10 lettres et 0 à 30 essais (0 pour illimités).")
            return
        traits = set(self.traits.values)
        options = TrainingOptions(
            GameRules(length, limit or None, "accents" not in traits), difficulty,
            "conjugated" in traits, "plurals" in traits, "feminines" in traits, "proper" in traits,
        )
        await _open_training(interaction, self.service, options)


def training_command(service: TrainingService) -> app_commands.Command:
    @app_commands.command(name="entrainement", description="Lance ou reprends un entraînement solo.")
    @app_commands.guild_only()
    @app_commands.describe(
        lettres="Longueur du mot (5 par défaut).", essais="Nombre maximal d’essais (7 par défaut).",
        illimite="Active les essais illimités.", difficulte="Fréquence des solutions possibles.",
        conjugaisons="Autorise les verbes conjugués parmi les solutions.", pluriels="Autorise les pluriels.",
        feminins="Autorise les formes féminines.", noms_propres="Autorise les noms propres identifiés dans le lexique.",
        accents_stricts="Distingue les lettres accentuées des lettres sans accent.",
    )
    @app_commands.choices(difficulte=[app_commands.Choice(name=label, value=value.value) for value, label in _DIFFICULTY.items()])
    async def entrainement(
        interaction: discord.Interaction,
        lettres: app_commands.Range[int, MIN_LETTERS, MAX_LETTERS] | None = None,
        essais: app_commands.Range[int, 1, MAX_ATTEMPTS] | None = None,
        illimite: bool | None = None, difficulte: str | None = None,
        conjugaisons: bool | None = None, pluriels: bool | None = None, feminins: bool | None = None,
        noms_propres: bool | None = None, accents_stricts: bool | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        if illimite and essais is not None:
            await interaction.edit_original_response(content="Choisis un nombre d’essais ou l’option illimitée.")
            return
        options = None
        values = (lettres, essais, illimite, difficulte, conjugaisons, pluriels, feminins, noms_propres, accents_stricts)
        if any(value is not None for value in values):
            rules = GameRules(lettres or 5, None if illimite else (essais or 7), not accents_stricts)
            options = TrainingOptions(
                rules, Difficulty(difficulte or Difficulty.ALL), bool(conjugaisons), pluriels is not False,
                feminins is not False, bool(noms_propres),
            )
        await _open_training(interaction, service, options)

    return entrainement
