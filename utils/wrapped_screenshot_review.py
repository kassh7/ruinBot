"""Owner-only, bounded, in-memory review of Discord screenshot candidates."""
import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
import random
import re
from urllib.parse import urlsplit

import aiohttp
import discord
from PIL import Image

from utils.wrapped_extra_cards import decode_screenshot, render_extra_cards
from utils.wrapped_extras import is_still_attachment, load_config
from utils.wordcloud import BUDAPEST

MAX_BYTES=8*1024*1024
PREVIEW_BYTES=2*1024*1024
NO_MENTIONS=discord.AllowedMentions.none()


def allowed_attachment_url(url, attachment_id, channel_id):
    """Only Discord's own attachment path, not URLs supplied in messages."""
    try:
        if not isinstance(url,str) or len(url)>4096:
            return False
        p=urlsplit(url)
        return (p.scheme=="https" and p.hostname in {"cdn.discordapp.com","media.discordapp.net"}
                and not p.username and not p.password and p.port in (None,443)
                and p.path.startswith(f"/attachments/{channel_id}/{attachment_id}/"))
    except ValueError:
        return False


def safe_preview(data):
    """Sanitized full-image preview, with bounded bytes and no metadata."""
    img=decode_screenshot(data)
    img.info.clear()
    img.thumbnail((2400,2400),Image.Resampling.LANCZOS)
    for _ in range(8):
        out=BytesIO()
        img.save(out,"PNG")
        if out.tell()<=PREVIEW_BYTES:
            return out.getvalue()
        img.thumbnail((max(1,int(img.width*.8)),max(1,int(img.height*.8))), Image.Resampling.LANCZOS)
    raise ValueError("Screenshot too large")


async def download_screenshot(attachment, channel_id):
    if (not is_still_attachment(attachment)
            or not allowed_attachment_url(attachment.url,attachment.id,channel_id)):
        return None
    try:
        timeout=aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(attachment.url,allow_redirects=False) as response:
                if (response.status!=200 or response.content_type not in {"image/png","image/jpeg","image/webp"}
                        or response.content_length is not None and response.content_length>MAX_BYTES):
                    return None
                data=bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(data)+len(chunk)>MAX_BYTES:
                        return None
                    data.extend(chunk)
        return await asyncio.to_thread(safe_preview,bytes(data))
    except (aiohttp.ClientError,asyncio.TimeoutError,OSError,ValueError,Image.DecompressionBombError):
        return None


@dataclass
class Candidate:
    message_id: int
    reactions: int
    image: bytes=field(repr=False)
    crop: tuple[int,int,int,int]=(0,0,100,100)

    def shown(self):
        if self.crop==(0,0,100,100):
            return self.image
        img=decode_screenshot(self.image)
        l,t,r,b=self.crop
        bounds=(round(l*img.width/100),round(t*img.height/100),
                round(r*img.width/100),round(b*img.height/100))
        if bounds[2]<=bounds[0] or bounds[3]<=bounds[1]:
            raise ValueError("Crop too small")
        buf=BytesIO()
        img.crop(bounds).save(buf,"PNG")
        return buf.getvalue()


def parse_crop(text):
    values=tuple(map(int,re.split(r"[\s,;]+",text.strip())))
    if (len(values)!=4 or not all(0<=v<=100 for v in values)
            or values[0]>=values[2] or values[1]>=values[3]):
        raise ValueError("Expected left, top, right, bottom percentages")
    return values


def parse_slots(text,count):
    values=set(map(int,re.split(r"[\s,;]+",text.strip())))
    if not values or not all(1<=n<=count for n in values):
        raise ValueError("Invalid screenshot numbers")
    return sorted(values,reverse=True)


def screenshot_bundle(config,now,candidates):
    # The main renderer has exactly the same layout for approved screenshots.
    # Limit the config to screenshots to avoid re-rendering other cards.
    cfg={k:v for k,v in config.items() if k in {"year","screenshot_title"}}
    return render_extra_cards(cfg,now,None,None,{}, {}, {},[(c.shown(),c.reactions) for c in candidates])[0]


