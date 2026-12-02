"""Vérification en lecture seule de l’instance Motus depuis Discord."""

import asyncio
from datetime import UTC, datetime, timedelta

import discord
from aiosqlite import Error as DatabaseError

from .announcement_health import PUBLICATIONS
from .backup import last_backup_at
from .database import Database
from .weekend import PARIS, week_start, weekend_window

_CHANNELS_PER_PAGE = 8
_QUEUES = """
SELECT 'daily' AS kind, channel_id FROM motus_panels WHERE last_daily_date IS NULL OR last_daily_date < :today
UNION ALL SELECT 'weekend', channel_id FROM motus_panels AS panel WHERE :weekend_open=1 AND NOT EXISTS (
    SELECT 1 FROM weekend_announcements WHERE week=:week AND guild_id=panel.guild_id
)
UNION ALL SELECT 'daily_ranking', channel_id FROM daily_ranking_posts WHERE day=:today AND published_revision < revision
UNION ALL SELECT 'daily_final', channel_id FROM daily_ranking_finals WHERE message_id IS NULL
UNION ALL SELECT 'weekly_ranking', channel_id FROM weekly_ranking_posts WHERE message_id IS NULL
UNION ALL SELECT 'duel', channel_id FROM duels WHERE announcement_pending=1
UNION ALL SELECT 'maintenance', channel_id FROM maintenance_announcements
"""


async def _channel_status(client: discord.Client, channel_id: int, message_id: int | None) -> str:
    try:
        if message_id is None:
            await client.fetch_channel(channel_id)
        else:
            await client.get_partial_messageable(channel_id).fetch_message(message_id)
    except discord.Forbidden:
        return "Accès refusé par Discord"
    except discord.NotFound:
        return "Panneau ou salon introuvable" if message_id is not None else "Salon introuvable"
    except discord.HTTPException as error:
        return f"Discord indisponible (HTTP {error.status})"
    return "Panneau accessible" if message_id is not None else "Salon accessible"


async def diagnostic_embed(
    client: discord.Client, database: Database, page: int, *, feedback_channel_id: int | None = None,
) -> discord.Embed:
    now = datetime.now(UTC)
    today = now.astimezone(PARIS).date()
    week = week_start(today)
    starts, ends = weekend_window(week)
    parameters = {"today": today.isoformat(), "week": week.isoformat(), "weekend_open": starts <= now < ends}
    embed = discord.Embed(title="Diagnostic Motus", colour=0x5865F2)
    try:
        async with database.connect() as connection:
            await connection.execute("BEGIN")
            version, = await connection.execute_fetchall("PRAGMA user_version")
            panels = await connection.execute_fetchall("SELECT channel_id, message_id FROM motus_panels ORDER BY guild_id")
            queues = await connection.execute_fetchall(
                f"SELECT kind, count(*) AS pending FROM ({_QUEUES}) GROUP BY kind", parameters,
            )
            extra = await connection.execute_fetchall(f"SELECT DISTINCT channel_id FROM ({_QUEUES})", parameters)
            failures = await connection.execute_fetchall(
                """SELECT kind, channel_id, status, failed_at, count(*) OVER () AS total FROM announcement_failures
                WHERE failed_at >= ? ORDER BY failed_at DESC, kind, channel_id LIMIT 6""",
                (int((now - timedelta(days=7)).timestamp()),),
            )
            replacements, = await connection.execute_fetchall("SELECT count(*) FROM motus_panel_replacements")
    except DatabaseError:
        embed.description = "SQLite inaccessible. Vérifie les logs du bot."
        return embed

    backup = await asyncio.to_thread(last_backup_at, database.path)
    backup_text = f"<t:{backup}:f> (<t:{backup}:R>)" if backup is not None else "Aucune sauvegarde enregistrée"
    embed.description = f"**SQLite accessible** · Schéma {version[0]}\n**Dernière sauvegarde locale enregistrée** · {backup_text}"
    pending = {row["kind"]: row["pending"] for row in queues}
    summary = [f"{label} · **{pending[kind]}**" for kind, label in PUBLICATIONS.items() if kind in pending]
    if replacements[0]:
        summary.append(f"Anciens panneaux à retirer · **{replacements[0]}**")
    embed.add_field(name="Publications en attente", value="\n".join(summary) or "Aucune", inline=False)

    destinations = {int(row["channel_id"]): (int(row["message_id"]), "panneau") for row in panels}
    for row in extra:
        destinations.setdefault(int(row["channel_id"]), (None, "annonces"))
    if feedback_channel_id is not None:
        message, label = destinations.get(feedback_channel_id, (None, ""))
        destinations[feedback_channel_id] = (message, f"{label} et retours" if label else "retours")
    offset = (page - 1) * _CHANNELS_PER_PAGE
    displayed = list(destinations.items())[offset:offset + _CHANNELS_PER_PAGE]
    checks = await asyncio.gather(*(_channel_status(client, channel, target[0]) for channel, target in displayed))
    lines = [f"<#{channel}> ({target[1]}) · {check}" for (channel, target), check in zip(displayed, checks, strict=True)]
    empty = "Aucun salon configuré" if not destinations else "Aucun salon sur cette page"
    embed.add_field(name=f"Salons · page {page}", value="\n".join(lines) or empty, inline=False)
    if offset + _CHANNELS_PER_PAGE < len(destinations):
        embed.set_footer(text=f"Page suivante avec /admin diagnostic page:{page + 1}")

    if failures:
        errors = [f"{PUBLICATIONS[row['kind']]} · <#{row['channel_id']}> · HTTP {row['status']} · <t:{row['failed_at']}:R>"
                  for row in failures]
        if failures[0]["total"] > len(failures):
            errors.append(f"{failures[0]['total'] - len(failures)} autre(s) incident(s)")
        embed.add_field(name="Incidents de publication des 7 derniers jours", value="\n".join(errors), inline=False)
    return embed
