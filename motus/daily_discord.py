"""Commande et interface Discord du mot du jour."""

import logging

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily import DailyBoard, DailyGameError, DailyService
from .game import GameFinishedError, GameStatus, InvalidWordError
from .grid_discord import GameView, attempt_text, game_card, grid_text, keyboard_text
from .grid_tiles import GridTiles, tiles_for
from .word_votes_discord import ReportWordButton

logger = logging.getLogger(__name__)

_SHAREABLE = {GameStatus.WON, GameStatus.LOST}
_STATUS = {
    GameStatus.IN_PROGRESS: "En cours",
    GameStatus.WON: "Mot trouvé !",
    GameStatus.LOST: "Partie terminée",
}
_DATABASE_ERROR = "La partie est momentanément indisponible. Réessaie dans un instant."


def board_card(board: DailyBoard, emojis: GridTiles | None = None) -> discord.ui.Container:
    limit = board.rules.max_attempts
    assert limit is not None
    used = len(board.attempts)
    status = f"Mot trouvé · {board.solution}" if board.solution else _STATUS[board.status]
    progress = f"{used}/{limit} essais"
    active = board.status is GameStatus.IN_PROGRESS
    if active:
        progress += f" · {limit - used} restants"
    return game_card(
        f"Motus #{board.number}", f"**{status}** · {progress}",
        grid=attempt_text(board.attempts, board.rules, row_count=limit, active=active, emojis=emojis),
        keyboard=keyboard_text(board.attempts, board.rules, emojis=emojis) if active else None,
        won=board.status is GameStatus.WON,
    )


def share_text(board: DailyBoard) -> str:
    if board.status not in _SHAREABLE:
        raise DailyGameError("Termine ta partie avant de partager ta grille.")
    result = len(board.attempts) if board.status is GameStatus.WON else "X"
    return f"🧩 Motus #{board.number} · {result}/{board.rules.max_attempts}"


async def _edit_board(interaction: discord.Interaction, service: DailyService, board: DailyBoard) -> None:
    await interaction.edit_original_response(
        content=None, embeds=[], attachments=[], view=DailyView(service, board, interaction.user.id, tiles_for(interaction)),
    )


async def check_owner(interaction: discord.Interaction, owner_id: int) -> bool:
    if interaction.user.id == owner_id:
        return True
    await interaction.response.send_message("Cette interface appartient à un autre joueur.", ephemeral=True)
    return False


class DailyView(GameView):
    actions = discord.ui.ActionRow()

    def __init__(self, service: DailyService, board: DailyBoard, owner_id: int, emojis: GridTiles | None = None) -> None:
        super().__init__(timeout=900)
        self.service = service
        self.board = board
        self.owner_id = owner_id
        self.emojis = emojis
        self.guess.disabled = board.status is not GameStatus.IN_PROGRESS
        self.share.disabled = board.status not in _SHAREABLE
        if self.guess.disabled:
            self.actions.remove_item(self.guess)
        if self.share.disabled:
            self.actions.remove_item(self.share)
        if board.status is GameStatus.WON:
            self.actions.add_item(ReportWordButton("daily", board.number))
        self.add_card(board_card(board, emojis))
        self._sharing = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner_id)

    @actions.button(label="Proposer un mot", style=discord.ButtonStyle.primary)
    async def guess(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(GuessModal(self))

    @actions.button(label="Partager la grille", style=discord.ButtonStyle.secondary)
    async def share(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self._sharing:
            await interaction.response.send_message("Le partage de cette grille est déjà pris en compte.", ephemeral=True)
            return
        self._sharing = True
        published = False
        try:
            await interaction.response.send_message("Préparation de ta grille…", ephemeral=True)
            board = await self.service.open(interaction.user.id, expected_day=self.board.day)
            limit = board.rules.max_attempts
            assert limit is not None
            grid = grid_text(
                tuple(attempt.tiles for attempt in board.attempts), columns=board.rules.word_length, row_count=limit,
                emojis=self.emojis,
            )
            view = GameView()
            view.add_card(game_card(share_text(board), grid=grid, won=board.status is GameStatus.WON))
            await interaction.followup.send(view=view, ephemeral=False)
            published = True
        except DailyGameError as error:
            await interaction.edit_original_response(content=str(error))
        except OperationalError:
            logger.exception("Lecture SQLite impossible pour le partage quotidien.")
            await interaction.edit_original_response(content=_DATABASE_ERROR)
        except discord.HTTPException:
            if interaction.response.is_done():
                await interaction.edit_original_response(content="Impossible de partager la grille dans ce salon.")
        else:
            await interaction.edit_original_response(content="Ta grille a été partagée.")
        finally:
            self._sharing = published


class GuessModal(discord.ui.Modal):
    def __init__(self, view: DailyView) -> None:
        super().__init__(title="Proposer un mot", timeout=900)
        self.daily_view = view
        self.word = discord.ui.TextInput(max_length=32)
        self.add_item(discord.ui.Label(text=f"Ton mot de {view.board.rules.word_length} lettres", component=self.word))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.daily_view.owner_id)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        view = self.daily_view
        try:
            board = await view.service.play(
                interaction.user.id, self.word.value, day=view.board.day, attempts_seen=len(view.board.attempts),
                guild_id=interaction.guild_id, channel_id=interaction.channel_id,
            )
        except (DailyGameError, GameFinishedError, InvalidWordError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except OperationalError:
            logger.exception("Écriture SQLite impossible pour une proposition quotidienne.")
            await interaction.followup.send(_DATABASE_ERROR, ephemeral=True)
        else:
            await _edit_board(interaction, view.service, board)
            view.stop()


async def open_daily(interaction: discord.Interaction, service: DailyService) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        board = await service.open(interaction.user.id)
    except DailyGameError as error:
        await interaction.edit_original_response(content=str(error))
    except OperationalError:
        logger.exception("Lecture SQLite impossible pour la partie quotidienne.")
        await interaction.edit_original_response(content=_DATABASE_ERROR)
    else:
        await _edit_board(interaction, service, board)


def daily_command(service: DailyService) -> app_commands.Command:
    @app_commands.command(name="motus", description="Joue ou reprends le mot du jour de Motus.")
    @app_commands.guild_only()
    async def motus(interaction: discord.Interaction) -> None:
        await open_daily(interaction, service)

    return motus
