"""Classement Discord du mot du jour."""

import logging
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from hashlib import blake2s
from re import Match
from sqlite3 import Row
from time import monotonic

import discord
from aiosqlite import OperationalError
from discord import app_commands

from . import announcement_health
from .daily import PARIS
from .database import Database
from .game import Tile
from .grid_tiles import STATES, GridTiles, tiles_for
from .ranking_phrases import DAILY_PHRASES, closing_lines
from .results import DailyRanking, ResultsError, ResultsService

logger = logging.getLogger(__name__)
_DATABASE_ERROR = "Le classement est momentanément indisponible. Réessaie dans un instant."
_FALLBACK_TILES = {"placed": "🟩", "present": "🟨", "absent": "◼️", "spare": "▪️"}
RANKING_COLOR = 0x2D9069


def ranking_duration(duration: timedelta) -> str:
    minutes, seconds = divmod(duration // timedelta(seconds=1), 60)
    return f"{minutes} min {seconds:02d} s" if minutes else f"{seconds} s"


def ranking_embeds(ranking: DailyRanking, emojis: GridTiles | None = None) -> list[discord.Embed]:
    title = f"Classement Motus · {ranking.day:%d/%m/%Y}" + (" · Final" if ranking.closed else "")
    description = closing_lines(DAILY_PHRASES, ranking.first_player_id, ranking.last_player_id) if ranking.closed else ""
    fields = []
    for entry in ranking.entries:
        status = " · Non trouvé" if entry.duration is None else ""
        name = f"#{entry.rank} · {entry.attempts}/{ranking.rows} essais{status}"
        footer = f"*{ranking_duration(entry.duration)}*" if entry.duration is not None else ""
        fields.append((name, ranking_grid(entry.player_id, entry.tiles, ranking.columns, ranking.rows, emojis, footer=footer)))
    return ranking_cards(title, fields, description=description)


def ranking_cards(title: str, fields: list[tuple[str, str]], *, description: str = "") -> list[discord.Embed]:
    embed = discord.Embed(title=title, color=RANKING_COLOR, description=(description or None) if fields else "Aucune partie à classer.")
    cards = [embed]
    for name, value in fields:
        if len(embed.fields) >= 25 or len(embed) + len(name) + len(value) > 6000:
            embed = discord.Embed(title=f"{title} · Suite", color=RANKING_COLOR)
            cards.append(embed)
        embed.add_field(name=name, value=value, inline=True)
    return cards


def _ranking_colors(emojis: GridTiles | None) -> dict[str, str]:
    if isinstance(emojis, GridTiles):
        colors = {state: color for state in _FALLBACK_TILES if (color := emojis.compact(state)) is not None}
        if colors.keys() == _FALLBACK_TILES.keys():
            return colors
    return _FALLBACK_TILES


def ranking_grid(
    player_id: int, tiles: tuple[tuple[Tile, ...], ...], columns: int, row_count: int,
    emojis: GridTiles | None, *, footer: str = "", field_limit: int | None = 1024, cell_separator: str = "",
) -> str:
    def render(colors: dict[str, str]) -> str:
        rows = [cell_separator.join(colors[STATES[tile]] for tile in row) for row in tiles]
        spare_row = cell_separator.join([colors["spare"]] * columns)
        rows.extend([spare_row] * (row_count - len(rows)))
        return "\n".join((f"<@{player_id}>", *rows, *((footer,) if footer else ())))

    content = render(_ranking_colors(emojis))
    return content if field_limit is None or len(content) <= field_limit else render(_FALLBACK_TILES)


async def send_ranking_cards(channel: discord.PartialMessageable, cards: Iterable[discord.Embed], nonce_key: str) -> int:
    first_id = 0
    for index, embed in enumerate(cards):
        key = f"{nonce_key}:{index}" if index else nonce_key
        message = await channel.send(
            embed=embed, allowed_mentions=discord.AllowedMentions.none(),
            nonce=blake2s(key.encode(), digest_size=10).hexdigest(),
        )
        if not index:
            first_id = message.id
    return first_id


class PublicRankingButton(discord.ui.DynamicItem[discord.ui.Button], template=r"motus:ranking:(?P<day>\d{4}-\d{2}-\d{2})"):
    """Ouvre le classement depuis un message publié avant la suppression des pages."""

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
        batch: list[tuple[Row, DailyRanking]] = []
        async with self.database.connect() as connection:
            # Les révisions et leur contenu doivent correspondre au même instant SQLite.
            await connection.execute("BEGIN")
            pending = await connection.execute_fetchall(
                """SELECT day, guild_id, channel_id, revision, 0 AS final
                FROM daily_ranking_posts WHERE day = ? AND published_revision < revision
                UNION ALL
                SELECT day, guild_id, channel_id, 1, 1 FROM daily_ranking_finals WHERE message_id IS NULL
                ORDER BY day, guild_id""",
                (today.isoformat(),),
            )
            rankings: dict[date, DailyRanking] = {}
            for post in pending:
                day = date.fromisoformat(post["day"])
                key = post["day"], post["guild_id"], bool(post["final"])
                if monotonic() < self._retry_after.get(key, 0):
                    continue
                try:
                    if day not in rankings:
                        rankings[day] = await self.service.ranking(day, snapshot=connection)
                except ResultsError:
                    self._retry_after[key] = monotonic() + 60
                    continue
                if rankings[day].closed == key[2]:
                    batch.append((post, rankings[day]))

        for post, ranking in batch:
            final = bool(post["final"])
            kind = "daily_final" if final else "daily_ranking"
            key = post["day"], post["guild_id"], final
            revision = post["revision"]
            try:
                message_id = await self._publish(post, ranking, revision)
            except discord.HTTPException as error:
                logger.warning("Classement du %s indisponible dans le salon %s (%s).", ranking.day, post["channel_id"], error.status)
                await announcement_health.failed(self.database, kind, post["channel_id"], post["day"], error.status)
                self._retry_after[key] = monotonic() + 60
                continue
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
                await announcement_health.recovered(connection, kind, post["channel_id"], post["day"])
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

    async def _publish(self, post: Row, ranking: DailyRanking, revision: int) -> int:
        channel = self.client.get_partial_messageable(int(post["channel_id"]))
        cards = ranking_embeds(ranking, getattr(self.client, "grid_tiles", None))
        event = "final" if ranking.closed else str(revision)
        nonce_key = f"daily:{post['guild_id']}:{ranking.day}:{event}"
        return await send_ranking_cards(channel, cards, nonce_key)


async def show_ranking(interaction: discord.Interaction, service: ResultsService, *, jour: str | None = None) -> None:
    try:
        day = datetime.strptime(jour.strip(), "%d/%m/%Y").date() if jour is not None else None
    except ValueError:
        await interaction.response.send_message("Saisis la date au format JJ/MM/AAAA.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=False, thinking=True)
    try:
        ranking = await service.ranking(day)
    except ResultsError as error:
        await interaction.edit_original_response(content=str(error))
    except OperationalError:
        logger.exception("Lecture SQLite impossible pour le classement quotidien.")
        await interaction.edit_original_response(content=_DATABASE_ERROR)
    else:
        first, *more = ranking_embeds(ranking, tiles_for(interaction))
        mentions = discord.AllowedMentions.none()
        await interaction.edit_original_response(embed=first, allowed_mentions=mentions)
        for embed in more:
            await interaction.followup.send(embed=embed, allowed_mentions=mentions)


def ranking_command(service: ResultsService) -> app_commands.Command:
    @app_commands.command(name="classement", description="Consulte le classement du mot du jour.")
    @app_commands.guild_only()
    @app_commands.describe(jour="Date au format JJ/MM/AAAA. Par défaut, aujourd’hui à Paris.")
    async def classement(interaction: discord.Interaction, jour: str | None = None) -> None:
        await show_ranking(interaction, service, jour=jour)

    return classement
