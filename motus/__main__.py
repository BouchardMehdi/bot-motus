import asyncio
import logging
import signal

import discord
from aiosqlite import Error as DatabaseError

from .bot import MotusBot
from .config import ConfigurationError, Settings
from .daily import DailyService
from .database import Database
from .duel import DuelService
from .lexicon import Lexicon
from .training import TrainingService
from .word_votes import load_word_additions

logger = logging.getLogger("motus.startup")


async def run_bot(settings: Settings) -> None:
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    if task is not None:
        try:
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
        except NotImplementedError:
            # Sous Windows, Ctrl+C reste géré par asyncio.run().
            pass

    try:
        lexicon = await asyncio.to_thread(Lexicon.load)
    except FileNotFoundError as error:
        raise ConfigurationError("Lexique introuvable. Lance python -m scripts.generate_dictionary.") from error

    database = Database(settings.database_path)
    await database.initialize()
    async with database.connect() as connection:
        await load_word_additions(connection, lexicon)
    daily = DailyService(database, lexicon)
    async with MotusBot(
        daily, settings.test_guild_id, training=TrainingService(daily, lexicon), duels=DuelService(daily, lexicon),
        admin_guild_id=settings.admin_guild_id, admin_user_id=settings.admin_user_id,
        feedback_channel_id=settings.feedback_channel_id,
    ) as bot:
        await bot.start(settings.token)


def main() -> int:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = Settings.from_environment()
        # Les traces de discord.py peuvent contenir les jetons d’interaction.
        logging.getLogger("motus").setLevel(settings.log_level)
        asyncio.run(run_bot(settings))
    except ConfigurationError as error:
        logger.error("%s", error)
        return 1
    except DatabaseError as error:
        logger.error("Impossible d’initialiser la base SQLite. %s", error)
        return 1
    except discord.LoginFailure:
        logger.error("Discord a refusé la connexion. Vérifie DISCORD_TOKEN dans le fichier .env.")
        return 1
    except (KeyboardInterrupt, asyncio.CancelledError):
        logger.info("Motus est arrêté.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
