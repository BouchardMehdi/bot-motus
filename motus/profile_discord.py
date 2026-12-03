"""Commande Discord de consultation des profils."""

import logging

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily_discord import check_owner
from .duel import DuelService, DuelStats
from .duel_discord import options_text
from .grid_tiles import GridTiles, tiles_for
from .profile import ProfileService, ProfileStats
from .training import TrainingCounts, TrainingService
from .weekly_summary_discord import show_summary

logger = logging.getLogger(__name__)
_NUMBER_EMOJIS = tuple(f"{number}\ufe0f\u20e3" for number in range(10)) + ("🔟",)


def _profile_card(player: discord.Member | discord.User, mode: str) -> discord.Embed:
    embed = discord.Embed(title=f"Profil Motus · {mode}", color=discord.Color.green())
    embed.set_author(name=player.display_name, icon_url=str(player.display_avatar.url))
    return embed


def _wins_histogram(counts: tuple[int, ...], tiles: GridTiles | None) -> str:
    peak = max(counts)
    height = min(4, max(3, peak))
    highlighted, filled, empty = (
        (tiles.compact(state) if tiles is not None else None) or fallback
        for state, fallback in (("placed", "🟩"), ("absent", "🟦"), ("spare", "⬛"))
    )
    show_counts_in_grid = peak < len(_NUMBER_EMOJIS)
    rows = []
    if not show_counts_in_grid:
        rows.append(" · ".join(f"**{count}**" for count in counts))
    columns = [(count, (count * height + peak - 1) // peak) for count in counts]
    for row in range(height + int(show_counts_in_grid), 0, -1):
        cells = []
        for count, bar_height in columns:
            if show_counts_in_grid and count and row == bar_height + 1:
                cells.append(_NUMBER_EMOJIS[count])
            elif row <= bar_height:
                cells.append(highlighted if count == peak else filled)
            else:
                cells.append(empty)
        rows.append(" ".join(cells))
    rows.append(" ".join(_NUMBER_EMOJIS[1:len(counts) + 1]))
    return "\n".join(rows)


def profile_embed(player: discord.Member | discord.User, stats: ProfileStats, tiles: GridTiles | None = None) -> discord.Embed:
    win_rate = stats.win_rate
    average = stats.average_attempts
    win_rate_text = f"{100 * win_rate:.2f}".replace(".", ",") + " %" if win_rate is not None else "—"
    average_text = f"{average:.2f}".replace(".", ",") if average is not None else "—"
    embed = _profile_card(player, "Mot du jour")
    if not stats.games_played:
        embed.description = "Aucune partie quotidienne terminée."
    embed.add_field(
        name="En bref",
        value=(
            f"Série actuelle · **{stats.current_streak}**\n"
            f"Taux de réussite · **{win_rate_text}**\n"
            f"Parties terminées · **{stats.games_played}**"
        ),
        inline=False,
    )
    embed.add_field(
        name="Bilan",
        value=(
            f"**{stats.wins}** victoires · **{stats.losses}** défaites\n"
            f"Record de série · **{stats.best_streak}** · Points du profil · **{stats.points}**\n"
            f"Essais moyens par victoire · **{average_text}**"
        ),
        inline=False,
    )
    if stats.wins:
        embed.add_field(
            name="Victoires par nombre d’essais", value=_wins_histogram(stats.wins_by_attempt, tiles), inline=False,
        )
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
    view = ProfileView(interaction.user.id, player, service, training, duels, selector=selector)
    await view.show(interaction, "daily")


class ProfileView(discord.ui.View):
    def __init__(
        self, owner: int, player: discord.Member | discord.User, service: ProfileService,
        training: TrainingService, duels: DuelService, *, selector: bool,
    ) -> None:
        super().__init__(timeout=900)
        self.owner = owner
        self.player = player
        self.service = service
        self.training_service = training
        self.duel_service = duels
        if not selector:
            self.remove_item(self.select_player)
        if player.id != owner:
            self.remove_item(self.weekly)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @discord.ui.button(label="Mot du jour", row=0)
    async def daily(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        await self.show(interaction, "daily")

    @discord.ui.button(label="Entraînement", row=0)
    async def training(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        await self.show(interaction, "training")

    @discord.ui.button(label="Duels", row=0)
    async def duels(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        await self.show(interaction, "duels")

    @discord.ui.button(label="Bilan de la semaine", row=0)
    async def weekly(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.player.id:
            await interaction.response.send_message("Le bilan est réservé à son propriétaire.", ephemeral=True)
            return
        await show_summary(interaction, interaction.client.weekly_summary)

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Consulter le profil d’un autre joueur", row=1)
    async def select_player(self, interaction: discord.Interaction, menu: discord.ui.UserSelect) -> None:
        await show_profile(
            interaction, self.service, self.training_service, self.duel_service, player=menu.values[0], selector=True,
        )

    async def show(self, interaction: discord.Interaction, mode: str) -> None:
        try:
            if mode == "daily":
                embed = profile_embed(self.player, await self.service.get(self.player.id), tiles_for(interaction))
            elif mode == "training":
                stats = await self.training_service.stats(self.player.id)
                embed = _profile_card(self.player, "Entraînement")
                embed.add_field(name="Toutes les parties", value=_training_summary(stats.all_games), inline=False)
                embed.add_field(name="Dont essais illimités", value=_training_summary(stats.unlimited), inline=False)
            else:
                embed = _profile_card(self.player, "Duels")
                _add_duel_fields(embed, await self.duel_service.stats(self.player.id))
        except OperationalError:
            logger.exception("Lecture SQLite impossible pour le profil.")
            await interaction.edit_original_response(content="Le profil est momentanément indisponible. Réessaie dans un instant.")
        else:
            for name, button in (("daily", self.daily), ("training", self.training), ("duels", self.duels)):
                button.disabled = name == mode
                button.style = discord.ButtonStyle.primary if name == mode else discord.ButtonStyle.secondary
            await interaction.edit_original_response(content=None, embed=embed, view=self)


def profile_command(service: ProfileService, training: TrainingService, duels: DuelService) -> app_commands.Command:
    @app_commands.command(name="profil", description="Consulte les statistiques du quotidien, de l’entraînement et des duels.")
    @app_commands.guild_only()
    @app_commands.describe(joueur="Consulter le profil d’un autre membre du serveur.")
    async def profil(interaction: discord.Interaction, joueur: discord.Member | None = None) -> None:
        await show_profile(interaction, service, training, duels, player=joueur)

    return profil
