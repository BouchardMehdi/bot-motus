from unittest.mock import AsyncMock, Mock, call

import discord
import pytest

from motus.bot import MotusBot
from motus.config import ConfigurationError, Settings
from motus.daily import DailyService
from motus.database import Database
from motus.duel import DuelService
from motus.lexicon import Lexicon
from motus.training import TrainingService


@pytest.fixture
def daily_service(tmp_path):
    daily = Mock(spec=DailyService)
    daily.database = Database(tmp_path / "motus.db")
    daily.lexicon = Lexicon([])
    return daily


@pytest.mark.parametrize("token", ["", "remplace_par_ton_token"])
def test_invalid_token_fails_without_discord(monkeypatch, token):
    monkeypatch.setenv("DISCORD_TOKEN", token)

    with pytest.raises(ConfigurationError, match="DISCORD_TOKEN"):
        Settings.from_environment()


def test_environment_settings_keep_token_out_of_repr(monkeypatch):
    monkeypatch.setenv("DISCORD_TOKEN", "token-fictif")
    monkeypatch.setenv("DISCORD_TEST_GUILD_ID", "123456789012345678")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("DISCORD_FEEDBACK_CHANNEL_ID", "987654321098765432")

    settings = Settings.from_environment()

    assert settings.token == "token-fictif"
    assert "token-fictif" not in repr(settings)
    assert settings.test_guild_id == 123456789012345678
    assert settings.log_level == "DEBUG"
    assert settings.feedback_channel_id == 987654321098765432


def test_admin_configuration_requires_both_discord_ids(monkeypatch):
    monkeypatch.setenv("DISCORD_TOKEN", "token-fictif")
    monkeypatch.setenv("DISCORD_ADMIN_GUILD_ID", "10")
    monkeypatch.setenv("DISCORD_ADMIN_USER_ID", "")

    with pytest.raises(ConfigurationError, match="ensemble"):
        Settings.from_environment()

    monkeypatch.setenv("DISCORD_ADMIN_USER_ID", "invalide")
    with pytest.raises(ConfigurationError, match="DISCORD_ADMIN_USER_ID"):
        Settings.from_environment()

    monkeypatch.setenv("DISCORD_ADMIN_USER_ID", "100")
    settings = Settings.from_environment()
    assert (settings.admin_guild_id, settings.admin_user_id) == (10, 100)


@pytest.mark.asyncio
@pytest.mark.parametrize("guild_id", [None, 123456789012345678])
async def test_command_sync(monkeypatch, guild_id, daily_service):
    async with MotusBot(daily_service, guild_id, training=Mock(spec=TrainingService), duels=Mock(spec=DuelService)) as bot:
        sync = AsyncMock(return_value=[])
        monkeypatch.setattr(bot.tree, "sync", sync)

        await bot.setup_hook()

        guild = discord.Object(id=guild_id) if guild_id is not None else None
        sync.assert_awaited_once_with(guild=guild)
        commands = {command.name for command in bot.tree.get_commands(guild=guild)}
        assert {"aide", "regles", "motus", "profil", "resultats", "classement", "classement_hebdo",
                "historique", "entrainement", "duel", "weekend", "classement_weekend", "suggestion", "signalement"} <= commands
        assert not bot.intents.message_content


@pytest.mark.asyncio
@pytest.mark.parametrize("test_guild_id", [None, 10, 20])
async def test_admin_sync_only_targets_the_configured_guild(monkeypatch, daily_service, test_guild_id):
    async with MotusBot(
        daily_service, test_guild_id, training=Mock(spec=TrainingService), duels=Mock(spec=DuelService),
        admin_guild_id=10, admin_user_id=100,
    ) as bot:
        sync = AsyncMock(return_value=[])
        monkeypatch.setattr(bot.tree, "sync", sync)
        await bot.setup_hook()

        test_guild = discord.Object(id=test_guild_id) if test_guild_id is not None else None
        admin_guild = discord.Object(id=10)
        expected = [call(guild=test_guild)]
        if test_guild != admin_guild:
            expected.append(call(guild=admin_guild))
        assert sync.await_args_list == expected
        assert bot.tree.get_command("admin") is None
        admin = bot.tree.get_command("admin", guild=admin_guild)
        assert {"suggestions", "signalements"} <= {command.name for command in admin.commands}
        assert bot.tree.get_command("admin", guild=discord.Object(id=20)) is None


@pytest.mark.asyncio
async def test_help_replies_privately(daily_service):
    async with MotusBot(daily_service, training=Mock(spec=TrainingService), duels=Mock(spec=DuelService)) as bot:
        interaction = Mock(spec=discord.Interaction)
        interaction.response = Mock(spec=discord.InteractionResponse)
        command = bot.tree.get_command("aide")

        await command.callback(interaction)

        interaction.response.send_message.assert_awaited_once()
        args, kwargs = interaction.response.send_message.await_args
        assert "Motus" in args[0]
        assert "`/motus`" in args[0]
        assert "`/profil`" in args[0]
        assert "`/resultats`" in args[0]
        assert "`/historique`" in args[0]
        assert "`/entrainement`" in args[0]
        assert "`/duel creer`" in args[0]
        assert kwargs["ephemeral"] is True
