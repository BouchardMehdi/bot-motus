"""Panneau de jeu permanent dans un salon Discord."""

import asyncio
import logging
from datetime import datetime
from re import Match

import discord
from aiosqlite import OperationalError
from discord import app_commands

from . import admin_journal, announcement_health
from .daily import PARIS, DailyService
from .daily_discord import check_owner, open_daily
from .dictionary_discord import DictionarySearch
from .duel_discord import DuelDiscord
from .history import HistoryService
from .history_discord import show_history
from .profile import ProfileService
from .profile_discord import show_profile
from .ranking_discord import show_ranking
from .results import ResultsService
from .results_discord import show_daily_results
from .training import TrainingService
from .training_discord import training_menu
from .weekend_discord import open_weekend
from .weekly_ranking_discord import show_weekly_ranking
from .weekly_summary_discord import show_summary
from .word_votes_discord import WordProposal

logger = logging.getLogger(__name__)
_BUTTONS = {
    "daily": "Mot du jour", "weekend": "Défi du week-end", "training": "Entraînement", "duel": "Duel",
    "consult": "Consulter",
}
_RULES = (
    "🟩 Bien placée · 🟨 Présente ailleurs · ⬛ Absente ou en trop. Un mot invalide ne consomme aucun essai.\n\n"
    "**Mot du jour** · 5 lettres, 7 essais, accents ignorés. Les pluriels, les féminins et les infinitifs sont admis. "
    "Les noms propres, les sigles et les abréviations sont exclus. Œ compte comme OE et Æ comme AE. "
    "Le mot change à minuit, heure de Paris.\n\n"
    "**Défi du week-end** · Du samedi à 14 h au lundi à 0 h, heure de Paris. Le bot tire un mot commun à partir de 3 lettres. "
    "Les accents sont ignorés. Pluriels, formes féminines, noms propres et conjugaisons sont autorisés indépendamment "
    "selon les règles annoncées. La longueur et la difficulté fixent un maximum de 4 à 9 essais. "
    "La série quotidienne se calcule sur le Mot du jour.\n\n"
    "**Entraînement** · Joue en solo et choisis tes réglages.\n\n"
    "**Duel** · Cherche le même mot que les autres avant la fin du chrono. Entre deux victoires, le plus petit nombre d’essais "
    "l’emporte, puis le temps. Après le duel, tu peux proposer une revanche et chacun confirme sa place. "
    "`/duel partage` règle la visibilité de tes grilles après les duels.\n\n"
    "**Classement hebdomadaire** · Du lundi au dimanche, Motus additionne les points attribués aux gagnants selon leur place. "
    "Mot du jour · 10, 8 et 6 points pour les trois premières places, puis 4 pour les autres. Les essais, puis le temps, "
    "déterminent la place. Défi du week-end · 15, 12 et 9 points pour les trois premières places, puis 6 pour les autres. "
    "Le défi départage selon les essais. Les défaites et absences valent 0 point. Les totaux identiques donnent des ex æquo."
)


