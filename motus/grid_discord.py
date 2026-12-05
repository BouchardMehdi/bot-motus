"""Grilles de jeu en composants Discord natifs."""

from collections.abc import Mapping

import discord

from .game import Attempt, GameRules, Tile, best_letter_tiles
from .grid_tiles import STATES, GridTiles

_TILES = {Tile.CORRECT: "🟩", Tile.PRESENT: "🟨", Tile.ABSENT: "◾"}
_KEY_ROWS = ("AZERTYUIOP", "QSDFGHJKLM", "WXCVBN")
MOBILE_GRID_COLUMNS = 5
_LEGEND = "-# 🟩 Bien placée · 🟨 Ailleurs · ◾ Absente"
OLDER_ATTEMPTS = "← Page d’essais"
NEWER_ATTEMPTS = "Page d’essais →"


def attempt_page_footer(page: int, last_page: int, first: int, count: int) -> str:
    if not last_page:
        return ""
    return f"Essais de cette partie · {first} à {first + count - 1} · Page {page + 1}/{last_page + 1}"


def game_card(
    title: str, description: str = "", *, grid: str | tuple[str, ...] | None = None,
    keyboard: str | None = None, footer: str = "", won: bool = False,
) -> discord.ui.Container:
    accent = 0x2D9069 if won else 0x5865F2
    header = f"### {title}\n{description}" if description else f"### {title}"
    card = discord.ui.Container(discord.ui.TextDisplay(header), accent_colour=accent)
    if isinstance(grid, tuple):
        for row in grid:
            lines = []
            segments = row.splitlines()
            for line in segments:
                heading = "#" if len(segments) == 1 and len(line.split()) <= MOBILE_GRID_COLUMNS else "###"
                lines.append(line if line.startswith("-# ") else f"{heading} {line}")
            card.add_item(discord.ui.TextDisplay("\n".join(lines)))
    elif grid is not None:
        card.add_item(discord.ui.Separator())
        card.add_item(discord.ui.TextDisplay(f"{grid}\n{_LEGEND}"))
    if keyboard is not None:
        card.add_item(discord.ui.Separator(visible=False))
        card.add_item(discord.ui.TextDisplay(f"-# Clavier\n{keyboard}"))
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
    rows: tuple[tuple[Tile, ...] | None, ...], *, columns: int, row_count: int,
    words: tuple[str | None, ...] | None = None, first: int | None = None, active: bool = False,
    emojis: GridTiles | None = None, mobile: bool = False,
) -> str | tuple[str, ...]:
    """Une suite d’emojis par rangée, avec un rendu texte si un emoji manque."""
    if emojis is not None:
        custom = _emoji_rows(emojis, rows, words, columns, row_count, active, mobile=mobile, first=first or 1)
        if custom is not None:
            return custom

    lines = []
    number_rows = first is not None or columns > MOBILE_GRID_COLUMNS
    first = first if first is not None else 1
    for index in range(row_count):
        if index < len(rows):
            row = rows[index]
            word = words[index] if words is not None else None
            if row is None:
                cells = ["⬛"] * columns
            elif word is None:
                colors = (_TILES[tile] for tile in row)
                cells = list(colors)
            else:
                cells = [f"`{_TILES[tile]} {letter}`" for tile, letter in zip(row, word, strict=True)]
        elif words is None:
            cells = ["⬛"] * columns
        else:
            empty = "▫️" if active else "⬛"
            cells = [f"`{empty} ·`"] * columns

        for offset in range(0, columns, MOBILE_GRID_COLUMNS):
            prefix = ""
            if number_rows:
                prefix = f"`{first + index:02d}` " if not offset else "`↳ ` "
            lines.append(prefix + " ".join(cells[offset:offset + MOBILE_GRID_COLUMNS]))
    return "\n".join(lines)


def attempt_text(
    attempts: tuple[Attempt | None, ...], rules: GameRules, *, row_count: int, first: int | None = None, active: bool,
    emojis: GridTiles | None = None, mobile: bool = False,
) -> str | tuple[str, ...]:
    return grid_text(
        tuple(attempt.tiles if attempt is not None else None for attempt in attempts),
        columns=rules.word_length, row_count=row_count,
        words=tuple(attempt.word if attempt is not None else None for attempt in attempts),
        first=first, active=active, emojis=emojis, mobile=mobile,
    )


def _emoji_rows(
    emojis: GridTiles, rows: tuple[tuple[Tile, ...] | None, ...], words: tuple[str | None, ...] | None,
    columns: int, row_count: int, active: bool, *, mobile: bool = False, first: int = 1,
) -> tuple[str, ...] | None:
    blank = emojis.get("open" if active else "spare")
    lines = []
    for index in range(row_count):
        row = rows[index] if index < len(rows) else None
        if row is not None:
            word = words[index] if words is not None else None
            letters = ("",) * columns if word is None else word
            cells = [emojis.get(STATES[tile], letter) for tile, letter in zip(row, letters, strict=True)]
        else:
            cells = [blank] * columns
        if any(cell is None for cell in cells):
            return None
        tiles = [cell for cell in cells if cell is not None]
        if mobile and columns > MOBILE_GRID_COLUMNS:
            parts = [" ".join(tiles[begin:begin + MOBILE_GRID_COLUMNS]) for begin in range(0, columns, MOBILE_GRID_COLUMNS)]
            lines.append("\n".join((f"-# Essai {first + index}", *parts)))
        else:
            lines.append(" ".join(tiles))
    return tuple(lines)


def keyboard_text(
    attempts: tuple[Attempt, ...], rules: GameRules, best: Mapping[str, Tile] | None = None, *,
    emojis: GridTiles | None = None, mobile: bool = False,
) -> str:
    if best is None:
        best = best_letter_tiles(attempts, ignore_accents=rules.ignore_accents)
    extras = "".join(sorted(best.keys() - set("".join(_KEY_ROWS) + "ŒÆ")))
    rows = (*_KEY_ROWS, *(extras[index:index + 10] for index in range(0, len(extras), 10)))
    if mobile:
        rows = tuple(part for row in rows for part in ((row[:5], row[5:]) if len(row) > 6 else (row,)))
    if emojis is not None:
        emoji_rows = [
            [emojis.get(STATES[best[letter]] if letter in best else "key", letter) for letter in row]
            for row in rows
        ]
        if all(key is not None for row in emoji_rows for key in row):
            keyboard = "\n".join("".join(key for key in row if key is not None) for row in emoji_rows)
            # Laisse la place aux sept rangées et à l’en-tête, même dans une partie à dix lettres.
            grid_budget = 7 * (45 * rules.word_length + 2)
            if mobile or len(keyboard) + grid_budget + 256 <= 4000:
                return keyboard
    lines = []
    for row in rows:
        for offset in range(0, len(row), MOBILE_GRID_COLUMNS):
            keys = []
            for letter in row[offset:offset + MOBILE_GRID_COLUMNS]:
                mark = f"{_TILES[best[letter]]} " if letter in best else ""
                keys.append(f"`{mark}{letter}`")
            lines.append(" ".join(keys))
    return "\n".join(lines)
