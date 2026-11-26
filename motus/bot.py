import logging

import discord
from discord import app_commands

logger = logging.getLogger(__name__)


@app_commands.command(name="aide", description="Affiche l’aide de MotArena.")
@app_commands.guild_only()
async def help_command(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(
        "Bienvenue sur **MotArena**, le jeu de lettres en français !\n"
        "`/aide` affiche ce message. Le mode mot du jour est en préparation.",
        ephemeral=True,
    )


class MotArenaBot(discord.Client):
    def __init__(self, test_guild_id: int | None = None) -> None:
        super().__init__(intents=discord.Intents.none())
        self.tree = app_commands.CommandTree(self)
        self.test_guild = discord.Object(id=test_guild_id) if test_guild_id else None
        self.tree.add_command(help_command)

    async def setup_hook(self) -> None:
        if self.test_guild is not None:
            self.tree.copy_global_to(guild=self.test_guild)

        commands = await self.tree.sync(guild=self.test_guild)
        scope = f"serveur de test {self.test_guild.id}" if self.test_guild else "portée globale"
        logger.info("Commandes Discord synchronisées (%s, %d).", scope, len(commands))

    async def on_ready(self) -> None:
        logger.info("MotArena est connecté à Discord.")
