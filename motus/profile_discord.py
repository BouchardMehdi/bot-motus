"""Commande Discord de consultation des profils."""

import logging

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .profile import ProfileService, ProfileStats
from .training import TrainingCounts, TrainingService

logger = logging.getLogger(__name__)


def profile_embed(player: discord.Member | discord.User, stats: ProfileStats) -> discord.Embed:
    win_rate = stats.win_rate
    average = stats.average_attempts
    win_rate_text = f"{100 * win_rate:.2f}".replace(".", ",") + " %" if win_rate is not None else "—"
    average_text = f"{average:.2f}".replace(".", ",") if average is not None else "—"
    embed = discord.Embed(title="📊 Profil Motus", color=discord.Color.green())
    embed.set_author(name=player.display_name, icon_url=str(player.display_avatar.url))
    if not stats.games_played:
        embed.description = "Aucune partie quotidienne terminée."
    embed.add_field(
        name="Mot du jour",
        value=(
            f"Parties terminées · **{stats.games_played}**\n"
            f"Victoires · **{stats.wins}**\n"
            f"Défaites · **{stats.losses}**\n"
            f"Taux de réussite · **{win_rate_text}**\n"
            f"Essais moyens par victoire · **{average_text}**\n"
            f"Points · **{stats.points}**"
        ),
        inline=True,
    )
    embed.add_field(
        name="Séries de victoires",
        value=f"Actuelle · **{stats.current_streak}**\nRecord · **{stats.best_streak}**",
        inline=True,
    )
    distribution = "\n".join(
        f"{number} {'essai' if number == 1 else 'essais'} · **{count}**"
        for number, count in enumerate(stats.wins_by_attempt, start=1)
    )
    embed.add_field(name="Victoires par nombre d’essais", value=distribution, inline=False)
    return embed


def _training_summary(counts: TrainingCounts) -> str:
    rate = counts.win_rate
    average = counts.average_attempts
    rate_text = f"{100 * rate:.2f}".replace(".", ",") + " %" if rate is not None else "—"
    average_text = f"{average:.2f}".replace(".", ",") if average is not None else "—"
    return (
        f"Parties terminées · **{counts.games}**\n"
        f"Réussites · **{counts.wins}** · Défaites · **{counts.losses}** · Abandons · **{counts.abandoned}**\n"
        f"Taux de réussite · **{rate_text}** · Essais moyens · **{average_text}**"
    )


def profile_command(service: ProfileService, training: TrainingService) -> app_commands.Command:
    @app_commands.command(name="profil", description="Consulte les statistiques du quotidien et de l’entraînement.")
    @app_commands.guild_only()
    @app_commands.describe(joueur="Consulter le profil d’un autre membre du serveur.")
    async def profil(interaction: discord.Interaction, joueur: discord.Member | None = None) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        player = joueur if joueur is not None else interaction.user
        try:
            stats = await service.get(player.id)
            training_stats = await training.stats(player.id)
        except OperationalError:
            logger.exception("Lecture SQLite impossible pour le profil.")
            await interaction.edit_original_response(content="Le profil est momentanément indisponible. Réessaie dans un instant.")
        else:
            embed = profile_embed(player, stats)
            embed.add_field(name="Entraînement", value=_training_summary(training_stats.all_games), inline=False)
            embed.add_field(name="Dont entraînements à essais illimités", value=_training_summary(training_stats.unlimited), inline=False)
            await interaction.edit_original_response(embed=embed)

    return profil
