"""Discord-specific scanning for optional owner-only companion cards."""
import asyncio
from collections import Counter
from datetime import datetime, timedelta
import heapq
import inspect
import random

import discord

from utils.wrapped_extras import (CreatorStats, VoiceStats, excluded_ids, is_media_attachment,
                                  is_still_attachment, trip_dates)
from utils.wordcloud import BUDAPEST
from utils.wrapped_names import current_names, voice_names
from utils.wrapped_checkpoint import load_extra_checkpoint, save_extra_checkpoint
from utils.wrapped_screenshot_review import download_screenshot

NO_MENTIONS=discord.AllowedMentions.none()


async def resolve_channel(guild, requester, cid):
    # fetch_channel also resolves archived threads absent from cache; never look
    # outside the guild selected by the interaction.
    channel=guild.get_channel(cid) or guild.get_thread(cid) or await guild.fetch_channel(cid)
    if not isinstance(channel,(discord.TextChannel,discord.Thread)) or channel.guild.id!=guild.id:
        raise ValueError("Invalid configured channel")
    for member in (guild.me,requester):
        permissions=channel.permissions_for(member)
        if not (permissions.view_channel and permissions.read_message_history):
            raise PermissionError("Unreadable configured channel")
        if isinstance(channel,discord.Thread) and channel.is_private() and not permissions.manage_threads:
            await channel.fetch_member(member.id)
    return channel


async def history(channel,start,end):
    if start>=end:
        return
    async for msg in channel.history(limit=None,after=start-timedelta(milliseconds=1),before=end):
        if start<=msg.created_at<end:
            yield msg


async def scan_extras(guild,requester,config,now,approved,discover_channels,public_channel,status,
                      prepare=False,fresh=False,precomputed_chat=None,precomputed_channels=None,persist=False):
    year=config["year"]
    start=datetime(year,1,1,tzinfo=BUDAPEST)
    end=min(datetime(year+1,1,1,tzinfo=BUDAPEST),now)
    voice=creators=None
    chat_days=Counter()
    source_channels=[]
    public_channels=[]
    screenshots=[]
    shortlist=[]
    if "trip" in config:
        public_channels=(precomputed_channels if precomputed_channels is not None
                         else await discover_channels(guild,requester,excluded_ids(config)))
    trip_ids={ch.id for ch in public_channels}
    saved=None if fresh else await asyncio.to_thread(load_extra_checkpoint,guild.id,config,end,trip_ids)
    old_ids=set()
    cutoff=None
    if saved:
        voice,creators,chat_days,old_ids,cutoff=saved
    lower=cutoff if cutoff is not None else start
    if "voice_log" in config:
        await status.edit(content="📊 Privát Wrapped: voice napló…")
        ch=await resolve_channel(guild,requester,config["voice_log"])
        source_channels.append(ch.id)
        voice=voice if voice is not None else VoiceStats(config["afk_channels"])
        async for msg in history(ch,lower,end):
            if not msg.author.bot:
                continue
            for emb in msg.embeds:
                # Dyno puts the join and the target channel into its description.
                if voice.add(msg.created_at,emb.description,emb.footer.text):
                    break
    if "source_channel" in config:
        await status.edit(content="📊 Privát Wrapped: forráskreditek (média letöltése nélkül)…")
        ch=await resolve_channel(guild,requester,config["source_channel"])
        source_channels.append(ch.id)
        creators=creators if creators is not None else CreatorStats()
        async for msg in history(ch,lower,end):
            if not msg.author.bot and not msg.webhook_id and any(is_media_attachment(a) for a in msg.attachments):
                creators.add(msg.content)
    if "trip" in config:
        await status.edit(content="📊 Privát Wrapped: utazás alatti chataktivitás…")
        first,_,_,last=trip_dates(config["trip"])
        lo=datetime.combine(first,datetime.min.time(),BUDAPEST)
        hi=min(datetime.combine(last,datetime.min.time(),BUDAPEST),end)
        if precomputed_chat is not None:
            chat_days=Counter({day:n for day,n in precomputed_chat.items() if first<=day<last})
        elif lo<hi:
            semaphore=asyncio.Semaphore(4)
            async def worker(ch):
                async with semaphore:
                    channel_start=max(lo,cutoff) if cutoff is not None and ch.id in old_ids else lo
                    async for msg in history(ch,channel_start,hi):
                        if (not msg.author.bot and not msg.webhook_id
                                and msg.type in (discord.MessageType.default,discord.MessageType.reply)):
                            chat_days[msg.created_at.astimezone(BUDAPEST).date()]+=1
            async with asyncio.TaskGroup() as group:
                for ch in public_channels:
                    group.create_task(worker(ch))
    async def check_sources():
        # Recheck source permissions after aggregation and image retrieval.
        for cid in source_channels:
            await resolve_channel(guild,requester,cid)
        for channel in public_channels:
            current=(guild.get_thread(channel.id) or channel) if isinstance(channel,discord.Thread) else guild.get_channel(channel.id)
            allowed=public_channel(current,guild,requester) if current is not None else False
            if inspect.isawaitable(allowed):
                allowed=await allowed
            if not allowed:
                raise PermissionError("Source permissions changed")
    # Persist completed aggregates independently of screenshot selection and
    # rendering, after confirming the configured sources are still readable.
    if prepare or persist:
        await check_sources()
        await asyncio.to_thread(save_extra_checkpoint,guild.id,config,end,trip_ids,voice,creators,chat_days)

    if "screenshot_thread" in config and not prepare:
        await status.edit(content="📊 Privát Wrapped: képernyőkép-jelöltek…")
        ch=await resolve_channel(guild,requester,config["screenshot_thread"])
        source_channels.append(ch.id)
        if not isinstance(ch,discord.Thread):
            raise ValueError("Screenshot source must be a thread")
        heap=[]
        candidates={}
        async for msg in history(ch,start,end):
            if msg.author.bot or msg.webhook_id:
                continue
            attachment=next((a for a in msg.attachments if is_still_attachment(a)),None)
            if attachment is None:
                continue
            count=sum(r.count for r in msg.reactions)
            key=(count,-msg.id)
            if len(heap)<15:
                heapq.heappush(heap,key)
            elif key>heap[0]:
                heapq.heapreplace(heap,key)
            if msg.id in approved:
                candidates[msg.id]=(attachment,count)
        shortlist=[(-negative_id,count) for count,negative_id in sorted(heap,reverse=True)]
        if approved:
            if set(candidates)!=approved:
                raise ValueError("Approved ID not an eligible screenshot in this year's thread")
            # Owner explicitly checked these original screenshots. No retrieval
            # of unapproved images, including candidates for the shortlist.
            await resolve_channel(guild,requester,ch.id)
            for mid in random.sample(sorted(candidates),min(4,len(candidates))):
                attachment,count=candidates[mid]
                data=await download_screenshot(attachment,ch.id)
                if data is not None:
                    screenshots.append((data,count))
    # Screenshot resolution is always current and never stored in a checkpoint.
    if not prepare:
        await check_sources()
    if voice is not None and not voice.recognized:
        # An unknown/unpopulated log is not zero activity.
        voice=None
    names={}
    members={}
    if voice:
        names=await voice_names(guild,requester,voice.channels,config.get("voice_channel_names",{}))
        members=await current_names(guild,voice.member_days)
    return voice,creators,chat_days,names,members,screenshots,shortlist,cutoff
