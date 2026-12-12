"""Grille privée et annonce du défi du week-end dans Discord."""

import logging
from datetime import date
from math import ceil
from re import Match

import discord
from aiosqlite import OperationalError
from discord import app_commands

from . import announcement_health
from .daily import DailyGameError
from .daily_discord import check_owner
from .database import Database
from .game import GameStatus, InvalidWordError
from .grid_discord import (
    MOBILE_GRID_COLUMNS, NEWER_ATTEMPTS, OLDER_ATTEMPTS, GameView, attempt_page_footer, attempt_text, game_card, keyboard_text,
)
from .grid_tiles import GridTiles, tiles_for
from .scoring import POSITION_SCORING_FROM, WEEKLY_WEEKEND_POINTS
from .weekend import DIFFICULTIES, WeekendBoard, WeekendError, WeekendService
from .word_votes_discord import ReportWordButton

logger = logging.getLogger(__name__)
_ERROR = "Le défi du week-end est momentanément indisponible."
_GRID_LINES_PER_PAGE = 10


def weekend_rules(board: WeekendBoard) -> str:
    rules = board.rules
    flags = (("Pluriels", rules.plurals), ("Formes féminines", rules.feminine),
             ("Noms propres", rules.proper), ("Verbes conjugués", rules.conjugated))
    if board.week >= POSITION_SCORING_FROM:
        first, second, third, others = WEEKLY_WEEKEND_POINTS
        order = "Essais, puis temps" if board.rank_by_time else "Classement par essais"
        points = f"{order} · **{first}, {second}, {third} points** aux trois premières places · **{others}** aux autres gagnants."
    else:
        points = f"Jusqu’à **{rules.legacy_points(1)} points** pour le classement hebdomadaire."
    return (
        f"**{rules.length} lettres · {DIFFICULTIES[rules.difficulty]} · {rules.game.max_attempts} essais**\n"
        "Accents ignorés\n"
        + " · ".join(f"{label} **{'oui' if enabled else 'non'}**" for label, enabled in flags)
        + f"\n{points}"
    )


