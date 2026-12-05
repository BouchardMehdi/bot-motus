"""Suivi des erreurs de publication Discord par annonce et salon."""

from time import time

from aiosqlite import Connection

from .database import Database

PUBLICATIONS = {
    "daily": "Mot du jour",
    "weekend": "Défi du week-end",
    "weekend_ranking": "Classement du week-end",
    "weekend_final": "Classement du week-end final",
    "daily_ranking": "Classement quotidien",
    "daily_final": "Classement quotidien final",
    "weekly_ranking": "Classement hebdomadaire",
    "maintenance": "Maintenance",
    "duel": "Fin de duel",
}


async def failed(database: Database, kind: str, channel: int | str, event: str, status: int) -> None:
    async with database.transaction() as connection:
        await connection.execute(
            """INSERT INTO announcement_failures (kind, channel_id, event, status, failed_at) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (kind, channel_id, event) DO UPDATE SET status=excluded.status, failed_at=excluded.failed_at""",
            (kind, str(channel), event, status, int(time())),
        )


async def recovered(connection: Connection, kind: str, channel: int | str, event: str) -> None:
    await connection.execute(
        "DELETE FROM announcement_failures WHERE kind=? AND channel_id=? AND event=?", (kind, str(channel), event),
    )
