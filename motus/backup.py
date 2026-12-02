"""Sauvegarde et restauration de la base SQLite de Motus."""

import argparse
import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time

from dotenv import load_dotenv

from .config import database_path_from_environment
from .database import MIGRATIONS_PATH

logger = logging.getLogger(__name__)


def _backup_stamp(database: Path) -> Path:
    database = database.resolve()
    return database.with_name(f"{database.name}.sqlite-backup-stamp")


def last_backup_at(database: Path) -> int | None:
    try:
        return int(_backup_stamp(database).read_text(encoding="ascii"))
    except (OSError, ValueError):
        return None


def _check_database(connection: sqlite3.Connection) -> None:
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("Le contrôle d’intégrité SQLite a échoué.")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("La base contient des références SQLite invalides.")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    latest = max(int(path.name[:3]) for path in MIGRATIONS_PATH.glob("[0-9][0-9][0-9]_*.sql"))
    tables = connection.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('daily_words', 'daily_games')",
    ).fetchone()[0]
    if not 0 < version <= latest or tables != 2:
        raise ValueError("Le schéma SQLite est incompatible avec cette version de Motus.")


@contextmanager
def _snapshot(source: Path, target: Path) -> Iterator[Path]:
    source = source.resolve(strict=True)
    if source == target or (target.exists() and target.samefile(source)):
        raise ValueError("Choisis des fichiers distincts pour la source et la destination.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(prefix=".motus-", suffix=".sqlite3", dir=target.parent, delete=False) as temporary:
        path = Path(temporary.name)
    try:
        with (
            closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original,
            closing(sqlite3.connect(path)) as copy,
        ):
            original.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")
            _check_database(copy)
        yield path
    finally:
        path.unlink(missing_ok=True)


def save_backup(database: Path, file: Path) -> None:
    """Crée un fichier de sauvegarde autonome sans écraser de fichier existant."""
    file = file.resolve()
    with _snapshot(database, file) as copy:
        os.link(copy, file)
    stamp = _backup_stamp(database)
    temporary_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="ascii", dir=stamp.parent, prefix=".motus-", delete=False) as receipt:
            temporary_path = Path(receipt.name)
            receipt.write(str(int(time())))
        os.replace(temporary_path, stamp)
    except OSError:
        logger.warning("La sauvegarde a été créée mais sa date n’a pas pu être enregistrée dans le diagnostic.")
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def restore_backup(file: Path, database: Path) -> None:
    """Remplace la base à l’arrêt par une copie validée de la sauvegarde."""
    database = database.resolve()
    with _snapshot(file, database) as copy:
        if any(database.with_name(database.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise ValueError("La base a des fichiers de journalisation actifs. Arrête Motus et ferme les connexions SQLite.")
        os.replace(copy, database)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("save", "restore"), help="sauvegarder ou restaurer la base")
    parser.add_argument("file", type=Path, help="chemin du fichier de sauvegarde")
    parser.add_argument("--database", type=Path, help="chemin de la base Motus")
    args = parser.parse_args()
    load_dotenv()
    database = args.database or database_path_from_environment()
    try:
        if args.action == "save":
            save_backup(database, args.file)
            print(f"Sauvegarde créée dans {args.file}.")
        else:
            restore_backup(args.file, database)
            print(f"Base restaurée dans {database}.")
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Opération SQLite impossible. {error}\n")


if __name__ == "__main__":
    main()
