"""Classement Discord du mot du jour."""

import logging
from datetime import date, datetime, timedelta
from hashlib import blake2s
from re import Match
from sqlite3 import Row
from time import monotonic

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily import PARIS
from .daily_discord import check_owner
from .database import Database
from .grid_tiles import STATES, GridTiles, tiles_for
from .ranking_phrases import DAILY_PHRASES, closing_lines
from .results import RankedPlayer, RankingPage, ResultsError, ResultsService

logger = logging.getLogger(__name__)
_DATABASE_ERROR = "Le classement est momentanément indisponible. Réessaie dans un instant."
_FALLBACK_TILES = {"placed": "🟩", "present": "🟨", "absent": "◼️", "spare": "▪️"}


def _duration_text(duration: timedelta) -> str:
    minutes, seconds = divmod(duration // timedelta(seconds=1), 60)
    return f"{minutes} min {seconds:02d} s" if minutes else f"{seconds} s"


def ranking_embed(page: RankingPage, emojis: GridTiles | None = None) -> discord.Embed:
    embed = discord.Embed(
        title=f"Classement Motus · {page.day:%d/%m/%Y}" + (" · Final" if page.closed else ""), color=0x2D9069,
    )
    if not page.entries:
        embed.description = "Aucun joueur n’a trouvé le mot." if page.closed else "Aucun joueur n’a encore trouvé le mot."
    if page.closed and (notes := closing_lines(DAILY_PHRASES, page.first_player_id, page.last_player_id)):
        embed.description = notes
    colors = _ranking_colors(emojis)
    for entry in page.entries:
        value = _mini_grid(entry, page, colors)
        if len(value) > 1024:
            value = _mini_grid(entry, page, _FALLBACK_TILES)
        embed.add_field(name=f"#{entry.rank} · {entry.attempts}/{page.rows} essais", value=value, inline=True)
    if page.index or page.has_next:
        embed.set_footer(text=f"Page {page.index + 1}")
    return embed


def _ranking_colors(emojis: GridTiles | None) -> dict[str, str]:
    if isinstance(emojis, GridTiles):
        colors = {state: color for state in _FALLBACK_TILES if (color := emojis.compact(state)) is not None}
        if colors.keys() == _FALLBACK_TILES.keys():
            return colors
    return _FALLBACK_TILES


def _mini_grid(entry: RankedPlayer, page: RankingPage, colors: dict[str, str]) -> str:
    rows = ["".join(colors[STATES[tile]] for tile in row) for row in entry.tiles]
    rows.extend([colors["spare"] * page.columns] * (page.rows - len(rows)))
    return "\n".join((f"<@{entry.player_id}>", *rows, f"*{_duration_text(entry.duration)}*"))


class PublicRankingButton(discord.ui.DynamicItem[discord.ui.Button], template=r"motus:ranking:(?P<day>\d{4}-\d{2}-\d{2})"):
    def __init__(self, day: date) -> None:
        self.day = day
        super().__init__(discord.ui.Button(label="Voir le classement complet", custom_id=f"motus:ranking:{day.isoformat()}"))

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: Match[str], /,
    ) -> "PublicRankingButton":
        return cls(date.fromisoformat(match["day"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await show_ranking(interaction, interaction.client.ranking_posts.service, jour=f"{self.day:%d/%m/%Y}")


class DailyRankingPosts:
    def __init__(self, client: discord.Client, database: Database, service: ResultsService) -> None:
        self.client = client
        self.database = database
        self.service = service
        self._retry_after: dict[tuple[str, str, bool], float] = {}
        self._scheduled_day: date | None = None

    async def sync(self, now: datetime) -> None:
        today = now.astimezone(PARIS).date()
        if self._scheduled_day != today:
            await self._schedule_final(today - timedelta(days=1))
            self._scheduled_day = today
            self._retry_after = {key: retry for key, retry in self._retry_after.items() if key[2]}
        async with self.database.connect() as connection:
            pending = await connection.execute_fetchall(
                """SELECT day, guild_id, channel_id, published_revision, revision, 0 AS final
                FROM daily_ranking_posts WHERE day = ? AND published_revision < revision
                UNION ALL
                SELECT day, guild_id, channel_id, 0, 1, 1 FROM daily_ranking_finals WHERE message_id IS NULL
                ORDER BY day, guild_id""",
                (today.isoformat(),),
            )
        pages: dict[date, RankingPage] = {}
        for post in pending:
            final = bool(post["final"])
            key = post["day"], post["guild_id"], final
            if monotonic() < self._retry_after.get(key, 0):
                continue
            day = date.fromisoformat(post["day"])
            for revision in range(post["published_revision"] + 1, post["revision"] + 1):
                try:
                    if day not in pages:
                        pages[day] = await self.service.ranking(day)
                    page = pages[day]
                    if page.closed != final:
                        break
                    message_id = await self._publish(post, page, revision)
                except ResultsError:
                    self._retry_after[key] = monotonic() + 60
                    break
                except discord.HTTPException as error:
                    logger.warning("Classement du %s indisponible dans le salon %s (%s).", day, post["channel_id"], error.status)
                    self._retry_after[key] = monotonic() + 60
                    break
                async with self.database.transaction() as connection:
                    if final:
                        await connection.execute(
                            "UPDATE daily_ranking_finals SET message_id = ? WHERE day = ? AND guild_id = ?",
                            (str(message_id), *key[:2]),
                        )
                    else:
                        await connection.execute(
                            """UPDATE daily_ranking_posts SET message_id = ?, published_revision = ?
                            WHERE day = ? AND guild_id = ? AND published_revision < ?""",
                            (str(message_id), revision, *key[:2], revision),
                        )
                self._retry_after.pop(key, None)

    async def _schedule_final(self, day: date) -> None:
        async with self.database.transaction() as connection:
            await connection.execute(
                """INSERT OR IGNORE INTO daily_ranking_finals (day, guild_id, channel_id)
                SELECT posts.day, posts.guild_id, COALESCE(panel.channel_id, posts.channel_id)
                FROM daily_ranking_posts AS posts LEFT JOIN motus_panels AS panel ON panel.guild_id = posts.guild_id
                WHERE posts.day = :day""",
                {"day": day.isoformat()},
            )

    async def _publish(self, post: Row, page: RankingPage, revision: int) -> int:
        channel = self.client.get_partial_messageable(int(post["channel_id"]))
        embed = ranking_embed(page, getattr(self.client, "grid_tiles", None))
        view = None
        if page.has_next:
            embed.set_footer(text="Premiers résultats · Utilise le bouton pour consulter la suite.")
            view = discord.ui.View(timeout=None)
            view.add_item(PublicRankingButton(page.day))
        event = "final" if page.closed else str(revision)
        nonce_key = f"daily:{post['guild_id']}:{page.day}:{event}"
        message = await channel.send(
            embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none(),
            nonce=blake2s(nonce_key.encode(), digest_size=10).hexdigest(),
        )
        return message.id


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
    await interaction.edit_original_response(
        embed=ranking_embed(page, tiles_for(interaction)), view=view, allowed_mentions=discord.AllowedMentions.none(),
    )


async def show_ranking(interaction: discord.Interaction, service: ResultsService, *, jour: str | None = None) -> None:
    try:
        day = datetime.strptime(jour.strip(), "%d/%m/%Y").date() if jour is not None else None
    except ValueError:
        await interaction.response.send_message("Saisis la date au format JJ/MM/AAAA.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=False, thinking=True)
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
