"""Consultation privée du dictionnaire Motus."""

from collections.abc import Iterator
from enum import StrEnum
from itertools import islice

import discord
from discord import app_commands

from .daily_discord import check_owner
from .game import DAILY_RULES
from .grid_discord import ModalSelect
from .lexicon import Lexicon, normalize_word
from .training import MAX_LETTERS, MIN_LETTERS

_PAGE_SIZE = 25
_MAX_LENGTH = 100


class DictionaryMode(StrEnum):
    ALL = "all"
    DAILY = "daily"
    WEEKEND = "weekend"
    TRAINING = "training"
    DUEL = "duel"

    @property
    def label(self) -> str:
        return _MODE_LABELS[self]


_MODE_LABELS = {
    DictionaryMode.ALL: "Tous les modes",
    DictionaryMode.DAILY: "Mot du jour",
    DictionaryMode.WEEKEND: "Défi du week-end",
    DictionaryMode.TRAINING: "Entraînement",
    DictionaryMode.DUEL: "Duel",
}
_MODE_LENGTHS = {
    DictionaryMode.DAILY: (DAILY_RULES.word_length,),
    DictionaryMode.WEEKEND: range(3, _MAX_LENGTH + 1),
    DictionaryMode.TRAINING: range(MIN_LETTERS, MAX_LETTERS + 1),
    DictionaryMode.DUEL: range(MIN_LETTERS, MAX_LETTERS + 1),
}


def _search_words(lexicon: Lexicon, prefix: str, mode: DictionaryMode, length: int | None) -> Iterator[str]:
    lengths = _MODE_LENGTHS.get(mode)
    if length is not None:
        if lengths is not None and length not in lengths:
            return iter(())
        lengths = (length,)
    return lexicon.prefix_words(prefix, lengths=lengths, daily=mode == DictionaryMode.DAILY)


class DictionarySearch(discord.ui.Modal, title="Rechercher dans le dictionnaire"):
    def __init__(
        self, lexicon: Lexicon, mode: DictionaryMode = DictionaryMode.ALL, length: int | None = None, prefix: str = "",
    ) -> None:
        super().__init__()
        self.lexicon = lexicon
        self.prefix = discord.ui.TextInput(placeholder="Ex. ré", max_length=_MAX_LENGTH, default=prefix)
        self.mode = ModalSelect(options=[
            discord.SelectOption(label=option.label, value=option.value, default=option == mode)
            for option in DictionaryMode
        ])
        self.length = discord.ui.TextInput(
            placeholder="Ex. 5", required=False, max_length=3, default=str(length) if length is not None else None,
        )
        self.add_item(discord.ui.Label(text="Début du mot", component=self.prefix))
        self.add_item(discord.ui.Label(text="Mode de jeu", component=self.mode))
        self.add_item(discord.ui.Label(text="Nombre de lettres (facultatif)", component=self.length))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        length = self.length.value.strip()
        if length and (not length.isascii() or not length.isdecimal() or not 1 <= int(length) <= _MAX_LENGTH):
            await interaction.response.send_message("Saisis un nombre de lettres entre 1 et 100.", ephemeral=True)
            return
        await _show_search(
            interaction, self.lexicon, self.prefix.value, DictionaryMode(self.mode.values[0]),
            int(length) if length else None,
        )


class DictionaryResults(discord.ui.View):
    def __init__(
        self, lexicon: Lexicon, owner: int, prefix: str, mode: DictionaryMode, length: int | None, words: tuple[str, ...],
    ) -> None:
        super().__init__(timeout=900)
        self.lexicon = lexicon
        self.owner = owner
        self.prefix = prefix
        self.mode = mode
        self.length = length
        self.words = words
        self.page = 0
        self.pages = max(1, (len(words) + _PAGE_SIZE - 1) // _PAGE_SIZE)
        if self.pages == 1:
            self.remove_item(self.previous)
            self.remove_item(self.next_page)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_owner(interaction, self.owner)

    def embed(self) -> discord.Embed:
        self.previous.disabled = self.page == 0
        self.next_page.disabled = self.page == self.pages - 1
        start = self.page * _PAGE_SIZE
        words = " · ".join(self.words[start:start + _PAGE_SIZE])
        length = self.length
        if self.mode == DictionaryMode.DAILY and length is None:
            length = DAILY_RULES.word_length
        filters = self.mode.label + (f" · {length} lettres" if length is not None else "")
        embed = discord.Embed(
            title="Dictionnaire Motus",
            description=f"**Mots commençant par {self.prefix}**\n{filters}\n\n"
                        f"{words or 'Aucun mot ne correspond à la recherche.'}",
        )
        total = f"{len(self.words)} mot{'s' if len(self.words) != 1 else ''}"
        embed.set_footer(text=f"{total} · Page {self.page + 1}/{self.pages}" if self.pages > 1 else total)
        return embed

    @discord.ui.button(label="Précédent")
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = max(0, self.page - 1)
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Suivant")
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = min(self.pages - 1, self.page + 1)
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Nouvelle recherche", style=discord.ButtonStyle.primary)
    async def search(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(DictionarySearch(self.lexicon, self.mode, self.length, self.prefix))


async def _show_search(
    interaction: discord.Interaction, lexicon: Lexicon, prefix: str, mode: DictionaryMode, length: int | None,
) -> None:
    prefix = prefix.strip()
    if not normalize_word(prefix, ignore_accents=True).isalpha():
        await interaction.response.send_message("Saisis uniquement les premières lettres d’un mot.", ephemeral=True)
        return
    words = tuple(_search_words(lexicon, prefix, mode, length))
    view = DictionaryResults(lexicon, interaction.user.id, prefix, mode, length, words)
    await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)


def dictionary_command(lexicon: Lexicon) -> app_commands.Command:
    @app_commands.command(name="dictionnaire", description="Recherche les mots du dictionnaire Motus.")
    @app_commands.describe(mot="Les premières lettres du mot", mode="Mode de jeu", longueur="Nombre de lettres")
    @app_commands.choices(mode=[app_commands.Choice(name=mode.label, value=mode.value) for mode in DictionaryMode])
    @app_commands.guild_only()
    async def dictionnaire(
        interaction: discord.Interaction, mot: app_commands.Range[str, 1, _MAX_LENGTH] | None = None,
        mode: DictionaryMode = DictionaryMode.ALL, longueur: app_commands.Range[int, 1, _MAX_LENGTH] | None = None,
    ) -> None:
        if mot is None:
            await interaction.response.send_modal(DictionarySearch(lexicon, mode, longueur))
        else:
            await _show_search(interaction, lexicon, mot, mode, longueur)

    @dictionnaire.autocomplete("mot")
    async def autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        mode = DictionaryMode(interaction.namespace.mode or DictionaryMode.ALL)
        length = getattr(interaction.namespace, "longueur", None)
        words = _search_words(lexicon, current, mode, length)
        return [app_commands.Choice(name=word, value=word) for word in islice(
            (word for word in words if len(word) <= _MAX_LENGTH), 25,
        )]

    return dictionnaire
