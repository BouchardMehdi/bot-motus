"""Classement public du défi du week-end dans Discord."""

import logging
from datetime import UTC, date, datetime, timedelta
from sqlite3 import Row
from textwrap import wrap
from time import monotonic

import discord
from aiosqlite import OperationalError
from discord import app_commands

from . import announcement_health
from .database import Database
from .grid_tiles import GridTiles, tiles_for
from .ranking_discord import RANKING_COLOR, ranking_cards, ranking_duration, ranking_grid, send_ranking_cards
from .weekend import PARIS, WeekendError, WeekendRanking, week_start, weekend_ranking, weekend_window

logger = logging.getLogger(__name__)
_ERROR = "Le classement du week-end est momentanément indisponible."
_INLINE_COLUMNS = 10


def weekend_ranking_embeds(ranking: WeekendRanking, emojis: GridTiles | None = None) -> list[discord.Embed]:
    saturday = ranking.week + timedelta(days=5)
    title = f"Classement du week-end · {saturday:%d/%m/%Y}" + (" · Final" if ranking.closed else "")
    if not ranking.entries:
        return ranking_cards(title, [])

    if ranking.rules.word_length <= _INLINE_COLUMNS:
        fields = _weekend_fields(ranking, emojis)
        if all(len(value) <= 1024 for _, value in fields):
            return ranking_cards(title, fields)

    cards = []
    for name, value in _weekend_fields(ranking, emojis, cell_separator=" "):
        card_title = title if not cards else f"{title} · Suite"
        cards.extend(_wide_grid_cards(card_title, name, value))
    return cards


def _weekend_fields(
    ranking: WeekendRanking, emojis: GridTiles | None, *, cell_separator: str = "",
) -> list[tuple[str, str]]:
    rules = ranking.rules
    assert rules.max_attempts is not None
    fields = []
    for entry in ranking.entries:
        status = "" if entry.won else " · Non trouvé"
        name = f"#{entry.rank} · {len(entry.tiles)}/{rules.max_attempts} essais{status}"
        footer = ""
        if entry.won:
            footer = f"*{ranking_duration(entry.duration)}*" if entry.duration is not None else "*Temps non enregistré*"
        value = ranking_grid(
            entry.player_id, entry.tiles, rules.word_length, rules.max_attempts, emojis,
            footer=footer, field_limit=None, cell_separator=cell_separator,
        )
        fields.append((name, value))
    return fields


def _wide_grid_cards(title: str, name: str, value: str) -> list[discord.Embed]:
    player, *lines = value.splitlines()
    heading = f"**{name}**\n{player}"
    card = discord.Embed(title=title, description=heading, color=RANKING_COLOR)
    cards = [card]
    # Une ligne ordinaire reste entière lors du découpage de la carte.
    for line in (part for row in lines for part in wrap(row, width=1024, break_long_words=False)):
        if len(card) + len(line) + 1 > 6000:
            card = discord.Embed(title=f"{title} · Grille (suite)", description=heading, color=RANKING_COLOR)
            cards.append(card)
        if not card.fields and len(card.description) + len(line) + 1 <= 4096:
            card.description += f"\n{line}"
        elif card.fields and len(card.fields[-1].value) + len(line) + 1 <= 1024:
            card.set_field_at(len(card.fields) - 1, name="\u200b", value=f"{card.fields[-1].value}\n{line}", inline=False)
        else:
            card.add_field(name="\u200b", value=line, inline=False)
    return cards


