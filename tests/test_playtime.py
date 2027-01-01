import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from cogs.playtime import OWNER_ONLY, Playtime, snapshot
from utils.playtime import INTERVAL, MAX_GAP, Playing, PlaytimeStore, local_date


T = 1_700_000_000


class PlaytimeStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = PlaytimeStore(Path(self.temp.name) / "nested" / "playtime.sqlite3")
        self.store.enable(10, 99, now=T)
        self.store.enable(20, 99, now=T)

    def rows(self):
        return [(r["guild_id"], r["user_id"], r["game"], r["started_at"], r["last_seen_at"], r["ended_at"])
                for r in self.store.sessions()]

    def test_session_opens_extends_and_closes(self):
        self.store.record_snapshot([Playing(10, 1, "Dota 2")], now=T)
        self.store.record_snapshot([Playing(10, 1, "Dota 2")], now=T + INTERVAL)
        self.assertEqual(self.rows(), [(10, 1, "Dota 2", T, T + INTERVAL, None)])
        self.store.record_snapshot([], now=T + 2 * INTERVAL)
        self.assertEqual(self.rows(), [(10, 1, "Dota 2", T, T + INTERVAL, T + INTERVAL)])

    def test_same_user_logged_separately_per_guild(self):
        self.store.record_snapshot([Playing(10, 1, "A"), Playing(20, 1, "A")], now=T)
        self.store.record_snapshot([Playing(10, 1, "A")], now=T + INTERVAL)
        self.assertEqual(self.rows(), [(10, 1, "A", T, T + INTERVAL, None), (20, 1, "A", T, T, T)])

    def test_only_enabled_guilds_are_recorded(self):
        self.store.record_snapshot([Playing(30, 1, "A"), Playing(10, 1, "A")], now=T)
        self.assertEqual([r[0] for r in self.rows()], [10])

    def test_enable_disable_and_status(self):
        self.assertFalse(self.store.enable(10, 5))
        self.assertTrue(self.store.enable(30, 5, now=T))
        self.assertEqual(self.store.enabled_guilds(), {10, 20, 30})
        self.store.record_snapshot([Playing(10, 1, "A"), Playing(20, 1, "A")], now=T)
        self.assertEqual(self.store.status(10), ({"enabled_by": 99, "enabled_at": T}, 1, 1))
        self.assertTrue(self.store.disable(10))
        self.assertFalse(self.store.disable(10))
        self.assertEqual(self.store.status(10), (None, 1, 0))
        # A kikapcsolt szerver menete lezárult és nem indul újra, a másik szerveré fut tovább.
        self.store.record_snapshot([Playing(10, 1, "A"), Playing(20, 1, "A")], now=T + INTERVAL)
        self.assertEqual(self.rows(), [(10, 1, "A", T, T, T), (20, 1, "A", T, T + INTERVAL, None)])

    def test_activity_start_used_but_capped(self):
        self.store.record_snapshot([Playing(10, 1, "A", 42, T - 60), Playing(10, 2, "B", None, T - 10_000),
                                    Playing(10, 3, "C", None, T + 100)], now=T)
        starts = {r["game"]: r["started_at"] for r in self.store.sessions()}
        self.assertEqual(starts, {"A": T - 60, "B": T - INTERVAL, "C": T})
        self.assertEqual(self.store.sessions()[0]["application_id"], 42)

    def test_multiple_games_and_switching(self):
        self.store.record_snapshot([Playing(10, 1, "A"), Playing(10, 1, "B"), Playing(10, 1, "A")], now=T)
        self.store.record_snapshot([Playing(10, 1, "B"), Playing(10, 1, "C")], now=T + INTERVAL)
        self.assertEqual(self.rows(), [(10, 1, "A", T, T, T), (10, 1, "B", T, T + INTERVAL, None),
                                       (10, 1, "C", T + INTERVAL, T + INTERVAL, None)])

    def test_gap_starts_new_session_without_counting_downtime(self):
        self.store.record_snapshot([Playing(10, 1, "A")], now=T)
        later = T + MAX_GAP + 1
        self.store.record_snapshot([Playing(10, 1, "A", None, T - 60)], now=later)
        self.assertEqual(self.rows(), [(10, 1, "A", T, T, T), (10, 1, "A", later - INTERVAL, later, None)])

    def test_close_all_and_reopen_store(self):
        self.store.record_snapshot([Playing(10, 1, "A")], now=T)
        reopened = PlaytimeStore(self.store.path)
        reopened.close_all()
        self.assertEqual(self.rows(), [(10, 1, "A", T, T, T)])
        self.assertEqual(reopened.enabled_guilds(), {10, 20})

    def test_date_is_budapest_local(self):
        # 2026-12-31 23:30 UTC = 2027-01-01 00:30 Budapesten
        t = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc).timestamp()
        self.assertEqual(local_date(t), "2027-01-01")
        self.store.record_snapshot([Playing(10, 1, "A")], now=t)
        self.assertEqual(self.store.sessions()[0]["date"], "2027-01-01")


