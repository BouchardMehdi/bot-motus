import logging

import discord
from discord import app_commands

from .daily import DailyService
from .daily_discord import daily_command
from .profile import ProfileService
from .profile_discord import profile_command
from .results import ResultsService
from .results_discord import history_command, results_command
from .training import TrainingService
from .training_discord import training_command

logger = logging.getLogger(__name__)


@app_commands.command(name="aide", description="Affiche l’aide de Motus.")
@app_commands.guild_only()
async def help_command(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(
        "Bienvenue sur **Motus**, le jeu de lettres en français !\n"
        "`/motus` ouvre ta grille privée du mot du jour. Tu as 7 essais pour trouver un mot de 5 lettres.\n"
        "`/profil` affiche tes statistiques et tes séries de victoires.\n"
        "`/resultats` affiche les grilles terminées. `/historique` retrouve tes anciennes parties.\n"
        "`/entrainement` lance ou reprend une partie solo avec tes réglages.",
        ephemeral=True,
    )


class MotusBot(discord.Client):
    def __init__(self, daily: DailyService, test_guild_id: int | None = None, *, training: TrainingService) -> None:
        super().__init__(intents=discord.Intents.none())
        self.tree = app_commands.CommandTree(self)
        self.test_guild = discord.Object(id=test_guild_id) if test_guild_id else None
        self.tree.add_command(help_command)
        self.tree.add_command(daily_command(daily))
        self.tree.add_command(profile_command(ProfileService(daily.database), training))
        results = ResultsService(daily.database)
        self.tree.add_command(results_command(results))
        self.tree.add_command(history_command(results))
        self.tree.add_command(training_command(training))

    async def setup_hook(self) -> None:
        if self.test_guild is not None:
            self.tree.copy_global_to(guild=self.test_guild)

        commands = await self.tree.sync(guild=self.test_guild)
        scope = f"serveur de test {self.test_guild.id}" if self.test_guild else "portée globale"
        logger.info("Commandes Discord synchronisées (%s, %d).", scope, len(commands))

    async def on_ready(self) -> None:
        logger.info("Motus est connecté à Discord.")
