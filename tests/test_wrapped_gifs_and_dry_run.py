from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
import gzip
import json
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image

from cogs.wrapped import Wrapped, public_channel
from utils.wrapped import WrappedStats, Sample
from utils.wrapped_checkpoint import VERSION, checkpoint_path, load_checkpoint, load_extra_checkpoint
from utils.wrapped_gifs import allowed_media_url, candidate_urls, first_still, collect_gif_frames, download_still, MAX_BYTES
from utils.wrapped_cards import render_cards
from test_wrapped import mock_channel, mock_guild, message, iter_async, ts


class GifPreviewTests(unittest.TestCase):
    def test_allowed_cdn_only(self):
        for url in ["https://media.tenor.com/test.gif","https://images-ext-1.discordapp.net/external/xyz",
                    "https://media3.giphy.com/media/xyz/giphy.gif"]:
            self.assertTrue(allowed_media_url(url))
        for url in ["http://media.tenor.com/abc.gif","https://media.tenor.com.evil.invalid/a.gif",
                    "https://evil.invalid/a.gif","https://user:pass@media.tenor.com/abc.gif",
                    "https://media.tenor.com:8443/abc.gif","https://127.0.0.1/a.gif"]:
            self.assertFalse(allowed_media_url(url))

    def test_match_reference_and_proxy(self):
        msg=MagicMock()
        msg.content="https://tenor.com/view/example"
        embed=discord.Embed.from_dict({"type":"gifv","url":msg.content,"thumbnail":{
            "url":"https://media.tenor.com/example.png",
            "proxy_url":"https://images-ext-1.discordapp.net/external/abc/example.png"}})
        msg.embeds=[embed]
        self.assertEqual(candidate_urls(msg,"tenor.com/view/example"),[
            "https://images-ext-1.discordapp.net/external/abc/example.png",
            "https://media.tenor.com/example.png"])
        self.assertEqual(candidate_urls(msg,"tenor.com/view/edited"),[])
        msg.content="https://private.invalid/image.gif"
        msg.embeds=[]
        self.assertEqual(candidate_urls(msg,"private.invalid/image.gif"),[])

    def test_selects_existing_animation_frame(self):
        gif=BytesIO()
        images=[Image.new("RGB",(40,30),color) for color in ("red","green","blue")]
        images[0].save(gif,"GIF",save_all=True,append_images=images[1:],duration=100,loop=0)
        frame=first_still(gif.getvalue())
        self.assertIsNotNone(frame)
        self.assertEqual(frame.getpixel((20,15)),(0,0,255))
        self.assertIsNone(first_still(b"not an image"))

    def test_card_renders_thumbnails(self):
        stats=WrappedStats(2026,ts(2027,1,1))
        for i in range(3):
            stats.add(Sample(i+1,1,2,ts(2026,10,1),"https://tenor.com/view/demo"))
        cards=render_cards(stats,42,1,{2:"test"},{1:"test"},gif_frames={"tenor.com/view/demo":Image.new("RGB",(400,300),"#FF0000")})
        with Image.open(cards[4]) as card:
            self.assertEqual(card.getpixel((200,960)),(255,0,0))


class GifFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_arbitrary_fetch_redirect_or_large_download(self):
        session=MagicMock()
        response=AsyncMock()
        response.status=302
        response.content_type="image/gif"
        response.content_length=1
        cm=MagicMock()
        cm.__aenter__=AsyncMock(return_value=response)
        cm.__aexit__=AsyncMock(return_value=False)
        session.get.return_value=cm
        self.assertIsNone(await download_still(session,"https://localhost/a.gif"))
        session.get.assert_not_called()
        self.assertIsNone(await download_still(session,"https://media.tenor.com/a.gif"))
        session.get.assert_called_once_with("https://media.tenor.com/a.gif",allow_redirects=False)
        response.status=200
        response.content_length=MAX_BYTES+1
        self.assertIsNone(await download_still(session,"https://media.tenor.com/a.gif"))

    async def test_only_top_public_gif_media_fetched(self):
        stats=WrappedStats(2026,ts(2027,1,1))
        guild=mock_guild()
        public,private=mock_channel(10),mock_channel(11,False)
        guild.text_channels=[public,private]
        for c,slug in ((public,"a"),(private,"b")):
            for i in range(3):
                stats.add(Sample(c.id*100+i,1,c.id,ts(2026,10,1),f"https://tenor.com/view/{slug}"))
        msg=MagicMock()
        msg.content="https://tenor.com/view/a"
        msg.embeds=[discord.Embed.from_dict({"type":"gifv","url":msg.content,
                                             "thumbnail":{"url":"https://media.tenor.com/demo.png"}})]
        public.fetch_message=AsyncMock(return_value=msg)
        private.fetch_message=AsyncMock()
        with patch("utils.wrapped_gifs.download_still",new=AsyncMock(return_value=Image.new("RGB",(10,10)))) as dl:
            frames=await collect_gif_frames(stats,guild,MagicMock(),[public,private],public_channel)
            self.assertEqual(set(frames),{"tenor.com/view/a"})
            dl.assert_awaited_once()
            public.fetch_message.assert_awaited_once_with(1000)
            private.fetch_message.assert_not_awaited()


class DryRunTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_dry_run_delivers_main_and_extras_only_in_dm(self):
        bot=MagicMock()
        bot.is_owner=AsyncMock(return_value=True)
        cog=Wrapped(bot)
        guild=mock_guild()
        channel=mock_channel(10)
        guild.text_channels=[channel]
        channel.history.side_effect=lambda **kw:iter_async([message(1,2)])
        interaction=MagicMock()
        interaction.guild=guild
        interaction.guild_id=guild.id
        interaction.channel=channel
        statuses=[AsyncMock(),AsyncMock(),AsyncMock(),AsyncMock()]
        interaction.user.send=AsyncMock(side_effect=statuses)
        interaction.response.defer=AsyncMock()
        interaction.response.send_message=AsyncMock()
        interaction.edit_original_response=AsyncMock()
        cfg={"year":2026,"games":{"1":["Example"]},"afk_channels":[],"excluded_channels":[]}
        with patch("cogs.wrapped.load_config",return_value=cfg),patch("cogs.wrapped.load_checkpoint",return_value=None),patch("cogs.wrapped.save_checkpoint") as save,patch("utils.wrapped_extra_scan.save_extra_checkpoint") as save_extra:
            await Wrapped.wrapped_dry_run.callback(cog,interaction,2026)
            task=cog.jobs[guild.id]
            # One job across main and extras.
            await Wrapped.wrapped_dry_run.callback(cog,interaction,2026)
            await task
            save.assert_called_once()
            save_extra.assert_called_once()
        channel.send.assert_not_awaited()
        self.assertEqual(interaction.user.send.await_count,4)
        posts=interaction.user.send.call_args_list[2:]
        self.assertEqual([len(call.kwargs["files"]) for call in posts],[10,1])
        self.assertEqual(posts[0].args[0].splitlines()[0],"**Szerver Wrapped 2026**")
        self.assertIn("előnézete elkészült",statuses[0].edit.call_args.kwargs["content"])
        self.assertIn("Összesítés mentve",statuses[0].edit.call_args.kwargs["content"])
        self.assertIn("végleges Wrapped részei",statuses[1].edit.call_args.kwargs["content"])
        self.assertFalse(cog.jobs)
        self.assertTrue(cog.wrapped_dry_run.guild_only)
        self.assertEqual(cog.wrapped_dry_run.default_permissions.value,0)

    async def test_dry_runs_replace_old_checkpoint_and_only_scan_new_tail(self):
        cog=Wrapped(MagicMock())
        guild=mock_guild()
        chat,voice=mock_channel(10),mock_channel(11)
        voice.guild=guild
        guild.text_channels=[chat,voice]
        requester=MagicMock()
        requester.send=AsyncMock(return_value=AsyncMock())
        cfg={"year":2026,"voice_log":11,"afk_channels":[],"excluded_channels":[]}
        first,second=ts(2026,12,24),ts(2026,12,25)
        chat.history.side_effect=lambda **kw:iter_async([message(1,2,date=ts(2026,12,23))])
        def join(mid,date):
            msg=message(mid,999,date=date);msg.author.bot=True
            msg.embeds=[discord.Embed(description="<@123> joined voice channel <#444>").set_footer(text="ID: 123")]
            return msg
        voice.history.side_effect=lambda **kw:iter_async([join(5,ts(2026,12,23))])
        with tempfile.TemporaryDirectory() as root,patch("utils.wrapped_checkpoint.ROOT",Path(root)),patch(
                "cogs.wrapped.load_config",return_value=cfg),patch(
                "utils.wrapped_extra_scan.voice_names",new=AsyncMock(return_value={444:"voice"})),patch(
                "utils.wrapped_extra_scan.current_names",new=AsyncMock(return_value={123:"member"})):
            old=checkpoint_path(guild.id,2026)
            with gzip.open(old,"wt") as f:
                json.dump({"version":3},f)
            first_status=AsyncMock()
            await cog.run_dry_run(guild,requester,first_status,2026,first,cfg,set(),False)
            self.assertIn("Összesítés mentve",first_status.edit.call_args.kwargs["content"])
            with gzip.open(old,"rt") as f:
                self.assertEqual(json.load(f)["version"],VERSION)
            saved=load_checkpoint(guild.id,2026,second,{10},{11})
            self.assertEqual(saved[0].messages,1)
            self.assertEqual(saved[2],first)
            extra=load_extra_checkpoint(guild.id,cfg,second,set())
            self.assertEqual(extra[0].channels,{444:1})
            self.assertEqual(extra[-1],first)
            chat.history.side_effect=lambda **kw:iter_async([message(1,2,date=ts(2026,12,23)),message(2,2,date=first)])
            voice.history.side_effect=lambda **kw:iter_async([join(5,ts(2026,12,23)),join(6,first)])
            status=AsyncMock()
            await cog.run_dry_run(guild,requester,status,2026,second,cfg,set(),False)
            self.assertEqual(chat.history.call_args.kwargs["after"],first-timedelta(milliseconds=1))
            self.assertEqual(voice.history.call_args.kwargs["after"],first-timedelta(milliseconds=1))
            self.assertIn("**2** üzenet",requester.send.call_args_list[-2].kwargs["files"][0].description)
            self.assertEqual(load_checkpoint(guild.id,2026,second,{10},{11})[2],second)
            self.assertEqual(load_extra_checkpoint(guild.id,cfg,second,set())[0].channels,{444:2})
            self.assertEqual(load_extra_checkpoint(guild.id,cfg,second,set())[-1],second)
        chat.send.assert_not_awaited()
        voice.send.assert_not_awaited()

    async def test_failed_or_empty_dry_run_does_not_save_partial(self):
        cog=Wrapped(MagicMock())
        guild=mock_guild()
        chat=mock_channel(10)
        guild.text_channels=[chat]
        requester=MagicMock()
        with patch("cogs.wrapped.load_config",return_value=None),patch("cogs.wrapped.load_checkpoint",return_value=None),patch("cogs.wrapped.save_checkpoint") as save:
            await cog.run_dry_run(guild,requester,AsyncMock(),2026,ts(2026,12,24),None,set(),False)
            save.assert_not_called()
            async def fail(**kw):
                yield message(1,2)
                raise RuntimeError("interrupted history")
            chat.history.side_effect=fail
            with self.assertLogs("cogs.wrapped",level="ERROR"):
                await cog.run_dry_run(guild,requester,AsyncMock(),2026,ts(2026,12,24),None,set(),False)
            save.assert_not_called()

    async def test_complete_dry_run_scan_is_saved_even_when_render_fails(self):
        cog=Wrapped(MagicMock())
        guild=mock_guild()
        chat=mock_channel(10)
        guild.text_channels=[chat]
        chat.history.side_effect=lambda **kw:iter_async([message(1,2)])
        with tempfile.TemporaryDirectory() as root,patch("utils.wrapped_checkpoint.ROOT",Path(root)),patch(
                "cogs.wrapped.load_config",return_value=None),patch("cogs.wrapped.render_cards",side_effect=RuntimeError("render failed")):
            with self.assertLogs("cogs.wrapped",level="ERROR"):
                await cog.run_dry_run(guild,MagicMock(),AsyncMock(),2026,ts(2026,12,24),None,set(),False)
            saved=load_checkpoint(guild.id,2026,ts(2026,12,25),{10},set())
            self.assertEqual(saved[0].messages,1)

    async def test_non_owner_and_disabled_dms_do_not_start_public_job(self):
        bot=MagicMock()
        bot.is_owner=AsyncMock(return_value=False)
        cog=Wrapped(bot)
        interaction=MagicMock()
        interaction.guild=mock_guild()
        channel=mock_channel(10)
        interaction.guild.text_channels=[channel]
        interaction.channel=channel
        interaction.response.send_message=AsyncMock()
        interaction.response.defer=AsyncMock()
        interaction.edit_original_response=AsyncMock()
        interaction.user.send=AsyncMock(side_effect=RuntimeError("DM unavailable"))
        interaction.channel.send=AsyncMock()
        await Wrapped.wrapped_dry_run.callback(cog,interaction,2026)
        interaction.user.send.assert_not_awaited()
        bot.is_owner.return_value=True
        with patch("cogs.wrapped.load_config",return_value=None):
            await Wrapped.wrapped_dry_run.callback(cog,interaction,2026)
        interaction.channel.send.assert_not_awaited()
        self.assertFalse(cog.jobs)
