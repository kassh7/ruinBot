"""Private persistent exclusions and owner-only live Hall of Fame review."""
import asyncio
import gzip
import json
from pathlib import Path
import re

import discord

from utils.wrapped_checkpoint import atomic_json
from utils.wrapped_hall import collect_hall_entries
from utils.wrapped_cards import render_hall_card

ROOT=Path("usr/wrapped_hall_exclusions")
MAX_EXCLUSIONS=100
NO_MENTIONS=discord.AllowedMentions.none()
ID_OR_LINK=re.compile(r"(?:https://(?:www\.)?discord(?:app)?\.com/channels/(\d{1,20})/(\d{1,20})/)?(\d{1,20})")


def exclusion_path(guild_id,year,root=None):
    return (ROOT if root is None else Path(root))/f"{int(guild_id)}-{int(year)}.json.gz"


def load_hall_exclusions(guild_id,year,root=None):
    path=exclusion_path(guild_id,year,root)
    try:
        with gzip.open(path,"rt",encoding="utf-8") as file:
            value=json.load(file)
    except FileNotFoundError:
        return set()
    if (not isinstance(value,list) or len(value)>MAX_EXCLUSIONS
            or any(type(mid) is not int or mid<=0 or mid>=2**64 for mid in value)):
        raise ValueError("Invalid Hall of Fame exclusions")
    return set(value)


def change_hall_exclusions(guild_id,year,ids,restore=False,root=None):
    if any(type(mid) is not int or mid<=0 or mid>=2**64 for mid in ids):
        raise ValueError("Invalid message ID")
    former=load_hall_exclusions(guild_id,year,root)
    updated=former-set(ids) if restore else former|set(ids)
    if len(updated)>MAX_EXCLUSIONS:
        raise ValueError("Too many exclusions")
    atomic_json(exclusion_path(guild_id,year,root),sorted(updated))
    return updated


def parse_hall_ids(value,guild_id):
    values=set()
    for part in re.split(r"[,\s]+",value.strip()):
        match=ID_OR_LINK.fullmatch(part)
        if not match or match[1] and int(match[1])!=guild_id:
            raise ValueError("Invalid ID or link")
        mid=int(match[3])
        if not 0<mid<2**64:
            raise ValueError("Invalid message ID")
        values.add(mid)
    if not values or len(values)>MAX_EXCLUSIONS:
        raise ValueError("Invalid message ID list")
    return values


def hall_links(guild_id,entries):
    return " · ".join(f"[H{i}](https://discord.com/channels/{guild_id}/{entry.channel_id}/{entry.message_id})"
                      for i,entry in enumerate(entries,1))


class HallReviewView(discord.ui.View):
    def __init__(self,review,entries):
        super().__init__(timeout=1800)
        self.review=review
        if entries:
            menu=discord.ui.Select(placeholder="Melyik üzenet maradjon ki?",
                min_values=1,max_values=len(entries),
                options=[discord.SelectOption(label=f"H{i} · {entry.count} reakció",
                          description=f"#{review.channel_names.get(entry.channel_id,'csatorna')}"[:100],
                          value=str(entry.message_id)) for i,entry in enumerate(entries,1)])
            menu.callback=self.exclude
            self.menu=menu
            self.add_item(menu)
        if review.undo:
            button=discord.ui.Button(label="Utolsó kizárás visszavonása",style=discord.ButtonStyle.secondary)
            button.callback=self.restore
            self.add_item(button)
        if review.confirmation:
            button=discord.ui.Button(label="Hall of Fame jóváhagyása",style=discord.ButtonStyle.success)
            button.callback=self.confirm
            self.confirm_button=button
            self.add_item(button)

    async def confirm(self,interaction):
        await self.review.confirm(interaction,self)

    async def interaction_check(self,interaction):
        if interaction.user.id!=self.review.requester.id or interaction.guild_id is not None:
            await interaction.response.send_message("Ezt csak a Wrappedet kérő tulajdonos használhatja DM-ben.",ephemeral=True)
            return False
        return True

    async def exclude(self,interaction):
        await self.review.change(interaction,{int(mid) for mid in self.menu.values},False,self)

    async def restore(self,interaction):
        await self.review.change(interaction,set(self.review.undo),True,self)

    async def on_timeout(self):
        if self.review.view is self and self.review.message is not None:
            if self.review.confirmation and not self.review.confirmation.done():
                self.review.confirmation.set_result(None)
            try:
                await self.review.message.edit(view=None)
            except discord.HTTPException:
                pass


