"""Consultation privée et envoi du bilan hebdomadaire sur abonnement."""

import logging
from datetime import datetime, timedelta
from hashlib import blake2s

import discord
from aiosqlite import OperationalError

from .daily_discord import check_owner
from .scoring import POSITION_SCORING_FROM
from .weekly import ModeSummary, WeeklySummary, WeeklySummaryService

logger = logging.getLogger(__name__)
_ERROR = "Le bilan est momentanément indisponible."


def _decimal(value: float) -> str:
    return f"{value:.2f}".replace(".", ",")


def _summary_text(current: ModeSummary, previous: ModeSummary, *, compare_points: bool) -> str:
    rate = f"{_decimal(current.rate * 100)} %" if current.rate is not None else "—"
    average = _decimal(current.average) if current.average is not None else "—"
    text = (
        f"Parties **{current.games}** · Victoires **{current.wins}** · Réussite **{rate}**\n"
        f"Essais moyens sur les victoires **{average}** · Points **{current.points}**\n"
        f"Écart avec la semaine précédente · {current.games - previous.games:+d} partie(s) · "
        f"{current.wins - previous.wins:+d} victoire(s)"
    )
    if compare_points:
        text += f" · {current.points - previous.points:+d} point(s)"
    if current.average is not None and previous.average is not None:
        delta = current.average - previous.average
        text += f" · {'+' if delta >= 0 else ''}{_decimal(delta)} essai(s) en moyenne"
    if current.rate is not None and previous.rate is not None:
        delta = (current.rate - previous.rate) * 100
        text += f" · {'+' if delta >= 0 else ''}{_decimal(delta)} point(s) de réussite"
    return text


def summary_embed(summary: WeeklySummary) -> discord.Embed:
    sunday = summary.week + timedelta(days=6)
    embed = discord.Embed(
        title="Ton bilan de la semaine", color=0x2D9069,
        description=f"Du **lundi {summary.week:%d/%m/%Y}** au **dimanche {sunday:%d/%m/%Y}**",
    )
    compare_points = summary.week != POSITION_SCORING_FROM
    embed.add_field(name="Mot du jour", value=_summary_text(summary.daily, summary.previous_daily, compare_points=compare_points), inline=False)
    embed.add_field(name="Défi du week-end", value=_summary_text(summary.weekend, summary.previous_weekend, compare_points=compare_points), inline=False)
    footer = f"Total hebdomadaire · {summary.daily.points + summary.weekend.points} points"
    if not compare_points:
        footer += " · Nouveau barème cette semaine"
    embed.set_footer(text=footer)
    return embed


class WeeklySummaryView(discord.ui.View):
    def __init__(self, service: WeeklySummaryService, owner: int, subscribed: bool) -> None:
        super().__init__(timeout=900)
        self.service, self.owner, self.subscribed = service, owner, subscribed
        self.subscription.label = "Désactiver les messages privés" if subscribed else "Recevoir le bilan en privé"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @discord.ui.button(label="Recevoir le bilan en privé")
    async def subscription(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        try:
            await self.service.set_subscription(interaction.user.id, not self.subscribed)
        except OperationalError:
            await interaction.followup.send(_ERROR, ephemeral=True)
        else:
            await _edit_summary(interaction, self.service)
            self.stop()


async def _edit_summary(interaction: discord.Interaction, service: WeeklySummaryService) -> None:
    user = interaction.user.id
    try:
        summary = await service.get(user)
        subscribed = await service.subscribed(user)
    except OperationalError:
        await interaction.edit_original_response(content=_ERROR, embed=None, view=None)
    else:
        status = "Envoi privé activé le lundi à 8 h, heure de Paris." if subscribed else "Envoi privé désactivé."
        await interaction.edit_original_response(
            content=status, embed=summary_embed(summary), view=WeeklySummaryView(service, user, subscribed),
        )


async def show_summary(interaction: discord.Interaction, service: WeeklySummaryService) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    await _edit_summary(interaction, service)


async def send_weekly_summaries(client: discord.Client, service: WeeklySummaryService, now: datetime) -> None:
    week = service.latest_week(now)
    for user in await service.pending(week):
        try:
            member = client.get_user(user) or await client.fetch_user(user)
            summary = await service.get(user, week)
            nonce = blake2s(f"bilan:{week.isoformat()}:{user}".encode(), digest_size=10).hexdigest()
            await member.send(embed=summary_embed(summary), nonce=nonce, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.NotFound):
            pass
        except discord.HTTPException as error:
            logger.warning("Échec temporaire de l’envoi d’un bilan hebdomadaire (%s).", error.status)
            continue
        await service.mark_delivered(week, user)
