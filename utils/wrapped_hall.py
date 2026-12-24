"""Bounded current-message excerpts, fetched only for the five existing winners."""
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


def shareable_excerpt(channel,guild):
    """Raw excerpts have a stricter scope than aggregate counts.

    A restricted source's link and count can still be shown, but not its words.
    """
    if isinstance(channel,discord.Thread):
        if channel.is_private():
            return False
        channel=guild.get_channel(channel.parent_id)
    if channel is None or getattr(channel,"is_nsfw",lambda:False)() is True:
        return False
    permissions=channel.permissions_for(guild.default_role)
    if not (permissions.view_channel and permissions.read_message_history):
        return False
    return not any(overwrite.view_channel is False or overwrite.read_message_history is False
                   for overwrite in channel.overwrites.values())


async def collect_hall_previews(stats,guild,requester,channels,can_scan_channel):
    by_id={c.id:c for c in channels}
    previews={}
    for _,mid,cid in stats.reaction_hall():
        channel=by_id.get(cid)
        if channel is None or not shareable_excerpt(channel,guild):
            previews[mid]="[Korlátozott csatorna – csak link]"
            continue
        if not await can_scan_channel(channel,guild,requester):
            previews[mid]="[Az üzenet már nem elérhető]"
            continue
        try:
            message=await channel.fetch_message(mid)
        except (discord.NotFound,discord.Forbidden,discord.HTTPException):
            previews[mid]="[Az üzenet már nem elérhető]"
            continue
        previews[mid]=message_excerpt(message)
    return previews

# For the final card only, use the actual image attached to the original message,
# or a still from its Discord image embed. Never resolve arbitrary text URLs.
import asyncio
from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp
from PIL import Image

from utils.wrapped_gifs import allowed_media_url, download_still

@dataclass
class HallEntry:
    count: int
    message_id: int
    channel_id: int
    excerpt: str
    frame: Image.Image | None = None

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
            for url in (attachment.proxy_url,attachment.url):
                if attachment_url(url,channel_id,attachment.id):
                    add(url)
    for embed in message.embeds:
        # A Discord-hosted proxy or known media CDN only; no external web page.
        for proxy in (embed.image,embed.thumbnail if embed.type in ("image","gifv","video") else None):
            if proxy is not None:
                add(getattr(proxy,"proxy_url",None))
                add(getattr(proxy,"url",None))
    return urls[:4]


async def collect_hall_entries(candidates,guild,requester,channels,can_scan_channel,excluded=()):
    """Fill up to five places, skipping excluded and confirmed deleted messages."""
    by_id={c.id:c for c in channels}
    excluded=set(excluded)
    result=[]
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
            if not shareable_excerpt(channel,guild):
                result.append(HallEntry(count,mid,cid,"[Korlátozott csatorna – csak link]"))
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
                        frame=await download_still(session,url)
                        if frame is not None:
                            break
            except (asyncio.TimeoutError,TypeError,ValueError,AttributeError,OSError):
                pass
            result.append(HallEntry(count,mid,cid,preview,frame))
    return result
