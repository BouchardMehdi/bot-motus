"""Suspension des nouvelles parties par mode de jeu."""

import json
from collections.abc import Iterable
from enum import StrEnum
from time import time

from aiosqlite import Connection

from . import admin_journal


class Mode(StrEnum):
    DAILY = "quotidien"
    TRAINING = "entrainement"
    DUEL = "duel"
    WEEKEND = "weekend"


LABELS = {
    Mode.DAILY: "Mot du jour", Mode.TRAINING: "Entraînement", Mode.DUEL: "Duel", Mode.WEEKEND: "Défi du week-end",
}


class ScheduleError(ValueError):
    """Un créneau de maintenance ne peut pas être enregistré ou annulé."""


def describe_modes(modes: Iterable[Mode]) -> str:
    scope = set(modes)
    if scope == set(Mode):
        return "Tous les modes"
    return ", ".join(label for mode, label in LABELS.items() if mode in scope)


def message(mode: Mode) -> str:
    return f"Mode {LABELS[mode]} en maintenance. Les nouvelles parties sont temporairement suspendues."


async def status(connection: Connection) -> dict[Mode, int | None]:
    rows = await connection.execute_fetchall(
        "SELECT mode, ends_at FROM maintenance_modes WHERE ends_at IS NULL OR ends_at > ?", (time(),),
    )
    return {Mode(row["mode"]): row["ends_at"] for row in rows}


async def is_active(connection: Connection, mode: Mode) -> bool:
    rows = await connection.execute_fetchall(
        """SELECT 1 FROM maintenance_modes WHERE mode = :mode AND (ends_at IS NULL OR ends_at > :now)
        UNION ALL
        SELECT 1 FROM maintenance_schedules AS schedule, json_each(schedule.modes) AS target
        WHERE schedule.starts_at <= :now AND schedule.ends_at > :now AND target.value = :mode
        LIMIT 1""", {"mode": mode, "now": time()},
    )
    return bool(rows)


async def set_active(
    connection: Connection, modes: tuple[Mode, ...], active: bool, duration_minutes: int | None,
    *, guild_id: int, channel_id: int, actor_id: int,
) -> None:
    now = time()
    await synchronize(connection, now=now)
    ends_at = int(now) + duration_minutes * 60 if active and duration_minutes is not None else None
    changed = await _change(connection, modes, active, ends_at, guild_id=guild_id, channel_id=channel_id)
    if changed:
        detail = describe_modes(changed)
        if ends_at is not None:
            detail += f" · jusqu’au <t:{ends_at}:f>"
        action = "Maintenance activée ou prolongée" if active else "Maintenance désactivée"
        await admin_journal.record(connection, action, detail, actor_id=actor_id, guild_id=guild_id)


async def _change(
    connection: Connection, modes: tuple[Mode, ...], active: bool, ends_at: int | None,
    *, guild_id: int | str, channel_id: int | str,
) -> dict[Mode, str | None]:
    rows = await connection.execute_fetchall("SELECT * FROM maintenance_modes")
    previous = {Mode(row["mode"]): row for row in rows}
    panel = await connection.execute_fetchall("SELECT 1 FROM motus_panels WHERE guild_id = ?", (str(guild_id),))
    changed = {}
    for mode in modes:
        old = previous.get(mode)
        if active:
            if old is not None and old["ends_at"] == ends_at:
                continue
            fallback = (old["fallback_channel_id"] if old is not None else None) or (None if panel else str(channel_id))
            await connection.execute(
                """INSERT INTO maintenance_modes (mode, ends_at, fallback_channel_id) VALUES (?, ?, ?)
                ON CONFLICT (mode) DO UPDATE SET ends_at = excluded.ends_at, fallback_channel_id = excluded.fallback_channel_id""",
                (mode, ends_at, fallback),
            )
        else:
            if old is None:
                continue
            fallback = old["fallback_channel_id"]
            await connection.execute("DELETE FROM maintenance_modes WHERE mode = ?", (mode,))
        changed[mode] = fallback
    await _queue_announcement(connection, changed, active, ends_at)
    return changed


