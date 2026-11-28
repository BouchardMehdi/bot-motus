"""Commande et interface Discord du mot du jour."""

import logging
from string import ascii_uppercase

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily import DailyBoard, DailyGameError, DailyService
from .game import GameFinishedError, GameStatus, InvalidWordError, Tile, normalize_word

logger = logging.getLogger(__name__)

_COLORS = {Tile.CORRECT: "🟩", Tile.PRESENT: "🟨", Tile.ABSENT: "⬛"}
_PRIORITIES = {None: 0, Tile.ABSENT: 1, Tile.PRESENT: 2, Tile.CORRECT: 3}
_SHAREABLE = {GameStatus.WON, GameStatus.LOST}
_STATUS = {
    GameStatus.IN_PROGRESS: "En cours",
    GameStatus.WON: "Mot trouvé !",
    GameStatus.LOST: "Partie terminée",
}
_DATABASE_ERROR = "La partie est momentanément indisponible. Réessaie dans un instant."


def tiles_text(tiles: tuple[Tile, ...]) -> str:
    return "".join(_COLORS[tile] for tile in tiles)


def _keyboard(board: DailyBoard) -> str:
    best: dict[str, Tile] = {}
    for attempt in board.attempts:
        key = normalize_word(attempt.word, ignore_accents=board.rules.ignore_accents)
        for letter, tile in zip(key, attempt.tiles, strict=True):
            if _PRIORITIES[tile] > _PRIORITIES[best.get(letter)]:
                best[letter] = tile

    alphabet = ascii_uppercase + "ÆŒ"
    alphabet += "".join(sorted(best.keys() - set(alphabet)))
    letters = [f"{_COLORS.get(best.get(letter), '⬜')}{letter}" for letter in alphabet]
    return "\n".join(" ".join(letters[index:index + 7]) for index in range(0, len(letters), 7))


def board_embed(board: DailyBoard) -> discord.Embed:
    limit = board.rules.max_attempts
    assert limit is not None
    used = len(board.attempts)
    rows = [f"{tiles_text(attempt.tiles)}  **{attempt.word}**" for attempt in board.attempts]
    rows.extend(["⬜" * board.rules.word_length] * (limit - used))
    status = f"Mot trouvé · {board.solution}" if board.solution else _STATUS[board.status]
    embed = discord.Embed(
        title=f"🧩 Motus #{board.number}",
        description=f"**{status}** · {used}/{limit} essais utilisés · {limit - used} restants",
        color=discord.Color.green() if board.status is GameStatus.WON else discord.Color.dark_grey(),
    )
    embed.add_field(name="Grille", value="\n".join(rows), inline=False)
    embed.add_field(name="Clavier", value=_keyboard(board), inline=False)
    return embed


def share_text(board: DailyBoard) -> str:
    if board.status not in _SHAREABLE:
        raise DailyGameError("Termine ta partie avant de partager ta grille.")
    result = len(board.attempts) if board.status is GameStatus.WON else "X"
    rows = "\n".join(tiles_text(attempt.tiles) for attempt in board.attempts)
    return f"🧩 Motus #{board.number} · {result}/{board.rules.max_attempts}\n\n{rows}"


async def check_owner(interaction: discord.Interaction, owner_id: int) -> bool:
    if interaction.user.id == owner_id:
        return True
    await interaction.response.send_message("Cette interface appartient à un autre joueur.", ephemeral=True)
    return False


class DailyView(discord.ui.View):
    def __init__(self, service: DailyService, board: DailyBoard, owner_id: int) -> None:
        super().__init__(timeout=900)
        self.service = service
        self.board = board
        self.owner_id = owner_id
        self.guess.disabled = board.status is not GameStatus.IN_PROGRESS
        self.share.disabled = board.status not in _SHAREABLE
        self._sharing = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner_id)

    @discord.ui.button(label="Proposer un mot", style=discord.ButtonStyle.primary)
    async def guess(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(GuessModal(self))

    @discord.ui.button(label="Partager la grille", style=discord.ButtonStyle.secondary)
    async def share(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self._sharing:
            await interaction.response.send_message("Le partage de cette grille est déjà pris en compte.", ephemeral=True)
            return
        self._sharing = True
        published = False
        try:
            await interaction.response.send_message("Préparation de ta grille…", ephemeral=True)
            board = await self.service.open(interaction.user.id, expected_day=self.board.day)
            await interaction.followup.send(share_text(board), ephemeral=False)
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
            )
        except (DailyGameError, GameFinishedError, InvalidWordError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except OperationalError:
            logger.exception("Écriture SQLite impossible pour une proposition quotidienne.")
            await interaction.followup.send(_DATABASE_ERROR, ephemeral=True)
        else:
            await interaction.edit_original_response(
                embed=board_embed(board), view=DailyView(view.service, board, interaction.user.id),
            )
            view.stop()


async def open_daily(interaction: discord.Interaction, service: DailyService) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        board = await service.open(interaction.user.id)
    except OperationalError:
        logger.exception("Lecture SQLite impossible pour la partie quotidienne.")
        await interaction.edit_original_response(content=_DATABASE_ERROR)
    else:
        await interaction.edit_original_response(
            embed=board_embed(board), view=DailyView(service, board, interaction.user.id),
        )


def daily_command(service: DailyService) -> app_commands.Command:
    @app_commands.command(name="motus", description="Joue ou reprends le mot du jour de Motus.")
    @app_commands.guild_only()
    async def motus(interaction: discord.Interaction) -> None:
        await open_daily(interaction, service)

    return motus
