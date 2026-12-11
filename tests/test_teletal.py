import asyncio
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

import utils.holiday_cache as holiday_cache
from cogs.teletal import FIRE_GRACE, teletalReminder

BUDAPEST = ZoneInfo("Europe/Budapest")
GUILD_ID = "777"


class FrozenDatetime(datetime):
    """A datetime.now() a tavolagi 'most'-ra fagy a tesztben."""

    frozen = None

    @classmethod
    def now(cls, tz=None):
        assert cls.frozen is not None, "nincs befagyasztott idopont"
        return cls.frozen


class TeletalFireTests(unittest.IsolatedAsyncioTestCase):
    """A reggresszios lenyege: a pontos :00-as ebredes elengedese meg nem egye el a hetet."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

        self.channel = SimpleNamespace(name="étterem", send=AsyncMock())
        self.bot = SimpleNamespace(
            get_channel=Mock(return_value=self.channel),
            wait_until_ready=AsyncMock(),
        )
        self.last_workday = date(2026, 12, 11)
        FrozenDatetime.frozen = datetime(2026, 12, 11, 16, 7, tzinfo=BUDAPEST)

        self.last_workday_mock = AsyncMock(return_value=self.last_workday)
        patches = [
            patch("cogs.teletal.datetime", FrozenDatetime),
            patch("cogs.teletal.get_last_workday", self.last_workday_mock),
            patch("cogs.teletal.CONFIG_FILE", os.path.join(self.tmp.name, "nincs.json")),
        ]
        for p in patches:
            p.start()
        self.addCleanup(patch.stopall)

    def make_cog(self, hour=16, amount=1):
        cog = teletalReminder(self.bot)
        cog.config = {
            GUILD_ID: {"channel_id": 111, "role_id": 222, "hour": hour, "amount": amount}
        }
        return cog

    def freeze(self, year, month, day, hour, minute):
        FrozenDatetime.frozen = datetime(year, month, day, hour, minute, tzinfo=BUDAPEST)

    async def test_fires_at_exact_trigger_hour(self):
        cog = self.make_cog()
        self.freeze(2026, 12, 11, 16, 0)
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 1)
        message = self.channel.send.await_args.args[0]
        self.assertIn("<@&222>", message)

    async def test_fires_after_late_wakeup(self):
        # Ez volt a hiba: a perc != 0 miatt a 16:07-es ebredes eldobta az egesz hetet.
        cog = self.make_cog()
        self.freeze(2026, 12, 11, 16, 7)
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 1)

    async def test_repeated_calls_do_not_duplicate_ping(self):
        cog = self.make_cog()
        self.freeze(2026, 12, 11, 16, 7)
        await cog._fire_reminders()
        await cog._fire_reminders()
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 1)

    async def test_late_wakeup_across_hours_sends_only_latest(self):
        # 16:00 es 17:00 is esedekes 17:05-re; csak a legutobbi megy ki, a regi leadottnak szamit.
        cog = self.make_cog(hour=16, amount=2)
        self.freeze(2026, 12, 11, 17, 5)
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 1)
        self.assertIn((GUILD_ID, 16), cog._fired_hours)
        self.assertIn((GUILD_ID, 17), cog._fired_hours)

    async def test_second_hour_still_fires_on_time_after_catchup(self):
        cog = self.make_cog(hour=16, amount=2)
        self.freeze(2026, 12, 11, 16, 7)
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 1)
        self.freeze(2026, 12, 11, 17, 2)
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 2)

    async def test_trigger_beyond_grace_is_not_sent_retroactively(self):
        cog = self.make_cog(hour=16, amount=1)
        self.freeze(2026, 12, 11, 16, 0)
        FrozenDatetime.frozen += FIRE_GRACE + timedelta(minutes=1)
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 0)

    async def test_trigger_at_exactly_grace_boundary_still_fires(self):
        cog = self.make_cog(hour=16, amount=1)
        self.freeze(2026, 12, 11, 16, 0)
        FrozenDatetime.frozen += FIRE_GRACE
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 1)

    async def test_skips_when_today_is_not_last_workday(self):
        cog = self.make_cog()
        self.last_workday_mock.return_value = date(2026, 12, 10)
        self.freeze(2026, 12, 11, 16, 0)
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 0)

    async def test_before_trigger_hour_nothing_fires(self):
        cog = self.make_cog()
        self.freeze(2026, 12, 11, 15, 59)
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 0)

    async def test_failed_send_is_not_marked_fired(self):
        cog = self.make_cog()
        self.freeze(2026, 12, 11, 16, 5)
        self.channel.send.side_effect = [RuntimeError("nincs jog"), None]
        await cog._fire_reminders()
        self.assertNotIn((GUILD_ID, 16), cog._fired_hours)
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 2)
        self.assertIn((GUILD_ID, 16), cog._fired_hours)

    async def test_missing_channel_does_not_crash(self):
        cog = self.make_cog()
        self.bot.get_channel = Mock(return_value=None)
        self.freeze(2026, 12, 11, 16, 5)
        await cog._fire_reminders()

    async def test_fired_hours_reset_on_new_day(self):
        cog = self.make_cog()
        self.freeze(2026, 12, 11, 16, 0)
        await cog._fire_reminders()
        self.assertEqual(cog._fired_hours, {(GUILD_ID, 16)})
        self.freeze(2026, 12, 18, 16, 0)
        self.last_workday_mock.return_value = date(2026, 12, 18)
        await cog._fire_reminders()
        self.assertEqual(self.channel.send.await_count, 2)

    async def test_run_loop_catches_up_missed_trigger_on_startup(self):
        # Regelerkezes utan a kovetkezo trigger mar a jovoheti lenne - a loop
        # felallas elott utolag megprobalja a maira esedeket.
        cog = self.make_cog()
        cog._fire_reminders = AsyncMock()
        cog._get_next_trigger_across_all_guilds = AsyncMock(
            return_value=FrozenDatetime.frozen + timedelta(hours=20)
        )
        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= 2:
                raise asyncio.CancelledError()

        fake_asyncio = SimpleNamespace(
            sleep=fake_sleep,
            CancelledError=asyncio.CancelledError,
            create_task=asyncio.create_task,
        )
        with patch("cogs.teletal.asyncio", fake_asyncio):
            await cog._run_loop()

        self.assertEqual(cog._fire_reminders.await_count, 2)
        # startup catch-up + a trigger kiszamitasa a masodik alvas elott
        self.assertEqual(cog._get_next_trigger_across_all_guilds.await_count, 2)


class _FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status = status
        self._payload = payload

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    def __init__(self, response):
        self._response = response

    def get(self, url):
        return self._response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class HolidayCacheGuardTests(unittest.IsolatedAsyncioTestCase):
    """A hibas API-valasz nem kerulhet cache-be: a vergyileg kulonben orokre eltavolja a remindert."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache_file = os.path.join(self.tmp.name, "holidays.json")
        patcher = patch("utils.holiday_cache.HOLIDAY_CACHE_FILE", self.cache_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def patch_api(self, response):
        return patch.object(
            holiday_cache.aiohttp, "ClientSession",
            return_value=_FakeSession(response),
        )

    async def test_non_list_api_response_is_not_cached(self):
        with self.patch_api(_FakeResponse(payload={"message": "server exploded"})):
            result = await holiday_cache.get_holidays(2027)
        self.assertEqual(result, [])
        self.assertFalse(os.path.exists(self.cache_file))

    async def test_valid_response_is_cached_and_returned(self):
        payload = [{"date": "2027-01-01", "localName": "Újév", "name": "New Year's Day"}]
        with self.patch_api(_FakeResponse(payload=payload)):
            result = await holiday_cache.get_holidays(2027)
        self.assertEqual(result, payload)
        self.assertTrue(os.path.exists(self.cache_file))

    async def test_error_status_returns_empty_without_cache(self):
        with self.patch_api(_FakeResponse(status=503, payload=None)):
            result = await holiday_cache.get_holidays(2027)
        self.assertEqual(result, [])
        self.assertFalse(os.path.exists(self.cache_file))


if __name__ == "__main__":
    unittest.main()
