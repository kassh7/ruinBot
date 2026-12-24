import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from io import BytesIO

import discord
from PIL import Image, ImageDraw

from utils.wrapped_screenshot_review import (
    Candidate, ScreenshotReview, CropUploadModal, allowed_attachment_url, allowed_upload_url, download_uploaded_screenshot,
    safe_preview, screenshot_bundle, send_screenshot_review,
)
from test_wrapped import mock_channel, mock_guild, mock_thread, message, ts
from cogs.wrapped import Wrapped


def test_image():
    image=Image.new("RGB",(800,400),"red")
    ImageDraw.Draw(image).rectangle((400,0,800,400),fill="blue")
    out=BytesIO()
    image.save(out,"PNG")
    return out.getvalue()


class TestScreenshotReview(unittest.TestCase):
    def test_attachment_urls(self):
        same="https://cdn.discordapp.com/attachments/10/20/screenshot.png?ex=token"
        self.assertTrue(allowed_attachment_url(same,20,10))
        for url in (same.replace("https:","http:"),same.replace("20/","21/"),
                    same.replace("cdn.discordapp.com","cdn.discordapp.com.example.com"),
                    "https://cdn.discordapp.com@evil.example/attachments/10/20/image.png",
                    "https://cdn.discordapp.com:8080/attachments/10/20/image.png"):
            self.assertFalse(allowed_attachment_url(url,20,10))

    def test_modal_uploaded_attachment_paths(self):
        attachment=MagicMock(id=42,ephemeral=True,filename="crop.png",content_type="image/png",size=500)
        attachment.url="https://cdn.discordapp.com/ephemeral-attachments/123/42/crop.png?hm=abc"
        self.assertTrue(allowed_upload_url(attachment,50))
        self.assertFalse(allowed_attachment_url(attachment.url,42,50))
        for url in (attachment.url.replace("/42/","/43/"),
                    attachment.url.replace("cdn.discordapp.com","evil.invalid"),
                    attachment.url.replace("https:","http:"),
                    attachment.url.replace("cdn.discordapp.com","cdn.discordapp.com:8080")):
            attachment.url=url
            self.assertFalse(allowed_upload_url(attachment,50))

    def test_uploaded_crop_is_the_entire_new_image(self):
        data=safe_preview(test_image())
        with Image.open(BytesIO(data)) as original:
            buf=BytesIO()
            original.crop((400,0,800,400)).save(buf,"PNG")
        crop=safe_preview(buf.getvalue())
        full=Candidate(42,5,crop)
        with Image.open(BytesIO(full.image)) as image:
            self.assertEqual(image.size,(400,400))
            self.assertEqual(image.getpixel((1,1)),(0,0,255))

    def test_card_does_not_crop(self):
        name,buf,alt=screenshot_bundle({"year":2026},ts(2027,1,1),[Candidate(42,5,test_image())])
        self.assertIn("screenshots",name)
        with Image.open(buf) as image:
            self.assertEqual(image.size,(1080,1350))
            # Both outer edges of the original remain visible.
            self.assertEqual(image.getpixel((74,720)),(255,0,0))
            self.assertEqual(image.getpixel((1003,720)),(0,0,255))