class MotusPanelButton(discord.ui.DynamicItem[discord.ui.Button], template=r"motus:panel:(?P<action>daily|weekend|training|duel|consult)"):
    def __init__(self, action: str) -> None:
        self.action = action
        style = discord.ButtonStyle.primary if action == "daily" else discord.ButtonStyle.secondary
        super().__init__(discord.ui.Button(custom_id=f"motus:panel:{action}", label=_BUTTONS[action], style=style))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: Match[str], /) -> "MotusPanelButton":
        return cls(match["action"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.panel_ui.handle(interaction, self.action)


def game_panel() -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for action in _BUTTONS:
        view.add_item(MotusPanelButton(action))
    return view


class PanelDiscord:
    def __init__(
        self, client: discord.Client, daily: DailyService, training: TrainingService, duel_ui: DuelDiscord,
        profiles: ProfileService, results: ResultsService, history: HistoryService,
    ) -> None:
        self.client = client
        self.daily = daily
        self.training = training
        self.duel_ui = duel_ui
        self.profiles = profiles
        self.results = results
        self.history = history
        self._publish_lock = asyncio.Lock()

    async def handle(self, interaction: discord.Interaction, action: str) -> None:
        bot_user = self.client.user
        if (interaction.guild_id is None or interaction.message is None or bot_user is None
                or interaction.message.author.id != bot_user.id):
            await interaction.response.send_message("Ce bouton doit être utilisé depuis le panneau Motus d’un serveur.", ephemeral=True)
            return
        if action == "daily":
            await open_daily(interaction, self.daily)
        elif action == "weekend":
            await open_weekend(interaction, interaction.client.weekend)
        elif action == "training":
            await training_menu(interaction, self.training)
        elif action == "duel":
            await self.duel_ui.show_menu(interaction)
        else:
            await interaction.response.send_message(view=ConsultView(self, interaction.user.id), ephemeral=True)

    async def publish(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild_id
        channel = interaction.channel_id
        if guild is None or channel is None or not _can_publish(interaction):
            await interaction.response.send_message("Il faut la permission Gérer le serveur pour publier le panneau.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            async with self._publish_lock:
                channel, message, text = await self._publish_in(guild, channel, interaction.user.id)
        except OperationalError:
            logger.exception("Écriture SQLite impossible pour le panneau Motus.")
            await interaction.edit_original_response(content="Le panneau est momentanément indisponible.")
        except discord.HTTPException:
            await interaction.edit_original_response(content="Vérifie que Motus peut envoyer des messages et intégrer des liens dans ce salon.")
        else:
            view = discord.ui.View()
            view.add_item(discord.ui.Button(label="Aller au panneau Motus", url=f"https://discord.com/channels/{guild}/{channel}/{message}"))
            await interaction.edit_original_response(content=text, view=view)

    async def _publish_in(self, guild: int, channel: int, actor: int) -> tuple[int, int, str]:
        database = self.daily.database
        async with database.connect() as connection:
            rows = await connection.execute_fetchall(
                """SELECT panel.channel_id, panel.message_id, previous.channel_id AS previous_channel,
                    previous.message_id AS previous_message
                FROM motus_panels AS panel LEFT JOIN motus_panel_replacements AS previous USING (guild_id)
                WHERE panel.guild_id = ?""", (str(guild),),
            )
        old = rows[0] if rows else None
        if old is not None and old["previous_message"] is not None:
            text = await self._remove_previous(guild, int(old["previous_channel"]), int(old["previous_message"]))
            return int(old["channel_id"]), int(old["message_id"]), text

        embed = discord.Embed(title="Motus", description=(
            "**Mot du jour** · Un nouveau mot chaque jour.\n"
            "**Défi du week-end** · Un mot bonus du samedi à 14 h au lundi à 0 h, heure de Paris.\n"
            "**Entraînement** et **Duel** · Joue en solo ou avec d’autres joueurs.\n"
            "**Consulter** · Profil, bilan privé, classements, historique, dictionnaire et règles."
        ))
        target = self.client.get_partial_messageable(channel)
        today = datetime.now(PARIS).date().isoformat()
        message = await target.send(embed=embed, view=game_panel(), allowed_mentions=discord.AllowedMentions.none())
        try:
            async with database.transaction() as connection:
                await connection.execute(
                    """INSERT INTO motus_panels (guild_id, channel_id, message_id, last_daily_date) VALUES (?, ?, ?, ?)
                    ON CONFLICT(guild_id) DO UPDATE SET channel_id = excluded.channel_id, message_id = excluded.message_id""",
                    (str(guild), str(channel), str(message.id), today),
                )
                if old is not None:
                    await connection.execute(
                        "INSERT INTO motus_panel_replacements (guild_id, channel_id, message_id) VALUES (?, ?, ?)",
                        (str(guild), old["channel_id"], old["message_id"]),
                    )
                action = "Panneau publié"
                detail = f"<#{channel}>"
                if old is not None:
                    action = "Panneau republié" if old["channel_id"] == str(channel) else "Panneau déplacé"
                    if action == "Panneau déplacé":
                        detail = f"<#{old['channel_id']}> → <#{channel}>"
                await admin_journal.record(connection, action, detail, actor_id=actor, guild_id=guild)
        except OperationalError:
            try:
                await message.delete()
            except discord.NotFound:
                pass
            except discord.HTTPException:
                logger.warning("Impossible de retirer le panneau non enregistré dans le salon %s.", channel)
            raise
        if old is None:
            return channel, message.id, "Panneau publié. Épingle-le dans le salon pour le retrouver facilement."
        text = await self._remove_previous(guild, int(old["channel_id"]), int(old["message_id"]))
        return channel, message.id, text

    async def _remove_previous(self, guild: int, channel: int, message: int) -> str:
        old = self.client.get_partial_messageable(channel).get_partial_message(message)
        try:
            await old.delete()
        except discord.NotFound:
            pass
        except discord.HTTPException:
            return (
                "Le nouveau panneau est publié. Pour terminer le remplacement, vérifie que Motus a accès à l’ancien salon "
                "puis relance **Publier le panneau**."
            )
        async with self.daily.database.transaction() as connection:
            await connection.execute("DELETE FROM motus_panel_replacements WHERE guild_id = ?", (str(guild),))
        return "Panneau remplacé. Pense à épingler le nouveau message."

    async def sync_daily_announcements(self, now: datetime) -> None:
        day = now.astimezone(PARIS).date()
        today = day.isoformat()
        database = self.daily.database
        async with self._publish_lock:
            async with database.connect() as connection:
                panels = await connection.execute_fetchall(
                    """SELECT guild_id, channel_id FROM motus_panels
                    WHERE last_daily_date IS NULL OR last_daily_date < ?""",
                    (today,),
                )
            for panel in panels:
                channel_id = int(panel["channel_id"])
                view = discord.ui.View(timeout=None)
                view.add_item(MotusPanelButton("daily"))
                embed = discord.Embed(
                    title=f"Mot du jour · {day:%d/%m/%Y}",
                    description="Un nouveau mot est disponible ! Clique pour ouvrir ta grille et jouer.",
                )
                try:
                    await self.client.get_partial_messageable(channel_id).send(
                        embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none(),
                        nonce=f"q{channel_id:x}:{day.toordinal():x}",
                    )
                except discord.HTTPException as error:
                    logger.warning("Impossible de publier le mot du jour dans le salon %s (%s).", channel_id, error.status)
                    await announcement_health.failed(database, "daily", channel_id, today, error.status)
                    continue
                async with database.transaction() as connection:
                    await connection.execute(
                        "UPDATE motus_panels SET last_daily_date = ? WHERE guild_id = ?",
                        (today, panel["guild_id"]),
                    )
                    await announcement_health.recovered(connection, "daily", channel_id, today)


class ConsultView(discord.ui.View):
    def __init__(self, ui: PanelDiscord, owner: int) -> None:
        super().__init__(timeout=900)
        self.ui = ui
        self.owner = owner

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @discord.ui.select(placeholder="Que veux-tu consulter ?", options=[
        discord.SelectOption(label="Profil", value="profile"), discord.SelectOption(label="Bilan de la semaine", value="summary"),
        discord.SelectOption(label="Résultats", value="results"),
        discord.SelectOption(label="Classement", value="ranking"),
        discord.SelectOption(label="Classement hebdomadaire", value="weekly_ranking"),
        discord.SelectOption(label="Historique", value="history"), discord.SelectOption(label="Règles", value="rules"),
        discord.SelectOption(label="Dictionnaire", value="dictionary"),
        discord.SelectOption(label="Proposer un mot", value="propose_word"),
    ])
    async def select(self, interaction: discord.Interaction, menu: discord.ui.Select) -> None:
        action = menu.values[0] if menu.values else None
        if action == "profile":
            await show_profile(interaction, self.ui.profiles, self.ui.training, self.ui.duel_ui.service, selector=True)
        elif action == "summary":
            await show_summary(interaction, interaction.client.weekly_summary)
        elif action == "results":
            await show_daily_results(interaction, self.ui.results)
        elif action == "ranking":
            await show_ranking(interaction, self.ui.results)
        elif action == "weekly_ranking":
            await show_weekly_ranking(interaction, self.ui.results)
        elif action == "history":
            await show_history(interaction, self.ui.history)
        elif action == "rules":
            await _show_rules(interaction)
        elif action == "dictionary":
            await interaction.response.send_modal(DictionarySearch(self.ui.daily.lexicon))
        elif action == "propose_word":
            await interaction.response.send_modal(WordProposal(interaction.client.word_votes))
        else:
            await interaction.response.send_message("Choisis une option dans le menu.", ephemeral=True)


class PublishPanelView(discord.ui.View):
    def __init__(self, ui: PanelDiscord, owner: int) -> None:
        super().__init__(timeout=900)
        self.ui = ui
        self.owner = owner

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @discord.ui.button(label="Publier le panneau", style=discord.ButtonStyle.primary)
    async def publish(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.ui.publish(interaction)


def _can_publish(interaction: discord.Interaction) -> bool:
    return interaction.permissions.manage_guild or interaction.permissions.administrator


def help_command(ui: PanelDiscord) -> app_commands.Command:
    @app_commands.command(name="aide", description="Affiche l’aide de Motus.")
    @app_commands.guild_only()
    async def aide(interaction: discord.Interaction) -> None:
        can_publish = _can_publish(interaction)
        view = PublishPanelView(ui, interaction.user.id) if can_publish else discord.utils.MISSING
        text = (
            "**Jouer à Motus** · `/motus` pour le Mot du jour, `/weekend` pour le défi du samedi, "
            "`/entrainement` pour jouer en solo et `/duel creer` pour inviter d’autres joueurs.\n"
            "**Consulter** · `/profil` pour tes stats et ton **Bilan de la semaine**, `/resultats` et `/historique` "
            "pour revoir les grilles, `/classement` et `/classement_hebdo` pour les scores, "
            "`/dictionnaire` pour chercher des mots.\n"
            "**Régler tes grilles de duel** · `/duel partage` pour choisir ce que les autres peuvent voir après tes duels.\n"
            "**Dictionnaire** · `/proposer_mot` pour soumettre un ajout et `/votes_mots` pour retrouver les votes.\n"
            "**Règles et retours** · `/regles`, `/suggestion` et `/signalement`."
        )
        if can_publish:
            text += "\n\n**Publier le panneau** installe le panneau dans ce salon et remplace celui déjà publié sur le serveur."
        await interaction.response.send_message(
            text, ephemeral=True, view=view,
        )

    return aide


@app_commands.command(name="regles", description="Affiche les règles de Motus.")
@app_commands.guild_only()
async def rules_command(interaction: discord.Interaction) -> None:
    await _show_rules(interaction)


async def _show_rules(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(_RULES, ephemeral=True)
