"""Connexions et migrations SQLite de Motus."""

import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

MIGRATIONS_PATH = Path(__file__).with_name("migrations")


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[aiosqlite.Connection]:
        async with aiosqlite.connect(self.path, isolation_level=None, timeout=5) as connection:
            connection.row_factory = sqlite3.Row
            await connection.execute("PRAGMA foreign_keys = ON")
            yield connection

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._connect() as connection:
            await connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        async with self._connect() as connection:
            await connection.execute_fetchall("PRAGMA journal_mode = WAL")

        migrations = sorted(MIGRATIONS_PATH.glob("[0-9][0-9][0-9]_*.sql"))
        async with self.transaction() as connection:
            version = (await connection.execute_fetchall("PRAGMA user_version"))[0][0]
            for migration in migrations:
                number = int(migration.name[:3])
                if number <= version:
                    continue

                statement = ""
                for line in migration.read_text(encoding="utf-8").splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        await connection.execute(statement)
                        statement = ""
                if statement.strip():
                    raise ValueError(f"Migration SQLite incomplète. {migration.name}")
                await connection.execute(f"PRAGMA user_version = {number}")
