"""Votes publics du dictionnaire et publication des échéances dans Discord."""

import logging
from datetime import date
from re import Match
from sqlite3 import Row

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .word_votes import WordVoteError, WordVotes

logger = logging.getLogger(__name__)
_ERROR = "Le vote est momentanément indisponible."


class ReportWordButton(discord.ui.Button):
    def __init__(self, mode: str, number: int | date) -> None:
        super().__init__(label="Signaler ce mot")
        self.mode = mode
        self.number = number

    async def callback(self, interaction: discord.Interaction) -> None:
        channel = interaction.channel
        guild = interaction.guild
        if guild is None or guild.default_role is None or not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Ouvre ta grille dans un salon textuel public pour signaler le mot.", ephemeral=True)
            return
        everyone = channel.permissions_for(guild.default_role)
        bot = interaction.app_permissions
        if not (everyone.view_channel and everyone.read_message_history and bot.view_channel and bot.send_messages and bot.embed_links):
            await interaction.response.send_message(
                "Choisis un salon visible par tous où Motus peut envoyer des messages et intégrer des liens.", ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            available_at = await interaction.client.word_votes.report(
                self.mode, self.number, interaction.user.id, guild=guild.id, channel=channel.id,
            )
        except WordVoteError as error:
            text = str(error)
        except OperationalError:
            logger.exception("Impossible d’enregistrer le signalement.")
            text = _ERROR
        else:
            text = "Mot signalé. Motus publiera le vote dans ce salon."
            if available_at > int(discord.utils.utcnow().timestamp()):
                text += f" Ouverture prévue <t:{available_at}:R>, après la fin de l’épreuve."
        await interaction.edit_original_response(content=text)


class PublicWordVoteButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"motus:vote-mot:(?P<number>[0-9]{1,19}):(?P<choice>[01])",
):
    def __init__(self, number: int, retire: bool) -> None:
        self.number, self.retire = number, retire
        super().__init__(discord.ui.Button(
            label="Retirer du tirage" if retire else "Conserver",
            style=discord.ButtonStyle.danger if retire else discord.ButtonStyle.secondary,
            custom_id=f"motus:vote-mot:{number}:{int(retire)}",
        ))

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: Match[str], /,
    ) -> "PublicWordVoteButton":
        return cls(int(match["number"]), match["choice"] == "1")

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None or interaction.user.bot:
            await interaction.response.send_message("Le vote est réservé aux membres du serveur.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await interaction.client.word_votes.vote(
                self.number, interaction.guild_id, interaction.user.id, retire=self.retire,
            )
        except WordVoteError as error:
            text = str(error)
        except OperationalError:
            logger.exception("Impossible d’enregistrer un bulletin.")
            text = _ERROR
        else:
            choice = "Retirer du tirage" if self.retire else "Conserver"
            text = f"Vote enregistré · **{choice}**. Tu peux modifier ton choix jusqu’à la clôture."
        await interaction.edit_original_response(content=text)


def _link(row: Row) -> str:
    return f"https://discord.com/channels/{row['guild_id']}/{row['channel_id']}/{row['message_id']}"


def word_votes_command(service: WordVotes) -> app_commands.Command:
    @app_commands.command(name="votes_mots", description="Retrouve les votes du dictionnaire ouverts sur ce serveur.")
    @app_commands.guild_only()
    async def votes_mots(interaction: discord.Interaction, page: app_commands.Range[int, 1, 100000] = 1) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            votes = await service.open_votes(interaction.guild_id, page=page - 1)
        except OperationalError:
            logger.exception("Impossible de lister les votes du serveur.")
            await interaction.edit_original_response(content=_ERROR)
            return
        lines = [f"[**{row['word'].upper()}**]({_link(row)}) · Fin <t:{row['closes_at']}:R>" for row in votes]
        embed = discord.Embed(title=f"Votes du dictionnaire · Page {page}",
                              description="\n".join(lines) or "Aucun vote ouvert sur cette page.")
        if len(votes) == 15:
            embed.set_footer(text=f"Page suivante avec /votes_mots page:{page + 1}")
        await interaction.edit_original_response(embed=embed)

    return votes_mots


async def publish_word_votes(client: discord.Client, service: WordVotes) -> None:
    pending = await service.pending()
    for row in pending.result:
        result = {
            "retired": "Le mot est retiré des futurs tirages de Motus.",
            "kept": "Le mot est conservé dans les futurs tirages.",
            "tie": "Égalité. Un nouveau vote de 24 h va s’ouvrir dans ce salon.",
            "empty": "Aucun bulletin. Le mot est conservé.",
        }[row["result"]]
        embed = discord.Embed(title=f"Résultat du vote · {row['word'].upper()}", description=(
            f"**{row['proponents']}** pour le retrait · **{row['opponents']}** pour conserver\n\n{result}"
        ))
        if await _send(client, row, "r", embed):
            await service.mark_result(row["id"])
    for row in pending.reminder:
        embed = discord.Embed(title=f"Rappel du vote · {row['word'].upper()}", description=(
            f"[Voter dans ce salon]({_link(row)}) avant la clôture <t:{row['closes_at']}:R>."
        ))
        if await _send(client, row, "m", embed):
            await service.mark_reminded(row["id"])
    for row in pending.opening:
        deadline = service.deadline()
        view = discord.ui.View(timeout=None)
        view.add_item(PublicWordVoteButton(row["id"], True))
        view.add_item(PublicWordVoteButton(row["id"], False))
        embed = discord.Embed(title=f"Vote du dictionnaire · {row['word'].upper()}", description=(
            "Faut-il retirer ce mot des futurs tirages de Motus ?\n"
            f"Chaque membre a une voix. Fin du vote <t:{deadline}:f> (<t:{deadline}:R>)."
        ))
        message = await _send(client, row, "o", embed, view=view)
        if message is not None:
            await service.mark_open(row["id"], message.id, deadline)


async def _send(
    client: discord.Client, row: Row, phase: str, embed: discord.Embed, *, view: discord.ui.View | None = None,
) -> discord.Message | None:
    channel = int(row["channel_id"])
    try:
        return await client.get_partial_messageable(channel).send(
            embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none(), nonce=f"wm{phase}{row['id']:x}",
        )
    except discord.HTTPException as error:
        logger.warning("Publication du vote de dictionnaire %s %s indisponible dans le salon %s (%s).",
                       row["id"], phase, channel, error.status)
        return None
