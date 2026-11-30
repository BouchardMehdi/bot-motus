import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


class ConfigurationError(ValueError):
    pass


def database_path_from_environment() -> Path:
    return Path(os.getenv("DATABASE_PATH", "").strip() or "data/motus.db")


def _discord_id(name: str) -> int | None:
    value = os.getenv(name, "").strip()
    if not value:
        return None
    if not value.isascii() or not value.isdecimal() or len(value) > 20 or not 0 < int(value) < 2**64:
        raise ConfigurationError(f"{name} doit être un identifiant Discord valide.")
    return int(value)


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    test_guild_id: int | None = None
    log_level: str = "INFO"
    database_path: Path = Path("data/motus.db")
    admin_guild_id: int | None = None
    admin_user_id: int | None = None
    feedback_channel_id: int | None = None

    @classmethod
    def from_environment(cls) -> "Settings":
        load_dotenv()

        token = os.getenv("DISCORD_TOKEN", "").strip()
        if not token or token == "remplace_par_ton_token":
            raise ConfigurationError("Renseigne DISCORD_TOKEN dans le fichier .env.")

        guild_id = _discord_id("DISCORD_TEST_GUILD_ID")
        admin_guild_id = _discord_id("DISCORD_ADMIN_GUILD_ID")
        admin_user_id = _discord_id("DISCORD_ADMIN_USER_ID")
        feedback_channel_id = _discord_id("DISCORD_FEEDBACK_CHANNEL_ID")
        if (admin_guild_id is None) != (admin_user_id is None):
            raise ConfigurationError("Renseigne DISCORD_ADMIN_GUILD_ID et DISCORD_ADMIN_USER_ID ensemble.")

        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()
        if log_level not in logging.getLevelNamesMapping():
            raise ConfigurationError("LOG_LEVEL doit être un niveau de journalisation valide.")

        database_path = database_path_from_environment()
        return cls(token, guild_id, log_level, database_path, admin_guild_id, admin_user_id, feedback_channel_id)
