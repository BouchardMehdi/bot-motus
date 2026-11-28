"""Grilles et claviers lisibles sur les petits écrans Discord."""

from collections.abc import Mapping
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import discord
from PIL import Image, ImageDraw, ImageFont

from .game import Attempt, GameRules, Tile, best_letter_tiles

_WIDTH = 640
_PADDING = 24
_GAP = 10
_NUMBER_WIDTH = 42
_BACKGROUND = "#111721"
_TEXT = "#F5F8FF"
_MUTED = "#A7B2C5"
_OUTLINE = "#536279"
_INACTIVE = "#1E2633"
_KEY = "#293548"
_COLORS = {
    Tile.CORRECT: ("#216B4E", _TEXT),
    Tile.PRESENT: ("#EAC05A", "#1A1D24"),
    Tile.ABSENT: ("#424C5C", _TEXT),
}
_LABELS = {Tile.CORRECT: "Bien placée", Tile.PRESENT: "Ailleurs", Tile.ABSENT: "Absente"}
_KEY_ROWS = ("AZERTYUIOP", "QSDFGHJKLM", "WXCVBNŒÆ")
_FONT_PATH = Path(__file__).with_name("fonts") / "BarlowSemiCondensed-SemiBold.ttf"


@lru_cache(maxsize=48)
def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(_FONT_PATH, size)


def _centered(draw: ImageDraw.ImageDraw, x: int, y: int, text: str, size: int, color: str) -> None:
    draw.text((x, y), text, font=_font(size), fill=color, anchor="mm")


def attempt_file(
    embed: discord.Embed, attempts: tuple[Attempt, ...], rules: GameRules, *, row_count: int,
    first: int = 1, active: bool, keyboard: Mapping[str, Tile] | None = None,
) -> discord.File:
    if keyboard is None:
        keyboard = best_letter_tiles(attempts, ignore_accents=rules.ignore_accents)
    return grid_file(
        embed, tuple(attempt.tiles for attempt in attempts), columns=rules.word_length, row_count=row_count,
        words=tuple(attempt.word for attempt in attempts), keyboard=keyboard, first=first, active=active,
    )


def grid_file(
    embed: discord.Embed, rows: tuple[tuple[Tile, ...], ...], *, columns: int, row_count: int,
    words: tuple[str, ...] | None = None, keyboard: Mapping[str, Tile] | None = None,
    first: int = 1, active: bool = False,
) -> discord.File:
    """Dessine une grille. Les lettres absentes du paramètre words restent masquées."""
    available_width = _WIDTH - 2 * _PADDING - _NUMBER_WIDTH
    side = min(100, (available_width - _GAP * (columns - 1)) // columns)
    grid_width = columns * side + (columns - 1) * _GAP
    left = (_WIDTH - grid_width + _NUMBER_WIDTH) // 2
    grid_height = row_count * (side + _GAP) - _GAP
    key_rows = () if keyboard is None else _keyboard_rows(keyboard)
    keyboard_height = 24 + 63 * len(key_rows) if key_rows else 0
    image = Image.new("RGB", (_WIDTH, _PADDING + grid_height + keyboard_height + 75), _BACKGROUND)
    draw = ImageDraw.Draw(image)

    for index in range(row_count):
        y = _PADDING + index * (side + _GAP)
        played = index < len(rows)
        _centered(draw, left - 25, y + side // 2, str(first + index), 22, _MUTED)
        for column in range(columns):
            x = left + column * (side + _GAP)
            box = (x, y, x + side - 1, y + side - 1)
            if played:
                background, foreground = _COLORS[rows[index][column]]
                draw.rounded_rectangle(box, radius=9, fill=background)
                if words is not None:
                    _centered(draw, x + side // 2, y + side // 2, words[index][column], round(side * 0.58), foreground)
            else:
                draw.rounded_rectangle(box, radius=9, fill=_INACTIVE, outline=_OUTLINE if active else None, width=3)

    if keyboard is not None:
        _draw_keyboard(draw, keyboard, key_rows, _PADDING + grid_height + 26)
    _draw_legend(draw, image.height - 42)

    buffer = BytesIO()
    image.save(buffer, format="PNG", compress_level=3)
    buffer.seek(0)
    filename = "grille-motus.png"
    embed.set_image(url=f"attachment://{filename}")
    description = _describe_grid(rows, words, row_count, first, active)
    return discord.File(buffer, filename=filename, description=description)


def _keyboard_rows(tiles: Mapping[str, Tile]) -> tuple[str, ...]:
    extras = "".join(sorted(tiles.keys() - set("".join(_KEY_ROWS))))
    return (*_KEY_ROWS, *(extras[index:index + 10] for index in range(0, len(extras), 10)))


def _draw_keyboard(
    draw: ImageDraw.ImageDraw, tiles: Mapping[str, Tile], rows: tuple[str, ...], top: int,
) -> None:
    for index, keys in enumerate(rows):
        x = (_WIDTH - (len(keys) * 60 - 6)) // 2
        y = top + index * 63
        for letter in keys:
            background, foreground = _COLORS.get(tiles.get(letter), (_KEY, _TEXT))
            draw.rounded_rectangle((x, y, x + 53, y + 54), radius=9, fill=background)
            _centered(draw, x + 27, y + 27, letter, 33, foreground)
            x += 60


def _draw_legend(draw: ImageDraw.ImageDraw, top: int) -> None:
    font = _font(25)
    widths = [round(draw.textlength(label, font=font)) + 28 for label in _LABELS.values()]
    x = (_WIDTH - sum(widths) - 48) // 2
    for (tile, label), width in zip(_LABELS.items(), widths, strict=True):
        draw.rounded_rectangle((x, top - 8, x + 17, top + 9), radius=4, fill=_COLORS[tile][0])
        draw.text((x + 27, top), label, font=font, fill=_MUTED, anchor="lm")
        x += width + 24


def _describe_grid(
    rows: tuple[tuple[Tile, ...], ...], words: tuple[str, ...] | None, row_count: int, first: int, active: bool,
) -> str:
    lines = []
    for index, tiles in enumerate(rows):
        labels = ", ".join(_LABELS[tile].lower() for tile in tiles)
        word = f" {words[index]}" if words is not None else ""
        lines.append(f"Essai {first + index}{word} · {labels}.")
    if remaining := row_count - len(rows):
        state = "à jouer" if active else "sans proposition"
        lines.append(f"Lignes {first + len(rows)} à {first + row_count - 1} {state}." if remaining > 1 else
                     f"Ligne {first + len(rows)} {state}.")
    return "\n".join(lines)[:1024]
