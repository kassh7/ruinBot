"""5 percenként feljegyzi, ki mivel játszik. Parancs még nincs, ez csak az adatgyűjtés a Wrappedhez."""

import asyncio
import logging

import discord
from discord.ext import commands, tasks

from utils.playtime import INTERVAL, Playing, PlaytimeStore


log = logging.getLogger(__name__)


def snapshot(guilds):
    """Mindenki, aki most épp játszik. A presence globális, így több közös szerver se duplikál."""
    seen = {}
    for guild in guilds:
        for member in guild.members:
            if member.bot or member.id in seen:
                continue
            games = []
            for activity in member.activities:
                name = (getattr(activity, "name", None) or "").strip()
                if activity.type != discord.ActivityType.playing or not name:
                    continue
                start = getattr(activity, "start", None)
                games.append(Playing(member.id, name, getattr(activity, "application_id", None),
                                     start.timestamp() if start else None))
            seen[member.id] = games
    return [game for games in seen.values() for game in games]


class Playtime(commands.Cog):
    def __init__(self, bot: commands.Bot, store=None):
        self.bot = bot
        self.store = store

    async def cog_load(self):
        if self.store is None:
            self.store = await asyncio.to_thread(PlaytimeStore)
        # Az előző futásból nyitva maradt menetek a leállásnál véget értek.
        await asyncio.to_thread(self.store.close_all)
        self.track.start()

    async def cog_unload(self):
        self.track.cancel()
        try:
            await asyncio.to_thread(self.store.close_all)
        except Exception:
            log.exception("Nem sikerült lezárni a játékmeneteket")

    @tasks.loop(seconds=INTERVAL)
    async def track(self):
        try:
            playing = snapshot(self.bot.guilds)
            await asyncio.to_thread(self.store.record_snapshot, playing)
        except Exception:
            log.exception("Elakadt a játékidő-mérés")

    @track.before_loop
    async def before_track(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(Playtime(bot))