class HallReview:
    def __init__(self,guild,requester,year,scope,channel_names,candidates,channels,cutoff,can_scan_channel,scope_unchanged,
                 require_confirmation=False,initial_exclusions=None):
        self.guild=guild
        self.requester=requester
        self.year=year
        self.scope=scope
        self.channel_names=channel_names
        self.candidates=candidates
        self.channels=channels
        self.cutoff=cutoff
        self.can_scan_channel=can_scan_channel
        self.scope_unchanged=scope_unchanged
        self.lock=asyncio.Lock()
        self.undo=set()
        self.message=None
        self.view=None
        self.confirmation=asyncio.get_running_loop().create_future() if require_confirmation else None
        self.entries=[]
        self.expected_exclusions=initial_exclusions

    async def send(self,entries):
        if not entries and not self.confirmation:
            return
        await self.refresh(entries,initial=True)

    async def refresh(self,entries,initial=False):
        if not await self.scope_unchanged():
            raise PermissionError("Wrapped source scope changed")
        view=HallReviewView(self,entries)
        body="**Hall of Fame – privát ellenőrzés**\n"
        body+="Válaszd ki a kihagyandó üzeneteket. A következő helyezettek automatikusan bekerülnek. A kizárás ennél az évnél megmarad, így a januári Wrapped is figyelembe veszi."
        if self.confirmation:
            body+="\nHa kész vagy, hagyd jóvá a végleges válogatást."
        if entries:
            body+="\n"+hall_links(self.guild.id,entries)
        else:
            body+="\nNincs további üzenet."
        if initial and not self.confirmation:
            self.message=await self.requester.send(body,view=view,allowed_mentions=NO_MENTIONS,suppress_embeds=True)
        else:
            card=await asyncio.to_thread(render_hall_card,self.year,self.scope,self.channel_names,
                [entry.hit for entry in entries],{entry.message_id:entry.excerpt for entry in entries},
                {entry.message_id:entry.frame for entry in entries},self.cutoff)
            # Verify again after rendering and before the DM leaves this process.
            if not await self.scope_unchanged():
                raise PermissionError("Wrapped source scope changed")
            attachment=discord.File(card.png(),filename="wrapped-hall-of-fame.png",
                                    description="Hall of Fame – frissített kártya")
            try:
                if initial:
                    self.message=await self.requester.send(body,file=attachment,view=view,
                        suppress_embeds=True,allowed_mentions=NO_MENTIONS)
                else:
                    await self.message.edit(content=body,attachments=[attachment],view=view,
                                            suppress=True,allowed_mentions=NO_MENTIONS)
            finally:
                attachment.close()
        if self.view:
            self.view.stop()
        self.view=view
        self.entries=entries

    async def confirm(self,interaction,view):
        await interaction.response.defer()
        async with self.lock:
            if view is not self.view or view.is_finished() or not self.confirmation or self.confirmation.done():
                return
            try:
                if not await self.scope_unchanged():
                    raise PermissionError("Wrapped source scope changed")
                if self.expected_exclusions!=load_hall_exclusions(self.guild.id,self.year):
                    raise PermissionError("Hall exclusions changed")
                await self.message.edit(content="✅ Hall of Fame jóváhagyva.\n"+hall_links(self.guild.id,self.entries),
                                        view=None,allowed_mentions=NO_MENTIONS)
                view.stop()
                if not self.confirmation.done():
                    self.confirmation.set_result((self.entries,self.expected_exclusions))
            except (OSError,ValueError,discord.HTTPException):
                if not self.confirmation.done():
                    self.confirmation.set_result(None)
                await interaction.followup.send("Az ellenőrzés megváltozott; indítsd újra a Wrappedet.",ephemeral=True)

    async def wait_confirmation(self):
        try:
            result=await asyncio.wait_for(self.confirmation,timeout=1800)
            if result is None:
                raise TimeoutError("Hall review not confirmed")
            return result
        finally:
            async with self.lock:
                if self.view:
                    self.view.stop()
                if self.message:
                    try:
                        await self.message.edit(view=None)
                    except discord.HTTPException:
                        pass

    async def change(self,interaction,ids,restore,view):
        await interaction.response.defer()
        async with self.lock:
            if view is not self.view or view.is_finished():
                await interaction.followup.send("Az előnézet időközben változott, válassz újra.",ephemeral=True)
                return
            try:
                if not await self.scope_unchanged():
                    raise PermissionError("Wrapped source scope changed")
                before=load_hall_exclusions(self.guild.id,self.year)
                excluded=change_hall_exclusions(self.guild.id,self.year,ids,restore)
                self.undo=set() if restore else excluded-before
                entries=await collect_hall_entries(self.candidates,self.guild,self.requester,
                    self.channels,self.can_scan_channel,excluded)
                await self.refresh(entries)
                self.expected_exclusions=excluded
            except (OSError,ValueError,EOFError,discord.HTTPException):
                await interaction.followup.send("A módosítás vagy az előnézet nem sikerült. "
                    "A mentett kizárásokat a /wrapped_hall_exclude paranccsal ellenőrizheted.",ephemeral=True)
