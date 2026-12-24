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


def screenshot_bundle(config,now,candidates):
    # The main renderer has exactly the same layout for approved screenshots.
    # Limit the config to screenshots to avoid re-rendering other cards.
    cfg={k:v for k,v in config.items() if k in {"year","screenshot_title"}}
    return render_extra_cards(cfg,now,None,None,{}, {}, {},[(c.shown(),c.reactions) for c in candidates])[0]


class CropModal(discord.ui.Modal):
    def __init__(self,vote):
        super().__init__(title=f"{vote.number}. kép kivágása")
        self.vote=vote
        self.generation=vote.generation
        self.bounds=discord.ui.TextInput(label="Bal, felső, jobb, alsó szélek (%)",
                                        placeholder="0, 20, 100, 80",max_length=40)
        self.add_item(self.bounds)

    async def on_submit(self, interaction):
        if not await self.vote.interaction_check(interaction):
            return
        await interaction.response.defer()
        review=self.vote.review
        async with review.lock:
            if (self.generation!=self.vote.generation or self.vote.decision is not None
                    or review.is_finished()):
                await interaction.followup.send("Az előnézet időközben változott.",ephemeral=True)
                return
            try:
                await review.source()
                candidate=self.vote.candidate
                previous=candidate.crop
                candidate.crop=parse_crop(self.bounds.value)
                try:
                    await asyncio.to_thread(candidate.shown)
                except ValueError:
                    candidate.crop=previous
                    raise
                await self.vote.refresh()
            except (PermissionError,discord.HTTPException):
                await review.abort("A képernyőképek hozzáférése vagy előnézete megváltozott.")
            except ValueError:
                await interaction.followup.send("Érvénytelen kivágás. A határok 0–100 közötti százalékok.",ephemeral=True)


class ScreenshotVote(discord.ui.View):
    """One full screenshot and an explicit accept/deny decision in a private DM."""
    def __init__(self,review,candidate,number,total):
        super().__init__(timeout=1800)
        self.review=review
        self.candidate=candidate
        self.number=number
        self.total=total
        self.decision=None
        self.generation=0
        self.message=None

    def heading(self):
        return f"**Képernyőkép {self.number}/{self.total}** · {self.candidate.reactions} reakció"

    async def interaction_check(self,interaction):
        return await self.review.interaction_check(interaction)

    async def refresh(self):
        self.generation+=1
        candidate=self.candidate
        content=(self.heading()+"\nElfogadás vagy elutasítás (elutasításkor jön a következő kép). Ha kell, előbb válaszd a kivágást."
                 "\nCsak engedélyezett, személyes adatoktól mentes képet fogadj el.")
        files=[]
        try:
            files.append(discord.File(BytesIO(candidate.image),filename=f"kep-{self.number}.png"))
            if candidate.crop!=(0,0,100,100):
                crop=await asyncio.to_thread(candidate.shown)
                files.append(discord.File(BytesIO(crop),filename=f"kivagas-{self.number}.png"))
                content+="\nAz első kép az eredeti; a második a kivágás előnézete."
            await self.review.source()
            if self.message is None:
                self.message=await self.review.requester.send(content,files=files,view=self,
                                                              allowed_mentions=NO_MENTIONS)
            else:
                await self.message.edit(content=content,attachments=files,view=self,allowed_mentions=NO_MENTIONS)
        finally:
            for file in files:
                file.close()

    async def decide(self,interaction,accepted):
        await interaction.response.defer()
        review=self.review
        async with review.lock:
            if review.is_finished() or self.decision is not None:
                return
            try:
                await review.source()
                self.decision=accepted
                self.generation+=1
                self.stop()
                if accepted:
                    await self.message.edit(content=self.heading()+"\n✅ Elfogadva.",view=None,
                                            allowed_mentions=NO_MENTIONS)
                else:
                    self.candidate.image=b""
                    await self.message.edit(content=self.heading()+"\n❌ Elutasítva. Keresem a következő jelöltet…",
                                            view=None,allowed_mentions=NO_MENTIONS)
                    replacement=await review.next_candidate()
                    if replacement is not None:
                        # New view/custom IDs: queued clicks on this discarded view
                        # can never accept the as-yet-unseen replacement image.
                        next_vote=ScreenshotVote(review,replacement,self.number,self.total)
                        next_vote.message=self.message
                        review.votes[self.number-1]=next_vote
                        review.candidates[self.number-1]=replacement
                        await next_vote.refresh()
                    else:
                        await self.message.edit(content=self.heading()+"\n❌ Elutasítva; nincs több betölthető jelölt.",
                                                view=None,allowed_mentions=NO_MENTIONS)
                await review.finish_if_ready()
            except (PermissionError,ValueError,discord.HTTPException):
                await review.abort("A képernyőképek ellenőrzése megszakadt. Nem készült jóváhagyott kártya.")

    async def on_timeout(self):
        async with self.review.lock:
            if self.decision is None and not self.review.is_finished():
                await self.review.abort("A képernyőkép-ellenőrzés lejárt. Új válogatáshoz /wrapped_extras.")

    @discord.ui.button(label="Elfogadás",style=discord.ButtonStyle.success)
    async def accept(self,interaction,button):
        await self.decide(interaction,True)

    @discord.ui.button(label="Elutasítás",style=discord.ButtonStyle.danger)
    async def deny(self,interaction,button):
        await self.decide(interaction,False)

    @discord.ui.button(label="Kivágás",style=discord.ButtonStyle.secondary)
    async def crop(self,interaction,button):
        if self.review.is_finished() or self.decision is not None:
            await interaction.response.send_message("Ez a kép már el lett bírálva.",ephemeral=True)
            return
        await interaction.response.send_modal(CropModal(self))


