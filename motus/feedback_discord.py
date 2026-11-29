"""Formulaires Discord pour les suggestions et les signalements."""

import logging

import discord
from discord import app_commands

from .daily_discord import check_owner

logger = logging.getLogger(__name__)
_SUGGESTION = "Suggestion"
_REPORT = "Signalement"
_PAGE_SIZE = 5
_NOT_CONFIGURED = "La réception des messages n’est pas encore configurée."
_HISTORY_UNAVAILABLE = "Impossible de lire les retours. Vérifie l’accès de Motus au salon et à son historique."


class FeedbackModal(discord.ui.Modal):
    def __init__(self, channel_id: int, *, report: bool) -> None:
        super().__init__(title="Signaler un problème" if report else "Proposer une idée", timeout=900)
        self.channel_id = channel_id
        self.report = report
        self.subject = discord.ui.TextInput(max_length=100)
        self.details = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=1500,
            placeholder="Que s’est-il passé ? Comment reproduire le problème ?" if report else "Que voudrais-tu ajouter à Motus ?",
        )
        self.add_item(discord.ui.Label(text="Titre", component=self.subject))
        self.add_item(discord.ui.Label(text="Message transmis à l’équipe Motus", component=self.details))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        subject = self.subject.value.strip()
        details = self.details.value.strip()
        if not subject or not details:
            await interaction.response.send_message("Remplis le titre et le message avant d’envoyer.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        escape = discord.utils.escape_markdown
        category = _REPORT if self.report else _SUGGESTION
        embed = discord.Embed(
            title=f"{category} · {escape(subject)}",
            description=escape(details),
            color=0xE67E22 if self.report else 0x5865F2,
            timestamp=interaction.created_at,
        )
        embed.add_field(name="Auteur", value=f"{escape(interaction.user.display_name)} · `{interaction.user.id}`")
        guild = interaction.guild
        server = escape(guild.name) if guild is not None else "Serveur Discord"
        embed.add_field(name="Origine", value=f"{server} · Serveur `{interaction.guild_id}` · Salon `{interaction.channel_id}`")

        try:
            channel = interaction.client.get_partial_messageable(self.channel_id)
            message = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none(), nonce=str(interaction.id))
        except discord.HTTPException as error:
            logger.warning("Envoi du formulaire Motus impossible dans le salon %s (%s).", self.channel_id, error.status)
            await interaction.edit_original_response(content="Impossible de transmettre ton message pour le moment. Réessaie plus tard.")
            return

        await interaction.edit_original_response(content=f"Ton message a été transmis à l’équipe Motus. Référence `{message.id}`.")


def feedback_commands(channel_id: int | None) -> tuple[app_commands.Command, app_commands.Command]:
    async def open_form(interaction: discord.Interaction, *, report: bool) -> None:
        if channel_id is None:
            await interaction.response.send_message(_NOT_CONFIGURED, ephemeral=True)
            return
        await interaction.response.send_modal(FeedbackModal(channel_id, report=report))

    @app_commands.command(name="suggestion", description="Propose une amélioration ou une nouvelle fonctionnalité pour Motus.")
    @app_commands.guild_only()
    async def suggestion(interaction: discord.Interaction) -> None:
        await open_form(interaction, report=False)

    @app_commands.command(name="signalement", description="Signale un problème rencontré avec Motus.")
    @app_commands.guild_only()
    async def signalement(interaction: discord.Interaction) -> None:
        await open_form(interaction, report=True)

    return suggestion, signalement


async def show_feedback(interaction: discord.Interaction, channel_id: int | None, *, report: bool) -> None:
    if channel_id is None:
        await interaction.response.send_message(_NOT_CONFIGURED, ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        channel = await interaction.client.fetch_channel(channel_id)
    except discord.HTTPException:
        await interaction.edit_original_response(content=_HISTORY_UNAVAILABLE)
        return
    if not isinstance(channel, discord.TextChannel):
        await interaction.edit_original_response(content="Configure un salon textuel pour recevoir les retours de Motus.")
        return
    await _edit_feedback_page(interaction, channel, report=report)


async def _edit_feedback_page(
    interaction: discord.Interaction, channel: discord.TextChannel, *, report: bool, before: discord.Message | None = None,
) -> bool:
    category = _REPORT if report else _SUGGESTION
    prefix = f"{category} · "
    embed = discord.Embed(title="Signalements reçus" if report else "Suggestions reçues")
    entries = []
    try:
        async for message in channel.history(limit=None, before=before):
            if message.author.id != interaction.client.user.id or not message.embeds:
                continue
            card = message.embeds[0]
            if card.title and card.title.startswith(prefix):
                entries.append((message, card))
                if len(entries) > _PAGE_SIZE:
                    break
    except discord.HTTPException:
        if before is None:
            await interaction.edit_original_response(content=_HISTORY_UNAVAILABLE)
        else:
            await interaction.followup.send(_HISTORY_UNAVAILABLE, ephemeral=True)
        return False

    if not entries:
        embed.description = "Aucun signalement reçu." if report else "Aucune suggestion reçue."
    for message, card in entries[:_PAGE_SIZE]:
        excerpt = card.description or ""
        if len(excerpt) > 700:
            excerpt = excerpt[:699].rstrip() + "…"
        link = f"[Ouvrir le message complet]({message.jump_url})"
        embed.add_field(
            name=card.title.removeprefix(prefix),
            value=f"{excerpt}\n{discord.utils.format_dt(message.created_at)} · {link}",
            inline=False,
        )

    view = (
        FeedbackHistoryView(channel, report, interaction.user.id, entries[_PAGE_SIZE - 1][0])
        if len(entries) > _PAGE_SIZE else None
    )
    await interaction.edit_original_response(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
    return True


class FeedbackHistoryView(discord.ui.View):
    def __init__(self, channel: discord.TextChannel, report: bool, owner_id: int, before: discord.Message) -> None:
        super().__init__(timeout=600)
        self.channel = channel
        self.report = report
        self.owner_id = owner_id
        self.before = before

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner_id)

    @discord.ui.button(label="Plus anciens")
    async def older(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        if await _edit_feedback_page(interaction, self.channel, report=self.report, before=self.before):
            self.stop()
