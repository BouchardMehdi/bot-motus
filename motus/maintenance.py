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


async def set_active(connection: Connection, active: bool, duration_minutes: int | None = None) -> int | None:
    ends_at = int(time()) + duration_minutes * 60 if active and duration_minutes is not None else None
    await connection.execute("UPDATE maintenance SET active = ?, ends_at = ? WHERE id = 1", (active, ends_at))
    return ends_at
