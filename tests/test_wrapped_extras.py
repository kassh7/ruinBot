import asyncio
from collections import Counter
from datetime import datetime, date, timezone
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image, ImageDraw

from cogs.wrapped import Wrapped, discover_channels
from utils.wrapped import Sample, WrappedStats
from utils.wrapped_checkpoint import load_checkpoint, save_checkpoint, load_extra_checkpoint, save_extra_checkpoint
from utils.wrapped_extra_cards import render_extra_cards, game_tile, load_game_art
from utils.wrapped_cards import Card
from utils.wrapped_extras import CreatorStats, VoiceStats, approved_ids, creator_credit, parse_join, trip_summary
from utils.wrapped_extra_scan import scan_extras
from utils.wordcloud import BUDAPEST
from test_wrapped import mock_channel, mock_guild, mock_thread, message, iter_async, ts


class TestCheckpoint(unittest.TestCase):
    def test_lossless_roundtrip_and_scope_changes(self):
        old=WrappedStats(2026,ts(2026,12,24))
        old.add(Sample(1,10,20,ts(2025,5),"alma"))
        old.add(Sample(2,11,20,ts(2026,6),"piros alma 😂 https://tenor.com/view/cat",reactions=(("😂",5),)))
        old.add(Sample(3,10,20,ts(2026,8),"piros alma",reply_to=2))
        with tempfile.TemporaryDirectory() as directory:
            path=save_checkpoint(42,old,{20},{90},directory)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            now=ts(2027,1,1)
            resumed,ids,cutoff=load_checkpoint(42,2026,now,{20,25},{90},directory)
            self.assertEqual(ids,{20})
            self.assertEqual(cutoff,old.end)
            self.assertEqual({k:v for k,v in vars(old).items() if k!="end"},
                             {k:v for k,v in vars(resumed).items() if k!="end"})
            sample=Sample(4,11,25,ts(2026,12,30),"piros alma",reply_to=2)
            resumed.add(sample)
            expected=WrappedStats(2026,now)
            for s in [Sample(1,10,20,ts(2025,5),"alma"),
                      Sample(2,11,20,ts(2026,6),"piros alma 😂 https://tenor.com/view/cat",reactions=(("😂",5),)),
                      Sample(3,10,20,ts(2026,8),"piros alma",reply_to=2),sample]:
                expected.add(s)
            self.assertEqual(vars(resumed),vars(expected))
            self.assertIsNone(load_checkpoint(42,2026,now,{25},{90},directory))
            self.assertIsNone(load_checkpoint(42,2026,now,{20},{91},directory))
            self.assertIsNone(load_checkpoint(42,2026,ts(2026,12,23),{20},{90},directory))
            path.write_bytes(b"corrupted")
            self.assertIsNone(load_checkpoint(42,2026,now,{20},{90},directory))

    def test_extra_checkpoint_roundtrip_and_scope_changes(self):
        config={"year":2026,"afk_channels":[333],"voice_log":10}
        voice=VoiceStats([333])
        voice.add(ts(2026,1,1),"<@123> joined voice channel <#444>")
        creators=CreatorStats()
        creators.add("ArtistName")
        chat=Counter({date(2026,10,8):10})
        with tempfile.TemporaryDirectory() as directory:
            saved=save_extra_checkpoint(42,config,ts(2026,12,24),{10},voice,creators,chat,directory)
            loaded=load_extra_checkpoint(42,config,ts(2027,1,1),{10,11},directory)
            self.assertEqual(vars(loaded[0]),vars(voice))
            self.assertEqual(vars(loaded[1]),vars(creators))
            self.assertEqual(loaded[2:],(chat,{10},ts(2026,12,24)))
            self.assertIsNone(load_extra_checkpoint(42,config,ts(2027,1,1),{11},directory))
            self.assertIsNone(load_extra_checkpoint(42,{**config,"voice_log":12},ts(2027,1,1),{10},directory))

    def test_credit_normalization_and_top_five(self):
        creators=CreatorStats()
        for name in ["ArtistName","artistname","@ArtistName","Other_Artist","https://example.com","something unrelated",""]:
            creators.add(name)
        self.assertEqual(creators.top(),[("ArtistName",3),("Other_Artist",1)])
        self.assertEqual(creators.skipped,3)
        self.assertIsNone(creator_credit("www.example.com"))
        self.assertIsNone(creator_credit("<@123>"))
        for i in range(10):
            creators.add(f"artist{i}")
        self.assertEqual(len(creators.top()),5)

    def test_voice_join_days_afk_and_footer(self):
        voice=VoiceStats([333])
        self.assertEqual(parse_join("**<@!123> joined voice channel <#444>**","ID: 123 • 2026-01-02"),(123,444))
        self.assertIsNone(parse_join("<@123> left voice channel <#444>","ID: 123"))
        self.assertIsNone(parse_join("<@123> joined voice channel <#444>","ID: 124"))
        voice.add(datetime(2026,1,2,23,30,tzinfo=timezone.utc),"<@123> joined voice channel <#444>")
        voice.add(ts(2026,1,3),"<@123> joined voice channel <#444>")
        voice.add(ts(2026,1,4),"<@123> joined voice channel <#444>")
        voice.add(ts(2026,1,5),"<@123> joined voice channel <#333>")
        self.assertEqual(voice.channels,{444:3})
        self.assertEqual(voice.top_members(),[(123,2)])
        self.assertEqual(voice.days[date(2026,1,3)],2)

    def test_trip_uses_daily_averages_and_includes_zero_days(self):
        cfg={"start":"2026-10-08","end":"2026-10-23","travelers":9}
        counts=Counter({date(2026,10,1):70,date(2026,10,8):80,date(2026,10,24):80})
        days,averages,change=trip_summary(counts,cfg,ts(2027,1,1))
        self.assertEqual(len(days),31)
        self.assertEqual(averages,[10,5,10])
        self.assertEqual(change,-.5)

    def test_approved_ids(self):
        self.assertEqual(approved_ids("123, 456 123"),{123,456})
        with self.assertRaises(ValueError):approved_ids("https://discord.com/foo")

    def test_game_art_is_local_and_dual_tiles_split_evenly(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            Image.new("RGB",(300,200),"#FF0000").save(root/"red.png")
            Image.new("RGB",(300,200),"#0000FF").save(root/"blue.png")
            c=Card(1,"Test",2026,"Test",total=1)
            game_tile(c,56,350,"nov",["Red","Blue"],["red.png","blue.png"],root)
            left=c.image.getpixel((200,395))
            right=c.image.getpixel((420,395))
            self.assertGreater(left[0],left[2])
            self.assertGreater(right[2],right[0])
            self.assertIsNone(load_game_art("../red.png",(200,100),root))
            self.assertIsNone(load_game_art("missing.jpg",(200,100),root))

    def test_render_all_six(self):
        config={"year":2026,"games":{str(i):["Title","Other title"] if i in (9,11,12) else ["Title"] for i in range(1,13)},
                "evergreen":"Evergreen","trip":{"start":"2026-10-08","end":"2026-10-23","travelers":9}}
        voice=VoiceStats([333])
        for uid in range(100,111):
            voice.add(ts(2026,10,8),f"<@{uid}> joined voice channel <#444>")
        creators=CreatorStats()
        for i in range(5): creators.add(f"Creator{i}")
        img=Image.new("RGB",(800,400),"#17253a")
        ImageDraw.Draw(img).text((40,60),"Synthetic approved test screenshot",fill="white")
        buf=BytesIO();img.save(buf,"PNG")
        cards=render_extra_cards(config,ts(2027,1,1),voice,creators,Counter({date(2026,10,8):40}),
                                 {444:"Voice room"},{},[(buf.getvalue(),10)]*4)
        self.assertEqual(len(cards),6)
        for name,card,alt in cards:
            self.assertTrue(name.endswith(".png") and alt)
            im=Image.open(card)
            self.assertEqual(im.size,(1080,1350))
            im.verify()
            self.assertLess(len(card.getvalue()),8*1024*1024)


class TestCheckpointCog(unittest.IsolatedAsyncioTestCase):
    async def test_incremental_history_boundary_and_new_channel(self):
        guild=mock_guild()
        old,new=mock_channel(10),mock_channel(11)
        guild.text_channels=[old,new]
        cutoff=ts(2026,12,24)
        stats=WrappedStats(2026,cutoff)
        stats.add(Sample(1,2,10,ts(2026,12,23),"cached"))
        stats.end=ts(2027,1,1)
        old.history.side_effect=lambda **kw: iter_async([message(1,2,date=ts(2026,12,23)),message(2,2,date=cutoff)])
        new.history.side_effect=lambda **kw: iter_async([message(3,3,date=ts(2026,1,1))])
        progress={"total":None,"done":0,"messages":0}
        await Wrapped(MagicMock()).scan(guild,MagicMock(),stats,progress,[old,new],{10},cutoff)
        self.assertEqual(stats.messages,3)
        self.assertGreater(old.history.call_args.kwargs["after"],new.history.call_args.kwargs["after"])
        self.assertEqual(stats.authors,{2:2,3:1})

    async def test_scope_includes_age_restricted_unless_explicitly_configured(self):
        guild=mock_guild()
        normal,nsfw,configured=mock_channel(10),mock_channel(11),mock_channel(12)
        nsfw.is_nsfw.return_value=True
        guild.text_channels=[normal,nsfw,configured]
        thread=mock_thread(23,configured)
        guild.active_threads.return_value=[thread]
        result=await discover_channels(guild,MagicMock(),{12})
        self.assertEqual([ch.id for ch in result],[10,11])

    async def test_prepare_is_dm_only_and_owner_only(self):
        bot=MagicMock()
        bot.is_owner=AsyncMock(return_value=True)
        cog=Wrapped(bot)
        guild=mock_guild()
        normal=mock_channel(10)
        guild.text_channels=[normal]
        normal.history.side_effect=lambda **kw: iter_async([message(1,2)])
        interaction=MagicMock()
        interaction.guild=guild
        interaction.guild_id=guild.id
        interaction.user.send=AsyncMock(return_value=AsyncMock())
        interaction.response.defer=AsyncMock()
        interaction.response.send_message=AsyncMock()
        interaction.edit_original_response=AsyncMock()
        interaction.channel=normal
        interaction.channel.send=AsyncMock()
        with patch("cogs.wrapped.load_checkpoint",return_value=None),patch("cogs.wrapped.save_checkpoint") as save:
            await Wrapped.wrapped_prepare.callback(cog,interaction,2026)
            await cog.jobs[guild.id]
            save.assert_called_once()
            interaction.user.send.assert_awaited_once()
            interaction.channel.send.assert_not_awaited()
        bot.is_owner.return_value=False
        await Wrapped.wrapped_extras.callback(cog,interaction,2026)
        await Wrapped.wrapped_prepare.callback(cog,interaction,2026)
        interaction.user.send.assert_awaited_once()
        self.assertEqual(interaction.response.send_message.await_count,2)
        for command in (cog.wrapped_prepare,cog.wrapped_extras):
            self.assertTrue(command.guild_only)
            self.assertEqual(command.default_permissions.value,0)

    async def test_prepare_then_publish_only_fetches_tail(self):
        cog=Wrapped(MagicMock())
        guild=mock_guild()
        channel=mock_channel(10)
        guild.text_channels=[channel]
        requester=MagicMock()
        status=AsyncMock()
        cutoff=ts(2026,12,24)
        channel.history.side_effect=lambda **kw:iter_async([message(1,2,date=ts(2026,12,23))])
        with tempfile.TemporaryDirectory() as directory, patch("utils.wrapped_checkpoint.ROOT",Path(directory)):
            await cog.run_prepare(guild,requester,status,2026,cutoff,False)
            self.assertIn("összesítés mentve",status.edit.call_args.kwargs["content"])
            channel.history.side_effect=lambda **kw:iter_async([message(1,2,date=ts(2026,12,23)),message(2,2,date=cutoff)])
            status=AsyncMock()
            await cog.run(guild,requester,channel,status,2026,ts(2027,1,1))
            self.assertEqual(channel.history.call_args.kwargs["after"],cutoff-__import__("datetime").timedelta(milliseconds=1))
            result=status.edit.call_args.kwargs
            self.assertEqual(len(result["attachments"]),10)
            self.assertIn("Előzetes összesítés",result["content"])
            self.assertIn("**2** üzenet",result["attachments"][0].description)

    async def test_extra_scan_never_downloads_unapproved_or_source_media(self):
        guild=mock_guild()
        voice,source,parent=mock_channel(10),mock_channel(11),mock_channel(12)
        thread=mock_thread(13,parent)
        for ch in (voice,source,parent,thread):ch.guild=guild
        guild.text_channels=[voice,source,parent]
        guild.get_thread.side_effect=lambda cid: thread if cid==thread.id else None
        attachment=MagicMock()
        attachment.filename="example.png";attachment.content_type="image/png";attachment.size=500
        attachment.read=AsyncMock(return_value=b"synthetic")
        approved_attachment=MagicMock()
        approved_attachment.filename="approved.png";approved_attachment.content_type="image/png";approved_attachment.size=500
        approved_attachment.read=AsyncMock(return_value=b"approved")
        credit=message(7,123,"ArtistName")
        credit.attachments=[attachment]
        screenshot=message(8,123);screenshot.attachments=[attachment]
        chosen=message(9,124);chosen.attachments=[approved_attachment]
        join=message(10,999)
        join.author.bot=True
        join.embeds=[discord.Embed(description="**<@123> joined voice channel <#444>**").set_footer(text="ID: 123")]
        voice.history.side_effect=lambda **kw:iter_async([join])
        source.history.side_effect=lambda **kw:iter_async([credit])
        thread.history.side_effect=lambda **kw:iter_async([screenshot,chosen])
        status=AsyncMock()
        cfg={"year":2026,"voice_log":10,"source_channel":11,"screenshot_thread":13,"afk_channels":[333]}
        with patch("utils.wrapped_extra_scan.download_screenshot",new=AsyncMock(return_value=b"approved")) as download:
            result=await scan_extras(guild,MagicMock(),cfg,ts(2027,1,1),{9},discover_channels,lambda *a:True,status)
            download.assert_awaited_once_with(approved_attachment,thread.id)
        self.assertEqual(result[0].channels,{444:1})
        self.assertEqual(result[1].top(),[("ArtistName",1)])
        self.assertEqual(result[5],[(b"approved",0)])
        self.assertEqual({v[0] for v in result[6]},{8,9})
        attachment.read.assert_not_awaited()
        approved_attachment.read.assert_not_awaited()
