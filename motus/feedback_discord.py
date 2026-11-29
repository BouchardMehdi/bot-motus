"""Formulaires Discord pour les suggestions et les signalements."""

import logging

import discord
from discord import app_commands

logger = logging.getLogger(__name__)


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
        category = "Signalement" if self.report else "Suggestion"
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
            await interaction.response.send_message("La réception des messages n’est pas encore configurée.", ephemeral=True)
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