async def schedule(
    connection: Connection, modes: tuple[Mode, ...], starts_at: int, duration_minutes: int,
    *, guild_id: int, channel_id: int, actor_id: int,
) -> tuple[int, int]:
    if starts_at <= time():
        raise ScheduleError("Le début de la maintenance doit être dans le futur.")
    ends_at = starts_at + duration_minutes * 60
    overlaps = await connection.execute_fetchall(
        """SELECT DISTINCT schedule.id FROM maintenance_schedules AS schedule, json_each(schedule.modes) AS target
        WHERE schedule.starts_at < :ends AND schedule.ends_at > :starts
            AND target.value IN (SELECT value FROM json_each(:modes))
        ORDER BY schedule.id LIMIT 1""",
        {"starts": starts_at, "ends": ends_at, "modes": json.dumps(modes)},
    )
    if overlaps:
        raise ScheduleError(f"Un mode sélectionné est déjà planifié sur ce créneau (maintenance #{overlaps[0]['id']}).")
    row, = await connection.execute_fetchall(
        """INSERT INTO maintenance_schedules (starts_at, ends_at, modes, guild_id, channel_id, author_id)
        VALUES (?, ?, ?, ?, ?, ?) RETURNING id""", (starts_at, ends_at, json.dumps(modes), guild_id, channel_id, actor_id),
    )
    await admin_journal.record(
        connection, "Maintenance planifiée",
        f"#{row['id']} · {describe_modes(modes)} · du <t:{starts_at}:f> au <t:{ends_at}:f>",
        actor_id=actor_id, guild_id=guild_id,
    )
    return row["id"], ends_at


async def cancel_schedule(connection: Connection, number: int, *, guild_id: int, actor_id: int) -> None:
    rows = await connection.execute_fetchall(
        """DELETE FROM maintenance_schedules WHERE id=? AND guild_id=? AND starts_at > ?
        RETURNING modes""", (number, guild_id, time()),
    )
    if not rows:
        raise ScheduleError("Ce créneau est introuvable ou a déjà commencé. Utilise `/admin maintenance desactiver` pour rouvrir un mode.")
    await admin_journal.record(
        connection, "Maintenance planifiée annulée", f"#{number} · {describe_modes(json.loads(rows[0]['modes']))}",
        actor_id=actor_id, guild_id=guild_id,
    )


async def synchronize(connection: Connection, *, now: float | None = None) -> None:
    now = time() if now is None else now
    due = await connection.execute_fetchall(
        "SELECT * FROM maintenance_schedules WHERE starts_at <= ? ORDER BY starts_at, id", (now,),
    )
    await _expire(connection, now)
    for row in due:
        modes = tuple(Mode(mode) for mode in json.loads(row["modes"]))
        await connection.execute("DELETE FROM maintenance_schedules WHERE id=?", (row["id"],))
        if row["ends_at"] <= now:
            action = "Créneau de maintenance écoulé avant exécution"
        else:
            await _change(connection, modes, True, row["ends_at"], guild_id=row["guild_id"], channel_id=row["channel_id"])
            action = "Maintenance planifiée démarrée"
        await admin_journal.record(
            connection, action, f"#{row['id']} · {describe_modes(modes)} · prévu par <@{row['author_id']}>",
            guild_id=row["guild_id"],
        )


async def _expire(connection: Connection, now: float) -> None:
    rows = await connection.execute_fetchall(
        "DELETE FROM maintenance_modes WHERE ends_at <= ? RETURNING mode, fallback_channel_id",
        (now,),
    )
    changed = {Mode(row["mode"]): row["fallback_channel_id"] for row in rows}
    await _queue_announcement(connection, changed, False, None)
    if changed:
        await admin_journal.record(connection, "Fin automatique de la maintenance", describe_modes(changed))


async def _queue_announcement(
    connection: Connection, changed: dict[Mode, str | None], active: bool, ends_at: int | None,
) -> None:
    if not changed:
        return
    panels = await connection.execute_fetchall("SELECT DISTINCT channel_id FROM motus_panels ORDER BY channel_id")
    channels = {row["channel_id"]: set(changed) for row in panels}
    for mode, fallback in changed.items():
        if fallback is not None:
            channels.setdefault(fallback, set()).add(mode)
    await connection.executemany(
        "INSERT INTO maintenance_announcements (channel_id, active, ends_at, modes) VALUES (?, ?, ?, ?)",
        [(channel, active, ends_at, json.dumps([mode for mode in Mode if mode in modes]))
         for channel, modes in channels.items()],
    )
