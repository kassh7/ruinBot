import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
from discord.ext import commands

from cogs.wordcloud import ContinueButton, Wordcloud
from utils.wordcloud import (
    MAX_WORDS, WordIndex, WordcloudError, channel_scan_progress, count_words,
    filter_messages, message_year, overall_progress, parse_users, parse_year,
    query_and_render, render_status_bar, render_wordcloud, top_words, year_choices,
)


def ts(year, month, day, hour=12):
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


class ParseTests(unittest.TestCase):
    def test_parse_one_or_several_users(self):
        self.assertEqual(parse_users("<@111>"), (111,))
        self.assertEqual(
            parse_users("<@111> <@222> <@!333>"),
            (111, 222, 333),
        )
        self.assertEqual(parse_users("  <@111>   <@111>  <@222> "), (111, 222))

    def test_parse_users_defaults_to_everyone_when_empty(self):
        self.assertIsNone(parse_users(None))
        self.assertIsNone(parse_users(""))
        self.assertIsNone(parse_users("   "))

    def test_parse_users_rejects_plain_names_roles_and_empty(self):
        for value in ("példa1", "@példa1", "<@&999>", "<@111> extra", "@everyone"):
            with self.assertRaises(WordcloudError):
                parse_users(value)

    def test_parse_year_from_2025_or_all(self):
        now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        self.assertIsNone(parse_year("all", now=now))
        self.assertIsNone(parse_year("ALL", now=now))
        self.assertEqual(parse_year("2025", now=now), 2025)
        self.assertEqual(parse_year("2026", now=now), 2026)
        self.assertEqual(year_choices(now), ["all", "2025", "2026"])
        self.assertIsNone(parse_year(None, now=now))
        self.assertIsNone(parse_year("", now=now))

    def test_parse_year_rejects_before_2025_and_junk(self):
        now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        for value in ("2024", "2027", "25", "év", "alll", "2025-2026"):
            with self.assertRaises(WordcloudError):
                parse_year(value, now=now)


