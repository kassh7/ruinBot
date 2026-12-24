"""Fetch bounded still previews of the three most-shared public GIF links.

Only original Discord embed media/known GIF CDNs are allowed. Never fetch
arbitrary URLs from message text, follow redirects, or persist the media.
"""
import asyncio
from io import BytesIO
import re
from urllib.parse import urlsplit

import aiohttp
import discord
from PIL import Image, ImageOps

from utils.wrapped import URL, gif_key, ranked

MAX_BYTES=6*1024*1024
ALLOWED_HOSTS={
    "cdn.discordapp.com","media.discordapp.net",
    "images-ext-1.discordapp.net","images-ext-2.discordapp.net",
    "media.tenor.com","c.tenor.com","i.giphy.com","media.giphy.com",
}
ALLOWED_TYPES={"image/gif","image/png","image/jpeg","image/webp"}


def allowed_media_url(url):
    try:
        if not isinstance(url,str) or len(url)>4096:
            return False
        p=urlsplit(url)
        host=p.hostname or ""
        return (p.scheme=="https" and not p.username and not p.password
                and p.port in (None,443)
                and (host in ALLOWED_HOSTS or re.fullmatch(r"media[0-9]+\.giphy\.com",host) is not None))
    except ValueError:
        return False


def first_still(data,max_size=(640,480)):
    """Choose an early real frame (when available), never reconstruct animation."""
    if len(data)>MAX_BYTES:
        return None
    try:
        with Image.open(BytesIO(data),formats=["GIF","PNG","JPEG","WEBP"]) as img:
            if img.width*img.height>16_000_000:
                return None
            if getattr(img,"is_animated",False):
                # Skip a potentially blank opening frame, without scanning the
                # entire animation or decoding arbitrary video.
                try:img.seek(2)
                except EOFError:img.seek(0)
            frame=ImageOps.exif_transpose(img).convert("RGB")
            frame.thumbnail(max_size,Image.Resampling.LANCZOS)
            return frame
    except (OSError,ValueError,EOFError,SyntaxError,Image.DecompressionBombError):
        return None


def candidate_urls(message,key):
    original=URL.findall(message.content or "")
    keys={v for u in original if (v:=gif_key(u))}
    # Cached messages can be edited. Do not depict a different/new GIF.
    if key not in keys:
        return []
    found=[]
    def add(url):
        if allowed_media_url(url) and url not in found:
            found.append(url)
    embeds=list(message.embeds)
    for embed in embeds:
        exact=gif_key(embed.url or "")==key
        image_url=getattr(embed.image,"url",None)
        if image_url and gif_key(image_url)==key:
            exact=True
        # Tenor sometimes canonicalizes the embed URL. A sole gifv embed for
        # the sole GIF link is an unambiguous alternative.
        sole=(len(keys)==1 and len(embeds)==1 and embed.type=="gifv")
        if not (exact or sole):
            continue
        for proxy in (embed.image,embed.thumbnail):
            add(getattr(proxy,"proxy_url",None))
        for proxy in (embed.image,embed.thumbnail):
            add(getattr(proxy,"url",None))
    # If the shared link itself is a known CDN GIF file, it is safe to use as
    # a fallback. Tenor/Giphy web pages and arbitrary sites are never fetched.
    for url in original:
        if gif_key(url)==key and urlsplit(url).path.lower().endswith(".gif"):
            add(url)
    return found[:4]


async def download_still(session,url,max_size=(640,480)):
    if not allowed_media_url(url):
        return None
    try:
        async with session.get(url,allow_redirects=False) as response:
            if (response.status!=200 or response.content_type not in ALLOWED_TYPES
                    or response.content_length is not None and response.content_length>MAX_BYTES):
                return None
            data=bytearray()
            async for chunk in response.content.iter_chunked(65536):
                if len(data)+len(chunk)>MAX_BYTES:
                    return None
                data.extend(chunk)
        return await asyncio.to_thread(first_still,bytes(data),max_size)
    except (aiohttp.ClientError,asyncio.TimeoutError):
        return None


async def collect_gif_frames(stats,guild,requester,channels,public_channel):
    """Return a map of GIF key -> image. Failure leaves link-only fallback."""
    by_id={c.id:c for c in channels}
    wanted=[key for key,count in ranked(stats.gifs,3) if count>1]
    if not wanted:
        return {}
    timeout=aiohttp.ClientTimeout(total=7)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async def worker(key):
            mid,cid=stats.gif_example[key]
            channel=by_id.get(cid)
            if channel is None or not public_channel(channel,guild,requester):
                return key,None
            try:
                message=await channel.fetch_message(mid)
                # Bound attempts for slow/broken embeds.
                async with asyncio.timeout(12):
                    for url in candidate_urls(message,key):
                        still=await download_still(session,url)
                        if still is not None:
                            return key,still
            except (discord.HTTPException,asyncio.TimeoutError,TypeError,ValueError,AttributeError,OSError):
                pass
            return key,None
        pairs=await asyncio.gather(*(worker(key) for key in wanted))
    return {key:still for key,still in pairs if still is not None}
