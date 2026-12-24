"""Bounded current-message excerpts and media from the selected Wrapped sources."""
import re
import unicodedata

import discord

URL=re.compile(r"https?://[^\s<>]+",re.I)
CUSTOM=re.compile(r"<a?:([A-Za-z0-9_~]{2,40}):\d{1,20}>")
MENTION=re.compile(r"<[@#][!&]?\d+>")

def message_excerpt(message):
    text=message.clean_content
    if not isinstance(text,str):
        text=message.content or ""
    text=URL.sub("[link]",text)
    text=CUSTOM.sub(r":\1:",text)
    text=MENTION.sub("[említés]",text)
    text=discord.utils.remove_markdown(text)
    text=" ".join("".join(c for c in unicodedata.normalize("NFKC",text)
                         if unicodedata.category(c) not in {"Cc","Cf"} or c.isspace()).split())
    if not text:
        if message.attachments:
            return "[Kép vagy csatolmány]"
        if message.stickers:
            return "[Matrica]"
        if message.embeds:
            return "[Beágyazott tartalom]"
        return "[Nincs szöveges tartalom]"
    return text if len(text)<=350 else text[:349].rstrip()+"…"


# For the final card only, use the actual image attached to the original message,
# or a still from its Discord image embed. Never resolve arbitrary text URLs.
import asyncio
from dataclasses import dataclass
from collections import Counter
from urllib.parse import urlsplit

import aiohttp
from PIL import Image

from utils.wrapped_gifs import allowed_media_url, download_still
from utils.wrapped_emoji import custom_url, download_asset, unicode_still
from utils.wrapped import CUSTOM_EMOJI, ranked

@dataclass
class HallEntry:
    count: int
    message_id: int
    channel_id: int
    excerpt: str
    frame: Image.Image | None = None
    author_name: str = "Ismeretlen szerző"
    reaction_icons: tuple[tuple[str, Image.Image | None], ...] = ()

    @property
    def hit(self):
        return self.count,self.message_id,self.channel_id


def attachment_url(url, channel_id, attachment_id):
    if not allowed_media_url(url):
        return False
    parsed=urlsplit(url)
    return (parsed.hostname in {"cdn.discordapp.com","media.discordapp.net"}
            and parsed.path.startswith(f"/attachments/{channel_id}/{attachment_id}/"))


def hall_image_urls(message, channel_id):
    urls=[]
    def add(url):
        if allowed_media_url(url) and url not in urls:
            urls.append(url)
    for attachment in message.attachments:
        mime=attachment.content_type or ""
        filename=attachment.filename or ""
        if isinstance(mime,str) and isinstance(filename,str) and (
            mime.startswith("image/") or filename.lower().endswith((".png",".jpg",".jpeg",".webp",".gif"))
        ):
            for url in (attachment.url,attachment.proxy_url):
                if attachment_url(url,channel_id,attachment.id):
                    add(url)
    for embed in message.embeds:
        # A Discord-hosted proxy or known media CDN only; no external web page.
        for proxy in (embed.image,embed.thumbnail if embed.type in ("image","gifv","video") else None):
            if proxy is not None:
                add(getattr(proxy,"url",None))
                add(getattr(proxy,"proxy_url",None))
    return urls[:4]


def top_reaction_tokens(message,limit=5):
    """Use the precise Discord emoji identities on this message, not grouped names."""
    counts=Counter()
    for reaction in message.reactions:
        if type(reaction.count) is not int or reaction.count<=0:
            continue
        token=str(reaction.emoji)
        if token:
            counts[token]+=reaction.count
    return tuple(token for token,_ in ranked(counts,limit))


async def hall_reaction_icons(message,session,cache):
    tokens=top_reaction_tokens(message)
    async def resolve(token):
        if token not in cache:
            if CUSTOM_EMOJI.fullmatch(token):
                frame=await download_asset(session,custom_url(token))
            else:
                frame=await asyncio.to_thread(unicode_still,token)
            cache[token]=frame
        return token,cache[token]
    return tuple(await asyncio.gather(*(resolve(token) for token in tokens)))


async def collect_hall_entries(candidates,guild,requester,channels,can_scan_channel,excluded=()):
    """Fill up to five places from the selected, readable sources.

    The configured Wrapped scope already handles channel exclusions; do not
    introduce a second role/age/overwrite filter at render time.
    """
    by_id={c.id:c for c in channels}
    excluded=set(excluded)
    result=[]
    reaction_cache={}
    timeout=aiohttp.ClientTimeout(total=5)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for count,mid,cid in candidates:
            if len(result)>=5:
                break
            if mid in excluded:
                continue
            channel=by_id.get(cid)
            if channel is None or not await can_scan_channel(channel,guild,requester):
                continue
            try:
                message=await channel.fetch_message(mid)
            except (discord.NotFound,discord.Forbidden):
                # Deleted or inaccessible source: advance to the next candidate.
                continue
            except discord.HTTPException:
                # A transient Discord error is not proof of deletion.
                result.append(HallEntry(count,mid,cid,"[Az üzenet most nem elérhető]"))
                continue
            preview=message_excerpt(message)
            frame=None
            try:
                async with asyncio.timeout(12):
                    for url in hall_image_urls(message,cid):
                        frame=await download_still(session,url,max_size=(1600,1600))
                        if frame is not None:
                            break
            except (asyncio.TimeoutError,TypeError,ValueError,AttributeError,OSError):
                pass
            author_name=next((value for value in (getattr(message.author,"display_name",None),
                                getattr(message.author,"name",None)) if isinstance(value,str) and value.strip()),
                             "Ismeretlen szerző")
            icons=await hall_reaction_icons(message,session,reaction_cache)
            result.append(HallEntry(count,mid,cid,preview,frame,author_name,icons))
    return result
