"""Journal privé des opérations d’administration."""

from time import time

from aiosqlite import Connection


async def record(
    connection: Connection, action: str, detail: str, *, actor_id: int | str | None = None,
    guild_id: int | str | None = None,
) -> None:
    await connection.execute(
        "INSERT INTO admin_journal (created_at, guild_id, actor_id, action, detail) VALUES (?, ?, ?, ?, ?)",
        (int(time()), guild_id, actor_id, action, detail),
    )
