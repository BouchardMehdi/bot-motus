"""Consultation et annonce du classement hebdomadaire dans Discord."""

import logging
from datetime import date, datetime, timedelta
from re import Match

import discord
from aiosqlite import OperationalError
from discord import app_commands

from . import announcement_health
from .daily import PARIS
from .daily_discord import check_owner
from .database import Database
from .ranking_phrases import WEEKLY_PHRASES, closing_lines
from .results import ResultsError, ResultsService, WeeklyRankingPage, week_start
from .scoring import POSITION_SCORING_FROM

logger = logging.getLogger(__name__)
_DATABASE_ERROR = "Le classement hebdomadaire est momentanément indisponible."
_WEEKDAYS = ("Lun.", "Mar.", "Mer.", "Jeu.", "Ven.", "Sam.", "Dim.")
_MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
_UNRANKED = "—"
_UPCOMING = "…"


def weekly_embed(page: WeeklyRankingPage) -> discord.Embed:
    sunday = page.monday + timedelta(days=6)
    lines = []
    for entry in page.entries:
        labels = [str(score) if score is not None else _UNRANKED for score in entry.daily_scores]
        labels.extend([_UPCOMING] * (len(_WEEKDAYS) - len(labels)))
        cells = [f"{day}\u00a0`{label}`" for day, label in zip(_WEEKDAYS, labels, strict=True)]
        first_row = " · ".join(cells[:4])
        second_row = " · ".join(cells[4:])
        rank = _MEDALS.get(entry.rank, f"**{entry.rank}e**")
        lines.append(f"{rank} <@{entry.player_id}> · **{entry.total} pts** · Défi **+{entry.weekend_score}**\n"
                     f"{first_row}\n{second_row}")
    description = f"**Du {page.monday:%d/%m/%Y} au {sunday:%d/%m/%Y}**\n\n"
    if page.monday >= POSITION_SCORING_FROM and not page.closed:
        description += "Les points évoluent jusqu’à la clôture de chaque épreuve.\n\n"
    description += "\n\n".join(lines) or "Aucun joueur classé cette semaine."
    if page.closed and (notes := closing_lines(WEEKLY_PHRASES, page.first_player_id, page.last_player_id)):
        description += f"\n\n{notes}"
    embed = discord.Embed(
        title="Classement hebdomadaire Motus" + (" · Final" if page.closed else ""),
        description=description,
        color=0x2D9069,
    )
    footer = []
    if page.index or page.has_next:
        footer.append(f"Page {page.index + 1}")
    if any(None in entry.daily_scores for entry in page.entries):
        footer.append(f"{_UNRANKED} Pas de résultat")
    if page.entries and len(page.entries[0].daily_scores) < len(_WEEKDAYS):
        footer.append(f"{_UPCOMING} À venir")
    if footer:
        embed.set_footer(text=" · ".join(footer))
    return embed


class WeeklyRankingView(discord.ui.View):
    def __init__(self, service: ResultsService, page: WeeklyRankingPage, owner: int) -> None:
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
            page = await self.service.weekly_ranking(self.page.monday, page=index)
        except ResultsError as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except OperationalError:
            logger.exception("Lecture SQLite impossible pour le classement hebdomadaire.")
            await interaction.followup.send(_DATABASE_ERROR, ephemeral=True)
        else:
            await _edit_page(interaction, self.service, page)
            self.stop()


async def _edit_page(interaction: discord.Interaction, service: ResultsService, page: WeeklyRankingPage) -> None:
    view = WeeklyRankingView(service, page, interaction.user.id) if page.index or page.has_next else None
    await interaction.edit_original_response(embed=weekly_embed(page), view=view, allowed_mentions=discord.AllowedMentions.none())


async def show_weekly_ranking(interaction: discord.Interaction, service: ResultsService, *, day: date | None = None) -> None:
    await interaction.response.defer(ephemeral=False, thinking=True)
    try:
        page = await service.weekly_ranking(day)
    except ResultsError as error:
        await interaction.edit_original_response(content=str(error))
    except OperationalError:
        logger.exception("Lecture SQLite impossible pour le classement hebdomadaire.")
        await interaction.edit_original_response(content=_DATABASE_ERROR)
    else:
        await _edit_page(interaction, service, page)


