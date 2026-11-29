from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from motus.admin_discord import admin_commands
from motus.database import Database
from motus.feedback_discord import feedback_commands


def make_interaction():
    interaction = Mock(spec=discord.Interaction)
    interaction.response = Mock(spec=discord.InteractionResponse)
    interaction.client = Mock(spec=discord.Client)
    interaction.created_at = datetime(2026, 11, 29, 12, tzinfo=UTC)
    interaction.id = 12345
    interaction.user = SimpleNamespace(id=123, display_name="Camille")
    interaction.guild = SimpleNamespace(name="Serveur de jeu")
    interaction.guild_id = 456
    interaction.channel_id = 789
    return interaction


@pytest.mark.asyncio
@pytest.mark.parametrize(("index", "label"), [(0, "Suggestion"), (1, "Signalement")])
async def test_feedback_sends_the_form_to_staff_and_replies_privately(index, label):
    command = feedback_commands(1000)[index]
    opened = make_interaction()
    await command.callback(opened)
    modal = opened.response.send_modal.await_args.args[0]
    modal.subject._value = " Une grille "
    modal.details._value = " Un exemple de retour @everyone "

    submission = make_interaction()
    channel = Mock(spec=discord.PartialMessageable)
    channel.send.return_value = SimpleNamespace(id=7654)
    submission.client.get_partial_messageable.return_value = channel
    await modal.on_submit(submission)

    submission.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    submission.client.get_partial_messageable.assert_called_once_with(1000)
    payload = channel.send.await_args.kwargs
    assert payload["embed"].title == f"{label} · Une grille"
    assert payload["embed"].description == "Un exemple de retour @everyone"
    assert payload["embed"].fields[0].value == "Camille · `123`"
    assert "Serveur de jeu · Serveur `456` · Salon `789`" in payload["embed"].fields[1].value
    assert not (payload["allowed_mentions"].everyone or payload["allowed_mentions"].users or payload["allowed_mentions"].roles)
    submission.edit_original_response.assert_awaited_once_with(
        content="Ton message a été transmis à l’équipe Motus. Référence `7654`.",
    )


@pytest.mark.asyncio
async def test_feedback_needs_a_destination_and_only_confirms_a_successful_delivery():
    opened = make_interaction()
    await feedback_commands(None)[0].callback(opened)
    opened.response.send_modal.assert_not_awaited()
    opened.response.send_message.assert_awaited_once_with(
        "La réception des messages n’est pas encore configurée.", ephemeral=True,
    )

    await feedback_commands(1000)[1].callback(opened)
    modal = opened.response.send_modal.await_args.args[0]
    modal.subject._value = " "
    modal.details._value = "La grille reste vide."
    submission = make_interaction()
    await modal.on_submit(submission)
    submission.response.send_message.assert_awaited_once()
    submission.client.get_partial_messageable.assert_not_called()

    modal.subject._value = "Grille"
    submission = make_interaction()
    channel = Mock(spec=discord.PartialMessageable)
    channel.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Interdit"), "")
    submission.client.get_partial_messageable.return_value = channel
    await modal.on_submit(submission)
    submission.edit_original_response.assert_awaited_once_with(
        content="Impossible de transmettre ton message pour le moment. Réessaie plus tard.",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "label", "other"), [
    ("suggestions", "Suggestion", "Signalement"),
    ("signalements", "Signalement", "Suggestion"),
])
async def test_admin_feedback_reads_only_matching_bot_messages_and_paginates(tmp_path, name, label, other):
    database = Database(tmp_path / "motus.db")
    command = admin_commands(database, 456, 123, AsyncMock(), feedback_channel_id=1000).get_command(name)
    interaction = make_interaction()
    client = interaction.client
    client.user = discord.Object(id=1010)
    channel = Mock(spec=discord.TextChannel)
    client.fetch_channel.return_value = channel
    messages = []
    for index, category, author in [(9, label, 1), (8, other, 1010), *((i, label, 1010) for i in range(7, 0, -1))]:
        messages.append(SimpleNamespace(
            id=index, author=discord.Object(id=author), created_at=interaction.created_at,
            jump_url=f"https://discord.com/channels/456/1000/{index}",
            embeds=[discord.Embed(title=f"{category} · Retour {index}", description="Un aperçu du retour")],
        ))

    async def history(*, limit, before):
        for message in messages:
            if before is None or message.id < before.id:
                yield message

    channel.history.side_effect = history
    await command.callback(interaction)

    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    client.fetch_channel.assert_awaited_once_with(1000)
    response = interaction.edit_original_response.await_args.kwargs
    assert [field.name for field in response["embed"].fields] == [f"Retour {index}" for index in range(7, 2, -1)]
    assert "https://discord.com/channels/456/1000/7" in response["embed"].fields[0].value

    next_page = make_interaction()
    next_page.client = client
    view = response["view"]
    await view.older.callback(next_page)
    assert channel.history.call_args.kwargs["before"].id == 3
    response = next_page.edit_original_response.await_args.kwargs
    assert [field.name for field in response["embed"].fields] == ["Retour 2", "Retour 1"]
    assert response["view"] is None


@pytest.mark.asyncio
async def test_admin_feedback_does_not_read_history_for_an_unauthorized_caller(tmp_path):
    database = Database(tmp_path / "motus.db")
    commands = admin_commands(database, 456, 123, AsyncMock(), feedback_channel_id=1000)
    for name in ("suggestions", "signalements"):
        interaction = make_interaction()
        interaction.guild_id = 999
        await commands.get_command(name).callback(interaction)
        interaction.response.send_message.assert_awaited_once_with(
            "Cette commande est réservée au compte d’administration.", ephemeral=True,
        )
        interaction.client.fetch_channel.assert_not_awaited()
