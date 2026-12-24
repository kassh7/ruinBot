import unittest
from unittest.mock import AsyncMock, MagicMock

import discord

from cogs.wrapped import build_embed, can_scan_channel
from utils.wrapped import Sample, WrappedStats
from utils.wrapped_hall import collect_hall_entries, message_excerpt
from utils.wrapped_names import current_names, voice_names
from utils.wrapped_extras import VoiceStats
from test_wrapped import mock_channel, mock_guild, message, ts, perms


class HallAndNamesTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_selected_readable_hall_winners_queried(self):
        guild=mock_guild()
        public,restricted,unreadable,excluded=(mock_channel(cid) for cid in range(1,5))
        restricted.permissions_for.side_effect=lambda member: perms(member is not guild.default_role)
        public.overwrites={MagicMock():discord.PermissionOverwrite(view_channel=False)}
        unreadable.permissions_for.return_value=perms(False)
        guild.text_channels=[public,restricted,unreadable,excluded]
        stats=WrappedStats(2026,ts(2027))
        for mid,cid,count in [(21,1,100),(22,2,90),(23,3,80),(24,4,70)]:
            stats.add(Sample(mid,5,cid,ts(2026,1),"test",reactions=(("😂",count),)))
        winner=message(21,5,"**Hello** https://example.com/signed?secret=1 "+ "long "*200)
        winner.clean_content=winner.content;winner.embeds=[]
        other=message(22,5,"Restricted but selected")
        other.clean_content=other.content;other.embeds=[]
        public.fetch_message=AsyncMock(return_value=winner)
        restricted.fetch_message=AsyncMock(return_value=other)
        unreadable.fetch_message=AsyncMock()
        excluded.fetch_message=AsyncMock()
        entries=await collect_hall_entries(stats.reaction_hall(),guild,MagicMock(),
                                           [public,restricted,unreadable],can_scan_channel)
        previews={entry.message_id:entry.excerpt for entry in entries}
        self.assertIn("Hello [link]",previews[21])
        self.assertNotIn("secret",previews[21])
        self.assertLessEqual(len(previews[21]),350)
        self.assertEqual(previews[22],"Restricted but selected")
        self.assertEqual(set(previews),{21,22})
        restricted.fetch_message.assert_awaited_once_with(22)
        unreadable.fetch_message.assert_not_awaited()
        excluded.fetch_message.assert_not_awaited()

    def test_attachment_only_message_has_honest_placeholder(self):
        msg=message(21,5,"")
        msg.clean_content=""
        msg.attachments=[MagicMock()]
        self.assertEqual(message_excerpt(msg),"[Kép vagy csatolmány]")

    async def test_member_ranking_skips_departed_but_totals_remain(self):
        guild=mock_guild()
        guild.chunked=True
        member=MagicMock()
        member.display_name="Still here";member.bot=False
        guild.get_member.side_effect=lambda uid:member if uid==2 else None
        stats=WrappedStats(2026,ts(2027))
        for i in range(10):
            stats.add(Sample(100+i,1,20,ts(2026,1),'word '*30))
            stats.add(Sample(200+i,2,20,ts(2026,1),'word'))
        names=await current_names(guild,stats.authors)
        self.assertEqual(names,{2:"Still here"})
        embed=build_embed(stats,42,1,names)
        self.assertIn("<@2>",embed.fields[8].value)
        self.assertNotIn("<@1>",embed.fields[8].value)
        self.assertEqual(stats.messages,20)
        voice=VoiceStats()
        voice.add(ts(2026,1),"<@1> joined voice channel <#20>")
        voice.add(ts(2026,1),"<@2> joined voice channel <#20>")
        self.assertEqual(voice.top_members(names),[(2,1)])
        self.assertEqual(sum(voice.channels.values()),2)

    async def test_missing_voice_channel_retains_alias(self):
        guild=mock_guild()
        guild.fetch_channel=AsyncMock(side_effect=discord.NotFound(MagicMock(status=404,reason="Not Found"),"not found"))
        self.assertEqual(await voice_names(guild,MagicMock(),[123,456],{"123":"Old room"}),
                         {123:"Old room",456:"Törölt / nem elérhető hangcsatorna"})
