"""Resolve current guild member names and historical voice channel labels."""
import discord

async def current_names(guild, ids):
    """Use current guild membership, not global users or stale author IDs."""
    ids=set(ids)
    names={}
    for uid in ids:
        member=guild.get_member(uid)
        if member is not None and isinstance(member.display_name,str) and not member.bot:
            names[uid]=member.display_name
    # A complete member cache answers membership authoritatively. If it is
    # incomplete, fetch current membership once rather than calling per past user.
    if guild.chunked is False and ids.difference(names):
        try:
            async for member in guild.fetch_members(limit=None):
                if member.id in ids and not member.bot:
                    names[member.id]=member.display_name
        except discord.HTTPException:
            pass  # Keep the verified cache entries; do not print raw IDs.
    return names


async def voice_names(guild, requester, ids, aliases):
    """Keep historical join totals even if the voice room no longer exists."""
    names={}
    for cid in ids:
        channel=guild.get_channel(cid)
        if channel is None:
            try:
                channel=await guild.fetch_channel(cid)
            except (discord.NotFound,discord.Forbidden,discord.HTTPException,TypeError):
                channel=None
        if channel is not None:
            if channel.permissions_for(requester).view_channel and isinstance(channel.name,str):
                names[cid]=channel.name
            else:
                names[cid]="Nem elérhető hangcsatorna"
        else:
            names[cid]=aliases.get(str(cid),"Törölt / nem elérhető hangcsatorna")
    return names
