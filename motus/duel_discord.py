"""Salons publics persistants et interfaces privées des duels."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from re import Match

import discord
from aiosqlite import OperationalError
from discord import app_commands

from .daily_discord import check_owner
from .grid_discord import NEWER_ATTEMPTS, OLDER_ATTEMPTS, GameView, attempt_page_footer, attempt_text, game_card, keyboard_text
from .grid_tiles import GridTiles, tiles_for
from .duel import DuelEntry, DuelError, DuelGrid, DuelOptions, DuelPanel, DuelService, DuelStatus
from .game import GameRules, GameStatus, InvalidWordError
from .training import PAGE_SIZE, Difficulty, TrainingError, TrainingOptions
from .word_votes_discord import ReportWordButton

logger = logging.getLogger(__name__)
_DATABASE_ERROR = "Le duel est momentanément indisponible. Réessaie dans un instant."
_STATE = {
    DuelStatus.WAITING: "Salon d’attente", DuelStatus.RUNNING: "En cours", DuelStatus.FINISHED: "Terminé",
    DuelStatus.CANCELLED: "Annulé", DuelStatus.EXPIRED: "Salon expiré",
}
_PLAYER = {
    GameStatus.IN_PROGRESS: "En jeu", GameStatus.WON: "Réussite", GameStatus.LOST: "Échec",
    GameStatus.ABANDONED: "Abandon", GameStatus.EXPIRED: "Temps écoulé",
}
_BUTTONS = {
    "join": "Rejoindre", "leave": "Quitter", "config": "Configurer", "start": "Lancer la partie",
    "cancel": "Annuler", "play": "Ouvrir ma grille", "results": "Voir les grilles", "rematch": "Revanche",
}
_ACK = {
    "join": "Tu es inscrit. Ta grille apparaîtra ici au lancement du duel.", "leave": "Tu as quitté le salon.",
    "cancel": "Le salon a été annulé.",
}


def panel_embed(panel: DuelPanel) -> discord.Embed:
    text = [f"**{_STATE[panel.status]}** · Créateur <@{panel.owner_id}>"]
    if panel.status is DuelStatus.WAITING:
        text.append(f"{len(panel.players)}/{panel.options.capacity} joueurs · Expire {discord.utils.format_dt(panel.expires_at, 'R')}")
        if panel.rematch_of is not None:
            text.append(f"Revanche du duel #{panel.rematch_of} · Les anciens participants peuvent confirmer leur place.")
        text.append("En rejoignant, ta grille s’affichera ici au lancement, visible uniquement par toi.")
    if panel.status is DuelStatus.RUNNING:
        text.append(f"Fin {discord.utils.format_dt(panel.expires_at, 'R')}")
        text.append("Pour ouvrir ou retrouver ta grille, clique sur **Ouvrir ma grille**.")
    if panel.status is DuelStatus.FINISHED:
        if panel.time_elapsed:
            text.append("⏱️ Temps écoulé.")
        if panel.solution is not None:
            text.append(f"Mot à trouver · **{panel.solution.upper()}**")
        if not any(player.status is GameStatus.WON for player in panel.players):
            text.append("Personne n’a trouvé le mot.")

    text.append("")
    for player in panel.players:
        name = f"<@{player.user_id}>"
        if panel.status is DuelStatus.FINISHED:
            medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(player.rank, "") if player.status is GameStatus.WON else ""
            result = f"{medal} **{player.rank}.** {name} · {_PLAYER[player.status]} · {player.count} essais"
            if player.status is GameStatus.WON and player.finished_at is not None and panel.started_at is not None:
                seconds = (player.finished_at - panel.started_at).total_seconds()
                result += f" · {seconds:.2f} s".replace(".", ",")
            elif player.status is not GameStatus.WON:
                result += f" · {player.best_correct} 🟩 {player.best_present} 🟨"
            text.append(result)
        else:
            status = f" · {_PLAYER[player.status]}" if panel.status is DuelStatus.RUNNING else ""
            text.append(f"{name}{status}")

    embed = discord.Embed(title=f"Duel Motus #{panel.number}", description="\n".join(text))
    embed.add_field(name="Réglages", value=options_text(panel.options), inline=False)
    return embed


def options_text(options: DuelOptions) -> str:
    words = options.words
    rules = words.rules
    limit = f"{rules.max_attempts} essais" if rules.max_attempts is not None else "Essais illimités"
    traits = [label for enabled, label in (
        (words.allow_conjugated, "conjugaisons"), (words.allow_plurals, "pluriels"),
        (words.allow_feminines, "féminins"), (words.allow_proper_nouns, "noms propres"),
    ) if enabled]
    difficulty = {Difficulty.ALL: "tous niveaux", Difficulty.COMMON: "courants", Difficulty.INTERMEDIATE: "intermédiaires"}
    accents = "ignorés" if rules.ignore_accents else "stricts"
    return (
        f"{rules.word_length} lettres · {limit} · {options.minutes} min · {difficulty[words.difficulty]}\n"
        f"Accents {accents} · Formes supplémentaires · {', '.join(traits) or 'aucune'}"
    )


class DuelButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"motus:duel:(?P<number>[0-9]{1,18}):(?P<action>join|leave|config|start|cancel|play|results|rematch)",
):
    def __init__(self, number: int, action: str) -> None:
        self.number = number
        self.action = action
        style = discord.ButtonStyle.primary if action in {"start", "play"} else discord.ButtonStyle.secondary
        super().__init__(discord.ui.Button(custom_id=f"motus:duel:{number}:{action}", label=_BUTTONS[action], style=style))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: Match[str], /) -> "DuelButton":
        return cls(int(match["number"]), match["action"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.duel_ui.public_action(interaction, self.number, self.action)


def panel_view(panel: DuelPanel) -> discord.ui.View | None:
    actions = {
        DuelStatus.WAITING: ("join", "leave", "config", "start", "cancel"),
        DuelStatus.RUNNING: ("play",), DuelStatus.FINISHED: ("results", "rematch"),
    }.get(panel.status, ())
    if not actions:
        return None
    view = discord.ui.View(timeout=None)
    for action in actions:
        if action == "config" and panel.rematch_of is not None:
            continue
        button = DuelButton(panel.number, action)
        if action == "join" and panel.rematch_of is not None:
            button.item.label = "Confirmer ma place"
        view.add_item(button)
    return view


class DuelDiscord:
    def __init__(self, client: discord.Client, service: DuelService) -> None:
        self.client = client
        self.service = service
        self._waiting_grids: dict[tuple[int, int], discord.Interaction] = {}
        self._open_grids: dict[int, tuple[discord.Interaction, DuelGrid]] = {}

    async def sync_panels(self) -> None:
        for guild, number in await self.service.pending_panels():
            panel = await self.service.panel(guild, number)
            if panel.message_id is None:
                continue
            message = self.client.get_partial_messageable(panel.channel_id).get_partial_message(panel.message_id)
            try:
                await message.edit(embed=panel_embed(panel), view=panel_view(panel), allowed_mentions=discord.AllowedMentions.none())
            except (discord.NotFound, discord.Forbidden):
                await self.service.forget_message(number, panel.message_id)
            except discord.HTTPException:
                logger.warning("Impossible de mettre à jour le salon du duel #%s.", number)
            else:
                await self.service.published(
                    number, panel.message_id, panel.revision,
                    reveal_later=panel.status is DuelStatus.FINISHED and panel.solution is None,
                )

    async def sync_grids(self) -> None:
        panels: dict[int, DuelPanel] = {}
        opening = []
        closing = []
        for key, interaction in tuple(self._waiting_grids.items()):
            if interaction.is_expired():
                self._waiting_grids.pop(key, None)
                continue
            number, user = key
            if number not in panels:
                panels[number] = await self.service.panel(interaction.guild_id, number)
            panel = panels[number]
            if self._waiting_grids.get(key) is not interaction:
                continue
            if (interaction.channel_id != panel.channel_id or panel.status not in {DuelStatus.WAITING, DuelStatus.RUNNING}
                    or all(player.user_id != user for player in panel.players)):
                self._waiting_grids.pop(key, None)
            elif panel.status is DuelStatus.RUNNING:
                opening.append((key, interaction))

        for message_id, (interaction, grid) in tuple(self._open_grids.items()):
            if interaction.is_expired():
                self._open_grids.pop(message_id, None)
                continue
            if grid.number not in panels:
                panels[grid.number] = await self.service.panel(grid.guild_id, grid.number)
            if panels[grid.number].status is DuelStatus.FINISHED:
                closing.append((message_id, interaction, grid))

        deliveries = await asyncio.gather(
            *(self._open_waiting_grid(*entry) for entry in opening),
            *(self._close_grid(*entry) for entry in closing), return_exceptions=True,
        )
        for delivery in deliveries:
            if isinstance(delivery, BaseException):
                raise delivery

    async def _open_waiting_grid(self, key: tuple[int, int], interaction: discord.Interaction) -> None:
        if self._waiting_grids.get(key) is not interaction:
            return
        try:
            await self.show_grid(interaction, key[0])
        except DuelError:
            pass
        except discord.HTTPException as error:
            if error.status >= 500 or error.status == 429:
                logger.warning("Ouverture temporairement indisponible pour une grille du duel #%s.", key[0])
                return
        if self._waiting_grids.get(key) is interaction:
            self._waiting_grids.pop(key, None)

    async def _close_grid(self, message_id: int, interaction: discord.Interaction, grid: DuelGrid) -> None:
        if self._open_grids.get(message_id) != (interaction, grid):
            return
        try:
            try:
                finished = await self.service.grid(grid.guild_id, grid.number, interaction.user.id, page=grid.page)
            except DuelError:
                view = GameView()
                view.add_card(game_card("Le duel est terminé"))
                await interaction.edit_original_response(content=None, embeds=[], attachments=[], view=view)
            else:
                await self.edit_grid(interaction, finished)
        except discord.HTTPException as error:
            if error.status >= 500 or error.status == 429:
                logger.warning("Fermeture temporairement indisponible pour une grille du duel #%s.", grid.number)
                return
        if self._open_grids.get(message_id) == (interaction, grid):
            self._open_grids.pop(message_id, None)

    async def sync_announcements(self) -> None:
        for guild, number in await self.service.pending_announcements():
            panel = await self.service.panel(guild, number)
            reason = "⏱️ Temps écoulé." if panel.time_elapsed else "🏁 Tous les joueurs ont terminé."
            channel = self.client.get_partial_messageable(panel.channel_id)
            try:
                await channel.send(
                    content=f"{reason} Le duel #{number} est terminé.", embed=panel_embed(panel), view=panel_view(panel),
                    nonce=f"d:{number}", allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException as error:
                await self.service.announcement_failed(number, panel.channel_id, error.status)
                if error.status >= 500 or error.status == 429:
                    logger.warning("Publication temporairement indisponible pour la fin du duel #%s.", number)
                else:
                    logger.warning("Impossible de publier la fin du duel #%s dans son salon.", number)
            else:
                await self.service.mark_announced(number)

    async def public_action(self, interaction: discord.Interaction, number: int, action: str) -> None:
        if action != "config":
            await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            panel = await self.service.panel(interaction.guild_id, number)
            message = interaction.message
            bot_user = self.client.user
            result_card = action in {"results", "rematch"} and message is not None and message.id != panel.message_id and (
                (bot_user is not None and message.author.id == bot_user.id)
                or (interaction.application_id is not None and message.webhook_id == interaction.application_id)
            )
            if (interaction.channel_id != panel.channel_id or message is None
                    or (message.id != panel.message_id and not result_card)):
                raise DuelError("Ce message ne correspond plus au salon du duel.")
            if action == "config":
                if panel.owner_id != interaction.user.id or panel.status is not DuelStatus.WAITING:
                    raise DuelError("Seul le créateur peut configurer un salon d’attente ouvert.")
                await interaction.response.send_modal(DuelConfigModal(self.service, panel))
                return
            if action == "play":
                await self.show_grid(interaction, number)
                return
            if action == "start":
                await self.service.start(panel.guild_id, number, interaction.user.id)
                await self.show_grid(interaction, number)
                return
            if action == "results":
                await self.show_results(interaction, panel)
                return
            if action == "rematch":
                await self.confirm_rematch(interaction, panel)
                return
            method = {"join": self.service.join, "leave": self.service.leave, "cancel": self.service.cancel}[action]
            await method(panel.guild_id, number, interaction.user.id)
            key = (number, interaction.user.id)
            if action == "leave":
                self._waiting_grids.pop(key, None)
            await interaction.edit_original_response(content=_ACK[action])
            if action == "join" and interaction.user.id != panel.owner_id:
                self._waiting_grids[key] = interaction
        except DuelError as error:
            await _reply_error(interaction, str(error))
        except OperationalError:
            logger.exception("Erreur SQLite lors d’une action du duel.")
            await _reply_error(interaction, _DATABASE_ERROR)

    async def confirm_rematch(self, interaction: discord.Interaction, original: DuelPanel) -> None:
        panel = await self.service.rematch(original.guild_id, original.number, interaction.user.id)
        if panel.message_id is None and panel.owner_id == interaction.user.id:
            try:
                await self.send_panel(interaction, panel)
            except discord.HTTPException:
                raise DuelError("Motus n’a pas pu publier la revanche. Vérifie ses permissions dans le salon.") from None
        await interaction.edit_original_response(content=f"Ta place est confirmée pour la revanche #{panel.number}.")
        if panel.owner_id != interaction.user.id:
            self._waiting_grids[panel.number, interaction.user.id] = interaction

    async def send_panel(self, interaction: discord.Interaction, panel: DuelPanel) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.abc.Messageable):
            raise DuelError("Utilise un salon où Motus peut envoyer des messages.")
        if panel.message_id is not None:
            original_channel = self.client.get_partial_messageable(panel.channel_id)
            try:
                await original_channel.fetch_message(panel.message_id)
            except discord.NotFound:
                await self.service.forget_message(panel.number, panel.message_id)
            else:
                raise DuelError("Le message du duel est toujours disponible dans son salon.")

        message = await channel.send(
            embed=panel_embed(panel), view=panel_view(panel), allowed_mentions=discord.AllowedMentions.none(),
            nonce=f"dr:{panel.number}" if panel.rematch_of is not None else None,
        )
        try:
            await self.service.attach_message(panel.guild_id, panel.number, interaction.user.id, channel.id, message.id)
        except (DuelError, OperationalError):
            await message.delete()
            raise

    async def show_grid(self, interaction: discord.Interaction, number: int) -> None:
        grid = await self.service.grid(interaction.guild_id, number, interaction.user.id)
        await self.edit_grid(interaction, grid)

    async def create_lobby(self, interaction: discord.Interaction) -> None:
        panel = await self.service.create(interaction.guild_id, interaction.channel_id, interaction.user.id)
        try:
            await self.send_panel(interaction, panel)
        except (DuelError, OperationalError, discord.HTTPException):
            try:
                await self.service.cancel(panel.guild_id, panel.number, panel.owner_id)
            except (DuelError, OperationalError):
                logger.warning("Impossible de fermer le salon du duel #%s après un échec de publication.", panel.number)
            raise
        await interaction.edit_original_response(content=f"Salon du duel #{panel.number} publié.")

    async def show_menu(self, interaction: discord.Interaction) -> None:
        async def reply() -> None:
            entries = await self.service.available_in(interaction.guild_id, interaction.channel_id, interaction.user.id)
            await interaction.edit_original_response(
                content="**Duel** · Crée un salon ou choisis un duel disponible.",
                view=DuelMenu(self, interaction.user.id, entries),
            )

        await _run_action(interaction, reply)

    async def edit_grid(self, interaction: discord.Interaction, grid: DuelGrid, *, target: int | None = None) -> None:
        message = await interaction.edit_original_response(
            content=None, embeds=[], attachments=[], view=DuelGridView(self, grid, interaction.user.id, target, tiles_for(interaction)),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        if grid.status is DuelStatus.RUNNING and target is None:
            self._open_grids[message.id] = (interaction, grid)
        else:
            self._open_grids.pop(message.id, None)

    async def show_results(self, interaction: discord.Interaction, panel: DuelPanel) -> None:
        if panel.status is not DuelStatus.FINISHED:
            raise DuelError("Les grilles seront disponibles à la fin du duel.")
        if interaction.channel_id != panel.channel_id and all(player.user_id != interaction.user.id for player in panel.players):
            raise DuelError("Consulte les résultats dans le salon du duel.")
        view = DuelResultsView(self, panel, interaction.user.id)
        await interaction.edit_original_response(embed=panel_embed(panel), view=view, allowed_mentions=discord.AllowedMentions.none())


def _config_values(options: DuelOptions) -> dict[str, str | int]:
    words = options.words
    rules = words.rules
    return {
        "lettres": rules.word_length, "essais": rules.max_attempts or 0, "minutes": options.minutes,
        "places": options.capacity, "difficulte": words.difficulty.value,
        "conjugaisons": "oui" if words.allow_conjugated else "non", "pluriels": "oui" if words.allow_plurals else "non",
        "feminins": "oui" if words.allow_feminines else "non", "noms_propres": "oui" if words.allow_proper_nouns else "non",
        "accents_stricts": "non" if rules.ignore_accents else "oui",
    }


def parse_options(text: str) -> DuelOptions:
    values: dict[str, str] = {}
    try:
        for line in text.splitlines():
            key, value = map(str.strip, line.split("=", 1))
            if key in values:
                raise ValueError
            values[key] = value.lower()
        if values.keys() != _config_values(DuelOptions()).keys():
            raise ValueError
        for key in ("conjugaisons", "pluriels", "feminins", "noms_propres", "accents_stricts"):
            if values[key] not in {"oui", "non"}:
                raise ValueError
        rules = GameRules(int(values["lettres"]), int(values["essais"]) or None, values["accents_stricts"] == "non")
        words = TrainingOptions(
            rules, Difficulty(values["difficulte"]), values["conjugaisons"] == "oui", values["pluriels"] == "oui",
            values["feminins"] == "oui", values["noms_propres"] == "oui",
        )
        return DuelOptions(words, int(values["minutes"]), int(values["places"]))
    except (DuelError, TrainingError):
        raise
    except ValueError as error:
        raise DuelError("Réglages invalides. Garde les noms des champs et modifie les valeurs après le signe =.") from error


class DuelConfigModal(discord.ui.Modal):
    def __init__(self, service: DuelService, panel: DuelPanel) -> None:
        super().__init__(title="Configurer le duel", timeout=900)
        self.service = service
        self.panel = panel
        self.settings = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=400,
            default="\n".join(f"{key}={value}" for key, value in _config_values(panel.options).items()),
        )
        self.add_item(discord.ui.Label(
            text="Réglages de la partie", component=self.settings,
            description="Essais à 0 pour illimités. Difficulté : tous, courants ou intermediaires.",
        ))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.panel.owner_id)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            options = parse_options(self.settings.value)
            await self.service.configure(self.panel.guild_id, self.panel.number, interaction.user.id, options, revision=self.panel.revision)
        except (DuelError, TrainingError) as error:
            await interaction.edit_original_response(content=str(error))
        except OperationalError:
            logger.exception("Écriture SQLite impossible pour la configuration du duel.")
            await interaction.edit_original_response(content=_DATABASE_ERROR)
        else:
            await interaction.edit_original_response(content="Réglages du duel enregistrés.")


class DuelGridView(GameView):
    actions = discord.ui.ActionRow()
    navigation = discord.ui.ActionRow()

    def __init__(
        self, ui: DuelDiscord, grid: DuelGrid, owner: int, target: int | None, emojis: GridTiles | None = None,
    ) -> None:
        super().__init__(timeout=1800)
        self.ui = ui
        self.service = ui.service
        self.grid = grid
        self.owner = owner
        self.target = target
        self.guess.disabled = (target is not None or grid.status is not DuelStatus.RUNNING
                               or grid.player.status is not GameStatus.IN_PROGRESS)
        self.abandon.disabled = self.guess.disabled
        self.older.disabled = grid.page >= grid.last_page
        self.newer.disabled = grid.page == 0
        if self.guess.disabled:
            self.actions.remove_item(self.guess)
            self.actions.remove_item(self.abandon)
        own_grid = target in (None, owner)
        if not own_grid or grid.player.sharing_configured:
            self.actions.remove_item(self.sharing)
        if own_grid and grid.status is DuelStatus.FINISHED and grid.player.status is GameStatus.WON:
            self.actions.add_item(ReportWordButton("duel", grid.number))
        if not self.actions.children:
            self.remove_item(self.actions)
        if not grid.last_page:
            self.remove_item(self.navigation)
        self.add_card(grid_card(
            grid, active=not self.guess.disabled, emojis=emojis, show_sharing=own_grid,
        ))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @actions.button(label="Proposer un mot", style=discord.ButtonStyle.primary)
    async def guess(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.guess.disabled or discord.utils.utcnow() >= self.grid.expires_at:
            await self._page(interaction, self.grid.page)
            return
        await interaction.response.send_modal(DuelGuessModal(self))

    @navigation.button(label=OLDER_ATTEMPTS)
    async def older(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._page(interaction, self.grid.page + 1)

    @navigation.button(label=NEWER_ATTEMPTS)
    async def newer(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._page(interaction, self.grid.page - 1)

    @actions.button(label="Abandonner", style=discord.ButtonStyle.danger)
    async def abandon(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        async def abandon_and_refresh() -> DuelGrid:
            await self.service.abandon(self.grid.guild_id, self.grid.number, interaction.user.id)
            return await self.service.grid(self.grid.guild_id, self.grid.number, interaction.user.id)

        await self.update(interaction, abandon_and_refresh)

    @actions.button(label="Partage de ma grille")
    async def sharing(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(view=DuelSharingView(
            self.service, self.owner, self.grid.player.share_hidden_attempts, grid_view=self,
        ))

    async def _page(self, interaction: discord.Interaction, page: int) -> None:
        await self.update(interaction, lambda: self.service.grid(
            self.grid.guild_id, self.grid.number, interaction.user.id, page=page, target=self.target,
        ))

    async def update(self, interaction: discord.Interaction, action: Callable[[], Awaitable[DuelGrid]]) -> None:
        await interaction.response.defer()
        try:
            grid = await action()
        except (DuelError, InvalidWordError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except OperationalError:
            logger.exception("Lecture ou écriture SQLite impossible pendant le duel.")
            await interaction.followup.send(_DATABASE_ERROR, ephemeral=True)
        else:
            await self.ui.edit_grid(interaction, grid, target=self.target)
            self.stop()


class DuelGuessModal(discord.ui.Modal):
    def __init__(self, view: DuelGridView) -> None:
        super().__init__(title="Proposer un mot", timeout=900)
        self.duel_view = view
        self.word = discord.ui.TextInput(max_length=32)
        self.add_item(discord.ui.Label(text=f"Ton mot de {view.grid.words.rules.word_length} lettres", component=self.word))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.duel_view.owner)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        view = self.duel_view
        await view.update(interaction, lambda: view.service.play(
            view.grid.guild_id, view.grid.number, interaction.user.id, self.word.value,
            seen=view.grid.player.count, submitted_at=interaction.created_at,
        ))


class DuelSharingView(GameView):
    choices = discord.ui.ActionRow()
    navigation = discord.ui.ActionRow()

    def __init__(
        self, service: DuelService, owner: int, hidden: int | None, *, grid_view: DuelGridView | None = None,
    ) -> None:
        super().__init__(timeout=900)
        self.service, self.owner, self.hidden, self.grid_view = service, owner, hidden, grid_view
        if grid_view is None:
            self.remove_item(self.navigation)
        self.add_card(game_card("Partage de mes grilles de duel", f"Visibilité après les duels · **{_sharing_label(hidden)}**"))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @choices.select(placeholder="Choisir la visibilité", options=[
        discord.SelectOption(label="Grille privée", value="private"),
        discord.SelectOption(label="Grille complète", value="full"),
        discord.SelectOption(label="Premiers essais masqués", value="partial"),
    ])
    async def visibility(self, interaction: discord.Interaction, menu: discord.ui.Select) -> None:
        mode = menu.values[0]
        if mode == "partial":
            await interaction.response.send_modal(DuelSharingModal(self))
        else:
            await self.save(interaction, 0 if mode == "full" else None)

    @navigation.button(label="Retour à ma grille")
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        assert self.grid_view is not None
        await self.grid_view._page(interaction, self.grid_view.grid.page)

    async def save(self, interaction: discord.Interaction, hidden: int | None) -> None:
        view = self.grid_view
        if view is None:
            await interaction.response.defer()
            try:
                await self.service.set_sharing_preference(self.owner, hidden)
            except DuelError as error:
                await interaction.followup.send(str(error), ephemeral=True)
            except OperationalError:
                logger.exception("Écriture SQLite impossible pour le partage de grilles.")
                await interaction.followup.send(_DATABASE_ERROR, ephemeral=True)
            else:
                confirmation = GameView(timeout=900)
                confirmation.add_card(game_card("Partage de mes grilles de duel", f"Préférence enregistrée · **{_sharing_label(hidden)}**"))
                await interaction.edit_original_response(view=confirmation)
                self.stop()
            return

        async def save_and_refresh() -> DuelGrid:
            grid = view.grid
            await self.service.set_sharing_preference(self.owner, hidden, first_only=True)
            return await self.service.grid(grid.guild_id, grid.number, self.owner, page=grid.page, target=view.target)

        await view.update(interaction, save_and_refresh)


class DuelSharingModal(discord.ui.Modal):
    def __init__(self, settings: DuelSharingView) -> None:
        super().__init__(title="Premiers essais masqués", timeout=900)
        self.settings = settings
        self.count = discord.ui.TextInput(max_length=16, default=str(settings.hidden or 2))
        self.add_item(discord.ui.Label(text="Nombre d’essais à masquer", component=self.count))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.settings.owner)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = self.count.value.strip()
        if not raw.isascii() or not raw.isdecimal() or int(raw) == 0:
            await interaction.response.send_message("Saisis un nombre d’essais supérieur à zéro.", ephemeral=True)
            return
        await self.settings.save(interaction, int(raw))


def _sharing_label(hidden: int | None) -> str:
    if hidden is None:
        return "Grille privée"
    if hidden == 0:
        return "Grille complète"
    return "Premier essai masqué" if hidden == 1 else f"{hidden} premiers essais masqués"


def grid_card(
    grid: DuelGrid, *, active: bool, emojis: GridTiles | None = None, played_on: date | None = None,
    show_sharing: bool = False,
) -> discord.ui.Container:
    rules = grid.words.rules
    count = grid.player.count
    progress = f"{count} essais · Illimités" if rules.max_attempts is None else f"{count}/{rules.max_attempts} essais"
    text = f"<@{grid.player.user_id}> · **{_PLAYER[grid.player.status]}** · {progress}"
    if grid.status is DuelStatus.RUNNING:
        text += f"\nFin {discord.utils.format_dt(grid.expires_at, 'R')}"
    elif grid.status is DuelStatus.FINISHED and played_on is None:
        text += "\nLe duel est terminé. Les résultats sont affichés dans le salon."
    if show_sharing:
        text += f"\nPartage après le duel · **{_sharing_label(grid.player.share_hidden_attempts)}**"
    elif any(attempt is None for attempt in grid.attempts):
        text += "\nLes cases sombres masquent les premiers essais à la demande du joueur."
    row_count = len(grid.attempts) if grid.page else min(PAGE_SIZE, rules.max_attempts or PAGE_SIZE)
    first = count - grid.page * PAGE_SIZE - len(grid.attempts) + 1
    title = f"Grille du duel #{grid.number}"
    if played_on is not None:
        title += f" · {played_on:%d/%m/%Y}"
    return game_card(
        title, text,
        grid=attempt_text(grid.attempts, rules, row_count=row_count, first=first, active=active, emojis=emojis),
        keyboard=keyboard_text(
            tuple(attempt for attempt in grid.attempts if attempt is not None), rules, grid.keyboard, emojis=emojis,
        ) if active else None,
        won=grid.player.status is GameStatus.WON,
        footer=attempt_page_footer(grid.page, grid.last_page, first, len(grid.attempts)),
    )


class DuelResultsView(discord.ui.View):
    def __init__(self, ui: DuelDiscord, panel: DuelPanel, owner: int) -> None:
        super().__init__(timeout=900)
        self.owner = owner
        menu = discord.ui.Select(placeholder="Afficher la grille d’un joueur", options=[
            discord.SelectOption(
                label=f"Joueur au rang {player.rank}", value=str(player.user_id),
                description="Grille privée" if player.share_hidden_attempts is None and player.user_id != owner
                else _PLAYER[player.status],
            )
            for player in panel.players
        ])

        async def select(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            allowed = {str(player.user_id): player.user_id for player in panel.players}
            target = allowed.get(menu.values[0]) if menu.values else None
            if target is None:
                await interaction.edit_original_response(content="Ce joueur ne figure pas dans le classement du duel.")
                return
            try:
                grid = await ui.service.grid(interaction.guild_id, panel.number, interaction.user.id, target=target)
            except DuelError as error:
                await interaction.edit_original_response(content=str(error))
            except OperationalError:
                logger.exception("Lecture SQLite impossible pour une grille de duel.")
                await interaction.edit_original_response(content=_DATABASE_ERROR)
            else:
                await ui.edit_grid(interaction, grid, target=target)

        menu.callback = select
        self.add_item(menu)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)


async def _reply_error(interaction: discord.Interaction, message: str) -> None:
    if interaction.response.is_done():
        await interaction.edit_original_response(content=message)
    else:
        await interaction.response.send_message(message, ephemeral=True)


async def _run_action(interaction: discord.Interaction, action: Callable[[], Awaitable[None]], *, ephemeral: bool = True) -> None:
    await interaction.response.defer(ephemeral=ephemeral, thinking=True)
    try:
        await action()
    except DuelError as error:
        await interaction.edit_original_response(content=str(error))
    except OperationalError:
        logger.exception("Erreur SQLite lors d’une commande de duel.")
        await interaction.edit_original_response(content=_DATABASE_ERROR)
    except discord.HTTPException:
        await interaction.edit_original_response(content="Impossible de répondre. Vérifie les permissions de Motus dans ce salon.")


class DuelMenu(discord.ui.View):
    def __init__(self, ui: DuelDiscord, owner: int, entries: tuple[DuelEntry, ...], *, page: int = 0) -> None:
        super().__init__(timeout=900)
        self.ui = ui
        self.owner = owner
        self.entries = entries
        self.page = page
        self.previous.disabled = page == 0
        self.next.disabled = (page + 1) * 25 >= len(entries)
        if len(entries) <= 25:
            self.remove_item(self.previous)
            self.remove_item(self.next)
        on_page = entries[page * 25:(page + 1) * 25]
        if on_page:
            menu = discord.ui.Select(placeholder="Choisir un duel", row=1, options=[
                discord.SelectOption(label=f"Duel #{entry.number}", value=str(entry.number), description=_STATE[entry.status])
                for entry in on_page
            ])
            candidates = {str(entry.number): entry for entry in on_page}

            async def select(interaction: discord.Interaction) -> None:
                entry = candidates.get(menu.values[0]) if menu.values else None
                if entry is None:
                    await interaction.response.send_message("Ce duel n’est plus dans le menu.", ephemeral=True)
                    return

                async def open_entry() -> None:
                    panel = await ui.service.panel(interaction.guild_id, entry.number)
                    if panel.status is not DuelStatus.WAITING:
                        await ui.show_grid(interaction, entry.number)
                    elif panel.message_id is not None and panel.channel_id == entry.channel_id:
                        view = discord.ui.View()
                        view.add_item(discord.ui.Button(label="Aller au salon d’attente", url=(
                            f"https://discord.com/channels/{panel.guild_id}/{panel.channel_id}/{panel.message_id}"
                        )))
                        await interaction.edit_original_response(content=f"Duel #{panel.number}", view=view)
                    else:
                        raise DuelError("Le message du salon d’attente est indisponible.")

                await _run_action(interaction, open_entry)

            menu.callback = select
            self.add_item(menu)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    @discord.ui.button(label="Créer un duel", style=discord.ButtonStyle.primary, row=0)
    async def create(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await _run_action(interaction, lambda: self.ui.create_lobby(interaction))

    @discord.ui.button(label="Précédent", row=2)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(view=DuelMenu(self.ui, self.owner, self.entries, page=self.page - 1))

    @discord.ui.button(label="Suivant", row=2)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(view=DuelMenu(self.ui, self.owner, self.entries, page=self.page + 1))


def duel_commands(ui: DuelDiscord) -> app_commands.Group:
    group = app_commands.Group(name="duel", description="Joue un duel multijoueur.", guild_only=True)
    service = ui.service

    @group.command(name="creer", description="Publie un salon d’attente dans ce salon Discord.")
    async def creer(interaction: discord.Interaction) -> None:
        await _run_action(interaction, lambda: ui.create_lobby(interaction))

    @group.command(name="reprendre", description="Ouvre ta grille privée pour ce duel.")
    async def reprendre(interaction: discord.Interaction, numero: int) -> None:
        await _run_action(interaction, lambda: ui.show_grid(interaction, numero))

    @group.command(name="partage", description="Règle la visibilité de tes grilles après les duels.")
    async def partage(interaction: discord.Interaction) -> None:
        owner = interaction.user.id
        try:
            hidden = await service.sharing_preference(owner)
        except OperationalError:
            logger.exception("Lecture SQLite impossible pour le partage de grilles.")
            await interaction.response.send_message(_DATABASE_ERROR, ephemeral=True)
        else:
            await interaction.response.send_message(view=DuelSharingView(service, owner, hidden), ephemeral=True)

    @group.command(name="abandonner", description="Abandonne ta partie de duel.")
    async def abandonner(interaction: discord.Interaction, numero: int) -> None:
        async def abandon_and_reply() -> None:
            await service.abandon(interaction.guild_id, numero, interaction.user.id)
            await interaction.edit_original_response(content="Tu as abandonné le duel.")

        await _run_action(interaction, abandon_and_reply)

    @group.command(name="salon", description="Republie un salon de duel si son message a disparu.")
    async def salon(interaction: discord.Interaction, numero: int) -> None:
        async def republish() -> None:
            panel = await service.panel(interaction.guild_id, numero)
            if panel.owner_id != interaction.user.id:
                raise DuelError("Seul le créateur peut republier le salon.")
            await ui.send_panel(interaction, panel)
            await interaction.edit_original_response(content=f"Salon du duel #{panel.number} publié.")

        await _run_action(interaction, republish)

    @group.command(name="resultats", description="Affiche les résultats du duel dans son salon.")
    async def resultats(interaction: discord.Interaction, numero: int) -> None:
        async def results() -> None:
            panel = await service.panel(interaction.guild_id, numero)
            if interaction.channel_id != panel.channel_id:
                raise DuelError("Utilise cette commande dans le salon du duel pour afficher les résultats.")
            if panel.status is not DuelStatus.FINISHED:
                raise DuelError("Les résultats seront disponibles à la fin du duel.")
            await interaction.edit_original_response(
                embed=panel_embed(panel), view=panel_view(panel), allowed_mentions=discord.AllowedMentions.none(),
            )

        await _run_action(interaction, results, ephemeral=False)

    return group
