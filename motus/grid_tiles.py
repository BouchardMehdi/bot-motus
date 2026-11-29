"""Noms stables des emojis de cases, propres à l’application Discord."""

from collections.abc import Iterable
from string import ascii_uppercase

import discord

from .game import Tile

LETTERS = ascii_uppercase + "ÀÂÃÆÇÈÉÊËÎÏÑÓÔÖÛÜŒ"
STATES = {Tile.CORRECT: "placed", Tile.PRESENT: "present", Tile.ABSENT: "absent"}
RANKING_TILES = {"placed": "mtg", "present": "mty", "absent": "mta", "spare": "mts"}
PALETTES = {
    "placed": ("#266B50", "#F8F9FA"),
    "present": ("#E9B957", "#171C25"),
    "absent": ("#384354", "#F8F9FA"),
    "key": ("#526177", "#F8F9FA"),
    "open": ("#1F2836", "#53647D"),
    "spare": ("#141B26", "#141B26"),
}


def tile_name(state: str, letter: str = "") -> str:
    return f"motus1_{state}_{ord(letter):04x}" if letter else f"motus1_{state}"


class GridTiles:
    def __init__(self, emojis: Iterable[discord.Emoji] = ()) -> None:
        self._emojis = {emoji.name: str(emoji) for emoji in emojis
                        if emoji.name.startswith("motus1_") or emoji.name in RANKING_TILES.values()}

    def get(self, state: str, letter: str = "") -> str | None:
        return self._emojis.get(tile_name(state, letter))

    def compact(self, state: str) -> str | None:
        return self._emojis.get(RANKING_TILES[state])


def tiles_for(interaction: discord.Interaction) -> GridTiles | None:
    tiles = getattr(interaction.client, "grid_tiles", None)
    return tiles if isinstance(tiles, GridTiles) else None