class WeekendGrid(GameView):
    actions = discord.ui.ActionRow()
    navigation = discord.ui.ActionRow()

    def __init__(
        self, service: WeekendService, board: WeekendBoard, owner: int, emojis: GridTiles | None, *, page: int | None = None,
    ) -> None:
        super().__init__(timeout=900)
        self.service, self.board, self.owner = service, board, owner
        active = board.status is GameStatus.IN_PROGRESS
        if not active:
            self.actions.remove_item(self.guess)
            if board.status is GameStatus.WON and not board.protected:
                self.actions.add_item(ReportWordButton("weekend", board.week))
            else:
                self.remove_item(self.actions)
        rules = board.rules.game
        assert rules.max_attempts is not None
        lines_per_attempt = ceil(rules.word_length / MOBILE_GRID_COLUMNS)
        page_size = min(7, max(1, _GRID_LINES_PER_PAGE // lines_per_attempt))
        last_page = max(0, (len(board.attempts) - 1) // page_size)
        self.page = last_page if page is None else min(max(0, page), last_page)
        self.older.disabled = self.page == 0
        self.newer.disabled = self.page == last_page
        if not last_page or board.protected:
            self.remove_item(self.navigation)
        result = {
            GameStatus.IN_PROGRESS: f"{len(board.attempts)}/{rules.max_attempts} essais · Fin {discord.utils.format_dt(board.closes_at, 'R')}",
            GameStatus.WON: f"Mot trouvé · **+{board.score} points** au classement hebdomadaire",
            GameStatus.LOST: "Essais épuisés · 0 point",
            GameStatus.EXPIRED: "Défi clôturé · 0 point",
        }[board.status]
        if board.score_provisional:
            result += " · Score provisoire jusqu’à la clôture"
        text = f"{result}\n{weekend_rules(board)}"
        if board.solution is not None:
            text += f"\nMot à trouver · **{board.solution}**"
        elif board.protected:
            text += "\nGrille momentanément indisponible."
        first = self.page * page_size
        attempts = board.attempts[first:first + page_size]
        if rules.max_attempts <= page_size:
            row_count = rules.max_attempts
        else:
            show_empty = active and self.page == last_page and len(attempts) < page_size
            row_count = max(1, len(attempts) + show_empty)
        grid = None if board.protected else attempt_text(
            attempts, rules, row_count=row_count, first=first + 1 if last_page else None,
            active=active, emojis=emojis,
        )
        grid_chars = sum(map(len, grid)) if isinstance(grid, tuple) else len(grid or "")
        self.add_card(game_card(
            f"Défi du week-end · Semaine du {board.week:%d/%m/%Y}", text, grid=grid,
            keyboard=keyboard_text(
                board.attempts, rules, emojis=emojis, grid_budget=grid_chars + len(text) + 256,
            ) if active else None,
            footer=attempt_page_footer(self.page, last_page, first + 1, len(attempts)),
            won=board.status is GameStatus.WON,
            compact_first_attempt=first + 1 if lines_per_attempt > 1 else None,
        ))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @actions.button(label="Proposer un mot", style=discord.ButtonStyle.primary)
    async def guess(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(WeekendGuess(self))

    @navigation.button(label=OLDER_ATTEMPTS)
    async def older(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, self.page - 1)

    @navigation.button(label=NEWER_ATTEMPTS)
    async def newer(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._navigate(interaction, self.page + 1)

    async def _navigate(self, interaction: discord.Interaction, page: int) -> None:
        await interaction.response.defer()
        try:
            board = await self.service.board(interaction.user.id, self.board.week)
        except (WeekendError, DailyGameError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except OperationalError:
            await interaction.followup.send(_ERROR, ephemeral=True)
        else:
            await _edit_grid(interaction, self.service, board, page=page)
            self.stop()


class WeekendGuess(discord.ui.Modal):
    def __init__(self, view: WeekendGrid) -> None:
        super().__init__(title="Proposer un mot")
        self.grid = view
        self.word = discord.ui.TextInput(max_length=100)
        self.add_item(discord.ui.Label(text=f"Ton mot de {view.board.rules.length} lettres", component=self.word))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.grid.owner)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        view = self.grid
        try:
            board = await view.service.play(
                interaction.user.id, view.board.week, self.word.value, seen=len(view.board.attempts),
                guild_id=interaction.guild_id, channel_id=interaction.channel_id,
            )
        except (WeekendError, DailyGameError, InvalidWordError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except OperationalError:
            await interaction.followup.send(_ERROR, ephemeral=True)
        else:
            await _edit_grid(interaction, view.service, board)
            view.stop()


async def _edit_grid(
    interaction: discord.Interaction, service: WeekendService, board: WeekendBoard, *, page: int | None = None,
) -> None:
    await interaction.edit_original_response(
        content=None, embeds=[], attachments=[],
        view=WeekendGrid(service, board, interaction.user.id, tiles_for(interaction), page=page),
    )


async def open_weekend(
    interaction: discord.Interaction, service: WeekendService, *, previous: bool = False, expected: date | None = None,
) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        board = await service.open(interaction.user.id, previous=previous, expected=expected)
    except (WeekendError, DailyGameError) as error:
        await interaction.edit_original_response(content=str(error))
    except OperationalError:
        await interaction.edit_original_response(content=_ERROR)
    else:
        await _edit_grid(interaction, service, board)


class WeekendButton(discord.ui.DynamicItem[discord.ui.Button], template=r"motus:weekend:(?P<week>\d{4}-\d{2}-\d{2})"):
    def __init__(self, week: date) -> None:
        self.week = week
        super().__init__(discord.ui.Button(label="Jouer au défi", custom_id=f"motus:weekend:{week.isoformat()}",
                                         style=discord.ButtonStyle.primary))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: Match[str], /) -> "WeekendButton":
        return cls(date.fromisoformat(match["week"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await open_weekend(interaction, interaction.client.weekend, expected=self.week)


def weekend_command(service: WeekendService) -> app_commands.Command:
    @app_commands.command(name="weekend", description="Joue au défi du week-end ou retrouve ta dernière partie.")
    @app_commands.guild_only()
    @app_commands.describe(dernier="Consulter le dernier défi auquel tu as joué et qui est déjà clôturé.")
    async def weekend(interaction: discord.Interaction, dernier: bool = False) -> None:
        await open_weekend(interaction, service, previous=dernier)

    return weekend


async def announce_weekend(client: discord.Client, database: Database, service: WeekendService) -> None:
    board = await service.current()
    if board is None:
        return
    week = board.week.isoformat()
    async with database.connect() as connection:
        panels = await connection.execute_fetchall(
            """SELECT guild_id, channel_id FROM motus_panels AS panel WHERE NOT EXISTS (
                SELECT 1 FROM weekend_announcements WHERE week=? AND guild_id=panel.guild_id
            )""", (week,),
        )
    for panel in panels:
        channel = int(panel["channel_id"])
        view = discord.ui.View(timeout=None)
        view.add_item(WeekendButton(board.week))
        embed = discord.Embed(title="Défi Motus du week-end", description=(
            f"{weekend_rules(board)}\n\nFin {discord.utils.format_dt(board.closes_at, 'f')}."
        ))
        try:
            await client.get_partial_messageable(channel).send(
                embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none(),
                nonce=f"wk{channel:x}:{board.week.toordinal():x}",
            )
        except discord.HTTPException as error:
            logger.warning("Annonce du défi indisponible dans le salon %s (%s).", channel, error.status)
            await announcement_health.failed(database, "weekend", channel, week, error.status)
            continue
        async with database.transaction() as connection:
            await connection.execute("INSERT OR IGNORE INTO weekend_announcements VALUES (?,?)", (week, panel["guild_id"]))
            await announcement_health.recovered(connection, "weekend", channel, week)
