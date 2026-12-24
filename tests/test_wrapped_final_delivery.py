import asyncio
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image

from cogs.wrapped import Wrapped
from utils.wrapped_cards import Card
from utils.wrapped_screenshot_review import ScreenshotVote
from utils.wrapped_hall_review import HallReviewView
from test_wrapped import mock_channel, mock_guild, mock_thread, message, iter_async, ts


class FinalDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_and_dry_run_share_identical_final_posts_after_dm_choices(self):
        guild=mock_guild()
        chat=mock_channel(10);chat.name="general"
        parent=mock_channel(12);parent.name="screenshots"
        thread=mock_thread(13,parent);thread.guild=guild
        guild.text_channels=[chat,parent]
        guild.active_threads.return_value=[thread]
        guild.get_thread.side_effect=lambda cid:thread if cid==13 else None
        now=ts(2026,12,24)
        first=message(100,2,"First candidate")
        second=message(101,2,"Approved candidate")
        for msg,count in ((first,22),(second,11)):
            msg.clean_content=msg.content;msg.embeds=[]
            msg.author.display_name="Poster"
            msg.reactions=[MagicMock(emoji="😂",count=count)]
        chat.history.side_effect=lambda **kw:iter_async([first,second])
        chat.fetch_message=AsyncMock(side_effect=lambda mid:{100:first,101:second}[mid])
        screenshot=message(200,2)
        attachment=MagicMock(filename="photo.png",content_type="image/png",size=500)
        screenshot.attachments=[attachment];screenshot.reactions=[MagicMock(count=5)]
        thread.history.side_effect=lambda **kw:iter_async([screenshot])
        thread.fetch_message=AsyncMock(return_value=screenshot)
        buf=BytesIO();Image.new("RGB",(300,140),"red").save(buf,"PNG")
        screenshot_bytes=buf.getvalue()
        config={"year":2026,"games":{"1":["Game"]},"screenshot_thread":13,
                "excluded_channels":[],"afk_channels":[]}
        requester=MagicMock();requester.id=9
        cog=Wrapped(MagicMock())
        def interaction():
            obj=MagicMock();obj.user.id=9;obj.guild_id=None
            obj.response.defer=AsyncMock();obj.followup.send=AsyncMock()
            return obj

        async def run_and_review(destination):
            hall_ready=asyncio.Event();screenshot_ready=asyncio.Event()
            seen={};private_posts=[];public_posts=[]
            def packet(title,files,kwargs):
                self.assertTrue(kwargs["suppress_embeds"])
                self.assertFalse(kwargs["allowed_mentions"].everyone)
                return title,[(f.filename,f.fp.read(),f.description) for f in files]
            async def dm_send(title,**kwargs):
                view=kwargs.get("view")
                if isinstance(view,HallReviewView):
                    seen["hall"]=view
                    self.assertIn("files",kwargs)
                    hall_ready.set()
                if isinstance(view,ScreenshotVote):
                    seen["screenshot"]=view
                    screenshot_ready.set()
                if "files" in kwargs and view is None:
                    private_posts.append(packet(title,kwargs["files"],kwargs))
                return AsyncMock()
            async def server_send(title,**kwargs):
                public_posts.append(packet(title,kwargs["files"],kwargs))
                return AsyncMock()
            requester.send=AsyncMock(side_effect=dm_send)
            chat.send=AsyncMock(side_effect=server_send)
            status=AsyncMock()
            task=asyncio.create_task(cog.run_package(guild,requester,status,2026,now,config,set(),True,destination))
            try:
                await asyncio.wait_for(hall_ready.wait(),10)
                self.assertEqual(public_posts,[])
                self.assertEqual(private_posts,[])
                hall=seen["hall"]
                await hall.review.change(interaction(),{100},False,hall)
                current=hall.review.view
                self.assertEqual([entry.message_id for entry in hall.review.entries],[101])
                await current.confirm_button.callback(interaction())
                await asyncio.wait_for(screenshot_ready.wait(),10)
                self.assertEqual(public_posts,[])
                self.assertEqual(private_posts,[])
                vote=seen["screenshot"]
                await vote.accept.callback(interaction())
                await asyncio.wait_for(task,15)
            finally:
                if not task.done():
                    task.cancel();await asyncio.gather(task,return_exceptions=True)
            posts=public_posts if destination is not None else private_posts
            self.assertEqual(len(posts),2)
            self.assertEqual([len(x[1]) for x in posts],[10,2])
            self.assertIn("/10/101",posts[0][0])
            self.assertIn("Poster",posts[0][1][2][2])
            self.assertNotIn("[H1](https://discord.com/channels/42/10/100)",posts[0][0])
            self.assertNotIn("Összesítés",posts[0][0])
            self.assertEqual(posts[1][1][-1][0],"wrapped-extra-screenshots.png")
            self.assertIn("1 jóváhagyott",posts[1][1][-1][2])
            self.assertEqual(private_posts if destination is not None else public_posts,[])
            return posts

        with tempfile.TemporaryDirectory() as root,patch("utils.wrapped_checkpoint.ROOT",Path(root)),patch(
                "utils.wrapped_hall_review.ROOT",Path(root)/"hall"),patch("cogs.wrapped.load_config",return_value=config),patch(
                "utils.wrapped_screenshot_review.load_config",return_value=config),patch(
                "utils.wrapped_screenshot_review.download_screenshot",new=AsyncMock(return_value=screenshot_bytes)):
            preview=await run_and_review(None)
            public=await run_and_review(chat)
            self.assertEqual(preview,public)

    async def test_seventeen_card_package_is_split_into_exactly_two_messages(self):
        guild=mock_guild();chat=mock_channel(10);guild.text_channels=[chat]
        requester=MagicMock();requester.send=AsyncMock(return_value=AsyncMock())
        cog=Wrapped(MagicMock())
        now=ts(2026,12,24)
        from utils.wrapped import WrappedStats
        stats=WrappedStats(2026,now)
        config={"year":2026,"games":{"1":["Game"]}}
        main=[(f"main-{i}.png",b"data",f"Main {i}") for i in range(11)]
        bonus=[(f"bonus-{i}.png",b"data",f"Bonus {i}") for i in range(6)]
        with patch("cogs.wrapped.load_config",return_value=config),patch("cogs.wrapped.load_hall_exclusions",return_value=set()),patch.object(
                cog,"run",new=AsyncMock(return_value=(stats,[chat],set(),"**Szerver Wrapped 2026**",main,set()))),patch.object(
                cog,"run_extras",new=AsyncMock(return_value=bonus)):
            await cog.run_package(guild,requester,AsyncMock(),2026,now,config,set(),False,chat)
        self.assertEqual(chat.send.await_count,2)
        self.assertEqual([len(call.kwargs["files"]) for call in chat.send.call_args_list],[10,7])
        self.assertEqual([f.filename for call in chat.send.call_args_list for f in call.kwargs["files"]],
                         [name for name,_,_ in main+bonus])
        self.assertIn("Folytatás",chat.send.call_args_list[1].args[0])

    async def test_review_timeout_never_publishes_any_cards(self):
        guild=mock_guild();chat=mock_channel(10);guild.text_channels=[chat]
        msg=message(1,2,"post");msg.clean_content=msg.content;msg.embeds=[]
        msg.reactions=[MagicMock(emoji="😂",count=4)]
        chat.history.side_effect=lambda **kw:iter_async([msg])
        chat.fetch_message=AsyncMock(return_value=msg)
        requester=MagicMock();requester.send=AsyncMock(return_value=AsyncMock())
        with tempfile.TemporaryDirectory() as root,patch("utils.wrapped_checkpoint.ROOT",Path(root)),patch(
                "cogs.wrapped.load_config",return_value=None),patch(
                "utils.wrapped_hall_review.HallReview.wait_confirmation",new=AsyncMock(side_effect=TimeoutError)):
            await Wrapped(MagicMock()).run_package(guild,requester,AsyncMock(),2026,ts(2026,12,24),None,set(),False,chat)
        chat.send.assert_not_awaited()


class FooterTests(unittest.TestCase):
    def test_scope_and_credit_do_not_change_footer(self):
        first=Card(3,"Title",2026,"one scope",footer="one credit")
        second=Card(3,"Title",2026,"another scope",footer="another credit")
        # No scope/credit text, but pagination remains visible.
        self.assertEqual(first.image.crop((0,1250,1080,1350)).tobytes(),
                         second.image.crop((0,1250,1080,1350)).tobytes())
        changed=Card(3,"Title",2026,"one scope",total=11)
        self.assertNotEqual(first.image.crop((890,1250,1080,1350)).tobytes(),
                            changed.image.crop((890,1250,1080,1350)).tobytes())
