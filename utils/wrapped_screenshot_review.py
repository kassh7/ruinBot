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


def allowed_upload_url(attachment, channel_id):
    """Only Discord-resolved modal attachments, including ephemeral uploads."""
    if allowed_attachment_url(attachment.url,attachment.id,channel_id):
        return True
    try:
        if not attachment.ephemeral or not isinstance(attachment.url,str) or len(attachment.url)>4096:
            return False
        p=urlsplit(attachment.url)
        return (p.scheme=="https" and p.hostname in {"cdn.discordapp.com","media.discordapp.net"}
                and not p.username and not p.password and p.port in (None,443)
                and re.fullmatch(r"/ephemeral-attachments/\d{1,20}/"+str(attachment.id)+r"/[^/]+",p.path) is not None)
    except ValueError:
        return False


async def download_screenshot(attachment, channel_id):
    if (not is_still_attachment(attachment)
            or not allowed_attachment_url(attachment.url,attachment.id,channel_id)):
        return None
    return await download_image(attachment.url)


async def download_uploaded_screenshot(attachment, channel_id):
    if not is_still_attachment(attachment) or not allowed_upload_url(attachment,channel_id):
        return None
    return await download_image(attachment.url)


async def download_image(url):
    try:
        timeout=aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url,allow_redirects=False) as response:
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
def screenshot_bundle(config,now,candidates):
    # The main renderer has exactly the same layout for approved screenshots.
    # Limit the config to screenshots to avoid re-rendering other cards.
    cfg={k:v for k,v in config.items() if k in {"year","screenshot_title"}}
    return render_extra_cards(cfg,now,None,None,{}, {}, {},[(c.image,c.reactions) for c in candidates])[0]


class CropUploadModal(discord.ui.Modal):
    def __init__(self,vote):
        super().__init__(title=f"{vote.number}. kivágott kép elfogadása",timeout=1800)
        self.vote=vote
        self.generation=vote.generation
        self.upload=discord.ui.FileUpload(required=True,min_values=1,max_values=1)
        self.add_item(discord.ui.Label(text="Kivágott kép",
            description="PNG, JPG vagy WEBP, max. 8 MB. Beküldéskor ezt a képet fogadod el.",
            component=self.upload))

    async def on_submit(self, interaction):
        if not await self.vote.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True,thinking=True)
        review=self.vote.review
        async with review.lock:
            if (self.generation!=self.vote.generation or self.vote.decision is not None
                    or review.is_finished() or self.vote.is_finished()):
                await interaction.followup.send("Az előnézet időközben változott.",ephemeral=True)
                return
            try:
                await review.source()
                files=self.upload.values
                data=(await download_uploaded_screenshot(files[0],interaction.channel_id)
                      if len(files)==1 else None)
                if data is None:
                    await interaction.followup.send(
                        "Nem sikerült betölteni a képet. Egy PNG, JPG vagy WEBP fájlt tölts fel, legfeljebb 8 MB méretben. Próbáld újra.",ephemeral=True)
                    return
                await self.vote.decide_locked(True,cropped=data)
                if self.vote.decision is True:
                    await interaction.followup.send("✅ A kivágott kép elfogadva.",ephemeral=True)
            except (PermissionError,ValueError,discord.HTTPException):
                await review.abort("A képernyőképek ellenőrzése megszakadt. Nem készült jóváhagyott kártya.")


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
        content=(self.heading()+"\nElfogadás vagy elutasítás (elutasításkor jön a következő kép). Ha kivágod a képet a saját gépeden, töltsd fel és fogadd el a kivágott változatot."
                 "\nCsak engedélyezett, személyes adatoktól mentes képet fogadj el.")
        files=[]
        try:
            files.append(discord.File(BytesIO(candidate.image),filename=f"kep-{self.number}.png"))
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
                await self.decide_locked(accepted)
            except (PermissionError,ValueError,discord.HTTPException):
                await review.abort("A képernyőképek ellenőrzése megszakadt. Nem készült jóváhagyott kártya.")

    async def decide_locked(self,accepted,cropped=None):
        """Apply one vote under the review lock; an uploaded crop is the approved image."""
        review=self.review
        await review.source()
        if accepted:
            content=self.heading()+"\n✅ Elfogadva."
            if cropped is not None:
                # Swap the DM attachment and the eventual card input, not just
                # the presentation. Keep no original image in the review state.
                file=discord.File(BytesIO(cropped),filename=f"kivagott-kep-{self.number}.png")
                try:
                    await self.message.edit(content=self.heading()+"\n✅ Kivágott kép elfogadva.",
                        attachments=[file],view=None,allowed_mentions=NO_MENTIONS)
                finally:
                    file.close()
                self.candidate.image=cropped
            else:
                await self.message.edit(content=content,view=None,allowed_mentions=NO_MENTIONS)
        else:
            self.candidate.image=b""
            await self.message.edit(content=self.heading()+"\n❌ Elutasítva. Keresem a következő jelöltet…",
                                    view=None,allowed_mentions=NO_MENTIONS)
        self.decision=accepted
        self.generation+=1
        self.stop()
        if not accepted:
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

    @discord.ui.button(label="Kivágott kép feltöltése",style=discord.ButtonStyle.secondary)
    async def crop(self,interaction,button):
        if self.review.is_finished() or self.decision is not None:
            await interaction.response.send_message("Ez a kép már el lett bírálva.",ephemeral=True)
            return
        await interaction.response.send_modal(CropUploadModal(self))


class ScreenshotReview:
    """One owner-only review; finish only after all (up to four) votes arrive."""
    def __init__(self,guild,requester,config,now,shortlist,resolve_channel,return_selection=False):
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
        self.selection=asyncio.get_running_loop().create_future() if return_selection else None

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
        if self.selection and not self.selection.done():
            self.selection.set_result(None)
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
        if self.selection is not None:
            if not self.selection.done():
                self.selection.set_result([(c.image,c.reactions) for c in accepted])
            self.clear()
            return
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

    async def wait_selection(self):
        try:
            result=await asyncio.wait_for(self.selection,timeout=1800)
            if result is None:
                raise TimeoutError("Screenshot review declined or expired")
            return result
        finally:
            async with self.lock:
                if not self.finished:
                    await self.abort("A képernyőkép-ellenőrzés megszakadt; nem készült végleges Wrapped.")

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


async def send_screenshot_review(guild,requester,config,now,shortlist,resolve_channel,return_selection=False):
    review=ScreenshotReview(guild,requester,config,now,shortlist,resolve_channel,return_selection)
    try:
        if await review.send():
            return review
        return None
    except Exception:
        await review.abort("A képernyőkép-ellenőrzés megszakadt. Új válogatáshoz /wrapped_extras.")
        raise
