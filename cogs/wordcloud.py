"""Szófelhő a megjelölt userek üzeneteiből."""

import asyncio
import logging
from datetime import timezone

import discord
from discord import app_commands
from discord.ext import commands

from utils.wordcloud import (
    WordIndex, WordcloudError, message_year, parse_users, parse_year,
    query_and_render, year_choices,
)


log = logging.getLogger(__name__)
HISTORY_BATCH = 80


def _can_read_history(channel, me):
    if me is None or not hasattr(channel, "history"):
        return False
    permissions = channel.permissions_for(me)
    return bool(permissions.view_channel and permissions.read_message_history)


def _payload(message):
    created = message.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return (
        message.id,
        message.guild.id,
        message.channel.id,
        message.author.id,
        int(created.timestamp()),
        message_year(created),
        message.content or "",
        bool(message.author.bot),
    )


class Wordcloud(commands.Cog):
    def __init__(self, bot, store=None):
        self.bot = bot
        self.store = store
        self.guild_locks = {}
        self.live_queue = asyncio.Queue(maxsize=500)
        self.live_task = None

    async def cog_load(self):
        if self.store is None:
            self.store = await asyncio.to_thread(WordIndex)
        self.live_task = asyncio.create_task(self._live_worker())

    async def cog_unload(self):
        if self.live_task is not None:
            self.live_task.cancel()
            try:
                await self.live_task
            except asyncio.CancelledError:
                pass

    def _lock_for(self, guild_id):
        lock = self.guild_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self.guild_locks[guild_id] = lock
        return lock

    async def _live_worker(self):
        batch = []
        try:
            while True:
                timeout = 1.0 if batch else None
                try:
                    item = await asyncio.wait_for(self.live_queue.get(), timeout=timeout)
                    batch.append(item)
                    if len(batch) < HISTORY_BATCH:
                        continue
                except asyncio.TimeoutError:
                    if not batch:
                        continue
                rows, batch = batch, []
                try:
                    await asyncio.to_thread(self.store.ingest_batch, rows)
                except Exception:
                    log.exception("A szófelhő élő indexelése elakadt")
        except asyncio.CancelledError:
            if batch:
                try:
                    await asyncio.to_thread(self.store.ingest_batch, batch)
                except Exception:
                    log.exception("A szófelhő élő indexelése leálláskor elakadt")
            raise

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.guild is None or message.author.bot or not message.content:
            return
        try:
            self.live_queue.put_nowait(_payload(message))
        except asyncio.QueueFull:
            log.warning("A szófelhő élő sora megtelt, ez az üzenet kimarad az indexből")

    async def year_autocomplete(self, interaction: discord.Interaction, current: str):
        query = (current or "").strip().casefold()
        choices = []
        for value in year_choices():
            if query in value:
                label = "összes eddigi év" if value == "all" else value
                choices.append(app_commands.Choice(name=label, value=value))
        return choices[:25]

    async def _iter_channels(self, guild):
        me = guild.me
        seen = set()

        def add(channel):
            if channel is None or channel.id in seen:
                return None
            seen.add(channel.id)
            if _can_read_history(channel, me):
                return channel
            return False

        for channel in list(getattr(guild, "text_channels", [])) + list(getattr(guild, "voice_channels", [])):
            readable = add(channel)
            if readable:
                yield readable
            elif readable is False:
                yield ("skip", channel)

        for forum in getattr(guild, "forums", []):
            if forum.id not in seen:
                seen.add(forum.id)
            if not _can_read_history(forum, me) and not getattr(forum.permissions_for(me), "view_channel", False):
                yield ("skip", forum)

        for thread in list(getattr(guild, "threads", [])):
            readable = add(thread)
            if readable:
                yield readable
            elif readable is False:
                yield ("skip", thread)

        parents = list(getattr(guild, "text_channels", [])) + list(getattr(guild, "forums", []))
        for parent in parents:
            if not hasattr(parent, "archived_threads"):
                continue
            if me is None or not parent.permissions_for(me).view_channel:
                continue
            for private in (False, True):
                try:
                    async for thread in parent.archived_threads(limit=None, private=private):
                        readable = add(thread)
                        if readable:
                            yield readable
                        elif readable is False:
                            yield ("skip", thread)
                        await asyncio.sleep(0)
                except (discord.Forbidden, discord.HTTPException, TypeError):
                    if private:
                        continue
                    log.info("Archivált threadek nem olvashatók: %s", getattr(parent, "id", "?"))

    async def _sync_channel(self, channel):
        newest_id, backfill_done = await asyncio.to_thread(self.store.channel_state, channel.id)
        kwargs = {"limit": None}
        if backfill_done and newest_id:
            kwargs["after"] = discord.Object(id=newest_id)
            kwargs["oldest_first"] = True
        batch = []
        seen_newest = newest_id or 0
        try:
            async for message in channel.history(**kwargs):
                seen_newest = max(seen_newest, message.id)
                if message.guild is None:
                    continue
                batch.append(_payload(message))
                if len(batch) >= HISTORY_BATCH:
                    await asyncio.to_thread(self.store.ingest_batch, batch)
                    batch = []
                    await asyncio.sleep(0)
            if batch:
                await asyncio.to_thread(self.store.ingest_batch, batch)
            await asyncio.to_thread(
                self.store.mark_channel, channel.guild.id, channel.id, seen_newest or None, True,
            )
            return True
        except (discord.Forbidden, discord.HTTPException):
            log.info("Csatornaelőzmény nem olvasható: %s", channel.id)
            if batch:
                await asyncio.to_thread(self.store.ingest_batch, batch)
            return False

    async def ensure_guild_index(self, guild):
        skipped = []
        async with self._lock_for(guild.id):
            async for item in self._iter_channels(guild):
                if isinstance(item, tuple) and item[0] == "skip":
                    skipped.append(item[1])
                    continue
                ok = await self._sync_channel(item)
                if not ok:
                    skipped.append(item)
        return skipped

    @app_commands.command(
        name="wordcloud",
        description="Szófelhő a megjelölt userek üzeneteiből, évre vagy mindenre.",
    )
    @app_commands.guild_only()
    @app_commands.describe(
        userek="Egy vagy több user, pl. @példa1 @példa2 @példa3",
        ev="Év 2025-től, pl. 2025 vagy 2026, vagy all az összes eddigi évre",
    )
    @app_commands.autocomplete(ev=year_autocomplete)
    async def wordcloud(self, interaction: discord.Interaction, userek: str, ev: str):
        try:
            user_ids = parse_users(userek)
            year = parse_year(ev)
        except WordcloudError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        await interaction.response.defer(thinking=True)
        try:
            skipped = await self.ensure_guild_index(interaction.guild)
            buffer, drawn, message_count = await asyncio.to_thread(
                query_and_render, self.store, interaction.guild_id, user_ids, year,
            )
        except WordcloudError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        except Exception:
            log.exception("A szófelhő nem készült el")
            await interaction.followup.send("A szófelhő most elakadt. Próbáld újra később.", ephemeral=True)
            return

        mentions = " ".join(f"<@{user_id}>" for user_id in user_ids)
        period = "összes eddigi év" if year is None else str(year)
        note = f"{mentions} • {period} • {message_count} üzenet • {len(drawn)} szó"
        if skipped:
            note += f" • {len(skipped)} csatornát nem tudtam olvasni"
        file = discord.File(buffer, filename="wordcloud.png")
        await interaction.followup.send(
            note,
            file=file,
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Wordcloud(bot))
