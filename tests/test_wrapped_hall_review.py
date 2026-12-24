import tempfile
from io import BytesIO
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image, ImageChops

from cogs.wrapped import Wrapped, can_scan_channel, build_embed
from utils.wrapped import WrappedStats, Sample, MAX_HALL_CANDIDATES
from utils.wrapped_cards import render_hall_card, render_hall_pages, hall_page_groups, render_cards, Card, centered_excerpt
from utils.wrapped_hall import HallEntry, collect_hall_entries, hall_image_urls, top_reaction_tokens, hall_reaction_icons
from utils.wrapped_gifs import first_still
from utils.wrapped_hall_review import HallReview, change_hall_exclusions, load_hall_exclusions, parse_hall_ids
from test_wrapped import mock_channel, mock_guild, message, ts, perms


class HallStoreTests(unittest.TestCase):
    def test_persistence_restore_and_scope(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(change_hall_exclusions(42,2026,{1,2},root=root),{1,2})
            self.assertEqual(load_hall_exclusions(42,2026,root),{1,2})
            self.assertEqual(load_hall_exclusions(43,2026,root),set())
            self.assertEqual(load_hall_exclusions(42,2027,root),set())
            self.assertEqual(change_hall_exclusions(42,2026,{1},True,root),{2})
            self.assertEqual(next(Path(root).glob("*")).stat().st_mode & 0o777,0o600)
        self.assertEqual(parse_hall_ids("123, https://discord.com/channels/42/7/456",42),{123,456})
        with self.assertRaises(ValueError):
            parse_hall_ids("https://discord.com/channels/99/7/456",42)

    def test_reserve_stable_and_exclusions_do_not_change_counts(self):
        s=WrappedStats(2026,ts(2027))
        for mid in range(1,201):
            s.add(Sample(mid,1,1,ts(2026,1),"test",reactions=(("😂",1),)))
        self.assertEqual(len(s.hits),MAX_HALL_CANDIDATES)
        self.assertEqual([x[1] for x in s.reaction_hall(excluded={1,2})],[3,4,5,6,7])
        self.assertEqual(s.messages,200)
        self.assertEqual(s.reactions_received[1],200)

    def test_actual_hall_image_is_rendered(self):
        entries=[HallEntry(90,1,10,"[Kép vagy csatolmány]",Image.new("RGB",(300,140),"red")),
                 HallEntry(80,2,10,"Message",Image.new("RGB",(160,160),"blue"))]
        card=render_hall_card(2026,"sample",{10:"test"},[e.hit for e in entries],
            {e.message_id:e.excerpt for e in entries},{e.message_id:e.frame for e in entries})
        self.assertEqual(card.image.getpixel((540,535)),(255,0,0))
        self.assertEqual(card.image.getpixel((294,820)),(0,0,255))

    def test_expanded_hall_images_and_author_labels(self):
        image=Image.new("RGB",(800,1000),"red")
        # Small distinctive corners demonstrate no clipping/cropping.
        image.putpixel((0,0),(0,255,0))
        entries=[HallEntry(90,1,10,"[Kép vagy csatolmány]",image,"Alice"),
                 HallEntry(80,2,10,"short message",None,"Bob"),
                 HallEntry(70,3,10,"another short message",None,"Carol"),
                 HallEntry(60,4,10,"[Kép vagy csatolmány]",image,"Dave"),
                 HallEntry(50,5,10,"[Kép vagy csatolmány]",image,"Eve")]
        groups=hall_page_groups(entries)
        self.assertEqual([[r for r,_ in g] for g in groups],[[1],[2,3,4,5]])
        names=[]
        original=Card.text
        def capture(card,x,y,value,*args,**kwargs):
            names.append(value)
            return original(card,x,y,value,*args,**kwargs)
        with patch.object(Card,"text",capture):
            pages=render_hall_pages(2026,"sample",{10:"general"},entries)
        self.assertEqual(len(pages),2)
        self.assertTrue(all(name in names for name in ("Alice","Bob","Carol","Dave","Eve")))
        self.assertTrue(all(pages[0].image.getpixel((540,y))==(255,0,0) for y in (460,750,1160)))
        self.assertEqual(pages[1].image.getpixel((294,1030)),(255,0,0))
        self.assertEqual(pages[1].image.getpixel((786,1030)),(255,0,0))
        self.assertEqual(pages[1].image.size,(1080,1350))
        self.assertIn("04/11",names)
        stats=WrappedStats(2026,ts(2027))
        cards=render_cards(stats,42,1,{10:"general"},{},hall_entries=entries,expanded_hall=True)
        self.assertEqual(len(cards),11)
        # Even 5 image-only winners use only two Hall pages.
        self.assertEqual(len(hall_page_groups([HallEntry(10,i,10,"[Kép]",image) for i in range(5)])),2)

    def test_text_post_is_centered_in_both_axes_and_long_text_stays_inside(self):
        for text in ("starfield?", "longer text that should wrap to multiple lines "*9):
            c=Card(4,"Hall of Fame",2026,"",total=11)
            c.box(56,350,476,426)
            original=c.image.copy()
            centered_excerpt(c,74,434,440,324,text,size=36)
            bbox=ImageChops.difference(original,c.image).getbbox()
            self.assertIsNotNone(bbox)
            x1,y1,x2,y2=bbox
            self.assertTrue(74<=x1<x2<=514)
            self.assertTrue(434<=y1<y2<=758)
            self.assertAlmostEqual((x1+x2)/2,294,delta=4)
            self.assertAlmostEqual((y1+y2)/2,596,delta=5)

    def test_hall_emoji_row_uses_actual_frames_below_total(self):
        colors=["red","lime","blue","yellow","magenta"]
        icons=tuple((str(i),Image.new("RGBA",(64,64),color)) for i,color in enumerate(colors))
        entry=HallEntry(90,1,10,"actual message",None,"Alice",icons)
        other=HallEntry(80,2,10,"second",None,"Bob",icons)
        pages=render_hall_pages(2026,"sample",{10:"general"},[entry,other])
        # Each 21px icon starts below the 2nd-place reaction count, not over
        # the name or centered message. All five are actual RGBA frames.
        icon_x=56+476-152-25
        for i,color in enumerate(colors):
            self.assertEqual(pages[1].image.getpixel((icon_x+i*26+10,407)),
                             Image.new("RGB",(1,1),color).getpixel((0,0)))
        self.assertEqual(pages[0].image.getpixel((56+968-250-25+12,409)),(255,0,0))

    def test_higher_resolution_hall_decode_preserves_more_detail_than_gif_thumbnail(self):
        data=BytesIO()
        Image.new("RGB",(1200,1500),"red").save(data,"PNG")
        self.assertEqual(first_still(data.getvalue()).size,(384,480))
        self.assertEqual(first_still(data.getvalue(),(1600,1600)).size,(1200,1500))

    def test_only_attachment_metadata_and_discord_embed_media(self):
        msg=message(7,1,"https://evil.invalid/img.png")
        att=MagicMock()
        att.id=9;att.filename="example.png";att.content_type="image/png"
        att.proxy_url="https://media.discordapp.net/attachments/10/9/example.png"
        att.url="https://cdn.discordapp.com/attachments/10/9/example.png"
        msg.attachments=[att];msg.embeds=[]
        self.assertEqual(hall_image_urls(msg,10),[att.url,att.proxy_url])
        self.assertEqual(hall_image_urls(msg,11),[])


class HallReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_top_five_reactions_preserve_same_named_custom_ids(self):
        msg=message(7,1)
        msg.reactions=[MagicMock(emoji=token,count=count) for token,count in (
            ("😂",10),("<:kekw:123>",8),("<:kekw~2:124>",7),("😭",6),
            ("❤️",5),("🔥",4),("👍",3))]
        self.assertEqual(top_reaction_tokens(msg),("😂","<:kekw:123>","<:kekw~2:124>","😭","❤️"))
        img=Image.new("RGBA",(32,32),"red")
        cache={}
        session=MagicMock()
        with patch("utils.wrapped_hall.download_asset",new=AsyncMock(return_value=img)) as download,patch(
                "utils.wrapped_hall.unicode_still",return_value=img) as unicode:
            icons=await hall_reaction_icons(msg,session,cache)
            self.assertEqual([token for token,_ in icons],list(top_reaction_tokens(msg)))
            self.assertEqual(download.await_count,2)
            self.assertEqual({call.args[1] for call in download.await_args_list},
                             {"https://cdn.discordapp.com/emojis/123.png?size=128",
                              "https://cdn.discordapp.com/emojis/124.png?size=128"})
            self.assertEqual(unicode.call_count,3)
            # If a second winner has the same reaction, reuse the exact same
            # asset; don't refetch or group by display name.
            await hall_reaction_icons(msg,session,cache)
            self.assertEqual(download.await_count,2)
            self.assertEqual(unicode.call_count,3)

    async def test_skip_excluded_deleted_and_promote_next(self):
        guild=mock_guild()
        ch=mock_channel(10);ch.name="test"
        guild.text_channels=[ch]
        requester=MagicMock()
        async def fetch(mid):
            if mid==2:
                raise discord.NotFound(MagicMock(status=404,reason="Not Found"),"not found")
            m=message(mid,1,"hello")
            m.clean_content="hello";m.embeds=[]
            m.author.display_name="Actual poster"
            return m
        ch.fetch_message=AsyncMock(side_effect=fetch)
        candidates=[(100-i,i,10) for i in range(1,10)]
        entries=await collect_hall_entries(candidates,guild,requester,[ch],can_scan_channel,{1})
        self.assertEqual([e.message_id for e in entries],[3,4,5,6,7])
        self.assertTrue(all(e.author_name=="Actual poster" for e in entries))
        self.assertNotIn(1,[call.args[0] for call in ch.fetch_message.await_args_list])
        s=WrappedStats(2026,ts(2027))
        self.assertIn("/10/3",build_embed(s,42,1,hall_entries=entries).fields[2].value)
        self.assertIn("Actual poster",build_embed(s,42,1,hall_entries=entries).fields[2].value)
        self.assertNotIn("/10/1",build_embed(s,42,1,hall_entries=entries).fields[2].value)

    async def test_review_excludes_by_id_and_refreshes(self):
        guild=mock_guild()
        ch=mock_channel(10);ch.name="test";guild.text_channels=[ch]
        ch.permissions_for.side_effect=lambda member: perms(member is not guild.default_role)
        ch.overwrites={MagicMock():discord.PermissionOverwrite(view_channel=False)}
        requester=MagicMock();requester.id=9;requester.send=AsyncMock(return_value=AsyncMock())
        async def fetch(mid):
            m=message(mid,1,f"hello {mid}");m.clean_content=m.content;m.embeds=[]
            return m
        ch.fetch_message=AsyncMock(side_effect=fetch)
        review=HallReview(guild,requester,2026,"sample",{10:"test"},
            [(100-i,i,10) for i in range(1,9)],[ch],None,can_scan_channel,AsyncMock(return_value=True))
        first=await collect_hall_entries(review.candidates,guild,requester,[ch],can_scan_channel)
        self.assertEqual(first[0].excerpt,"hello 1")
        with tempfile.TemporaryDirectory() as root, patch("utils.wrapped_hall_review.ROOT",Path(root)):
            await review.send(first)
            old_view=review.view
            interaction=MagicMock();interaction.user.id=requester.id;interaction.guild_id=None
            interaction.response.defer=AsyncMock();interaction.followup.send=AsyncMock()
            await review.change(interaction,{1,2},False,old_view)
            self.assertEqual(load_hall_exclusions(42,2026),{1,2})
            result=review.message.edit.await_args.kwargs
            self.assertIn("/10/7",result["content"])
            self.assertNotIn("/10/1)",result["content"])
            self.assertEqual(len(result["attachments"]),2)
            await review.change(interaction,{3},False,old_view)
            self.assertEqual(load_hall_exclusions(42,2026),{1,2})
            await review.change(interaction,{1,2},True,review.view)
            self.assertEqual(load_hall_exclusions(42,2026),set())
        review.view.stop()

    async def test_non_owner_command_does_not_change_exclusions(self):
        cog=Wrapped(MagicMock())
        cog.bot.is_owner=AsyncMock(return_value=False)
        interaction=MagicMock();interaction.guild.id=42
        interaction.response.send_message=AsyncMock()
        with patch("cogs.wrapped.change_hall_exclusions") as change:
            await Wrapped.wrapped_hall_exclude.callback(cog,interaction,2026,"123")
            change.assert_not_called()
        self.assertTrue(cog.wrapped_hall_exclude.guild_only)
        self.assertEqual(cog.wrapped_hall_exclude.default_permissions.value,0)
