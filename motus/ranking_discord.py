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
from .database import Database
from .grid_tiles import STATES, GridTiles, tiles_for
from .ranking_phrases import DAILY_PHRASES, closing_lines
from .results import DAILY_RANKING_MINI_GRIDS, DailyRanking, RankedPlayer, ResultsError, ResultsService

logger = logging.getLogger(__name__)
_DATABASE_ERROR = "Le classement est momentanément indisponible. Réessaie dans un instant."
_FALLBACK_TILES = {"placed": "🟩", "present": "🟨", "absent": "◼️", "spare": "▪️"}


def _duration_text(duration: timedelta) -> str:
    minutes, seconds = divmod(duration // timedelta(seconds=1), 60)
    return f"{minutes} min {seconds:02d} s" if minutes else f"{seconds} s"


def ranking_embeds(ranking: DailyRanking, emojis: GridTiles | None = None) -> list[discord.Embed]:
    title = f"Classement Motus · {ranking.day:%d/%m/%Y}" + (" · Final" if ranking.closed else "")
    embed = discord.Embed(title=title, color=0x2D9069)
    if not ranking.entries:
        embed.description = "Aucune partie à classer."
        return [embed]
    if ranking.closed:
        embed.description = closing_lines(DAILY_PHRASES, ranking.first_player_id, ranking.last_player_id) or None
    colors = _ranking_colors(emojis)
    for entry in ranking.entries[:DAILY_RANKING_MINI_GRIDS]:
        value = _mini_grid(entry, ranking, colors)
        if len(value) > 1024:
            value = _mini_grid(entry, ranking, _FALLBACK_TILES)
        status = " · Non trouvé" if entry.duration is None else ""
        embed.add_field(name=f"#{entry.rank} · {entry.attempts}/{ranking.rows} essais{status}", value=value, inline=True)

    cards = [embed]
    for entry in ranking.entries[DAILY_RANKING_MINI_GRIDS:]:
        status = _duration_text(entry.duration) if entry.duration is not None else "Non trouvé"
        line = f"**#{entry.rank}** · <@{entry.player_id}> · {entry.attempts}/{ranking.rows} essais · {status}"
        description = f"{embed.description}\n{line}" if embed.description else line
        growth = len(description) - len(embed.description or "")
        if len(description) > 4096 or len(embed) + growth > 6000:
            embed = discord.Embed(title=f"{title} · Suite", color=0x2D9069)
            cards.append(embed)
            description = line
        embed.description = description
    return cards


def _ranking_colors(emojis: GridTiles | None) -> dict[str, str]:
    if isinstance(emojis, GridTiles):
        colors = {state: color for state in _FALLBACK_TILES if (color := emojis.compact(state)) is not None}
        if colors.keys() == _FALLBACK_TILES.keys():
            return colors
    return _FALLBACK_TILES


def _mini_grid(entry: RankedPlayer, ranking: DailyRanking, colors: dict[str, str]) -> str:
    rows = ["".join(colors[STATES[tile]] for tile in row) for row in entry.tiles]
    rows.extend([colors["spare"] * ranking.columns] * (ranking.rows - len(rows)))
    duration = (f"*{_duration_text(entry.duration)}*",) if entry.duration is not None else ()
    return "\n".join((f"<@{entry.player_id}>", *rows, *duration))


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
            key = post["day"], post["guild_id"], final
            revision = post["revision"]
            try:
                message_id = await self._publish(post, ranking, revision)
            except discord.HTTPException as error:
                logger.warning("Classement du %s indisponible dans le salon %s (%s).", ranking.day, post["channel_id"], error.status)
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
        first, *more = ranking_embeds(ranking, getattr(self.client, "grid_tiles", None))
        event = "final" if ranking.closed else str(revision)
        nonce_key = f"daily:{post['guild_id']}:{ranking.day}:{event}"
        mentions = discord.AllowedMentions.none()
        message = await channel.send(
            embed=first, allowed_mentions=mentions, nonce=blake2s(nonce_key.encode(), digest_size=10).hexdigest(),
        )
        for index, embed in enumerate(more, start=1):
            nonce = blake2s(f"{nonce_key}:{index}".encode(), digest_size=10).hexdigest()
            await channel.send(embed=embed, allowed_mentions=mentions, nonce=nonce)
        return message.id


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
