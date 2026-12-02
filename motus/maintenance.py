"""Suspension des nouvelles parties par mode de jeu."""

import json
from collections.abc import Iterable
from enum import StrEnum
from time import time

from aiosqlite import Connection


class Mode(StrEnum):
    DAILY = "quotidien"
    TRAINING = "entrainement"
    DUEL = "duel"
    WEEKEND = "weekend"


LABELS = {
    Mode.DAILY: "Mot du jour", Mode.TRAINING: "Entraînement", Mode.DUEL: "Duel", Mode.WEEKEND: "Défi du week-end",
}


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
        "SELECT 1 FROM maintenance_modes WHERE mode = ? AND (ends_at IS NULL OR ends_at > ?)", (mode, time()),
    )
    return bool(rows)


async def set_active(
    connection: Connection, modes: tuple[Mode, ...], active: bool, duration_minutes: int | None,
    *, guild_id: int, channel_id: int,
) -> None:
    now = time()
    await expire_if_due(connection, now=now)
    rows = await connection.execute_fetchall("SELECT * FROM maintenance_modes")
    previous = {Mode(row["mode"]): row for row in rows}
    ends_at = int(now) + duration_minutes * 60 if active and duration_minutes is not None else None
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


async def expire_if_due(connection: Connection, *, now: float | None = None) -> None:
    rows = await connection.execute_fetchall(
        "DELETE FROM maintenance_modes WHERE ends_at <= ? RETURNING mode, fallback_channel_id",
        (time() if now is None else now,),
    )
    await _queue_announcement(connection, {Mode(row["mode"]): row["fallback_channel_id"] for row in rows}, False, None)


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