class ReviewModal(discord.ui.Modal):
    def __init__(self,review,mode):
        super().__init__(title="Képek kizárása" if mode=="exclude" else "Kép kivágása")
        self.review=review
        self.mode=mode
        self.generation=review.generation
        self.slots=discord.ui.TextInput(label="Képszám(ok)" if mode=="exclude" else "Képszám",
                                       placeholder="1, 3" if mode=="exclude" else "1",max_length=16)
        self.add_item(self.slots)
        if mode=="crop":
            self.bounds=discord.ui.TextInput(label="Bal, felső, jobb, alsó szélek (%)",
                                            placeholder="0, 20, 100, 80",max_length=40)
            self.add_item(self.bounds)

    async def on_submit(self, interaction):
        if not await self.review.interaction_check(interaction):
            return
        await interaction.response.defer()
        async with self.review.lock:
            if self.generation!=self.review.generation or self.review.is_finished():
                await interaction.followup.send("Az előnézet időközben változott. Nyisd meg újra.",ephemeral=True)
                return
            try:
                slots=parse_slots(self.slots.value,len(self.review.candidates))
                if self.mode=="crop":
                    if len(slots)!=1:
                        raise ValueError("Only one screenshot at a time")
                    candidate=self.review.candidates[slots[0]-1]
                    previous=candidate.crop
                    candidate.crop=parse_crop(self.bounds.value)
                    try:
                        candidate.shown()
                    except ValueError:
                        candidate.crop=previous
                        raise
                else:
                    for slot in slots:
                        self.review.candidates.pop(slot-1)
                await self.review.refresh()
            except (PermissionError,discord.HTTPException):
                await self.review.reject_changed(interaction)
            except ValueError:
                await interaction.followup.send("Érvénytelen képszám vagy kivágás. A határok 0–100 közötti százalékok.",ephemeral=True)


