"""Votes publics du dictionnaire et publication des échéances dans Discord."""

import logging
from datetime import date
from re import Match
from sqlite3 import Row

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .grid_discord import ModalSelect
from .word_votes import WordCategory, WordVoteError, WordVotes

logger = logging.getLogger(__name__)
_ERROR = "Le vote est momentanément indisponible."


def _can_publish_vote(interaction: discord.Interaction, channel: discord.TextChannel) -> bool:
    everyone = channel.permissions_for(interaction.guild.default_role)
    bot = interaction.app_permissions
    return everyone.view_channel and everyone.read_message_history and bot.view_channel and bot.send_messages and bot.embed_links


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
        if not _can_publish_vote(interaction, channel):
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
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"motus:vote-mot:(?:(?P<addition>ajout):)?(?P<number>[0-9]{1,19}):(?P<choice>[01])",
):
    def __init__(self, number: int, support: bool, *, addition: bool = False) -> None:
        self.number, self.support, self.addition = number, support, addition
        if addition:
            self.label = "Pour l’ajout" if support else "Contre l’ajout"
            style = discord.ButtonStyle.success if support else discord.ButtonStyle.secondary
        else:
            self.label = "Retirer du tirage" if support else "Conserver"
            style = discord.ButtonStyle.danger if support else discord.ButtonStyle.secondary
        kind = "ajout:" if addition else ""
        super().__init__(discord.ui.Button(
            label=self.label, style=style, custom_id=f"motus:vote-mot:{kind}{number}:{int(support)}",
        ))

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: Match[str], /,
    ) -> "PublicWordVoteButton":
        return cls(int(match["number"]), match["choice"] == "1", addition=match["addition"] is not None)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None or interaction.user.bot:
            await interaction.response.send_message("Le vote est réservé aux membres du serveur.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            service = interaction.client.word_votes
            parameters = self.number, interaction.guild_id, interaction.user.id
            if self.addition:
                await service.vote_addition(*parameters, add=self.support)
            else:
                await service.vote(*parameters, retire=self.support)
        except WordVoteError as error:
            text = str(error)
        except OperationalError:
            logger.exception("Impossible d’enregistrer un bulletin.")
            text = _ERROR
        else:
            text = f"Vote enregistré · **{self.label}**. Tu peux modifier ton choix jusqu’à la clôture."
        await interaction.edit_original_response(content=text)


def _link(row: Row) -> str:
    return f"https://discord.com/channels/{row['guild_id']}/{row['channel_id']}/{row['message_id']}"


class WordProposal(discord.ui.Modal, title="Proposer un mot"):
    def __init__(self, service: WordVotes) -> None:
        super().__init__(timeout=900)
        self.service = service
        self.word = discord.ui.TextInput(placeholder="Ex. chatons", max_length=32)
        self.category = ModalSelect(
            placeholder="Choisis une catégorie",
            options=[discord.SelectOption(label=category.label, value=category.value) for category in WordCategory],
        )
        self.base = discord.ui.TextInput(placeholder="Ex. chaton pour chatons", max_length=32, required=False)
        self.gender = ModalSelect(min_values=0, required=False, options=[
            discord.SelectOption(label="Masculin", value="m"), discord.SelectOption(label="Féminin", value="f"),
        ])
        self.number = ModalSelect(min_values=0, required=False, options=[
            discord.SelectOption(label="Singulier", value="s"), discord.SelectOption(label="Pluriel", value="p"),
        ])
        self.add_item(discord.ui.Label(text="Mot", component=self.word))
        self.add_item(discord.ui.Label(text="Catégorie", component=self.category))
        self.add_item(discord.ui.Label(text="Forme de base (facultatif)", component=self.base))
        self.add_item(discord.ui.Label(text="Genre (facultatif)", component=self.gender))
        self.add_item(discord.ui.Label(text="Nombre (facultatif)", component=self.number))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not self.category.values or self.category.values[0] not in {category.value for category in WordCategory}:
            await interaction.response.send_message("Choisis une catégorie pour ce mot.", ephemeral=True)
            return
        word = self.word.value
        category = WordCategory(self.category.values[0])
        details = {
            "lemma": self.base.value.strip(),
            "gender": next(iter(self.gender.values), ""),
            "grammatical_number": next(iter(self.number.values), ""),
        }
        if self.service.usage_exists(word, category, **details):
            await interaction.response.send_message("Ce mot est déjà dans le dictionnaire avec cet usage.", ephemeral=True)
            return
        guild, channel = interaction.guild, interaction.channel
        if (guild is None or guild.default_role is None or not isinstance(channel, discord.TextChannel)
                or not _can_publish_vote(interaction, channel)):
            await interaction.response.send_message(
                "Propose le mot dans un salon textuel visible par tous où Motus peut publier le vote.", ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            available_at = await self.service.propose(word, category, guild=guild.id, channel=channel.id, **details)
        except WordVoteError as error:
            text = str(error)
        except OperationalError:
            logger.exception("Impossible d’enregistrer la proposition de mot.")
            text = _ERROR
        else:
            text = "Mot proposé. Motus publiera le vote de 24 h dans ce salon."
            if available_at > int(discord.utils.utcnow().timestamp()):
                text += f" Ouverture prévue <t:{available_at}:R>, après la fin de l’épreuve."
        await interaction.edit_original_response(content=text)


def propose_word_command(service: WordVotes) -> app_commands.Command:
    @app_commands.command(name="proposer_mot", description="Ouvre le formulaire de proposition d’un mot pour le dictionnaire.")
    @app_commands.guild_only()
    async def proposer_mot(interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(WordProposal(service))

    return proposer_mot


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
        addition = row["addition_id"] is not None
        if addition:
            result = {
                "added": "Le mot est ajouté au dictionnaire Motus.",
                "rejected": "Égalité. Le mot n’est pas ajouté." if row["proponents"] == row["opponents"] else "L’ajout est refusé.",
                "empty": "Aucun bulletin. Le mot n’est pas ajouté.",
            }[row["result"]]
            counts = f"**{row['proponents']}** pour l’ajout · **{row['opponents']}** contre"
        else:
            result = {
                "retired": "Le mot est retiré des futurs tirages de Motus.",
                "kept": "Le mot est conservé dans les futurs tirages.",
                "tie": "Égalité. Un nouveau vote de 24 h va s’ouvrir dans ce salon.",
                "empty": "Aucun bulletin. Le mot est conservé.",
            }[row["result"]]
            counts = f"**{row['proponents']}** pour le retrait · **{row['opponents']}** pour conserver"
        embed = discord.Embed(title=f"Résultat du vote · {row['word'].upper()}", description=(
            f"{counts}\n\n{result}"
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
        addition = row["addition_id"] is not None
        view = discord.ui.View(timeout=None)
        view.add_item(PublicWordVoteButton(row["id"], True, addition=addition))
        view.add_item(PublicWordVoteButton(row["id"], False, addition=addition))
        question = "Faut-il retirer ce mot des futurs tirages de Motus ?"
        if addition:
            category = WordCategory(row["category"]).label
            details = [category]
            if row["lemma"] and row["lemma"] != row["word"]:
                details.append(f"Forme de base · {row['lemma']}")
            if row["gender"]:
                details.append({"m": "Masculin", "f": "Féminin"}[row["gender"]])
            if row["grammatical_number"]:
                details.append({"s": "Singulier", "p": "Pluriel"}[row["grammatical_number"]])
            question = f"Faut-il ajouter ce mot au dictionnaire Motus ?\n**{' · '.join(details)}**"
        embed = discord.Embed(title=f"Vote du dictionnaire · {row['word'].upper()}", description=(
            f"{question}\n"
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
