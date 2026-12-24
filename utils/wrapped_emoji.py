"""Combine named emoji variants and render the original top-ranked meme assets.

Images come from a fixed Discord CDN endpoint (asset snowflakes from messages),
or a local Noto Color Emoji font. Only small stills are retained in run memory.
"""
import asyncio
from collections import Counter, defaultdict
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re

import aiohttp
from PIL import Image, ImageDraw, ImageFont

from utils.wrapped import CUSTOM_EMOJI, ranked

MAX_ASSET_BYTES = 2 * 1024 * 1024
MAX_ASSET_PIXELS = 2_000_000
MAX_VARIANTS = 4
SUFFIX = re.compile(r"~\d+$")
NUMERIC_ID = re.compile(r"[1-9]\d{0,19}$")
ASSET_URL = re.compile(
    r"https://(?:cdn\.discordapp\.com/(?:emojis/[1-9]\d{0,19}\.(?:gif|png)\?size=128|stickers/[1-9]\d{0,19}\.png)"
    r"|media\.discordapp\.net/stickers/[1-9]\d{0,19}\.gif)$"
)
COLOR_FONT = Path("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf")


def emoji_rankings(counter, limit=3):
    """[(representative token, total, candidate tokens)], ranked by grouped usage.

    Only actual Discord custom emoji are merged by name. Unicode code points
    keep their original meaning. Asset candidates are ordered by usage and then
    by token for deterministic fallback if the most frequent ID was deleted.
    """
    groups = defaultdict(Counter)
    for token, count in counter.items():
        match = CUSTOM_EMOJI.fullmatch(token)
        key = ("custom", SUFFIX.sub("", match.group(1)).casefold()) if match else ("unicode", token)
        groups[key][token] += count
    rows = []
    for key, counts in sorted(groups.items(), key=lambda row: (-sum(row[1].values()), row[0]))[:limit]:
        candidates = tuple(token for token, _ in ranked(counts, MAX_VARIANTS))
        rows.append((candidates[0], sum(counts.values()), candidates))
    return rows


def sticker_rankings(stats, limit=3):
    return [(name, count, tuple(variant for variant, _ in ranked(stats.sticker_variants.get(name, {}), MAX_VARIANTS)))
            for name, count in ranked(stats.stickers, limit)]


def custom_url(token):
    m = CUSTOM_EMOJI.fullmatch(token)
    if not m or not NUMERIC_ID.fullmatch(m.group(2)):
        return None
    ext = "gif" if token.startswith("<a:") else "png"
    return f"https://cdn.discordapp.com/emojis/{m.group(2)}.{ext}?size=128"


def sticker_url(variant):
    sid, fmt = variant
    if not NUMERIC_ID.fullmatch(str(sid)):
        return None
    if fmt in (1, 2):  # PNG and APNG share the PNG endpoint
        return f"https://cdn.discordapp.com/stickers/{sid}.png"
    if fmt == 4:
        return f"https://media.discordapp.net/stickers/{sid}.gif"
    # Discord's Lottie format is JSON, not an image supported by Pillow.
    # Do not parse or run vector animation resources; use the sticker's label.
    return None


def asset_still(data):
    """Decode a bounded real frame, preserving alpha; no animation output."""
    if len(data) > MAX_ASSET_BYTES:
        return None
    try:
        with Image.open(BytesIO(data), formats=["PNG", "GIF", "WEBP"]) as source:
            if source.width * source.height > MAX_ASSET_PIXELS:
                return None
            # A blank first frame is common with animated emojis/stickers.
            for index in range(3):
                try:
                    source.seek(index)
                except EOFError:
                    break
                frame = source.convert("RGBA")
                if frame.getbbox():
                    frame.thumbnail((160, 160), Image.Resampling.LANCZOS)
                    return frame
    except (OSError, ValueError, EOFError, SyntaxError, Image.DecompressionBombError):
        pass
    return None


async def download_asset(session, url):
    if not url or ASSET_URL.fullmatch(url) is None:
        return None
    try:
        async with session.get(url, allow_redirects=False) as response:
            if (response.status != 200 or response.content_type not in {"image/gif", "image/png", "image/apng", "image/webp"}
                    or response.content_length is not None and response.content_length > MAX_ASSET_BYTES):
                return None
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                if len(data) + len(chunk) > MAX_ASSET_BYTES:
                    return None
                data.extend(chunk)
        return await asyncio.to_thread(asset_still, bytes(data))
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return None


@lru_cache(maxsize=1)
def color_font():
    # Noto Color Emoji's bitmap strike is 109px. Production Docker installs the
    # Debian package; local development without it keeps the readable label.
    try:
        return ImageFont.truetype(str(COLOR_FONT), 109)
    except OSError:
        return None


def unicode_still(token):
    font = color_font()
    if font is None:
        return None
    try:
        # A missing glyph can look like a box. Compare the rendered monochrome
        # mask with an unassigned scalar first, then use embedded colour.
        if bytes(font.getmask(token)) == bytes(font.getmask("\U0010ffff")):
            return None
        image = Image.new("RGBA", (256, 180))
        draw = ImageDraw.Draw(image)
        bounds = draw.textbbox((0, 0), token, font=font, embedded_color=True)
        if bounds[2] - bounds[0] > image.width or bounds[3] - bounds[1] > image.height:
            return None
        draw.text((-bounds[0], -bounds[1]), token, font=font, embedded_color=True)
        box = image.getbbox()
        return image.crop(box) if box else None
    except (ValueError, OSError, TypeError):
        return None


async def collect_asset_frames(stats):
    """Fetch at most the three leaders in each of the three categories.

    Repeated custom names may include several IDs, so try available variants in
    popularity order. The returned keys identify the grouped row, not whichever
    fallback ID rendered successfully. Unicode is rendered locally.
    """
    requests = [
        (group, token, variants)
        for group, counter in (("emoji", stats.emojis), ("reaction", stats.reaction_emojis))
        for token, _, variants in emoji_rankings(counter)
    ]
    requests += [("sticker", name, variants) for name, _, variants in sticker_rankings(stats)]
    if not requests:
        return {}
    timeout = aiohttp.ClientTimeout(total=3)
    semaphore = asyncio.Semaphore(3)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async def worker(group, token, variants):
            if group != "sticker" and not CUSTOM_EMOJI.fullmatch(token):
                return (group, token), await asyncio.to_thread(unicode_still, token)
            # Bound fallback attempts and concurrency, never fetch a URL
            # extracted from arbitrary message text or follow redirects.
            async with semaphore:
                for variant in variants:
                    url = sticker_url(variant) if group == "sticker" else custom_url(variant)
                    image = await download_asset(session, url)
                    if image is not None:
                        return (group, token), image
            return (group, token), None

        pairs = await asyncio.gather(*(worker(*request) for request in requests))
    return {key: frame for key, frame in pairs if frame is not None}
