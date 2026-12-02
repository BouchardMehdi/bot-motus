"""Commandes Discord réservées au serveur et au compte d’administration."""

import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

import discord
from aiosqlite import OperationalError
from discord import app_commands

from . import announcement_health, maintenance
from .admin_diagnostic import diagnostic_embed
from .daily import PARIS
from .database import Database
from .feedback_discord import show_feedback
from .word_votes import WordVoteError, restore_word, retired_words

logger = logging.getLogger(__name__)
_MODE_CHOICES = [app_commands.Choice(name="Tous les modes", value="tout")] + [
    app_commands.Choice(name=label, value=mode.value) for mode, label in maintenance.LABELS.items()
]


def _maintenance_status(modes: tuple[maintenance.Mode, ...], statuses: dict[maintenance.Mode, int | None]) -> str:
    active = any(mode in statuses for mode in modes)
    lines = ["**Maintenance active.** Les parties en cours peuvent continuer." if active else "**Maintenance inactive.**"]
    for mode in modes:
        if mode not in statuses:
            detail = "Ouvert"
        elif (ends_at := statuses[mode]) is None:
            detail = "En maintenance jusqu’à désactivation manuelle"
        else:
            detail = f"En maintenance jusqu’au <t:{ends_at}:f> (<t:{ends_at}:R>)"
        lines.append(f"- **{maintenance.LABELS[mode]}** · {detail}")
    return "\n".join(lines)


def _parse_start(value: str) -> int:
    try:
        local = datetime.strptime(value.strip(), "%d/%m/%Y %H:%M")
    except ValueError:
        raise maintenance.ScheduleError("Saisis le début au format JJ/MM/AAAA HH:MM, heure de Paris.") from None
    early, late = (local.replace(tzinfo=PARIS, fold=fold) for fold in (0, 1))
    if early.utcoffset() != late.utcoffset():
        raise maintenance.ScheduleError("Cette heure est ambiguë ou inexistante à Paris. Choisis une heure hors du changement d’heure.")
    return int(early.timestamp())


