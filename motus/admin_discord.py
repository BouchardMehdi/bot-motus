"""Commandes Discord réservées au serveur et au compte d’administration."""

import logging
from collections.abc import Awaitable, Callable

import discord
from aiosqlite import OperationalError
from discord import app_commands

from . import maintenance
from .database import Database
from .feedback_discord import show_feedback

logger = logging.getLogger(__name__)


def admin_commands(
    database: Database, guild_id: int, user_id: int, shutdown: Callable[[], Awaitable[None]],
    *, feedback_channel_id: int | None = None,
) -> app_commands.Group:
    admin = app_commands.Group(name="admin", description="Administre l’instance Motus.", guild_only=True)
    settings = app_commands.Group(name="maintenance", description="Gère la maintenance de Motus.", parent=admin)

    async def authorized(interaction: discord.Interaction) -> bool:
        if interaction.guild_id == guild_id and interaction.user.id == user_id:
            return True
        await interaction.response.send_message("Cette commande est réservée au compte d’administration.", ephemeral=True)
        return False

    async def change_maintenance(
        interaction: discord.Interaction, active: bool | None = None, *, duration_minutes: int | None = None,
    ) -> None:
        if not await authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if active is None:
                async with database.connect() as connection:
                    active, ends_at = await maintenance.status(connection)
            else:
                async with database.transaction() as connection:
                    ends_at = await maintenance.set_active(
                        connection, active, duration_minutes, guild_id=guild_id, channel_id=interaction.channel_id,
                    )
        except OperationalError:
            logger.exception("Impossible de consulter ou de modifier la maintenance.")
            await interaction.edit_original_response(content="La maintenance est momentanément indisponible.")
            return
        message = "Maintenance active. Les parties déjà en cours peuvent continuer." if active else "Maintenance inactive. Les nouvelles parties sont ouvertes."
        if ends_at is not None:
            message += f" Réouverture automatique le <t:{ends_at}:f> (<t:{ends_at}:R>)."
        await interaction.edit_original_response(content=message)

    @settings.command(name="activer", description="Suspend les nouvelles parties sur tous les serveurs.")
    @app_commands.describe(duree_minutes="Durée avant la réouverture automatique, de 1 minute à 1 an.")
    async def enable(interaction: discord.Interaction, duree_minutes: app_commands.Range[int, 1, 525600] | None = None) -> None:
        await change_maintenance(interaction, True, duration_minutes=duree_minutes)

    @settings.command(name="desactiver", description="Autorise de nouveau les nouvelles parties.")
    async def disable(interaction: discord.Interaction) -> None:
        await change_maintenance(interaction, False)

    @settings.command(name="statut", description="Affiche l’état actuel de la maintenance.")
    async def status(interaction: discord.Interaction) -> None:
        await change_maintenance(interaction)

    @admin.command(name="arret", description="Arrête Motus sur tous les serveurs.")
    @app_commands.describe(confirmer="Choisis Oui pour arrêter l’instance. Le redémarrage se fait depuis l’hébergement.")
    async def stop(interaction: discord.Interaction, confirmer: bool) -> None:
        if not await authorized(interaction):
            return
        if not confirmer:
            await interaction.response.send_message("Arrêt annulé.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Motus s’arrête sur tous les serveurs. Relance-le depuis l’hébergement.", ephemeral=True,
        )
        logger.info("Arrêt de Motus demandé depuis le serveur d’administration.")
        await shutdown()

    @admin.command(name="suggestions", description="Consulte les suggestions envoyées à Motus.")
    async def suggestions(interaction: discord.Interaction) -> None:
        if await authorized(interaction):
            await show_feedback(interaction, feedback_channel_id, report=False)

    @admin.command(name="signalements", description="Consulte les problèmes signalés à Motus.")
    async def signalements(interaction: discord.Interaction) -> None:
        if await authorized(interaction):
            await show_feedback(interaction, feedback_channel_id, report=True)

    return admin


async def publish_maintenance_announcements(client: discord.Client, database: Database) -> None:
    async with database.transaction() as connection:
        await maintenance.expire_if_due(connection)
        pending = await connection.execute_fetchall("SELECT * FROM maintenance_announcements ORDER BY id")

    failed_channels: set[int] = set()
    for post in pending:
        channel_id = int(post["channel_id"])
        if channel_id in failed_channels:
            continue
        if post["active"]:
            content = f"🛠️ **{maintenance.MESSAGE}** Les parties en cours peuvent continuer."
            if post["ends_at"] is not None:
                content += f" Réouverture prévue <t:{post['ends_at']}:R>."
        else:
            content = "✅ **Motus est de nouveau disponible !** Tu peux lancer une nouvelle partie."

        channel = client.get_partial_messageable(channel_id)
        try:
            await channel.send(content, allowed_mentions=discord.AllowedMentions.none(), nonce=f"m{post['id']:x}")
        except discord.HTTPException as error:
            failed_channels.add(channel_id)
            logger.warning("Annonce de maintenance indisponible dans le salon %s (%s).", channel_id, error.status)
            continue
        async with database.transaction() as connection:
            await connection.execute("DELETE FROM maintenance_announcements WHERE id = ?", (post["id"],))