def member(uid, activities, bot=False):
    return SimpleNamespace(id=uid, bot=bot, activities=activities)


class SnapshotTests(unittest.TestCase):
    def test_snapshot_per_enabled_guild(self):
        start = datetime(2026, 5, 1, tzinfo=timezone.utc)
        game = discord.Game(name="Factorio")
        rich = MagicMock(type=discord.ActivityType.playing, application_id=7, start=start)
        rich.name = "Elden Ring"
        listening = MagicMock(type=discord.ActivityType.listening, start=None)
        listening.name = "Spotify"
        guilds = [
            SimpleNamespace(id=10, members=[member(1, [game, listening]), member(2, [rich]),
                                            member(3, [game], bot=True)]),
            SimpleNamespace(id=20, members=[member(1, [game]), member(4, [])]),
            SimpleNamespace(id=30, members=[member(5, [game])]),
        ]
        self.assertEqual(snapshot(guilds, {10, 20}), [
            Playing(10, 1, "Factorio"), Playing(10, 2, "Elden Ring", 7, start.timestamp()),
            Playing(20, 1, "Factorio"),
        ])


class PlaytimeCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = PlaytimeStore(Path(self.temp.name) / "playtime.sqlite3")
        self.bot = MagicMock()
        self.bot.is_owner = AsyncMock(return_value=True)
        self.cog = Playtime(self.bot, self.store)
        self.interaction = MagicMock()
        self.interaction.guild_id = 10
        self.interaction.user.id = 99
        self.interaction.response.send_message = AsyncMock()

    def last_text(self):
        return self.interaction.response.send_message.await_args.args[0]

    async def test_owner_toggles_guild(self):
        await self.cog.enable.callback(self.cog, self.interaction)
        self.assertIn("Bekapcsolva", self.last_text())
        self.assertEqual(self.store.enabled_guilds(), {10})
        await self.cog.status.callback(self.cog, self.interaction)
        self.assertIn("Bekapcsolva", self.last_text())
        await self.cog.disable.callback(self.cog, self.interaction)
        self.assertIn("Leállítva", self.last_text())
        self.assertEqual(self.store.enabled_guilds(), set())
        self.assertTrue(self.interaction.response.send_message.await_args.kwargs["ephemeral"])

    async def test_non_owner_rejected(self):
        self.bot.is_owner.return_value = False
        for command in (self.cog.enable, self.cog.disable, self.cog.status):
            await command.callback(self.cog, self.interaction)
            self.assertEqual(self.last_text(), OWNER_ONLY)
        self.assertEqual(self.store.enabled_guilds(), set())

    def test_group_is_guild_only_and_hidden_by_default(self):
        group = self.cog.app_command
        self.assertEqual(group.name, "jatekido")
        self.assertTrue(group.guild_only)
        self.assertEqual(group.default_permissions.value, 0)
        self.assertEqual({c.name for c in group.commands}, {"bekapcs", "kikapcs", "allapot"})


if __name__ == "__main__":
    unittest.main()
