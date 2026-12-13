import logging
from datetime import UTC, datetime

import discord
from aiosqlite import OperationalError
from discord import app_commands
from discord.ext import tasks

from .admin_discord import admin_commands, publish_maintenance_announcements
from .daily import DailyGameError, DailyService
from .daily_discord import daily_command
from .dictionary_discord import dictionary_command
from .duel import DuelService
from .duel_discord import DuelButton, DuelDiscord, duel_commands
from .feedback_discord import feedback_commands
from .grid_tiles import GridTiles
from .history import HistoryService
from .history_discord import history_command
from .panel_discord import MotusPanelButton, PanelDiscord, help_command, rules_command
from .profile import ProfileService
from .profile_discord import profile_command
from .ranking_discord import DailyRankingPosts, PublicRankingButton, ranking_command
from .results import ResultsService
from .results_discord import results_command
from .training import TrainingService
from .training_discord import training_command
from .weekend import WeekendError, WeekendService
from .weekend_discord import WeekendButton, announce_weekend, weekend_command
from .weekend_ranking_discord import WeekendRankingPosts, weekend_ranking_command
from .weekly import WeeklySummaryService
from .weekly_ranking_discord import PublicWeeklyRankingButton, WeeklyRankingPosts, weekly_ranking_command
from .weekly_summary_discord import send_weekly_summaries
from .word_votes import WordVotes
from .word_votes_discord import PublicWordVoteButton, propose_word_command, publish_word_votes, word_votes_command

logger = logging.getLogger(__name__)


