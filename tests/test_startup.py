from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.bot import MotusBot
from motus.config import ConfigurationError, Settings
from motus.daily import DailyService
from motus.database import Database
from motus.duel import DuelService
from motus.training import TrainingService


@pytest.fixture
def daily_service(tmp_path):
    daily = Mock(spec=DailyService)
    daily.database = Database(tmp_path / "motus.db")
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

    settings = Settings.from_environment()

    assert settings.token == "token-fictif"
    assert "token-fictif" not in repr(settings)
    assert settings.test_guild_id == 123456789012345678
    assert settings.log_level == "DEBUG"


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
                "historique", "entrainement", "duel"} <= commands
        assert not bot.intents.message_content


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
