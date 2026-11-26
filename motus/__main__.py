import asyncio
import logging
import signal

import discord

from .bot import MotArenaBot
from .config import ConfigurationError, Settings

logger = logging.getLogger(__name__)


async def run_bot(settings: Settings) -> None:
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    if task is not None:
        try:
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
        except NotImplementedError:
            # Sous Windows, Ctrl+C reste géré par asyncio.run().
            pass

    async with MotArenaBot(settings.test_guild_id) as bot:
        await bot.start(settings.token)


def main() -> int:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = Settings.from_environment()
        logging.getLogger().setLevel(settings.log_level)
        asyncio.run(run_bot(settings))
    except ConfigurationError as error:
        logger.error("%s", error)
        return 1
    except discord.LoginFailure:
        logger.error("Discord a refusé la connexion. Vérifie DISCORD_TOKEN dans le fichier .env.")
        return 1
    except (KeyboardInterrupt, asyncio.CancelledError):
        logger.info("MotArena est arrêté.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
