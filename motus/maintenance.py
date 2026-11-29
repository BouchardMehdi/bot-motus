"""État de maintenance partagé par les modes de jeu."""

from aiosqlite import Connection

MESSAGE = "Motus est en maintenance. Les nouvelles parties sont temporairement suspendues."


async def is_active(connection: Connection) -> bool:
    rows = await connection.execute_fetchall("SELECT active FROM maintenance WHERE id = 1")
    return bool(rows[0]["active"])