class TestScreenshotButtons(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild=mock_guild()
        self.thread=mock_thread(13,mock_channel(12))
        self.thread.guild=self.guild
        self.requester=MagicMock()
        self.requester.id=42
        self.requester.send=AsyncMock(return_value=AsyncMock())
        self.config={"year":2026,"screenshot_thread":13}
        self.resolve=AsyncMock(return_value=self.thread)
        self.msg_by_id={}
        for mid in range(1,7):
            item=message(mid,124,date=ts(2026,1,1))
            attachment=MagicMock()
            attachment.filename="example.png"
            attachment.content_type="image/png"
            attachment.size=300
            item.attachments=[attachment]
            self.msg_by_id[mid]=item
        self.thread.fetch_message=AsyncMock(side_effect=lambda mid:self.msg_by_id[mid])

    def interaction(self):
        interaction=MagicMock()
        interaction.user.id=42
        interaction.guild_id=None
        interaction.response.defer=AsyncMock()
        interaction.response.send_message=AsyncMock()
        interaction.response.send_modal=AsyncMock()
        interaction.followup.send=AsyncMock()
        interaction.channel_id=150
        return interaction

    async def test_each_preview_has_two_decisions_and_replacement(self):
        self.requester.send.side_effect=[AsyncMock() for _ in range(5)]
        with patch("utils.wrapped_screenshot_review.load_config",return_value=self.config),patch(
                "utils.wrapped_screenshot_review.download_screenshot",new=AsyncMock(return_value=test_image())) as fetch:
            review=await send_screenshot_review(self.guild,self.requester,self.config,ts(2027,1,1),
                                                [(mid,mid) for mid in self.msg_by_id],self.resolve)
            self.assertEqual(len(review.votes),4)
            self.assertEqual(fetch.await_count,4)
            self.assertEqual(self.requester.send.await_count,4)
            for i,call in enumerate(self.requester.send.call_args_list,1):
                self.assertEqual(len(call.kwargs["files"]),1)
                self.assertIn(f"{i}/4",call.args[0])
                self.assertIsNone(call.kwargs["view"].decision)
            rejected=review.votes[0]
            accepted_ids={v.candidate.message_id for v in review.votes}
            await rejected.deny.callback(self.interaction())
            replacement=review.votes[0]
            self.assertIsNot(replacement,rejected)
            self.assertNotEqual(replacement.accept.custom_id,rejected.accept.custom_id)
            self.assertNotIn(replacement.candidate.message_id,accepted_ids)
            self.assertFalse(review.is_finished())
            self.assertEqual(fetch.await_count,5)
            self.assertIsNone(replacement.decision)
            self.assertEqual(rejected.candidate.image,b"")
            self.assertEqual(len(replacement.message.edit.call_args.kwargs["attachments"]),1)
            self.assertEqual(self.requester.send.await_count,4)
            # Old queued callbacks must not accept the replacement.
            await rejected.accept.callback(self.interaction())
            self.assertIsNone(replacement.decision)
            # Uploading a cropped image explicitly approves this slot.
            interaction=self.interaction()
            await replacement.crop.callback(interaction)
            modal=interaction.response.send_modal.call_args.args[0]
            self.assertIsInstance(modal,CropUploadModal)
            component=modal.to_dict()["components"][0]
            self.assertEqual(component["type"],18)
            self.assertEqual(component["component"]["type"],19)
            self.assertEqual(component["component"]["max_values"],1)
            with Image.open(BytesIO(test_image())) as image:
                cropped=BytesIO()
                image.crop((400,0,800,400)).save(cropped,"PNG")
            crop_data=safe_preview(cropped.getvalue())
            upload=MagicMock()
            modal.upload._values=[upload]
            with patch("utils.wrapped_screenshot_review.download_uploaded_screenshot",
                       new=AsyncMock(return_value=crop_data)) as download:
                await modal.on_submit(self.interaction())
                download.assert_awaited_once_with(upload,150)
            self.assertIs(replacement.decision,True)
            self.assertEqual(replacement.candidate.image,crop_data)
            self.assertEqual(len(replacement.message.edit.call_args.kwargs["attachments"]),1)
            self.assertIn("Kivágott kép elfogadva",replacement.message.edit.call_args.kwargs["content"])
            self.assertFalse(review.is_finished())
            for vote in review.votes[:-1]:
                await vote.accept.callback(self.interaction())
                self.assertFalse(review.is_finished())
                self.assertEqual(self.requester.send.await_count,4)
            selected_images=[]
            def capture(config,now,candidates):
                selected_images.extend(c.image for c in candidates)
                return screenshot_bundle(config,now,candidates)
            with patch("utils.wrapped_screenshot_review.screenshot_bundle",side_effect=capture) as bundle:
                await review.votes[-1].accept.callback(self.interaction())
                chosen=bundle.call_args.args[2]
                self.assertEqual(len(chosen),4)
                self.assertNotIn(rejected.candidate.message_id,[c.message_id for c in chosen])
                self.assertEqual(selected_images[0],crop_data)
            self.assertTrue(review.is_finished())
            self.assertEqual(len(review.candidates),0)
            self.assertEqual(self.requester.send.await_count,5)
            self.assertIn("4/4",self.requester.send.call_args.args[0])
            self.assertIn("file",self.requester.send.call_args.kwargs)

    async def test_invalid_upload_remains_pending_and_stale_modal_does_not_replace(self):
        with patch("utils.wrapped_screenshot_review.load_config",return_value=self.config),patch(
                "utils.wrapped_screenshot_review.download_screenshot",new=AsyncMock(return_value=test_image())):
            review=await send_screenshot_review(self.guild,self.requester,self.config,ts(2027,1,1),
                                                [(mid,mid) for mid in self.msg_by_id],self.resolve)
            vote=review.votes[0]
            modal=CropUploadModal(vote)
            modal.upload._values=[MagicMock()]
            with patch("utils.wrapped_screenshot_review.download_uploaded_screenshot",
                       new=AsyncMock(return_value=None)) as download:
                interaction=self.interaction()
                await modal.on_submit(interaction)
                self.assertIsNone(vote.decision)
                self.assertEqual(vote.candidate.image,test_image())
                self.assertIn("Próbáld újra",interaction.followup.send.call_args.args[0])
                unauthorized=self.interaction()
                unauthorized.user.id=999
                await modal.on_submit(unauthorized)
                self.assertEqual(download.await_count,1)
                await vote.deny.callback(self.interaction())
                await modal.on_submit(self.interaction())
                self.assertEqual(download.await_count,1)
                self.assertIsNone(review.votes[0].decision)
            review.clear()

    async def test_modal_upload_validation_precedes_download(self):
        attachment=MagicMock(id=42,ephemeral=True,filename="crop.png",content_type="image/png",size=500)
        attachment.url="https://cdn.discordapp.com/ephemeral-attachments/123/42/crop.png"
        with patch("utils.wrapped_screenshot_review.download_image",new=AsyncMock(return_value=b"image")) as download:
            self.assertEqual(await download_uploaded_screenshot(attachment,150),b"image")
            attachment.size=9*1024*1024
            self.assertIsNone(await download_uploaded_screenshot(attachment,150))
            attachment.size=500
            attachment.filename="file.exe"
            self.assertIsNone(await download_uploaded_screenshot(attachment,150))
            self.assertEqual(download.await_count,1)

    async def test_deny_exhausted_pool_keeps_only_accepted(self):
        with patch("utils.wrapped_screenshot_review.load_config",return_value=self.config),patch(
                "utils.wrapped_screenshot_review.download_screenshot",new=AsyncMock(return_value=test_image())):
            review=await send_screenshot_review(self.guild,self.requester,self.config,ts(2027,1,1),
                                                [(1,5),(2,3)],self.resolve)
            first,second=review.votes
            await first.deny.callback(self.interaction())
            self.assertIs(first.decision,False)
            self.assertFalse(review.is_finished())
            await second.accept.callback(self.interaction())
            self.assertTrue(review.is_finished())
            self.assertIn("1/2",self.requester.send.call_args.args[0])

    async def test_all_denied_never_sends_card(self):
        with patch("utils.wrapped_screenshot_review.load_config",return_value=self.config),patch(
                "utils.wrapped_screenshot_review.download_screenshot",new=AsyncMock(return_value=test_image())):
            review=await send_screenshot_review(self.guild,self.requester,self.config,ts(2027,1,1),
                                                [(1,5)],self.resolve)
            await review.votes[0].deny.callback(self.interaction())
            self.assertTrue(review.is_finished())
            self.assertNotIn("file",self.requester.send.call_args.kwargs)
            self.assertIn("Minden kép elutasítva",self.requester.send.call_args.args[0])

    async def test_wrong_owner_and_guild_rejected(self):
        review=ScreenshotReview(self.guild,self.requester,self.config,ts(2027,1,1),[],self.resolve)
        for uid,gid in ((99,None),(42,123)):
            interaction=MagicMock()
            interaction.user.id=uid
            interaction.guild_id=gid
            interaction.response.send_message=AsyncMock()
            self.assertFalse(await review.interaction_check(interaction))
            interaction.response.send_message.assert_awaited_once()
        review.clear()

    async def test_extras_entrypoint_starts_review_only_when_not_preapproved(self):
        cog=Wrapped(MagicMock())
        status=AsyncMock()
        result=(None,None,{}, {}, {}, [], [(123,9)], None)
        with patch("cogs.wrapped.scan_extras",new=AsyncMock(return_value=result)),patch(
                "cogs.wrapped.send_screenshot_review",new=AsyncMock()) as send:
            await cog.run_extras(self.guild,self.requester,status,self.config,ts(2027,1,1),set())
            send.assert_awaited_once()
            self.assertIn("külön DM-ben",status.edit.call_args.kwargs["content"])
            await cog.run_extras(self.guild,self.requester,status,self.config,ts(2027,1,1),{123})
            send.assert_awaited_once()
