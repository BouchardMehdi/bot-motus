"""Grilles de jeu en composants Discord natifs."""

from collections.abc import Mapping

import discord

from .game import Attempt, GameRules, Tile, best_letter_tiles

_TILES = {Tile.CORRECT: "🟩", Tile.PRESENT: "🟨", Tile.ABSENT: "◾"}
_KEY_ROWS = ("AZERTYUIOP", "QSDFGHJKLM", "WXCVBNŒÆ")
_MOBILE_COLUMNS = 5
_LEGEND = "-# 🟩 Bien placée · 🟨 Ailleurs · ◾ Absente"


def game_card(
    title: str, description: str = "", *, grid: str | None = None, keyboard: str | None = None,
    footer: str = "", won: bool = False,
) -> discord.ui.Container:
    accent = 0x2D9069 if won else 0x5865F2
    header = f"### {title}\n{description}" if description else f"### {title}"
    card = discord.ui.Container(discord.ui.TextDisplay(header), accent_colour=accent)
    if grid is not None:
        card.add_item(discord.ui.Separator())
        card.add_item(discord.ui.TextDisplay(f"{grid}\n{_LEGEND}"))
    if keyboard is not None:
        card.add_item(discord.ui.Separator(visible=False))
        card.add_item(discord.ui.TextDisplay(f"**Clavier**\n{keyboard}"))
    if footer:
        card.add_item(discord.ui.TextDisplay(f"-# {footer}"))
    return card


class GameView(discord.ui.LayoutView):
    def add_card(self, card: discord.ui.Container) -> None:
        for item in self.children:
            self.remove_item(item)
            card.add_item(item)
        self.add_item(card)


def grid_text(
    rows: tuple[tuple[Tile, ...], ...], *, columns: int, row_count: int,
    words: tuple[str, ...] | None = None, first: int | None = None, active: bool = False,
) -> str:
    """Affiche les sept lignes d’un quotidien, y compris celles restées vides."""
    lines = []
    number_rows = first is not None or columns > _MOBILE_COLUMNS
    first = first if first is not None else 1
    for index in range(row_count):
        if index < len(rows):
            colors = (_TILES[tile] for tile in rows[index])
            if words is None:
                cells = list(colors)
            else:
                cells = [f"`{color} {letter}`" for color, letter in zip(colors, words[index], strict=True)]
        elif words is None:
            cells = ["⬛"] * columns
        else:
            empty = "▫️" if active else "⬛"
            cells = [f"`{empty} ·`"] * columns

        for offset in range(0, columns, _MOBILE_COLUMNS):
            prefix = ""
            if number_rows:
                prefix = f"`{first + index:02d}` " if not offset else "`↳ ` "
            lines.append(prefix + " ".join(cells[offset:offset + _MOBILE_COLUMNS]))
    return "\n".join(lines)


def attempt_text(
    attempts: tuple[Attempt, ...], rules: GameRules, *, row_count: int, first: int | None = None, active: bool,
) -> str:
    return grid_text(
        tuple(attempt.tiles for attempt in attempts), columns=rules.word_length, row_count=row_count,
        words=tuple(attempt.word for attempt in attempts), first=first, active=active,
    )


def keyboard_text(
    attempts: tuple[Attempt, ...], rules: GameRules, best: Mapping[str, Tile] | None = None,
) -> str:
    if best is None:
        best = best_letter_tiles(attempts, ignore_accents=rules.ignore_accents)
    extras = "".join(sorted(best.keys() - set("".join(_KEY_ROWS))))
    lines = []
    for row in (*_KEY_ROWS, extras):
        for offset in range(0, len(row), _MOBILE_COLUMNS):
            keys = []
            for letter in row[offset:offset + _MOBILE_COLUMNS]:
                mark = f"{_TILES[best[letter]]} " if letter in best else ""
                keys.append(f"`{mark}{letter}`")
            lines.append(" ".join(keys))
    return "\n".join(lines)
