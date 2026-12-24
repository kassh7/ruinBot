import asyncio
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image

from cogs.wrapped import Wrapped, build_embed, discover_channels, public_channel
from utils.wrapped import Sample, WrappedStats, gif_key, year_window
from utils.wrapped_cards import render_cards


def ts(year, month=1, day=1, hour=12, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


class StatsTests(unittest.TestCase):
    def setUp(self):
        self.stats = WrappedStats(2026, ts(2026, 12, 24))

    def test_exact_budapest_year_and_snapshot_bounds(self):
        s = self.stats
        start, current, end = year_window(2026, ts(2026, 12, 24))
        self.assertEqual(current.astimezone(timezone.utc), ts(2025, 12, 31, 23))
        for i, date in enumerate((ts(2024,12,31,22,59), ts(2024,12,31,23),
                                  ts(2025,12,31,22,59), ts(2025,12,31,23),
                                  ts(2026,12,24,12), ts(2027)), 1):
            s.add(Sample(i, i, 1, date, "alma"))
        self.assertEqual(s.previous_messages, 2)
        self.assertEqual(s.messages, 1)
        self.assertEqual(s.month_messages[1], 1)
        self.assertEqual(s.end, end)

    def test_human_counts_thread_grouping_and_references(self):
        s = self.stats
        s.add(Sample(1, 10, 20, ts(2026,6), "Alma alma és körte https://example.com <@99>",
                     reactions=(("😂", 4),), attachments=(("a.png", None),), stickers=("Doge",)))
        s.add(Sample(2, 11, 21, ts(2026,6), "körte <:cool_emoji:33> 😂", parent=20, reply_to=1))
        s.add(Sample(3, 10, 20, ts(2026,6), "", attachments=(("a.txt","text/plain"),)))
        s.add(Sample(4, 99, 20, ts(2026,6), "bot", bot=True))
        self.assertEqual(s.messages,3)
        self.assertEqual(s.authors,{10:2,11:1})
        self.assertEqual(s.words,{"alma":2,"körte":2})
        self.assertEqual(s.total_words,5)
        self.assertEqual(s.images,1)
        self.assertEqual(s.links,1)
        self.assertEqual(s.channels,{20:3})
        self.assertEqual(s.channel_members[20],{10,11})
        self.assertEqual(s.replies_received(),{10:1})
        self.assertEqual(s.reaction_hall(),[(4,1,20)])
        self.assertEqual(s.emojis,{"<:cool_emoji:33>":1,"😂":1})
        self.assertEqual(s.stickers,{"Doge":1})
        self.assertEqual(s.busiest_day()[1:],(3,20,1,20))

    def test_recurring_phrases_only_count_adjacent_words_and_cap_memory(self):
        with patch("utils.wrapped.MAX_PHRASE_KEYS", 2):
            self.stats.add(Sample(1,1,2,ts(2026,6),"piros alma piros alma és banán. körte"))
            self.stats.add(Sample(2,1,2,ts(2026,6),"zöld kifejezés"))
        self.assertEqual(self.stats.phrases["piros alma"],2)
        self.assertNotIn("alma banán",self.stats.phrases)
        self.assertNotIn("banán körte",self.stats.phrases)
        self.assertTrue(self.stats.phrases_truncated)
        self.assertEqual(len(self.stats.phrases),2)

    def test_wrapped_stopwords_filter_both_years_and_months_without_losing_totals(self):
        s = self.stats
        s.add(Sample(1,1,2,ts(2025,5),"Alma és körte you meg sztem alma"))
        s.add(Sample(2,1,2,ts(2026,6),"MEG egy es amugy mar kb ja in you piros alma és körte"))
        s.add(Sample(3,1,2,ts(2026,7),"piros alma sztem körte xddddd"))
        self.assertEqual(s.previous_words,{"alma":2,"körte":1})
        self.assertEqual(s.words,{"piros":2,"alma":2,"körte":2})
        self.assertEqual(s.month_words[6],{"piros":1,"alma":1,"körte":1})
        self.assertEqual(s.month_words[7],{"piros":1,"alma":1,"körte":1})
        self.assertEqual(s.total_words,18)
        self.assertEqual(s.author_words[1],18)
        self.assertEqual(s.phrases,{"piros alma":2})

    def test_wrapped_phrases_do_not_bridge_stripped_markup(self):
        s = self.stats
        s.add(Sample(1,1,2,ts(2026,6),"alma https://example.com körte"))
        s.add(Sample(2,1,2,ts(2026,6),"alma <:not_a_word:33> körte"))
        s.add(Sample(3,1,2,ts(2026,6),"alma <@99> körte"))
        self.assertEqual(s.words,{"alma":3,"körte":3})
        self.assertEqual(s.total_words,6)
        self.assertFalse(s.phrases)

    def test_reaction_hall_is_bounded_and_stable(self):
        for i in reversed(range(1,10)):
            self.stats.add(Sample(i,1,2,ts(2026,7),reactions=(("😂",5),)))
        self.assertEqual([msg for _,msg,_ in self.stats.reaction_hall()], [1,2,3,4,5])

    def test_gif_links_ignore_queries_without_leaking_original_url(self):
        s = self.stats
        for i, query in enumerate(("secret1", "secret2"),1):
            s.add(Sample(i,1,2,ts(2026,8),f"https://tenor.com/view/cat?token={query}"))
        self.assertEqual(s.gifs,{"tenor.com/view/cat":2})
        self.assertIsNone(gif_key("https://example.com/notgif"))
        self.assertIsNone(gif_key("https://tenor.com.evil.example/view/cat"))
        embed = build_embed(s,42,1)
        self.assertNotIn("secret", str(embed.to_dict()))
        self.assertIn("https://discord.com/channels/42/2/1",embed.fields[4].value)

    def test_trends_use_frequency_not_raw_volume(self):
        s = self.stats
        s.add(Sample(1,1,2,ts(2025,5),"alma "*50+"banán "*50))
        s.add(Sample(2,1,2,ts(2026,5),"alma "*50+"banán "*150+"körte "*100))
        self.assertEqual([row[0] for row in s.trends()], ["körte"])
        self.assertEqual(s.previous_messages,1)
        self.assertEqual(s.previous_month_messages[5],1)

    def test_rendered_report_has_ten_sections_and_no_unsafe_mentions(self):
        s = self.stats
        s.add(Sample(1,1,2,ts(2026,6),"alma <:cool_emoji:33>",stickers=("@everyone",)))
        embed = build_embed(s,42,1)
        self.assertEqual(len(embed.fields),10)
        self.assertTrue(all(0 < len(field.value) <= 1024 for field in embed.fields))
        self.assertLessEqual(len(embed),6000)
        self.assertIn("<:cool_emoji:33>", embed.fields[4].value)
        self.assertNotIn("@everyone",embed.fields[4].value)
        self.assertEqual(Image.open(s.heatmap()).size, (880,330))
        self.assertEqual(Image.open(s.wordcloud(42)).size,(1024,768))

    def test_infographic_handles_empty_and_long_unicode_names(self):
        for stats in (self.stats, WrappedStats(2026,ts(2026,12,24))):
            if stats is not self.stats:
                stats.add(Sample(1,1,2,ts(2026,6),"teszt 😂",reactions=(("😂",3),)))
            cards = render_cards(stats,42,1,{2:"őű"*50},{1:"長い名前"*20})
            self.assertEqual(len(cards),10)
            for card in cards:
                self.assertLess(len(card.getvalue()), 2*1024*1024)
                im=Image.open(card)
                self.assertEqual(im.size,(1080,1350))
                im.verify()

    def test_space_art_assets_and_doodles_are_available(self):
        from utils.wrapped_cards import spacecraft_doodle, space_background
        self.assertEqual(space_background(1).size,(1080,1350))
        for kind in range(4):
            art=spacecraft_doodle(kind)
            self.assertEqual(art.mode,"RGBA")
            self.assertLessEqual(max(art.size),142)

    def test_empty_report_does_not_divide_by_zero(self):
        self.assertEqual(len(build_embed(self.stats,42,0).fields),10)
        self.assertIsNone(self.stats.wordcloud(42))
        self.assertEqual(Image.open(self.stats.heatmap()).format,"PNG")


def perms(read=True):
    return discord.Permissions(view_channel=read,read_message_history=read,
                               send_messages=True,send_messages_in_threads=True,
                               embed_links=True,attach_files=True)


async def iter_async(items):
    for item in items:
        yield item


def mock_channel(cid, public=True):
    ch = MagicMock(spec=discord.TextChannel)
    ch.id = cid
    ch.permissions_for.return_value = perms(public)
    ch.overwrites = {}
    ch.history.side_effect = lambda **kwargs: iter_async([])
    ch.archived_threads.side_effect = lambda **kwargs: iter_async([])
    ch.send = AsyncMock()
    return ch


def mock_thread(cid, parent, private=False):
    th = MagicMock(spec=discord.Thread)
    th.id = cid
    th.parent_id = parent.id
    th.is_private.return_value = private
    th.permissions_for.return_value = perms(True)
    th.history.side_effect = lambda **kwargs: iter_async([])
    return th


def mock_guild():
    guild = MagicMock()
    guild.id = 42
    guild.me = MagicMock()
    guild.default_role = MagicMock()
    guild.active_threads = AsyncMock(return_value=[])
    guild.voice_channels = []
    guild.forums = []
    guild.text_channels = []
    guild.get_channel.side_effect = lambda cid: next((c for c in guild.text_channels if c.id == cid), None)
    guild.get_thread.return_value = None
    return guild


def message(mid, author, text="teszt", date=None):
    msg = MagicMock()
    msg.id = mid
    msg.author.id = author
    msg.author.bot = False
    msg.type = discord.MessageType.default
    msg.webhook_id = None
    msg.reference = None
    msg.created_at = date or ts(2026,6)
    msg.content = text
    msg.reactions = []
    msg.attachments = []
    msg.stickers = []
    return msg


class WrappedCogTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_includes_other_role_denies_but_requires_private_thread_access(self):
        guild = mock_guild()
        requester = MagicMock()
        public = mock_channel(10)
        restricted = mock_channel(20, False)
        deny = mock_channel(30)
        deny.overwrites = {MagicMock(): discord.PermissionOverwrite(view_channel=False)}
        bot_denied = mock_channel(40)
        bot_denied.permissions_for.side_effect = lambda member: perms(member is not guild.me)
        guild.text_channels = [public, restricted, deny, bot_denied]
        private = mock_thread(50,public,True)
        private.fetch_member=AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403,reason="Forbidden"),"No access"))
        active = mock_thread(51,public)
        archived = mock_thread(52,public)
        restricted_thread = mock_thread(53,restricted)
        guild.active_threads.return_value = [private,active,restricted_thread]
        public.archived_threads.side_effect = lambda **kwargs: iter_async([archived,active])
        result = await discover_channels(guild,requester)
        self.assertEqual({c.id for c in result}, {10,30,51,52})
        restricted.archived_threads.assert_not_called()
        deny.archived_threads.assert_any_call(limit=None)
        bot_denied.archived_threads.assert_not_called()
        public.archived_threads.assert_any_call(limit=None)

    async def test_scan_honors_range_and_never_fetches_private_history(self):
        guild = mock_guild()
        public, private = mock_channel(10), mock_channel(20,False)
        guild.text_channels = [public,private]
        public.history.side_effect = lambda **kw: iter_async([message(1,2),message(2,3,date=ts(2025,6))])
        stats = WrappedStats(2026,ts(2026,12,24))
        progress = {"total":None,"done":0,"messages":0}
        await Wrapped(MagicMock()).scan(guild,MagicMock(),stats,progress)
        self.assertEqual(stats.messages,1)
        self.assertEqual(stats.previous_messages,1)
        self.assertEqual(progress,{"total":1,"done":1,"messages":2})
        options = public.history.call_args.kwargs
        self.assertEqual(options["before"],stats.end)
        self.assertLess(options["after"],stats.previous_start)
        self.assertIsNone(options["limit"])
        private.history.assert_not_called()

    async def test_complete_job_publishes_all_sections_and_attachments(self):
        cog = Wrapped(MagicMock())
        guild = mock_guild()
        channel = mock_channel(10)
        guild.text_channels = [channel]
        channel.history.side_effect = lambda **kw: iter_async([message(1,2)])
        status = AsyncMock()
        rendered = []
        async def capture(**kw):
            for f in kw.get("attachments", []):
                rendered.append((f.filename, Image.open(f.fp).size, f.description))
        status.edit.side_effect = capture
        await cog.run(guild,MagicMock(),channel,status,2026,ts(2026,12,24))
        final = status.edit.call_args.kwargs
        self.assertNotIn("embed", final)
        self.assertEqual(len(rendered),10)
        self.assertEqual({f[0] for f in rendered},{f"wrapped-{i:02}.png" for i in range(1,11)})
        self.assertTrue(all(size == (1080,1350) and desc for _, size, desc in rendered))
        self.assertIn("[D1]", final["content"])
        self.assertFalse(final["allowed_mentions"].everyone)
        for file in final["attachments"]:
            file.close()
        self.assertNotIn(guild.id,cog.jobs)

    async def test_hall_card_renders_selected_channel_even_with_role_denial(self):
        cog = Wrapped(MagicMock())
        guild = mock_guild()
        channel = mock_channel(10)
        channel.name = "general"
        guild.text_channels = [channel]
        channel.overwrites = {MagicMock():discord.PermissionOverwrite(view_channel=False)}
        channel.permissions_for.side_effect = lambda member: perms(member is not guild.default_role)
        msg=message(1,2,"A real message")
        msg.clean_content=msg.content
        msg.reactions=[MagicMock(emoji="😂",count=84)]
        attachment=MagicMock(id=9,filename="sample.png",content_type="image/png",
            proxy_url="https://media.discordapp.net/attachments/10/9/sample.png",
            url="https://cdn.discordapp.com/attachments/10/9/sample.png")
        msg.attachments=[attachment];msg.embeds=[]
        channel.history.side_effect=lambda **kw: iter_async([msg])
        channel.fetch_message=AsyncMock(return_value=msg)
        status=AsyncMock()
        cards={}
        async def capture(**kw):
            for f in kw.get("attachments",[]):
                cards[f.filename]=(Image.open(f.fp).copy(),f.description)
        status.edit.side_effect=capture
        with patch("utils.wrapped_hall.download_still",new=AsyncMock(
                return_value=Image.new("RGB",(300,140),"red"))):
            await cog.run(guild,MagicMock(),channel,status,2026,ts(2026,12,24))
        self.assertIn("[H1]",status.edit.call_args.kwargs["content"])
        hall,desc=cards["wrapped-03.png"]
        self.assertIn("A real message",desc)
        self.assertNotIn("Korlátozott csatorna",desc)
        self.assertEqual(hall.getpixel((297,535)),(255,0,0))
        channel.fetch_message.assert_awaited_once_with(1)

    async def test_permissions_change_discards_result(self):
        cog = Wrapped(MagicMock())
        guild = mock_guild()
        channel = mock_channel(10)
        guild.text_channels = [channel]
        async def change_permissions(**kw):
            yield message(1,2)
            channel.permissions_for.return_value = perms(False)
        channel.history.side_effect = change_permissions
        status = AsyncMock()
        await cog.run(guild,MagicMock(),channel,status,2026,ts(2026,12,24))
        self.assertIn("jogok változtak",status.edit.call_args.kwargs["content"])
        self.assertNotIn("embed",status.edit.call_args.kwargs)

    async def test_failed_history_does_not_publish_partial_data(self):
        cog = Wrapped(MagicMock())
        guild = mock_guild()
        public = mock_channel(10)
        guild.text_channels = [public]
        async def broken(**kwargs):
            yield message(1,2)
            raise RuntimeError("history unavailable")
        public.history.side_effect = broken
        status = AsyncMock()
        with self.assertLogs("cogs.wrapped",level="ERROR"):
            await cog.run(guild,MagicMock(),public,status,2026,ts(2026,12,24))
        self.assertNotIn("embed",status.edit.call_args.kwargs)
        self.assertIn("hiányos",status.edit.call_args.kwargs["content"])

    async def test_commands_are_disabled_by_default_and_guild_only(self):
        cog = Wrapped(MagicMock())
        for command in (cog.wrapped, cog.wrapped_cancel):
            self.assertTrue(command.guild_only)
            self.assertEqual(command.default_permissions.value, 0)

    async def test_non_owner_even_admin_cannot_start_or_cancel(self):
        bot = MagicMock()
        bot.is_owner = AsyncMock(return_value=False)
        cog = Wrapped(bot)
        interaction = MagicMock()
        interaction.guild_id = 42
        interaction.user.guild_permissions = discord.Permissions.all()
        interaction.response.send_message = AsyncMock()
        interaction.response.defer = AsyncMock()
        interaction.channel.send = AsyncMock()
        task = asyncio.create_task(asyncio.sleep(30))
        cog.jobs[42] = task
        try:
            await Wrapped.wrapped.callback(cog,interaction,2026)
            await Wrapped.wrapped_cancel.callback(cog,interaction)
            self.assertEqual(bot.is_owner.await_count, 2)
            self.assertEqual(interaction.response.send_message.await_count, 2)
            for call in interaction.response.send_message.await_args_list:
                self.assertTrue(call.kwargs["ephemeral"])
                self.assertIn("tulajdonosa",call.args[0])
            interaction.response.defer.assert_not_awaited()
            interaction.channel.send.assert_not_awaited()
            self.assertIs(cog.jobs[42], task)
            self.assertFalse(task.done())
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)

    async def test_command_starts_private_status_and_rejects_duplicate(self):
        bot = MagicMock()
        bot.is_owner = AsyncMock(return_value=True)
        cog = Wrapped(bot)
        guild = mock_guild()
        channel = mock_channel(10)
        guild.text_channels = [channel]
        channel.history.side_effect = lambda **kw: iter_async([message(1,2)])
        interaction = MagicMock()
        interaction.guild = guild
        interaction.guild_id = guild.id
        interaction.channel = channel
        interaction.user.guild_permissions.manage_guild = False
        interaction.response.defer = AsyncMock()
        interaction.response.send_message = AsyncMock()
        interaction.edit_original_response = AsyncMock()
        status = AsyncMock()
        interaction.user.send = AsyncMock(return_value=status)
        with patch("cogs.wrapped.load_config",return_value=None),patch("cogs.wrapped.load_checkpoint",return_value=None),patch("cogs.wrapped.save_checkpoint"):
            await Wrapped.wrapped.callback(cog,interaction,2026)
            task = cog.jobs[guild.id]
            await Wrapped.wrapped.callback(cog,interaction,2026)
            channel.send.assert_not_awaited()
            interaction.user.send.assert_awaited_once()
            interaction.response.defer.assert_awaited_once_with(ephemeral=True)
            interaction.response.send_message.assert_awaited_once()
            await task
        channel.send.assert_awaited_once()
        self.assertEqual(len(channel.send.call_args.kwargs["files"]),10)
        self.assertTrue(channel.send.call_args.args[0].startswith("**Szerver Wrapped 2026**"))
        self.assertEqual(cog.jobs,{})

    async def test_cancelled_scan_never_publishes_recap(self):
        cog = Wrapped(MagicMock())
        guild = mock_guild()
        channel = mock_channel(10)
        guild.text_channels = [channel]
        started = asyncio.Event()
        async def slow(**kwargs):
            yield message(1,2)
            started.set()
            await asyncio.sleep(30)
        channel.history.side_effect = slow
        status = AsyncMock()
        task = asyncio.create_task(cog.run(guild,MagicMock(),channel,status,2026,ts(2026,12,24)))
        cog.jobs[guild.id] = task
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertNotIn("embed",status.edit.call_args.kwargs)
        self.assertIn("megszakadt",status.edit.call_args.kwargs["content"])
        self.assertEqual(cog.jobs,{})

    async def test_cancel_does_not_initiate_new_scan(self):
        bot = MagicMock()
        bot.is_owner = AsyncMock(return_value=True)
        cog = Wrapped(bot)
        interaction = MagicMock()
        interaction.guild_id = 42
        interaction.user.guild_permissions.manage_guild = False
        interaction.response.send_message = AsyncMock()
        task = asyncio.create_task(asyncio.sleep(30))
        cog.jobs[42] = task
        await Wrapped.wrapped_cancel.callback(cog,interaction)
        with self.assertRaises(asyncio.CancelledError):
            await task
        interaction.response.send_message.assert_awaited_once()
        self.assertEqual(cog.jobs,{})


if __name__ == "__main__":
    unittest.main()