def weekend_ranking_command(database: Database) -> app_commands.Command:
    @app_commands.command(name="classement_weekend", description="Affiche le classement du défi du week-end.")
    @app_commands.guild_only()
    @app_commands.describe(jour="Date dans la semaine du défi, au format JJ/MM/AAAA. Par défaut, le dernier défi.")
    async def classement_weekend(interaction: discord.Interaction, jour: str | None = None) -> None:
        try:
            week = week_start(datetime.strptime(jour.strip(), "%d/%m/%Y").date()) if jour is not None else None
        except ValueError:
            await interaction.response.send_message("Saisis la date au format JJ/MM/AAAA.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=False, thinking=True)
        try:
            async with database.connect() as connection:
                await connection.execute("BEGIN")
                ranking = await weekend_ranking(connection, datetime.now(UTC), week)
        except WeekendError as error:
            await interaction.edit_original_response(content=str(error))
        except OperationalError:
            logger.exception("Lecture SQLite impossible pour le classement du week-end.")
            await interaction.edit_original_response(content=_ERROR)
        else:
            first, *more = weekend_ranking_embeds(ranking, tiles_for(interaction))
            mentions = discord.AllowedMentions.none()
            await interaction.edit_original_response(embed=first, allowed_mentions=mentions)
            for embed in more:
                await interaction.followup.send(embed=embed, allowed_mentions=mentions)

    return classement_weekend


class WeekendRankingPosts:
    def __init__(self, client: discord.Client, database: Database) -> None:
        self.client = client
        self.database = database
        self._seeded_week: date | None = None
        self._retry_after: dict[tuple[str, str, bool], float] = {}

    async def sync(self, now: datetime) -> None:
        now = now.astimezone(UTC)
        current_week = week_start(now.astimezone(PARIS).date())
        opens_at, closes_at = weekend_window(current_week)
        if self._seeded_week != current_week and opens_at <= now < closes_at:
            await self._register_existing_games(current_week)
            self._seeded_week = current_week

        batch: list[tuple[Row, WeekendRanking]] = []
        async with self.database.connect() as connection:
            await connection.execute("BEGIN")
            pending = await connection.execute_fetchall(
                """SELECT posts.*, COALESCE(panel.channel_id, posts.channel_id) AS target_channel_id,
                    puzzle.closes_at <= :now AS final
                FROM weekend_ranking_posts AS posts JOIN weekend_words AS puzzle USING (week)
                LEFT JOIN motus_panels AS panel ON panel.guild_id = posts.guild_id
                WHERE posts.final_message_id IS NULL AND (
                    puzzle.closes_at <= :now OR posts.published_revision < posts.revision
                ) ORDER BY posts.week, posts.guild_id""",
                {"now": now.isoformat()},
            )
            rankings: dict[str, WeekendRanking] = {}
            for post in pending:
                key = post["week"], post["guild_id"], bool(post["final"])
                if monotonic() < self._retry_after.get(key, 0):
                    continue
                week = post["week"]
                if week not in rankings:
                    rankings[week] = await weekend_ranking(connection, now, date.fromisoformat(week))
                batch.append((post, rankings[week]))

        for post, ranking in batch:
            await self._publish(post, ranking)

    async def _register_existing_games(self, week: date) -> None:
        async with self.database.transaction() as connection:
            await connection.execute(
                """INSERT OR IGNORE INTO weekend_ranking_posts (week, guild_id, channel_id, revision)
                SELECT :week, guild_id, channel_id, EXISTS (
                    SELECT 1 FROM weekend_games WHERE week = :week AND status IN ('won', 'lost')
                ) FROM motus_panels WHERE EXISTS (SELECT 1 FROM weekend_attempts WHERE week = :week)""",
                {"week": week.isoformat()},
            )

    async def _publish(self, post: Row, ranking: WeekendRanking) -> None:
        week, guild, final = post["week"], post["guild_id"], ranking.closed
        key = week, guild, final
        kind = "weekend_final" if final else "weekend_ranking"
        channel_id = int(post["target_channel_id"])
        revision = post["revision"]
        event = "final" if final else str(revision)
        cards = weekend_ranking_embeds(ranking, getattr(self.client, "grid_tiles", None))
        try:
            message_id = await send_ranking_cards(
                self.client.get_partial_messageable(channel_id), cards, f"weekend-ranking:{guild}:{week}:{event}",
            )
        except discord.HTTPException as error:
            logger.warning("Classement du week-end indisponible dans le salon %s (%s).", channel_id, error.status)
            await announcement_health.failed(self.database, kind, channel_id, week, error.status)
            self._retry_after[key] = monotonic() + 60
            return

        async with self.database.transaction() as connection:
            if final:
                await connection.execute(
                    "UPDATE weekend_ranking_posts SET final_message_id = ? WHERE week = ? AND guild_id = ?",
                    (str(message_id), week, guild),
                )
            else:
                await connection.execute(
                    """UPDATE weekend_ranking_posts SET published_revision = ?
                    WHERE week = ? AND guild_id = ? AND published_revision < ?""",
                    (revision, week, guild, revision),
                )
            await announcement_health.recovered(connection, kind, channel_id, week)
        self._retry_after.pop(key, None)
