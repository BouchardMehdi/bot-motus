"""État de maintenance partagé par les modes de jeu."""

from time import time

from aiosqlite import Connection

MESSAGE = "Motus est en maintenance. Les nouvelles parties sont temporairement suspendues."


async def status(connection: Connection) -> tuple[bool, int | None]:
    row, = await connection.execute_fetchall("SELECT active, ends_at FROM maintenance WHERE id = 1")
    ends_at = row["ends_at"]
    if not row["active"] or (ends_at is not None and ends_at <= time()):
        return False, None
    return True, ends_at


async def is_active(connection: Connection) -> bool:
    active, _ = await status(connection)
    return active


async def set_active(
    connection: Connection, active: bool, duration_minutes: int | None, *, guild_id: int, channel_id: int,
) -> int | None:
    await expire_if_due(connection)
    previous, = await connection.execute_fetchall(
        "SELECT active, ends_at, fallback_channel_id FROM maintenance WHERE id = 1",
    )
    ends_at = int(time()) + duration_minutes * 60 if active and duration_minutes is not None else None
    if previous["active"] == active and previous["ends_at"] == ends_at:
        return ends_at

    panel = await connection.execute_fetchall("SELECT 1 FROM motus_panels WHERE guild_id = ?", (str(guild_id),))
    fallback = None if panel else previous["fallback_channel_id"] or str(channel_id)
    await connection.execute(
        "UPDATE maintenance SET active = ?, ends_at = ?, fallback_channel_id = ? WHERE id = 1",
        (active, ends_at, fallback if active else None),
    )
    await _queue_announcement(connection, active, ends_at, fallback)
    return ends_at


async def expire_if_due(connection: Connection) -> None:
    rows = await connection.execute_fetchall(
        """UPDATE maintenance SET active = 0, ends_at = NULL
        WHERE id = 1 AND active = 1 AND ends_at <= ?
        RETURNING fallback_channel_id""",
        (time(),),
    )
    if rows:
        await connection.execute("UPDATE maintenance SET fallback_channel_id = NULL WHERE id = 1")
        await _queue_announcement(connection, False, None, rows[0]["fallback_channel_id"])


async def _queue_announcement(
    connection: Connection, active: bool, ends_at: int | None, fallback: str | None,
) -> None:
    await connection.execute(
        """INSERT INTO maintenance_announcements (channel_id, active, ends_at)
        SELECT channel_id, :active, :ends_at FROM motus_panels
        UNION
        SELECT :fallback, :active, :ends_at WHERE :fallback IS NOT NULL""",
        {"active": active, "ends_at": ends_at, "fallback": fallback},
    )
