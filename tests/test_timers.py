import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands

from cogs.timers import Timers, duration_text, timer_embed
from utils.timers import PAGE_SIZE, TimerError, TimerStore


class TimerStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "nested" / "timers.sqlite3"
        self.store = TimerStore(self.path)

    def test_persistent_intervals_and_statistics(self):
        timer = self.store.create(1, 2, "  Cserna   elkésett ", now=100)
        self.assertEqual(timer.name, "Cserna elkésett")
        self.assertEqual(timer.reset_count, 0)
        self.assertIsNone(timer.average)
        self.assertEqual(timer.elapsed(160), 60)
        self.assertEqual(timer.elapsed(90), 0)
        timer, duration = self.store.reset(1, 3, "CSERNA ELKÉSETT", now=160)
        self.assertEqual(duration, 60)
        self.assertEqual(timer.last_reset_by, 3)
        timer, duration = TimerStore(self.path).reset(1, 4, timer.name, now=340)
        self.assertEqual(duration, 180)
        self.assertEqual(timer.reset_count, 2)
        self.assertEqual(timer.average, 120)
        self.assertEqual(timer.shortest, 60)
        self.assertEqual(timer.longest, 180)
        self.assertEqual(timer.created_at, 100)
        self.assertEqual(timer.creator_id, 2)
        self.assertEqual(timer.elapsed(1000), 660)
        # A folyamatban lévő, hosszabb széria nem emeli meg az átlagot vagy a rekordot.
        self.assertEqual(TimerStore(self.path).get(1, timer.name), timer)
        with closing(self.store.connect()) as db:
            history = db.execute("SELECT reset_at, user_id, duration FROM timer_resets ORDER BY id").fetchall()
        self.assertEqual([tuple(row) for row in history], [(160, 3, 60), (340, 4, 180)])

    def test_multiple_timers_and_guild_isolation(self):
        first = self.store.create(1, 2, "első", now=100)
        second = self.store.create(1, 2, "második", now=200)
        elsewhere = self.store.create(9, 2, "első", now=300)
        self.store.reset(1, 3, first.name, now=400)
        self.assertEqual(self.store.get(1, second.name), second)
        self.assertEqual(self.store.get(9, elsewhere.name), elsewhere)
        for operation, args in ((self.store.get, (9, second.name)),
                                (self.store.reset, (9, 2, second.name)),
                                (self.store.delete, (9, 2, second.name, True))):
            with self.assertRaises(TimerError):
                operation(*args)
        self.assertEqual(self.store.names(9, ""), [elsewhere.name])

    def test_name_validation_normalization_and_duplicates(self):
        self.store.create(1, 2, "Árvíz", now=100)
        for name in (" árvíz ", "A\u0301rvíz"):
            with self.assertRaises(TimerError):
                self.store.create(1, 3, name, now=200)
        self.assertEqual(self.store.get(1, "ÁRVÍZ").last_reset_at, 100)
        for name in ("", " \n\t", "x" * 81, "rejtett\u200b", "null\x00"):
            with self.assertRaises(TimerError):
                self.store.create(1, 2, name)

    def test_pagination_and_autocomplete_are_scoped_and_bounded(self):
        for i in range(PAGE_SIZE + 1):
            self.store.create(1, 2, f"óra {i:02d}")
        self.store.create(2, 2, "titkos")
        timers, pages = self.store.list_page(1)
        self.assertEqual(len(timers), PAGE_SIZE)
        self.assertEqual(pages, 2)
        self.assertEqual([t.name for t in self.store.list_page(1, 2)[0]], ["óra 10"])
        self.assertEqual(self.store.list_page(3), ([], 1))
        for page in (0, 3):
            with self.assertRaises(TimerError):
                self.store.list_page(1, page)
        self.assertEqual(self.store.names(1, "ÓRA 10"), ["óra 10"])
        self.assertEqual(self.store.names(1, "%"), [])
        for i in range(30):
            self.store.create(4, 2, f"sok {i}")
        self.assertEqual(len(self.store.names(4, "")), 25)

    def test_concurrent_resets_do_not_lose_history(self):
        self.store.create(1, 2, "teszt", now=0)
        def reset(user):
            return self.store.reset(1, user, "teszt")
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(reset, range(10, 22)))
        timer = self.store.get(1, "teszt")
        self.assertEqual(timer.reset_count, 12)
        self.assertAlmostEqual(sum(duration for _, duration in results), timer.last_reset_at, places=4)
        self.assertGreaterEqual(timer.shortest, 0)

    def test_concurrent_creates_are_unique(self):
        def create(user):
            try:
                return self.store.create(1, user, "teszt")
            except TimerError:
                return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(create, range(6)))
        self.assertEqual(sum(timer is not None for timer in results), 1)

    def test_failed_reset_rolls_back_timestamp_and_history(self):
        original = self.store.create(1, 2, "teszt", now=100)
        with closing(self.store.connect()) as db, db:
            db.execute("""CREATE TRIGGER broken_clock BEFORE UPDATE ON timers
                BEGIN SELECT RAISE(ABORT, 'broken'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.reset(1, 3, "teszt", now=200)
        self.assertEqual(self.store.get(1, "teszt"), original)

    def test_clock_rollback_does_not_change_timer(self):
        original = self.store.create(1, 2, "teszt", now=100)
        with self.assertRaises(TimerError):
            self.store.reset(1, 3, "teszt", now=90)
        self.assertEqual(self.store.get(1, "teszt"), original)

    def test_delete_requires_owner_or_manager_and_cascades(self):
        self.store.create(1, 2, "teszt", now=100)
        self.store.reset(1, 3, "teszt", now=200)
        with self.assertRaises(TimerError):
            self.store.delete(1, 3, "teszt")
        self.store.delete(1, 2, "teszt")
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM timer_resets").fetchone()[0], 0)
        self.store.create(1, 2, "teszt")
        self.store.delete(1, 3, "teszt", True)
        self.assertEqual(self.store.list_page(1), ([], 1))


class TimerCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TimerStore(Path(self.temp.name) / "timers.sqlite3")
        self.cog = Timers(MagicMock(), self.store)
        self.interaction = MagicMock()
        self.interaction.guild_id = 1
        self.interaction.user.id = 2
        self.interaction.permissions.manage_guild = False
        self.interaction.response.defer = AsyncMock()
        self.interaction.response.send_message = AsyncMock()
        self.interaction.followup.send = AsyncMock()

    async def test_commands_create_reset_and_show_statistics(self):
        await self.cog.indit.callback(self.cog, self.interaction, "sör")
        await self.cog.nullaz.callback(self.cog, self.interaction, "sör")
        reset_message = self.interaction.followup.send.call_args
        reset_fields = {field.name: field.value for field in reset_message.kwargs["embed"].fields}
        self.assertIn("Az előző széria:", reset_message.args[0])
        self.assertNotIn("Mostani széria", reset_fields)
        self.assertEqual(reset_fields["Nullázások"], "1")
        self.assertIn("Átlagos idő", reset_fields)
        self.assertNotIn("A mostani széria", reset_message.kwargs["embed"].footer.text)
        await self.cog.allapot.callback(self.cog, self.interaction, "sör")
        self.assertEqual(self.store.get(1, "sör").reset_count, 1)
        message = self.interaction.followup.send.call_args.kwargs
        fields = {field.name: field.value for field in message["embed"].fields}
        self.assertIn("Mostani széria", fields)
        self.assertEqual(fields["Nullázások"], "1")
        self.assertIn("Átlagos idő", fields)
        self.assertEqual(message["allowed_mentions"].to_dict(), discord.AllowedMentions.none().to_dict())

    async def test_missing_timer_and_database_error_do_not_send_success(self):
        await self.cog.nullaz.callback(self.cog, self.interaction, "nincs")
        self.assertIn("nincs", self.interaction.followup.send.call_args.args[0])
        self.interaction.followup.send.reset_mock()
        with patch.object(self.store, "reset", side_effect=sqlite3.OperationalError("locked")):
            with self.assertLogs("cogs.timers", level="ERROR"):
                await self.cog.nullaz.callback(self.cog, self.interaction, "teszt")
        self.interaction.followup.send.assert_awaited_once()
        self.assertNotIn("embed", self.interaction.followup.send.call_args.kwargs)

    async def test_delete_confirmation_and_permissions(self):
        self.store.create(1, 8, "teszt")
        await self.cog.torles.callback(self.cog, self.interaction, "teszt")
        self.assertEqual(self.store.get(1, "teszt").creator_id, 8)
        self.interaction.response.send_message.assert_awaited_once()
        await self.cog.torles.callback(self.cog, self.interaction, "teszt", True)
        self.assertEqual(self.store.get(1, "teszt").creator_id, 8)
        self.interaction.permissions.manage_guild = True
        await self.cog.torles.callback(self.cog, self.interaction, "teszt", True)
        self.assertEqual(self.store.list_page(1), ([], 1))

    async def test_list_and_autocomplete(self):
        await self.cog.lista.callback(self.cog, self.interaction)
        self.assertIn("Még nincs", self.interaction.followup.send.call_args.kwargs["embed"].description)
        self.store.create(1, 2, "sör")
        self.store.create(9, 2, "másik")
        choices = await self.cog.timer_autocomplete(self.interaction, "SÖ")
        self.assertEqual([choice.value for choice in choices], ["sör"])
        self.interaction.guild_id = None
        self.assertEqual(await self.cog.timer_autocomplete(self.interaction, ""), [])

    async def test_extension_registers_guild_only_group(self):
        bot = commands.Bot(command_prefix="r!", intents=discord.Intents.none())
        async with bot:
            await bot.add_cog(self.cog)
            group = bot.tree.get_command("timer")
            self.assertTrue(group.guild_only)
            self.assertEqual({command.name for command in group.commands},
                             {"indit", "nullaz", "allapot", "lista", "torles"})
            group.to_dict(bot.tree)

    def test_duration_and_safe_embed(self):
        self.assertEqual(duration_text(90061), "1 nap 1 óra 1 perc 1 mp")
        self.assertEqual(duration_text(0.9), "0 mp")
        timer = self.store.create(1, 2, "**@everyone**")
        embed = timer_embed(timer)
        self.assertNotIn("@everyone", embed.description)
        self.assertIn("\\*", embed.description)
        self.assertLessEqual(len(embed), 6000)


if __name__ == "__main__":
    unittest.main()
