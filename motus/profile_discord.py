"""Commande Discord de consultation des profils."""

import logging

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily_discord import check_owner
from .duel import DuelService, DuelStats
from .duel_discord import options_text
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


def _add_duel_fields(embed: discord.Embed, stats: DuelStats) -> None:
    rate = f"{100 * stats.wins / stats.played:.2f}".replace(".", ",") + " %" if stats.played else "—"
    average = f"{stats.average_attempts:.2f}".replace(".", ",") if stats.average_attempts is not None else "—"
    embed.add_field(name="Duels", value=(
        f"Duels terminés · **{stats.played}** · Podiums · **{stats.podiums}**\n"
        f"Victoires · **{stats.wins}** · Défaites · **{stats.losses}** · Abandons · **{stats.abandoned}**\n"
        f"Taux de victoire · **{rate}** · Essais moyens · **{average}**"
    ), inline=False)
    if stats.timings:
        groups = []
        for timing in stats.timings[:4]:
            average = f"{timing.average:.2f}".replace(".", ",")
            best = f"{timing.best:.2f}".replace(".", ",")
            groups.append(f"{options_text(timing.options)}\nMoyen · **{average} s** · Meilleur · **{best} s**")
        embed.add_field(name="Temps des configurations récentes", value="\n\n".join(groups), inline=False)


async def show_profile(
    interaction: discord.Interaction, service: ProfileService, training: TrainingService, duels: DuelService,
    *, player: discord.Member | discord.User | None = None, selector: bool = False,
) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    player = player if player is not None else interaction.user
    try:
        stats = await service.get(player.id)
        training_stats = await training.stats(player.id)
        duel_stats = await duels.stats(player.id)
    except OperationalError:
        logger.exception("Lecture SQLite impossible pour le profil.")
        await interaction.edit_original_response(content="Le profil est momentanément indisponible. Réessaie dans un instant.")
    else:
        embed = profile_embed(player, stats)
        embed.add_field(name="Entraînement", value=_training_summary(training_stats.all_games), inline=False)
        embed.add_field(name="Dont entraînements à essais illimités", value=_training_summary(training_stats.unlimited), inline=False)
        _add_duel_fields(embed, duel_stats)
        if selector:
            view = ProfileView(interaction.user.id, service, training, duels)
            await interaction.edit_original_response(embed=embed, view=view)
        else:
            await interaction.edit_original_response(embed=embed)


class ProfileView(discord.ui.View):
    def __init__(self, owner: int, service: ProfileService, training: TrainingService, duels: DuelService) -> None:
        super().__init__(timeout=900)
        self.owner = owner
        menu = discord.ui.UserSelect(placeholder="Consulter le profil d’un autre joueur")

        async def select(interaction: discord.Interaction) -> None:
            await show_profile(interaction, service, training, duels, player=menu.values[0], selector=True)

        menu.callback = select
        self.add_item(menu)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)


def profile_command(service: ProfileService, training: TrainingService, duels: DuelService) -> app_commands.Command:
    @app_commands.command(name="profil", description="Consulte les statistiques du quotidien, de l’entraînement et des duels.")
    @app_commands.guild_only()
    @app_commands.describe(joueur="Consulter le profil d’un autre membre du serveur.")
    async def profil(interaction: discord.Interaction, joueur: discord.Member | None = None) -> None:
        await show_profile(interaction, service, training, duels, player=joueur)

    return profil
