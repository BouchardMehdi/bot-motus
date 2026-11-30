import sqlite3
from contextlib import closing

import pytest

from motus.backup import restore_backup, save_backup
from motus.database import Database


@pytest.mark.asyncio
async def test_backup_captures_committed_wal_and_restores_it(tmp_path):
    database = tmp_path / "motus.db"
    archive = tmp_path / "backup.sqlite3"
    await Database(database).initialize()

    with closing(sqlite3.connect(database)) as writer:
        writer.execute("INSERT INTO motus_panels (guild_id, channel_id, message_id) VALUES ('10', '11', '12')")
        writer.commit()
        assert database.with_name("motus.db-wal").is_file()
        save_backup(database, archive)
        with pytest.raises(FileExistsError):
            save_backup(database, archive)
        with pytest.raises(ValueError, match="journalisation"):
            restore_backup(archive, database)
        writer.execute("DELETE FROM motus_panels")
        writer.commit()

    restore_backup(archive, database)
    with closing(sqlite3.connect(database)) as restored:
        assert restored.execute("SELECT guild_id FROM motus_panels").fetchall() == [("10",)]
        assert restored.execute("PRAGMA quick_check").fetchone() == ("ok",)


@pytest.mark.asyncio
async def test_restore_rejects_incompatible_file_and_preserves_database(tmp_path):
    database = tmp_path / "motus.db"
    archive = tmp_path / "foreign.sqlite3"
    await Database(database).initialize()
    with closing(sqlite3.connect(archive)) as foreign:
        foreign.execute("CREATE TABLE autre (id INTEGER)")
    original = database.read_bytes()

    with pytest.raises(ValueError, match="incompatible"):
        restore_backup(archive, database)

    assert database.read_bytes() == original
    assert list(tmp_path.glob(".motus-*")) == []