def admin_commands(
    database: Database, guild_id: int, user_id: int, shutdown: Callable[[], Awaitable[None]],
    *, feedback_channel_id: int | None = None,
) -> app_commands.Group:
    admin = app_commands.Group(name="admin", description="Administre l’instance Motus.", guild_only=True)
    settings = app_commands.Group(name="maintenance", description="Gère la maintenance de Motus.", parent=admin)
    dictionary = app_commands.Group(name="dictionnaire", description="Gère les solutions retirées par vote.", parent=admin)

    async def authorized(interaction: discord.Interaction) -> bool:
        if interaction.guild_id == guild_id and interaction.user.id == user_id:
            return True
        await interaction.response.send_message("Cette commande est réservée au compte d’administration.", ephemeral=True)
        return False

    async def change_maintenance(
        interaction: discord.Interaction, mode: str, active: bool | None = None, *, duration_minutes: int | None = None,
        start: str | None = None, page: int = 1,
    ) -> None:
        if not await authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        modes = tuple(maintenance.Mode) if mode == "tout" else (maintenance.Mode(mode),)
        try:
            async with database.transaction() as connection:
                if start is not None:
                    if duration_minutes is None:
                        raise maintenance.ScheduleError("Renseigne aussi la durée en minutes pour planifier la maintenance.")
                    starts_at = _parse_start(start)
                    number, ends_at = await maintenance.schedule(
                        connection, modes, starts_at, duration_minutes, guild_id=guild_id,
                        channel_id=interaction.channel_id, actor_id=user_id,
                    )
                    message = f"Maintenance **#{number}** planifiée · {maintenance.describe_modes(modes)}. Du <t:{starts_at}:f> au <t:{ends_at}:f>."
                elif active is None:
                    await maintenance.synchronize(connection)
                    message = _maintenance_status(modes, await maintenance.status(connection))
                    rows = await connection.execute_fetchall(
                        """SELECT schedule.* FROM maintenance_schedules AS schedule WHERE EXISTS (
                            SELECT 1 FROM json_each(schedule.modes) WHERE value IN (SELECT value FROM json_each(?))
                        ) ORDER BY schedule.starts_at, schedule.id LIMIT 9 OFFSET ?""", (json.dumps(modes), (page - 1) * 8),
                    )
                    if rows:
                        lines = [
                            f"- #{row['id']} · {maintenance.describe_modes(json.loads(row['modes']))} · "
                            f"<t:{row['starts_at']}:f> → <t:{row['ends_at']}:f>" for row in rows[:8]
                        ]
                        message += f"\n\n**Créneaux à venir · Page {page}**\n" + "\n".join(lines)
                        if len(rows) > 8:
                            message += f"\nPage suivante avec l’option `page:{page + 1}`."
                    elif page > 1:
                        message += "\n\nAucun créneau sur cette page."
                else:
                    await maintenance.set_active(
                        connection, modes, active, duration_minutes, guild_id=guild_id, channel_id=interaction.channel_id,
                        actor_id=user_id,
                    )
                    message = _maintenance_status(modes, await maintenance.status(connection))
        except maintenance.ScheduleError as error:
            message = str(error)
        except OperationalError:
            logger.exception("Impossible de consulter ou de modifier la maintenance.")
            message = "La maintenance est momentanément indisponible."
        await interaction.edit_original_response(content=message)

    @settings.command(name="activer", description="Suspend les nouvelles parties du mode choisi sur tous les serveurs.")
    @app_commands.choices(mode=_MODE_CHOICES)
    @app_commands.describe(
        mode="Mode à suspendre. Par défaut, tous les modes.",
        duree_minutes="Durée avant la réouverture automatique, de 1 minute à 1 an.",
        debut="Pour planifier, saisis une date au format JJ/MM/AAAA HH:MM, heure de Paris.",
    )
    async def enable(
        interaction: discord.Interaction, duree_minutes: app_commands.Range[int, 1, 525600] | None = None,
        mode: str = "tout", debut: str | None = None,
    ) -> None:
        await change_maintenance(interaction, mode, True, duration_minutes=duree_minutes, start=debut)

    @settings.command(name="desactiver", description="Autorise de nouveau les nouvelles parties.")
    @app_commands.choices(mode=_MODE_CHOICES)
    @app_commands.describe(mode="Mode à rouvrir. Par défaut, tous les modes.")
    async def disable(interaction: discord.Interaction, mode: str = "tout") -> None:
        await change_maintenance(interaction, mode, False)

    @settings.command(name="statut", description="Affiche l’état actuel de la maintenance.")
    @app_commands.choices(mode=_MODE_CHOICES)
    @app_commands.describe(mode="Mode à consulter. Par défaut, tous les modes.", page="Page des créneaux planifiés.")
    async def status(
        interaction: discord.Interaction, mode: str = "tout", page: app_commands.Range[int, 1, 100000] = 1,
    ) -> None:
        await change_maintenance(interaction, mode, page=page)

    @settings.command(name="annuler", description="Annule un créneau de maintenance à venir.")
    @app_commands.describe(numero="Numéro du créneau indiqué par la commande statut.")
    async def cancel(interaction: discord.Interaction, numero: app_commands.Range[int, 1]) -> None:
        if not await authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            async with database.transaction() as connection:
                await maintenance.cancel_schedule(connection, numero, guild_id=guild_id, actor_id=user_id)
        except maintenance.ScheduleError as error:
            message = str(error)
        except OperationalError:
            logger.exception("Impossible d’annuler une maintenance planifiée.")
            message = "La maintenance est momentanément indisponible."
        else:
            message = f"Maintenance planifiée **#{numero}** annulée."
        await interaction.edit_original_response(content=message)

    @admin.command(name="diagnostic", description="Vérifie SQLite, la dernière sauvegarde et les publications Discord.")
    @app_commands.describe(page="Page des salons à vérifier.")
    async def diagnostic(interaction: discord.Interaction, page: app_commands.Range[int, 1, 100000] = 1) -> None:
        if not await authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        embed = await diagnostic_embed(interaction.client, database, page, feedback_channel_id=feedback_channel_id)
        await interaction.edit_original_response(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @admin.command(name="journal", description="Consulte les dernières opérations d’administration.")
    async def journal(interaction: discord.Interaction, page: app_commands.Range[int, 1, 100000] = 1) -> None:
        if not await authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        embed = discord.Embed(title=f"Journal Motus · Page {page}")
        try:
            async with database.connect() as connection:
                rows = await connection.execute_fetchall(
                    "SELECT * FROM admin_journal ORDER BY id DESC LIMIT 9 OFFSET ?", ((page - 1) * 8,),
                )
        except OperationalError:
            logger.exception("Impossible de lire le journal Motus.")
            embed.description = "Le journal est momentanément indisponible."
        else:
            if not rows:
                embed.description = "Aucune opération sur cette page."
            for row in rows[:8]:
                actor = f"<@{row['actor_id']}>" if row["actor_id"] else "Motus"
                guild = f" · Serveur `{row['guild_id']}`" if row["guild_id"] else ""
                embed.add_field(name=row["action"], value=f"<t:{row['created_at']}:f> · {actor}{guild}\n{row['detail']}", inline=False)
            if len(rows) > 8:
                embed.set_footer(text=f"Page suivante avec /admin journal page:{page + 1}")
        await interaction.edit_original_response(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @dictionary.command(name="retires", description="Liste les mots retirés et le résultat de leur vote.")
    async def retired(interaction: discord.Interaction, page: app_commands.Range[int, 1, 100000] = 1) -> None:
        if not await authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        embed = discord.Embed(title=f"Mots retirés · Page {page}")
        try:
            async with database.connect() as connection:
                words = await retired_words(connection, offset=(page - 1) * 10, limit=11)
        except OperationalError:
            logger.exception("Impossible de lister les mots retirés.")
            embed.description = "Le dictionnaire est momentanément indisponible."
        else:
            for vote in words[:10]:
                embed.add_field(
                    name=vote.word.upper(),
                    value=f"<t:{int(vote.retired_at.timestamp())}:f> · {vote.for_removal} pour le retrait · {vote.against_removal} contre",
                    inline=False,
                )
            if not words:
                embed.description = "Aucun mot retiré sur cette page."
            if len(words) > 10:
                embed.set_footer(text=f"Page suivante avec /admin dictionnaire retires page:{page + 1}")
        await interaction.edit_original_response(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @dictionary.command(name="reintegrer", description="Remet un mot retiré par vote dans le dictionnaire.")
    @app_commands.describe(mot="Mot à réintégrer.", motif="Raison inscrite dans le journal.")
    async def restore(
        interaction: discord.Interaction, mot: app_commands.Range[str, 1, 100], motif: app_commands.Range[str, 1, 250],
    ) -> None:
        if not await authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            async with database.transaction() as connection:
                word = await restore_word(connection, mot, motif, actor_id=user_id, guild_id=guild_id)
        except WordVoteError as error:
            message = str(error)
        except OperationalError:
            logger.exception("Impossible de réintégrer un mot.")
            message = "Le dictionnaire est momentanément indisponible."
        else:
            message = f"**{word.upper()}** a été réintégré. Le résultat de l’ancien vote et le motif sont dans le journal."
        await interaction.edit_original_response(content=message, allowed_mentions=discord.AllowedMentions.none())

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
        await maintenance.synchronize(connection)
        pending = await connection.execute_fetchall("SELECT * FROM maintenance_announcements ORDER BY id")

    failed_channels: set[int] = set()
    for post in pending:
        channel_id = int(post["channel_id"])
        if channel_id in failed_channels:
            continue
        modes = tuple(maintenance.Mode(mode) for mode in json.loads(post["modes"]))
        scope = maintenance.describe_modes(modes)
        all_modes = len(modes) == len(maintenance.Mode)
        if post["active"]:
            heading = "Motus est en maintenance." if all_modes else f"Maintenance en cours · {scope}"
            content = f"🛠️ **{heading}** Les nouvelles parties sont suspendues. Les parties en cours peuvent continuer."
            if post["ends_at"] is not None:
                content += f" Réouverture prévue <t:{post['ends_at']}:R>."
        else:
            heading = "Motus est de nouveau disponible !" if all_modes else f"Maintenance terminée · {scope}"
            content = f"✅ **{heading}** Tu peux de nouveau lancer une partie."

        channel = client.get_partial_messageable(channel_id)
        try:
            await channel.send(content, allowed_mentions=discord.AllowedMentions.none(), nonce=f"m{post['id']:x}")
        except discord.HTTPException as error:
            failed_channels.add(channel_id)
            logger.warning("Annonce de maintenance indisponible dans le salon %s (%s).", channel_id, error.status)
            await announcement_health.failed(database, "maintenance", channel_id, str(post["id"]), error.status)
            continue
        async with database.transaction() as connection:
            await connection.execute("DELETE FROM maintenance_announcements WHERE id = ?", (post["id"],))
            await announcement_health.recovered(connection, "maintenance", channel_id, str(post["id"]))
