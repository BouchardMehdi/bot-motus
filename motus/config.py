import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


class ConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    test_guild_id: int | None = None
    log_level: str = "INFO"
    database_path: Path = Path("data/motus.db")

    @classmethod
    def from_environment(cls) -> "Settings":
        load_dotenv()

        token = os.getenv("DISCORD_TOKEN", "").strip()
        if not token or token == "remplace_par_ton_token":
            raise ConfigurationError("Renseigne DISCORD_TOKEN dans le fichier .env.")

        guild_id = os.getenv("DISCORD_TEST_GUILD_ID", "").strip()
        if guild_id and (
            not guild_id.isascii()
            or not guild_id.isdecimal()
            or len(guild_id) > 20
            or not 0 < int(guild_id) < 2**64
        ):
            raise ConfigurationError("DISCORD_TEST_GUILD_ID doit être un identifiant Discord valide.")

        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()
        if log_level not in logging.getLevelNamesMapping():
            raise ConfigurationError("LOG_LEVEL doit être un niveau de journalisation valide.")

        database_path = Path(os.getenv("DATABASE_PATH", "").strip() or "data/motus.db")
        return cls(token, int(guild_id) if guild_id else None, log_level, database_path)
