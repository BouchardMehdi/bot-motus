"""Panneau de jeu permanent dans un salon Discord."""

import asyncio
import logging
from datetime import datetime
from re import Match

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily import PARIS, DailyService
from .daily_discord import check_owner, open_daily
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
from .weekly_ranking_discord import show_weekly_ranking

logger = logging.getLogger(__name__)
_BUTTONS = {"daily": "Mot du jour", "training": "Entraînement", "duel": "Duel", "consult": "Consulter"}
_RULES = (
    "**Mot du jour** · Trouve un mot de 5 lettres en 7 essais. Les accents sont facultatifs et toutes les difficultés sont possibles. "
    "Les pluriels et les féminins sont acceptés. Les verbes à l’infinitif sont admis ainsi que les mots qui ont un autre usage autorisé. "
    "Les noms propres, les sigles et les abréviations sont exclus. "
    "Œ compte comme OE et Æ comme AE. Un mot invalide ne consomme aucun essai. Le mot change à minuit, heure de Paris.\n"
    "🟩 Bien placée · 🟨 Présente ailleurs · ⬛ Absente ou en trop\n\n"
    "**Entraînement** · Joue en solo avec tes propres réglages.\n"
    "**Duel** · Cherche le même mot que les autres joueurs avant la fin du chrono. "
    "Entre deux réussites, le plus petit nombre d’essais l’emporte, puis le premier à avoir trouvé."
)


class MotusPanelButton(discord.ui.DynamicItem[discord.ui.Button], template=r"motus:panel:(?P<action>daily|training|duel|consult)"):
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
                channel, message, created = await self._publish_in(guild, channel)
        except OperationalError:
            logger.exception("Écriture SQLite impossible pour le panneau Motus.")
            await interaction.edit_original_response(content="Le panneau est momentanément indisponible.")
        except discord.HTTPException:
            await interaction.edit_original_response(content="Vérifie que Motus peut envoyer des messages et intégrer des liens dans ce salon.")
        else:
            view = discord.ui.View()
            view.add_item(discord.ui.Button(label="Aller au panneau Motus", url=f"https://discord.com/channels/{guild}/{channel}/{message}"))
            text = "Panneau publié. Épingle-le dans le salon pour le retrouver facilement." if created else "Le panneau Motus est déjà publié."
            await interaction.edit_original_response(content=text, view=view)

    async def _publish_in(self, guild: int, channel: int) -> tuple[int, int, bool]:
        database = self.daily.database
        async with database.connect() as connection:
            rows = await connection.execute_fetchall("SELECT channel_id, message_id FROM motus_panels WHERE guild_id = ?", (str(guild),))
        if rows:
            old_channel, old_message = int(rows[0]["channel_id"]), int(rows[0]["message_id"])
            try:
                await self.client.get_partial_messageable(old_channel).fetch_message(old_message)
            except discord.NotFound:
                pass
            except discord.Forbidden:
                return old_channel, old_message, False
            else:
                return old_channel, old_message, False

        embed = discord.Embed(title="Motus", description="Choisis un mode pour jouer, ou consulte tes résultats.")
        target = self.client.get_partial_messageable(channel)
        today = datetime.now(PARIS).date().isoformat()
        message = await target.send(embed=embed, view=game_panel(), allowed_mentions=discord.AllowedMentions.none())
        try:
            async with database.transaction() as connection:
                await connection.execute(
                    """INSERT INTO motus_panels (guild_id, channel_id, message_id, last_daily_date) VALUES (?, ?, ?, ?)
                    ON CONFLICT(guild_id) DO UPDATE SET channel_id = excluded.channel_id,
                        message_id = excluded.message_id, last_daily_date = excluded.last_daily_date""",
                    (str(guild), str(channel), str(message.id), today),
                )
        except OperationalError:
            await message.delete()
            raise
        return channel, message.id, True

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
                    continue
                async with database.transaction() as connection:
                    await connection.execute(
                        "UPDATE motus_panels SET last_daily_date = ? WHERE guild_id = ?",
                        (today, panel["guild_id"]),
                    )


class ConsultView(discord.ui.View):
    def __init__(self, ui: PanelDiscord, owner: int) -> None:
        super().__init__(timeout=900)
        self.ui = ui
        self.owner = owner

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @discord.ui.select(placeholder="Que veux-tu consulter ?", options=[
        discord.SelectOption(label="Profil", value="profile"), discord.SelectOption(label="Résultats", value="results"),
        discord.SelectOption(label="Classement", value="ranking"),
        discord.SelectOption(label="Classement hebdomadaire", value="weekly_ranking"),
        discord.SelectOption(label="Historique", value="history"), discord.SelectOption(label="Règles", value="rules"),
    ])
    async def select(self, interaction: discord.Interaction, menu: discord.ui.Select) -> None:
        action = menu.values[0] if menu.values else None
        if action == "profile":
            await show_profile(interaction, self.ui.profiles, self.ui.training, self.ui.duel_ui.service, selector=True)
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
        view = PublishPanelView(ui, interaction.user.id) if _can_publish(interaction) else discord.utils.MISSING
        await interaction.response.send_message(
            "Bienvenue sur **Motus** ! Ouvre le panneau Motus du serveur pour jouer avec les boutons.\n"
            "Raccourcis · `/motus` · `/weekend` · `/entrainement` · `/duel creer` · `/profil` · `/resultats` · `/classement` · "
            "`/classement_hebdo` · `/historique` · `/regles`\n"
            "Une idée ou un problème avec le bot ? Utilise `/suggestion` ou `/signalement`.",
            ephemeral=True, view=view,
        )

    return aide


@app_commands.command(name="regles", description="Affiche les règles de Motus.")
@app_commands.guild_only()
async def rules_command(interaction: discord.Interaction) -> None:
    await _show_rules(interaction)


async def _show_rules(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(_RULES, ephemeral=True)