class ScreenshotReview(discord.ui.View):
    """One DM with numbered screenshots and an exact candidate-card preview.

    Approve is explicit, never posts to a guild, and no data survives timeout.
    Excluding removes the selected image, then replacements can be requested.
    """
    def __init__(self,guild,requester,config,now,shortlist,resolve_channel):
        super().__init__(timeout=1800)
        self.guild=guild
        self.requester=requester
        self.config=config
        self.now=now
        self.resolve_channel=resolve_channel
        self.remaining=list(shortlist)
        random.shuffle(self.remaining)
        self.candidates=[]
        self.generation=0
        self.message=None
        self.lock=asyncio.Lock()

    async def source(self):
        current=load_config()
        if (not current or current.get("year")!=self.config["year"]
                or current.get("screenshot_thread")!=self.config.get("screenshot_thread")):
            raise PermissionError("Screenshot source changed")
        channel=await self.resolve_channel(self.guild,self.requester,self.config["screenshot_thread"])
        if not isinstance(channel,discord.Thread):
            raise ValueError("Screenshot source must be a thread")
        return channel

    async def replenish(self):
        channel=await self.source()
        start=datetime(self.config["year"],1,1,tzinfo=BUDAPEST)
        end=min(self.now,datetime(self.config["year"]+1,1,1,tzinfo=BUDAPEST))
        while self.remaining and len(self.candidates)<4:
            mid,count=self.remaining.pop()
            try:
                msg=await channel.fetch_message(mid)
                if (msg.author.bot or msg.webhook_id or not start<=msg.created_at<end):
                    continue
                attachment=next((a for a in msg.attachments if is_still_attachment(a)),None)
                if attachment is None:
                    continue
                data=await download_screenshot(attachment,channel.id)
                if data:
                    self.candidates.append(Candidate(mid,count,data))
            except (discord.HTTPException,asyncio.TimeoutError):
                continue

    async def interaction_check(self,interaction):
        if (interaction.user.id != self.requester.id or interaction.guild_id is not None):
            await interaction.response.send_message("Ezt csak a Wrappedet kérő tulajdonos használhatja DM-ben.",ephemeral=True)
            return False
        return True

    def clear(self):
        self.candidates.clear()
        self.remaining.clear()
        self.stop()

    async def on_timeout(self):
        self.clear()
        if self.message:
            try:
                await self.message.edit(content="A képernyőkép-ellenőrzés lejárt. Új előnézethez /wrapped_extras.",view=None)
            except discord.HTTPException:
                pass

    async def refresh(self):
        await self.source()
        self.generation+=1
        files=[]
        try:
            content="**Képernyőképek ellenőrzése** (csak neked)\n"
            if self.candidates:
                lines=[]
                for i,c in enumerate(self.candidates,1):
                    lines.append(f"{i}. kép · {c.reactions} reakció"+
                                 (" · kivágva" if c.crop!=(0,0,100,100) else ""))
                    # Show the full source image, even after crop, for context.
                    files.append(discord.File(BytesIO(c.image),filename=f"kep-{i}.png"))
                _,buf,alt=await asyncio.to_thread(screenshot_bundle,self.config,self.now,self.candidates)
                files.append(discord.File(buf,filename="kartya-elonezet.png",description=alt))
                content+="\n".join(lines)+"\nA kártya előnézete az utolsó kép."
            else:
                content+="Nincs kiválasztott kép."
            content+="\nHa valamelyik kimaradjon, használd a Kizárás gombot; a Másik képet gomb betölti a hiányzó helyeket. A Kivágásnál a kép szélei százalékban értendők."
            content+="\nCsak akkor hagyd jóvá, ha az érintettek engedélye és a személyes adatok takarása rendben van."
            self.approve.disabled=not self.candidates
            self.exclude.disabled=not self.candidates
            self.crop.disabled=not self.candidates
            self.replacement.disabled=len(self.candidates)>=4 or not self.remaining
            if self.message is None:
                self.message=await self.requester.send(content,files=files,view=self,allowed_mentions=NO_MENTIONS)
            else:
                await self.message.edit(content=content,attachments=files,view=self,allowed_mentions=NO_MENTIONS)
        finally:
            for file in files:
                file.close()

    async def reject_changed(self,interaction):
        self.clear()
        if self.message:
            await self.message.edit(content="A képernyőképek hozzáférése megváltozott. Nem készült jóváhagyott kártya.",view=None,attachments=[])
        else:
            await interaction.followup.send("A screenshot forrás már nem olvasható.",ephemeral=True)

    @discord.ui.button(label="Jóváhagyás",style=discord.ButtonStyle.success)
    async def approve(self,interaction,button):
        await interaction.response.defer()
        async with self.lock:
            if self.is_finished() or not self.candidates:
                return
            try:
                await self.source()
                name,buf,alt=await asyncio.to_thread(screenshot_bundle,self.config,self.now,self.candidates)
                await self.source()
            except (PermissionError,ValueError,discord.HTTPException):
                await self.reject_changed(interaction)
                return
            file=discord.File(buf,filename=name,description=alt)
            try:
                await self.message.edit(content="✅ Jóváhagyott képernyőkép-kártya. Csak DM-ben; kézzel oszthatod meg.",
                                        attachments=[file],view=None,allowed_mentions=NO_MENTIONS)
            finally:
                file.close()
                self.clear()

    @discord.ui.button(label="Kizárás",style=discord.ButtonStyle.danger)
    async def exclude(self,interaction,button):
        await interaction.response.send_modal(ReviewModal(self,"exclude"))

    @discord.ui.button(label="Kivágás",style=discord.ButtonStyle.secondary)
    async def crop(self,interaction,button):
        await interaction.response.send_modal(ReviewModal(self,"crop"))

    @discord.ui.button(label="Másik képet",style=discord.ButtonStyle.primary)
    async def replacement(self,interaction,button):
        await interaction.response.defer()
        async with self.lock:
            if self.is_finished():
                return
            try:
                await self.replenish()
                await self.refresh()
            except (PermissionError,ValueError,discord.HTTPException):
                await self.reject_changed(interaction)


async def send_screenshot_review(guild,requester,config,now,shortlist,resolve_channel):
    review=ScreenshotReview(guild,requester,config,now,shortlist,resolve_channel)
    try:
        await review.replenish()
        if not review.candidates:
            await requester.send("Nem sikerült megfelelő képernyőképet betölteni.",allowed_mentions=NO_MENTIONS)
            review.clear()
            return None
        await review.refresh()
        return review
    except Exception:
        review.clear()
        raise
