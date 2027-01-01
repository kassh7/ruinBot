import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord

from cogs.playtime import snapshot
from utils.playtime import INTERVAL, MAX_GAP, Playing, PlaytimeStore, local_date


class PlaytimeStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = PlaytimeStore(Path(self.temp.name) / "nested" / "playtime.sqlite3")

    def rows(self):
        return [(r["user_id"], r["game"], r["started_at"], r["last_seen_at"], r["ended_at"])
                for r in self.store.sessions()]

    def test_session_opens_extends_and_closes(self):
        t = 1_700_000_000
        self.store.record_snapshot([Playing(1, "Dota 2")], now=t)
        self.store.record_snapshot([Playing(1, "Dota 2")], now=t + INTERVAL)
        self.assertEqual(self.rows(), [(1, "Dota 2", t, t + INTERVAL, None)])
        self.store.record_snapshot([], now=t + 2 * INTERVAL)
        self.assertEqual(self.rows(), [(1, "Dota 2", t, t + INTERVAL, t + INTERVAL)])

    def test_activity_start_used_but_capped(self):
        t = 1_700_000_000
        self.store.record_snapshot([Playing(1, "A", 42, t - 60), Playing(2, "B", None, t - 10_000),
                                    Playing(3, "C", None, t + 100)], now=t)
        starts = {r["game"]: r["started_at"] for r in self.store.sessions()}
        self.assertEqual(starts, {"A": t - 60, "B": t - INTERVAL, "C": t})
        self.assertEqual(self.store.sessions()[0]["application_id"], 42)

    def test_multiple_games_and_switching(self):
        t = 1_700_000_000
        self.store.record_snapshot([Playing(1, "A"), Playing(1, "B"), Playing(1, "A")], now=t)
        self.store.record_snapshot([Playing(1, "B"), Playing(1, "C")], now=t + INTERVAL)
        self.assertEqual(self.rows(), [(1, "A", t, t, t), (1, "B", t, t + INTERVAL, None),
                                       (1, "C", t + INTERVAL, t + INTERVAL, None)])

    def test_gap_starts_new_session_without_counting_downtime(self):
        t = 1_700_000_000
        self.store.record_snapshot([Playing(1, "A")], now=t)
        later = t + MAX_GAP + 1
        self.store.record_snapshot([Playing(1, "A", None, t - 60)], now=later)
        self.assertEqual(self.rows(), [(1, "A", t, t, t), (1, "A", later - INTERVAL, later, None)])

    def test_close_all_and_reopen_store(self):
        t = 1_700_000_000
        self.store.record_snapshot([Playing(1, "A")], now=t)
        PlaytimeStore(self.store.path).close_all()
        self.assertEqual(self.rows(), [(1, "A", t, t, t)])

    def test_date_is_budapest_local(self):
        # 2026-12-31 23:30 UTC = 2027-01-01 00:30 Budapesten
        t = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc).timestamp()
        self.assertEqual(local_date(t), "2027-01-01")
        self.store.record_snapshot([Playing(1, "A")], now=t)
        self.assertEqual(self.store.sessions()[0]["date"], "2027-01-01")


def member(uid, activities, bot=False):
    return SimpleNamespace(id=uid, bot=bot, activities=activities)


class SnapshotTests(unittest.TestCase):
    def test_snapshot_filters_and_dedupes(self):
        start = datetime(2026, 5, 1, tzinfo=timezone.utc)
        game = discord.Game(name="Factorio")
        rich = MagicMock(type=discord.ActivityType.playing, application_id=7, start=start)
        rich.name = "Elden Ring"
        listening = MagicMock(type=discord.ActivityType.listening, start=None)
        listening.name = "Spotify"
        guilds = [
            SimpleNamespace(members=[member(1, [game, listening]), member(2, [rich]), member(3, [game], bot=True)]),
            SimpleNamespace(members=[member(1, [game]), member(4, [])]),
        ]
        result = snapshot(guilds)
        self.assertEqual(result, [Playing(1, "Factorio", None, None), Playing(2, "Elden Ring", 7, start.timestamp())])


if __name__ == "__main__":
    unittest.main()
