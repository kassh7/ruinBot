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