class FilterAndCountTests(unittest.TestCase):
    def test_filter_messages_by_year_and_users(self):
        messages = [
            {"author_id": 1, "year": 2024, "content": "régi alma"},
            {"author_id": 1, "year": 2025, "content": "idei körte"},
            {"author_id": 2, "year": 2025, "content": "másik körte"},
            {"author_id": 1, "year": 2026, "content": "jövő banán"},
            {"author_id": 3, "year": 2026, "content": "idegen szilva"},
        ]
        only_2025 = filter_messages(messages, (1, 2), 2025)
        self.assertEqual([m["content"] for m in only_2025], ["idei körte", "másik körte"])
        all_years = filter_messages(messages, (1,), None)
        self.assertEqual([m["year"] for m in all_years], [2024, 2025, 2026])

    def test_filter_messages_by_channel(self):
        messages = [
            {"author_id": 1, "year": 2026, "channel_id": 10, "content": "itt"},
            {"author_id": 1, "year": 2026, "channel_id": 11, "content": "ott"},
            {"author_id": 1, "year": 2026, "channel_id": 12, "content": "szál"},
        ]
        kept = filter_messages(messages, (1,), 2026, channel_ids=(10, 12))
        self.assertEqual([m["content"] for m in kept], ["itt", "szál"])

    def test_budapest_year_boundary(self):
        # 2025-12-31 23:30 UTC = 2026-01-01 00:30 Budapesten.
        self.assertEqual(message_year(datetime(2025, 12, 31, 23, 30, tzinfo=timezone.utc)), 2026)
        self.assertEqual(message_year(datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)), 2025)

    def test_word_counting_strips_noise_and_stopwords(self):
        counts, displays = count_words([
            "A cica meg a kutya https://example.com <@123> cica!",
            "CICA a kertben, kutya.",
            "xd lol és nem",
        ])
        self.assertEqual(counts["cica"], 3)
        self.assertEqual(counts["kutya"], 2)
        self.assertEqual(counts["kertben"], 1)
        self.assertEqual(counts["meg"], 1)
        self.assertNotIn("a", counts)
        self.assertNotIn("xd", counts)
        self.assertNotIn("és", counts)
        self.assertNotIn("nem", counts)
        self.assertEqual(displays["cica"], "cica")

    def test_approved_fillers_are_excluded_and_content_words_remain(self):
        counts, _ = count_words([
            "Nem MEGYEK a koncertre, mert NINCS jegyem.",
            "The holnap AND este lesz a meccs, cica marad.",
            "Ő és te itt vagytok, kutya is jön.",
        ])
        for filler in ("nem", "a", "mert", "nincs", "the", "and", "lesz", "ő", "és", "te", "itt", "is"):
            self.assertNotIn(filler, counts)
        self.assertGreaterEqual(counts["megyek"], 1)
        self.assertGreaterEqual(counts["koncertre"], 1)
        self.assertGreaterEqual(counts["jegyem"], 1)
        self.assertGreaterEqual(counts["holnap"], 1)
        self.assertGreaterEqual(counts["meccs"], 1)
        self.assertGreaterEqual(counts["cica"], 1)
        self.assertGreaterEqual(counts["kutya"], 1)
        self.assertIn("meg", count_words(["meg marad"])[0])

    def test_word_limit_keeps_at_most_reference_count(self):
        counts = {f"szo{chr(97 + i // 26)}{chr(97 + i % 26)}": 400 - i for i in range(240)}
        selected = top_words(counts, limit=MAX_WORDS)
        self.assertEqual(MAX_WORDS, 200)
        self.assertEqual(len(selected), 200)
        self.assertEqual(selected[0][0], "szoaa")
        self.assertEqual(selected[-1][0], "szohr")
        self.assertEqual(len(top_words(counts, limit=500)), 200)
        self.assertGreater(len(selected), 20)


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = WordIndex(Path(self.temp.name) / "nested" / "wordcloud.sqlite3")

    def ingest(self, message_id, author_id, created, content, guild_id=1, channel_id=10):
        year = message_year(created)
        self.store.remember_channel(guild_id, channel_id, channel_id)
        self.store.ingest_batch([(
            message_id, guild_id, channel_id, author_id, int(created.timestamp()),
            year, content, False,
        )])

    def test_index_filters_year_and_does_not_double_count(self):
        self.ingest(1, 7, ts(2025, 3, 1), "alma korte korte")
        self.ingest(2, 7, ts(2026, 3, 1), "banan banan banan")
        self.ingest(3, 8, ts(2025, 4, 1), "szilva")
        self.ingest(1, 7, ts(2025, 3, 1), "alma korte korte")  # ugyanaz az üzenet
        counts_2025, _ = self.store.query_counts(1, (7,), 2025)
        counts_all, _ = self.store.query_counts(1, (7,), None)
        self.assertEqual(counts_2025["korte"], 2)
        self.assertNotIn("banan", counts_2025)
        self.assertEqual(counts_all["banan"], 3)
        self.assertEqual(self.store.message_count(1, (7,), 2025), 1)
        self.assertEqual(self.store.message_count(1, (7, 8), None), 3)
        other, _ = self.store.query_counts(2, (7,), None)
        self.assertEqual(other, {})
        everyone, _ = self.store.query_counts(1, None, None)
        self.assertEqual(everyone["szilva"], 1)
        self.assertEqual(self.store.message_count(1, None, None), 3)

    def test_stored_filler_words_are_filtered_when_building_the_cloud(self):
        # Közvetlenül az indexbe írunk, mintha a régi számláló még tartalmazná a tölteléket.
        with self.store.connect() as db:
            db.execute(
                """
                INSERT INTO indexed_messages(id, guild_id, channel_id, author_id, created_at, year)
                VALUES (90, 1, 10, 7, 1, 2026)
                """
            )
            db.executemany(
                """
                INSERT INTO word_counts(guild_id, channel_id, author_id, year, word, display, count)
                VALUES (1, 10, 7, 2026, ?, ?, ?)
                """,
                [("nem", "nem", 9), ("koncert", "koncert", 4), ("xd", "xd", 3)],
            )
            db.commit()
        counts, displays = self.store.query_counts(1, (7,), 2026, (10,))
        self.assertNotIn("nem", counts)
        self.assertNotIn("xd", counts)
        self.assertEqual(counts["koncert"], 4)
        self.assertEqual(displays["koncert"], "koncert")

    def test_query_filters_by_channel_scope(self):
        self.ingest(21, 7, ts(2026, 2, 1), "alma korte", channel_id=10)
        self.ingest(22, 7, ts(2026, 2, 1), "banan banan", channel_id=11)
        self.ingest(23, 7, ts(2026, 2, 1), "szilva", channel_id=12)
        self.store.remember_channel(1, 12, 10)
        scoped = self.store.scope_channel_ids(1, 10)
        self.assertEqual(scoped, (10, 12))
        counts, _ = self.store.query_counts(1, (7,), 2026, scoped)
        self.assertEqual(counts["alma"], 1)
        self.assertEqual(counts["szilva"], 1)
        self.assertNotIn("banan", counts)
        self.assertEqual(self.store.message_count(1, (7,), 2026, scoped), 2)

    def test_query_and_render_respects_word_limit(self):
        words = " ".join(
            f"szo{chr(97 + i // 26)}{chr(97 + i % 26)} " * (40 - (i % 20))
            for i in range(80)
        )
        self.ingest(11, 5, ts(2026, 1, 2), words)
        buffer, drawn, message_count = query_and_render(self.store, 1, (5,), 2026, (10,))
        self.assertEqual(message_count, 1)
        self.assertLessEqual(len(drawn), MAX_WORDS)
        self.assertGreater(len(drawn), 20)
        self.assertTrue(buffer.getvalue().startswith(b"\x89PNG"))

    def test_render_caps_input_words_and_uses_black_background(self):
        words = [(f"szo{chr(97 + i // 26)}{chr(97 + i % 26)}", 240 - i) for i in range(230)]
        buffer, drawn = render_wordcloud(words, seed=3)
        self.assertLessEqual(len(drawn), MAX_WORDS)
        self.assertGreater(len(drawn), 20)
        from PIL import Image
        from io import BytesIO
        image = Image.open(BytesIO(buffer.getvalue())).convert("RGB")
        self.assertEqual(image.size, (1024, 768))
        # A felhő érje el a téglalap széleit, ne csak középen üljön.
        width, height = image.size

        def band_has_ink(points):
            return any(image.getpixel(point) != (0, 0, 0) for point in points)

        self.assertTrue(band_has_ink((x, y) for x in range(0, width, 4) for y in range(0, 12)))
        self.assertTrue(band_has_ink((x, y) for x in range(0, width, 4) for y in range(height - 12, height)))
        self.assertTrue(band_has_ink((x, y) for y in range(0, height, 4) for x in range(0, 12)))
        self.assertTrue(band_has_ink((x, y) for y in range(0, height, 4) for x in range(width - 12, width)))
        pixels = list(image.getdata())
        dark = sum(1 for pixel in pixels if pixel[0] < 20 and pixel[1] < 20 and pixel[2] < 20)
        bright = sum(1 for pixel in pixels if pixel[0] > 40 or pixel[1] > 40 or pixel[2] > 40)
        self.assertGreater(dark, 1000)
        self.assertGreater(bright, 1000)


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_command_option_order_and_guild_only(self):
        command = Wordcloud.wordcloud
        self.assertEqual(command.name, "wordcloud")
        params = list(command._params.keys())
        self.assertEqual(params, ["csatorna", "userek", "ev"])
        self.assertTrue(command.guild_only)
        self.assertFalse(command._params["csatorna"].required)
        self.assertFalse(command._params["userek"].required)
        self.assertFalse(command._params["ev"].required)

    async def test_invalid_users_are_rejected_before_scan(self):
        cog = Wordcloud(MagicMock(), store=MagicMock())
        interaction = MagicMock()
        interaction.response.send_message = AsyncMock()
        interaction.response.defer = AsyncMock()
        await cog.wordcloud.callback(cog, interaction, MagicMock(), "nem tag", "2026")
        interaction.response.send_message.assert_awaited()
        interaction.response.defer.assert_not_awaited()
        self.assertIn("Discord-taggel", interaction.response.send_message.await_args.args[0])

    async def test_command_shows_progress_bar_instead_of_thinking(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = WordIndex(Path(temp.name) / "wordcloud.sqlite3")
        created = datetime(2026, 3, 1, tzinfo=timezone.utc)
        store.ingest_batch([(
            1, 1, 10, 111, int(created.timestamp()), 2026, "felho felho adat adat insight", False,
        )])
        store.mark_channel(1, 10, newest_id=1, backfill_done=True, oldest_id=1)

        class FakeHistory:
            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

        me = MagicMock()
        me.guild_permissions.manage_threads = False
        channel = MagicMock()
        channel.id = 10
        channel.last_message_id = 1
        channel.permissions_for.return_value = MagicMock(view_channel=True, read_message_history=True)
        channel.history.return_value = FakeHistory()
        channel.archived_threads.return_value = FakeHistory()
        guild = MagicMock()
        guild.id = 1
        guild.me = me
        guild.text_channels = [channel]
        guild.voice_channels = []
        guild.forums = []
        guild.threads = []
        guild.active_threads = AsyncMock(return_value=[])

        cog = Wordcloud(MagicMock(), store=store)
        interaction = MagicMock()
        interaction.guild = guild
        interaction.guild_id = 1
        interaction.user = MagicMock(id=5)
        interaction.response.send_message = AsyncMock()
        interaction.response.defer = AsyncMock()
        interaction.edit_original_response = AsyncMock()

        await cog.wordcloud.callback(cog, interaction, channel, "<@111>", "2026")

        interaction.response.defer.assert_not_awaited()
        first = interaction.response.send_message.await_args.args[0]
        self.assertIn("%", first)
        self.assertTrue(any(char in first for char in "█▒░"))
        interaction.edit_original_response.assert_awaited()
        final = interaction.edit_original_response.await_args.kwargs
        self.assertIn("üzenet", final["content"])
        self.assertEqual(final["attachments"][0].filename, "wordcloud.png")


class ProgressTests(unittest.TestCase):
    def test_status_bar_uses_requested_characters_and_percent(self):
        empty = render_status_bar(0)
        self.assertEqual(empty, "░░░░░░░░░░░░░ 0%")
        full = render_status_bar(100)
        self.assertEqual(full, "█████████████ 100%")
        mid = render_status_bar(46)
        self.assertTrue(mid.endswith(" 46%"))
        bar = mid.split()[0]
        self.assertEqual(len(bar), 13)
        self.assertTrue(set(bar) <= {"█", "▒", "░"})
        self.assertIn("█", bar)
        self.assertIn("░", bar)
        self.assertEqual(render_status_bar(50), "██████▒░░░░░░ 50%")

    def test_overall_progress_weights_discovery_channels_and_render(self):
        self.assertEqual(overall_progress(
            discovery_done=0, discovery_total=10, channel_progress=[],
        ), 0)
        self.assertEqual(overall_progress(
            discovery_done=5, discovery_total=10, channel_progress=[],
        ), 5)
        self.assertEqual(overall_progress(
            discovery_done=10, discovery_total=10, channel_progress=[1, 1, 0, 0],
        ), 52)
        self.assertEqual(overall_progress(
            discovery_done=10, discovery_total=10, channel_progress=[1, 1, 1, 1],
        ), 95)
        self.assertEqual(overall_progress(
            discovery_done=10, discovery_total=10, channel_progress=[1, 1], rendering=True,
        ), 95)
        self.assertEqual(overall_progress(
            discovery_done=10, discovery_total=10, channel_progress=[1], finished=True,
        ), 100)

    def test_channel_progress_grows_until_the_channel_finishes(self):
        self.assertEqual(channel_scan_progress(0), 0.0)
        self.assertLess(channel_scan_progress(100, last_page_full=True), 1.0)
        self.assertGreater(
            channel_scan_progress(300, last_page_full=True),
            channel_scan_progress(100, last_page_full=True),
        )
        self.assertEqual(channel_scan_progress(250, done=True), 1.0)

    def test_incomplete_channel_resume_keeps_oldest_and_newest(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = WordIndex(Path(temp.name) / "wordcloud.sqlite3")
        store.mark_channel(1, 10, newest_id=500, backfill_done=False, oldest_id=200)
        newest, oldest, done = store.channel_state(10)
        self.assertEqual((newest, oldest, done), (500, 200, False))
        store.mark_channel(1, 10, newest_id=800, backfill_done=True, oldest_id=50)
        newest, oldest, done = store.channel_state(10)
        self.assertEqual((newest, oldest, done), (800, 50, True))

    def test_continue_job_survives_restart_and_stays_partial_until_done(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "wordcloud.sqlite3"
        store = WordIndex(path)
        job_id = store.create_job(1, 10, (111, 222), None, 5)
        store.set_job_partial(job_id, True)
        store.mark_channel(1, 10, newest_id=900, backfill_done=False, oldest_id=400)
        reopened = WordIndex(path)
        job = reopened.get_job(job_id)
        self.assertTrue(job["partial"])
        self.assertEqual(job["user_ids"], (111, 222))
        self.assertEqual(reopened.channel_state(10), (900, 400, False))
        reopened.mark_channel(1, 10, newest_id=900, backfill_done=False, oldest_id=120)
        self.assertEqual(reopened.channel_state(10)[1], 120)
        reopened.set_job_partial(job_id, True)
        self.assertTrue(WordIndex(path).get_job(job_id)["partial"])
        reopened.set_job_partial(job_id, False)
        self.assertFalse(WordIndex(path).get_job(job_id)["partial"])


class ContinueButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_continue_is_rejected_while_running(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = WordIndex(Path(temp.name) / "wordcloud.sqlite3")
        job_id = store.create_job(1, 10, (111,), 2026, 5)
        store.set_job_partial(job_id, True)
        cog = Wordcloud(MagicMock(), store=store)
        cog.running_jobs.add(job_id)
        interaction = MagicMock()
        interaction.guild_id = 1
        interaction.response.send_message = AsyncMock()
        interaction.response.edit_message = AsyncMock()
        await cog.handle_continue(interaction, job_id)
        interaction.response.send_message.assert_awaited()
        self.assertIn("Már töltöm", interaction.response.send_message.await_args.args[0])
        interaction.response.edit_message.assert_not_awaited()

    async def test_sync_continues_from_saved_oldest_id(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = WordIndex(Path(temp.name) / "wordcloud.sqlite3")
        store.mark_channel(1, 10, newest_id=900, backfill_done=False, oldest_id=400)
        seen = {}

        class FakeHistory:
            def __init__(self, kwargs):
                self.kwargs = kwargs

            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

        def history(**kwargs):
            seen.update(kwargs)
            return FakeHistory(kwargs)

        channel = MagicMock()
        channel.id = 10
        channel.last_message_id = 900
        channel.guild.id = 1
        channel.history.side_effect = history
        cog = Wordcloud(MagicMock(), store=store)
        from cogs.wordcloud import ScanProgress
        progress = ScanProgress()
        progress.channels[10] = 0.0
        await cog._sync_channel(channel, progress, deadline=10**12)
        self.assertIn("before", seen)
        self.assertEqual(seen["before"].id, 400)
        self.assertTrue(store.channel_state(10)[2])

    async def test_continue_button_custom_id_roundtrip(self):
        button = ContinueButton(42)
        self.assertEqual(button.item.custom_id, "ruinbot:wordcloud:continue:42")
        match = ContinueButton.__discord_ui_compiled_template__.fullmatch(button.item.custom_id)
        restored = await ContinueButton.from_custom_id(None, button.item, match)
        self.assertEqual(restored.job_id, 42)