class ScreenshotReview:
    """One owner-only review; finish only after all (up to four) votes arrive."""
    def __init__(self,guild,requester,config,now,shortlist,resolve_channel):
        self.guild=guild
        self.requester=requester
        self.config=config
        self.now=now
        self.resolve_channel=resolve_channel
        self.remaining=list(shortlist)[:15]
        random.shuffle(self.remaining)
        self.candidates=[]
        self.votes=[]
        self.ready=False
        self.finished=False
        self.lock=asyncio.Lock()

    async def source(self):
        try:
            current=load_config()
        except (ValueError,TypeError,KeyError,OSError) as exc:
            raise PermissionError("Screenshot config changed") from exc
        if (not current or current.get("year")!=self.config["year"]
                or current.get("screenshot_thread")!=self.config.get("screenshot_thread")):
            raise PermissionError("Screenshot source changed")
        channel=await self.resolve_channel(self.guild,self.requester,self.config["screenshot_thread"])
        if not isinstance(channel,discord.Thread):
            raise PermissionError("Screenshot source must be a thread")
        return channel

    async def next_candidate(self):
        channel=await self.source()
        start=datetime(self.config["year"],1,1,tzinfo=BUDAPEST)
        end=min(self.now,datetime(self.config["year"]+1,1,1,tzinfo=BUDAPEST))
        while self.remaining:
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
                    return Candidate(mid,count,data)
            except (discord.HTTPException,asyncio.TimeoutError):
                continue
        return None

    async def collect(self):
        while self.remaining and len(self.candidates)<4:
            candidate=await self.next_candidate()
            if candidate is None:
                break
            self.candidates.append(candidate)

    async def interaction_check(self,interaction):
        if (interaction.user.id != self.requester.id or interaction.guild_id is not None):
            await interaction.response.send_message("Ezt csak a Wrappedet kérő tulajdonos használhatja DM-ben.",ephemeral=True)
            return False
        return True

    def is_finished(self):
        return self.finished

    def clear(self):
        self.finished=True
        for vote in self.votes:
            vote.stop()
        for candidate in self.candidates:
            candidate.image=b""
        self.candidates.clear()
        self.remaining.clear()

    async def abort(self,text):
        if self.finished:
            return
        self.clear()
        for vote in self.votes:
            if vote.message is not None:
                try:
                    await vote.message.edit(content=vote.heading()+"\n"+text,view=None,allowed_mentions=NO_MENTIONS)
                except discord.HTTPException:
                    pass
        try:
            await self.requester.send(text,allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            pass

    async def finish_if_ready(self):
        if self.finished or not self.ready or any(v.decision is None for v in self.votes):
            return
        accepted=[v.candidate for v in self.votes if v.decision is True]
        await self.source()
        if accepted:
            name,buf,alt=await asyncio.to_thread(screenshot_bundle,self.config,self.now,accepted)
            file=discord.File(buf,filename=name,description=alt)
            try:
                await self.source()
                await self.requester.send(
                    f"✅ {len(accepted)}/{len(self.votes)} kép elfogadva. A végleges kártya csak DM-ben; kézzel oszthatod meg. Új válogatáshoz /wrapped_extras.",
                    file=file,allowed_mentions=NO_MENTIONS)
            finally:
                file.close()
        else:
            await self.requester.send("Minden kép elutasítva, ezért nem készült kártya. Új válogatáshoz /wrapped_extras.",
                                      allowed_mentions=NO_MENTIONS)
        self.clear()

    async def send(self):
        await self.collect()
        if not self.candidates:
            await self.requester.send("Nem sikerült megfelelő képernyőképet betölteni.",allowed_mentions=NO_MENTIONS)
            self.clear()
            return False
        self.votes=[ScreenshotVote(self,c,i,len(self.candidates))
                    for i,c in enumerate(self.candidates,1)]
        # Each candidate gets a separate DM and independent two-way decision.
        # All of them must be delivered and explicitly voted on before finalizing.
        async with self.lock:
            for vote in self.votes:
                await vote.refresh()
            self.ready=True
            await self.finish_if_ready()
        return True


async def send_screenshot_review(guild,requester,config,now,shortlist,resolve_channel):
    review=ScreenshotReview(guild,requester,config,now,shortlist,resolve_channel)
    try:
        if await review.send():
            return review
        return None
    except Exception:
        await review.abort("A képernyőkép-ellenőrzés megszakadt. Új válogatáshoz /wrapped_extras.")
        raise