def weekly_ranking_command(service: ResultsService) -> app_commands.Command:
    @app_commands.command(name="classement_hebdo", description="Affiche le classement par points du quotidien et du défi du week-end.")
    @app_commands.guild_only()
    @app_commands.describe(jour="Un jour de la semaine à consulter, au format JJ/MM/AAAA. Par défaut, cette semaine.")
    async def classement_hebdo(interaction: discord.Interaction, jour: str | None = None) -> None:
        try:
            day = datetime.strptime(jour.strip(), "%d/%m/%Y").date() if jour is not None else None
        except ValueError:
            await interaction.response.send_message("Saisis la date au format JJ/MM/AAAA.", ephemeral=True)
            return
        await show_weekly_ranking(interaction, service, day=day)

    return classement_hebdo


class PublicWeeklyRankingButton(discord.ui.DynamicItem[discord.ui.Button], template=r"motus:weekly:(?P<monday>\d{4}-\d{2}-\d{2})"):
    def __init__(self, monday: date) -> None:
        self.monday = monday
        super().__init__(discord.ui.Button(label="Voir le classement complet", custom_id=f"motus:weekly:{monday.isoformat()}"))

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: Match[str], /,
    ) -> "PublicWeeklyRankingButton":
        return cls(date.fromisoformat(match["monday"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await show_weekly_ranking(interaction, interaction.client.weekly_ranking_posts.service, day=self.monday)


class WeeklyRankingPosts:
    def __init__(self, client: discord.Client, database: Database, service: ResultsService) -> None:
        self.client = client
        self.database = database
        self.service = service

    async def sync(self, now: datetime) -> None:
        today = now.astimezone(PARIS).date()
        monday = week_start(today)
        if today == monday:
            await self._schedule(monday - timedelta(days=7), monday)

        async with self.database.connect() as connection:
            pending = await connection.execute_fetchall(
                "SELECT * FROM weekly_ranking_posts WHERE message_id IS NULL ORDER BY week_start, guild_id",
            )

        pages: dict[date, WeeklyRankingPage] = {}
        for post in pending:
            start = date.fromisoformat(post["week_start"])
            if start not in pages:
                pages[start] = await self.service.weekly_ranking(start)
            page = pages[start]
            view = None
            if page.has_next:
                view = discord.ui.View(timeout=None)
                view.add_item(PublicWeeklyRankingButton(start))
            channel_id = int(post["channel_id"])
            try:
                message = await self.client.get_partial_messageable(channel_id).send(
                    embed=weekly_embed(page), view=view, allowed_mentions=discord.AllowedMentions.none(),
                    nonce=f"w{channel_id:x}:{start.toordinal():x}",
                )
            except discord.HTTPException as error:
                logger.warning("Classement hebdomadaire du %s indisponible dans le salon %s (%s).", start, channel_id, error.status)
                await announcement_health.failed(self.database, "weekly_ranking", channel_id, post["week_start"], error.status)
                continue
            async with self.database.transaction() as connection:
                await connection.execute(
                    "UPDATE weekly_ranking_posts SET message_id = ? WHERE week_start = ? AND guild_id = ?",
                    (str(message.id), post["week_start"], post["guild_id"]),
                )
                await announcement_health.recovered(connection, "weekly_ranking", channel_id, post["week_start"])

    async def _schedule(self, start: date, end: date) -> None:
        async with self.database.transaction() as connection:
            await connection.execute(
                """WITH recent AS (
                    SELECT guild_id, channel_id, row_number() OVER (PARTITION BY guild_id ORDER BY day DESC) AS position
                    FROM daily_ranking_posts WHERE day >= :start AND day < :end
                ) INSERT OR IGNORE INTO weekly_ranking_posts (week_start, guild_id, channel_id)
                SELECT :start, guild_id, channel_id FROM motus_panels
                UNION ALL
                SELECT :start, guild_id, channel_id FROM recent
                WHERE position = 1 AND NOT EXISTS (SELECT 1 FROM motus_panels WHERE motus_panels.guild_id = recent.guild_id)""",
                {"start": start.isoformat(), "end": end.isoformat()},
            )