class MotusBot(discord.Client):
    def __init__(
        self, daily: DailyService, test_guild_id: int | None = None, *, training: TrainingService, duels: DuelService,
        admin_guild_id: int | None = None, admin_user_id: int | None = None,
        feedback_channel_id: int | None = None,
    ) -> None:
        super().__init__(intents=discord.Intents(guilds=True))
        self.tree = app_commands.CommandTree(self)
        self.database = daily.database
        self.word_votes = WordVotes(daily)
        self.weekend = WeekendService(daily, daily.lexicon)
        self.weekly_summary = WeeklySummaryService(daily.database)
        self.grid_tiles = GridTiles()
        self.test_guild = discord.Object(id=test_guild_id) if test_guild_id else None
        self.admin_guild = None
        if admin_guild_id is not None and admin_user_id is not None:
            self.admin_guild = discord.Object(id=admin_guild_id)
            commands = admin_commands(
                self.database, admin_guild_id, admin_user_id, self.close, feedback_channel_id=feedback_channel_id,
            )
            self.tree.add_command(commands, guild=self.admin_guild)
        self.duel_ui = DuelDiscord(self, duels)
        results = ResultsService(daily)
        self.ranking_posts = DailyRankingPosts(self, daily.database, results)
        self.weekend_ranking_posts = WeekendRankingPosts(self, daily.database)
        self.weekly_ranking_posts = WeeklyRankingPosts(self, daily.database, results)
        history = HistoryService(daily.database, results, training, duels)
        profiles = ProfileService(daily.database)
        self.panel_ui = PanelDiscord(self, daily, training, self.duel_ui, profiles, results, history)
        self.tree.add_command(help_command(self.panel_ui))
        self.tree.add_command(rules_command)
        self.tree.add_command(daily_command(daily))
        self.tree.add_command(dictionary_command(daily.lexicon))
        self.tree.add_command(profile_command(profiles, training, duels))
        self.tree.add_command(results_command(results))
        self.tree.add_command(ranking_command(results))
        self.tree.add_command(weekly_ranking_command(results))
        self.tree.add_command(history_command(history))
        self.tree.add_command(training_command(training))
        self.tree.add_command(duel_commands(self.duel_ui))
        self.tree.add_command(word_votes_command(self.word_votes))
        self.tree.add_command(propose_word_command(self.word_votes))
        self.tree.add_command(weekend_command(self.weekend))
        self.tree.add_command(weekend_ranking_command(self.database))
        for command in feedback_commands(feedback_channel_id):
            self.tree.add_command(command)

    async def setup_hook(self) -> None:
        self.add_dynamic_items(DuelButton, MotusPanelButton, PublicRankingButton, PublicWeeklyRankingButton, WeekendButton)
        self.add_dynamic_items(PublicWordVoteButton)
        if self.application_id is not None:
            try:
                self.grid_tiles = GridTiles(await self.fetch_application_emojis())
            except discord.HTTPException:
                logger.warning("Impossible de charger les emojis des grilles. Le rendu texte est disponible.")
        if self.test_guild is not None:
            self.tree.copy_global_to(guild=self.test_guild)

        commands = await self.tree.sync(guild=self.test_guild)
        scope = f"serveur de test {self.test_guild.id}" if self.test_guild else "portée globale"
        logger.info("Commandes Discord synchronisées (%s, %d).", scope, len(commands))
        if self.admin_guild is not None and self.admin_guild != self.test_guild:
            await self.tree.sync(guild=self.admin_guild)

    async def on_ready(self) -> None:
        logger.info("Motus est connecté à Discord.")
        if not self._duel_updates.is_running():
            self._duel_updates.start()
        if not self._daily_announcements.is_running():
            self._daily_announcements.start()
        if not self._ranking_updates.is_running():
            self._ranking_updates.start()
        if not self._weekly_ranking_announcements.is_running():
            self._weekly_ranking_announcements.start()
        if not self._maintenance_announcements.is_running():
            self._maintenance_announcements.start()
        if not self._weekend_and_summary.is_running():
            self._weekend_and_summary.start()
        if not self._word_vote_updates.is_running():
            self._word_vote_updates.start()

    @tasks.loop(seconds=10)
    async def _word_vote_updates(self) -> None:
        try:
            await publish_word_votes(self, self.word_votes)
        except OperationalError:
            logger.exception("Impossible de synchroniser les votes du dictionnaire avec SQLite.")

    @tasks.loop(seconds=10)
    async def _maintenance_announcements(self) -> None:
        try:
            await publish_maintenance_announcements(self, self.database)
        except OperationalError:
            logger.exception("Impossible de synchroniser les annonces de maintenance avec SQLite.")

    @tasks.loop(seconds=3)
    async def _ranking_updates(self) -> None:
        now = datetime.now(UTC)
        for publisher in (self.ranking_posts, self.weekend_ranking_posts):
            try:
                await publisher.sync(now)
            except OperationalError:
                logger.exception("Impossible de synchroniser les classements publics avec SQLite.")

    @tasks.loop(minutes=1)
    async def _daily_announcements(self) -> None:
        try:
            await self.panel_ui.sync_daily_announcements(datetime.now(UTC))
        except OperationalError:
            logger.exception("Impossible de synchroniser les annonces du mot du jour avec SQLite.")

    @tasks.loop(minutes=1)
    async def _weekly_ranking_announcements(self) -> None:
        try:
            await self.weekly_ranking_posts.sync(datetime.now(UTC))
        except OperationalError:
            logger.exception("Impossible de synchroniser les annonces du classement hebdomadaire avec SQLite.")

    @tasks.loop(seconds=3)
    async def _duel_updates(self) -> None:
        try:
            await self.duel_ui.sync_panels()
            await self.duel_ui.sync_announcements()
            await self.duel_ui.sync_grids()
        except OperationalError:
            logger.exception("Impossible de synchroniser les salons de duel avec SQLite.")

    @tasks.loop(minutes=1)
    async def _weekend_and_summary(self) -> None:
        try:
            await announce_weekend(self, self.database, self.weekend)
        except (WeekendError, DailyGameError) as error:
            logger.warning("%s", error)
        except OperationalError:
            logger.exception("Impossible de synchroniser les annonces du défi du week-end.")
        try:
            await send_weekly_summaries(self, self.weekly_summary, datetime.now(UTC))
        except OperationalError:
            logger.exception("Impossible de synchroniser les bilans personnels.")

    async def close(self) -> None:
        self._word_vote_updates.cancel()
        self._duel_updates.cancel()
        self._daily_announcements.cancel()
        self._ranking_updates.cancel()
        self._weekly_ranking_announcements.cancel()
        self._maintenance_announcements.cancel()
        self._weekend_and_summary.cancel()
        await super().close()
