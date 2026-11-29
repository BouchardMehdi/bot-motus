"""Installe les emojis de jeu manquants dans l’application Discord de Motus."""

import asyncio
from io import BytesIO
from pathlib import Path

import discord
from PIL import Image, ImageDraw, ImageFont

from motus.config import ConfigurationError, Settings
from motus.grid_tiles import LETTERS, PALETTES, RANKING_TILES, STATES, tile_name

_FONT = Path(__file__).resolve().parents[1] / "motus" / "fonts" / "BarlowSemiCondensed-SemiBold.ttf"


def tile_png(state: str, letter: str, font: ImageFont.FreeTypeFont) -> bytes:
    fill, ink = PALETTES[state]
    image = Image.new("RGBA", (128, 128))
    draw = ImageDraw.Draw(image)
    outline = ink if state == "open" else None
    draw.rounded_rectangle((3, 3, 124, 124), radius=12, fill=fill, outline=outline, width=5)
    if letter:
        draw.text((64, 63), letter, fill=ink, font=font, anchor="mm")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def install(token: str) -> None:
    font = ImageFont.truetype(_FONT, 82)
    assets = [(tile_name(state), state, "") for state in PALETTES if state != "key"]
    assets.extend((tile_name(state, letter), state, letter) for letter in LETTERS for state in (*STATES.values(), "key"))
    assets.extend((name, state, "") for state, name in RANKING_TILES.items())
    async with discord.Client(intents=discord.Intents.none()) as client:
        await client.login(token)
        installed = {emoji.name for emoji in await client.fetch_application_emojis()}
        pending = [(name, state, letter) for name, state, letter in assets if name not in installed]
        print(f"Emojis de Motus à ajouter à l’application {client.application_id} · {len(pending)}", flush=True)
        for index, (name, state, letter) in enumerate(pending, 1):
            await client.create_application_emoji(name=name, image=tile_png(state, letter, font))
            if index % 20 == 0:
                print(f"Emojis ajoutés · {index}/{len(pending)}", flush=True)
        print(f"Emojis de Motus disponibles · {len(assets)}", flush=True)


def main() -> int:
    try:
        asyncio.run(install(Settings.from_environment().token))
    except ConfigurationError as error:
        print(error)
        return 1
    except discord.LoginFailure:
        print("Discord a refusé le token du bot.")
        return 1
    except discord.HTTPException as error:
        print(f"Discord a interrompu l’installation des emojis (HTTP {error.status}, code {error.code}).")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
