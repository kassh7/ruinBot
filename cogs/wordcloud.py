"""Szófelhő a megjelölt userek üzeneteiből, egy csatornában."""

import asyncio
import logging
import re
import time
from datetime import timezone

import discord
from discord import app_commands
from discord.ext import commands

from utils.wordcloud import (
    WordIndex, WordcloudError, channel_scan_progress, message_year, overall_progress,
    parse_users, parse_year, query_and_render, render_status_bar, year_choices,
)


log = logging.getLogger(__name__)
HISTORY_BATCH = 400
SCAN_CONCURRENCY = 4
SCAN_DEADLINE_SECONDS = 300
PROGRESS_EDIT_SECONDS = 1.5
CHANNEL_TYPES = (
    discord.TextChannel, discord.VoiceChannel, discord.Thread, discord.ForumChannel,
)


def _can_read_history(channel, me):
    if me is None or not hasattr(channel, "history"):
        return False
    permissions = channel.permissions_for(me)
    return bool(permissions.view_channel and permissions.read_message_history)


def _parent_id(channel):
    parent_id = getattr(channel, "parent_id", None)
    return parent_id or channel.id


def _payload(message):
    created = message.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    guild = message.guild
    return (
        message.id,
        guild.id,
        message.channel.id,
        message.author.id,
        int(created.timestamp()),
        message_year(created),
        message.content or "",
        bool(message.author.bot),
    )


class ScanProgress:
    def __init__(self):
        self.discovery_done = 0
        self.discovery_total = 1
        self.channels = {}
        self.messages = 0
        self.rendering = False
        self.finished = False
        self.partial = False

    def percent(self):
        return overall_progress(
            discovery_done=self.discovery_done,
            discovery_total=self.discovery_total,
            channel_progress=list(self.channels.values()),
            rendering=self.rendering,
            finished=self.finished,
        )

    def text(self):
        line = render_status_bar(self.percent())
        if self.finished:
            return line
        if self.rendering:
            return f"{line}\nRajzolom a felhőt…"
        if self.discovery_done < self.discovery_total:
            return f"{line}\nCsatorna felderítése: {self.discovery_done}/{self.discovery_total}"
        done = sum(1 for value in self.channels.values() if value >= 1)
        total = len(self.channels)
        return f"{line}\nSzálak: {done}/{total} • {self.messages} üzenet"


class ContinueButton(discord.ui.DynamicItem[discord.ui.Button],
                     template=r"ruinbot:wordcloud:continue:(?P<job_id>[1-9][0-9]{0,18})"):
    def __init__(self, job_id: int):
        self.job_id = job_id
        super().__init__(discord.ui.Button(
            label="Folytatás",
            style=discord.ButtonStyle.primary,
            custom_id=f"ruinbot:wordcloud:continue:{job_id}",
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match[str]):
        return cls(int(match["job_id"]))

    async def callback(self, interaction: discord.Interaction):
        cog = interaction.client.get_cog("Wordcloud")
        if cog is None:
            await interaction.response.send_message("A szófelhő most nem elérhető.", ephemeral=True)
            return
        await cog.handle_continue(interaction, self.job_id)


def continue_view(job_id):
    view = discord.ui.View(timeout=None)
    view.add_item(ContinueButton(job_id))
    return view


class Wordcloud(commands.Cog):
    def __init__(self, bot, store=None):
        self.bot = bot
        self.store = store
        self.guild_locks = {}
        self.running_jobs = set()
        self.live_queue = asyncio.Queue(maxsize=500)
        self.live_task = None

    async def cog_load(self):
        if self.store is None:
            self.store = await asyncio.to_thread(WordIndex)
        self.bot.add_dynamic_items(ContinueButton)
        self.live_task = asyncio.create_task(self._live_worker())

    async def cog_unload(self):
        self.bot.remove_dynamic_items(ContinueButton)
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

    async def _discover_scope(self, guild, target, progress):
        me = guild.me
        seen = set()
        readable = []
        skipped = []
        guild_wide = target is None

        def consider(channel, parent_id=None):
            if channel is None or channel.id in seen:
                return
            seen.add(channel.id)
            if not guild_wide:
                scope_parent = target.id if channel.id == target.id else _parent_id(channel)
                if channel.id != target.id and scope_parent != target.id:
                    return
                parent_id = target.id if channel.id != target.id else channel.id
            elif parent_id is None:
                parent_id = _parent_id(channel)
            self.store.remember_channel(guild.id, channel.id, parent_id)
            if _can_read_history(channel, me):
                readable.append(channel)
            else:
                skipped.append(channel)

        progress.discovery_total = 2
        progress.discovery_done = 0
        if guild_wide:
            for channel in list(getattr(guild, "text_channels", [])) + list(getattr(guild, "voice_channels", [])):
                consider(channel, channel.id)
            for forum in getattr(guild, "forums", []):
                consider(forum, forum.id)
        else:
            consider(target)
        progress.discovery_done = 1

        scan_parents = []
        if guild_wide:
            scan_parents = list(getattr(guild, "text_channels", [])) + list(getattr(guild, "forums", []))
        elif target is not None and not isinstance(target, discord.Thread):
            scan_parents = [target]

        if scan_parents or guild_wide:
            try:
                active = await guild.active_threads()
            except (discord.HTTPException, AttributeError):
                active = list(getattr(guild, "threads", []))
            parent_ids = {parent.id for parent in scan_parents}
            for thread in active:
                parent_id = getattr(thread, "parent_id", None)
                if guild_wide or parent_id in parent_ids:
                    consider(thread, parent_id or thread.id)
            manage_threads = bool(me and me.guild_permissions.manage_threads)
            for parent in scan_parents:
                if not hasattr(parent, "archived_threads") or me is None or not parent.permissions_for(me).view_channel:
                    continue
                for private in (False, True):
                    if private and not manage_threads:
                        continue
                    try:
                        async for thread in parent.archived_threads(limit=None, private=private):
                            consider(thread, parent.id)
                    except (discord.Forbidden, discord.HTTPException, TypeError):
                        log.info("Archivált threadek nem olvashatók: %s", getattr(parent, "id", "?"))

        progress.discovery_done = progress.discovery_total
        for channel in readable:
            progress.channels[channel.id] = 0.0
        return readable, skipped

    async def _flush(self, batch):
        if batch:
            await asyncio.to_thread(self.store.ingest_batch, batch)
            batch.clear()

    async def _fetch_history(self, channel, progress, deadline, *, after=None, before=None):
        kwargs = {"limit": None}
        if after is not None:
            kwargs["after"] = discord.Object(id=after)
            kwargs["oldest_first"] = True
        if before is not None:
            kwargs["before"] = discord.Object(id=before)
        batch = []
        fetched = 0
        newest_id = after or 0
        oldest_id = before
        last_page_full = False
        page_count = 0
        timed_out = False
        try:
            async for message in channel.history(**kwargs):
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                newest_id = max(newest_id, message.id)
                oldest_id = message.id if oldest_id is None else min(oldest_id, message.id)
                fetched += 1
                page_count += 1
                if message.guild is not None:
                    batch.append(_payload(message))
                if len(batch) >= HISTORY_BATCH:
                    await self._flush(batch)
                if page_count >= 100:
                    last_page_full = True
                    page_count = 0
                    progress.messages += 100
                    progress.channels[channel.id] = channel_scan_progress(
                        fetched, last_page_full=True,
                    )
                    await asyncio.sleep(0)
            if page_count:
                last_page_full = page_count >= 100
                progress.messages += page_count
            await self._flush(batch)
            return {
                "ok": True,
                "timed_out": timed_out,
                "fetched": fetched,
                "newest_id": newest_id or None,
                "oldest_id": oldest_id,
                "last_page_full": last_page_full,
            }
        except (discord.Forbidden, discord.HTTPException):
            log.info("Csatornaelőzmény nem olvasható: %s", channel.id)
            await self._flush(batch)
            return {
                "ok": False,
                "timed_out": False,
                "fetched": fetched,
                "newest_id": newest_id or None,
                "oldest_id": oldest_id,
                "last_page_full": last_page_full,
            }

    async def _sync_channel(self, channel, progress, deadline):
        newest_id, oldest_id, backfill_done = await asyncio.to_thread(self.store.channel_state, channel.id)
        last_id = getattr(channel, "last_message_id", None)

        if last_id is None and not backfill_done and newest_id is None:
            await asyncio.to_thread(
                self.store.mark_channel, channel.guild.id, channel.id, None, True, None,
            )
            progress.channels[channel.id] = 1.0
            return True

        if backfill_done and newest_id and last_id is not None and last_id <= newest_id:
            progress.channels[channel.id] = 1.0
            return True

        timed_out = False
        if newest_id:
            catchup = await self._fetch_history(channel, progress, deadline, after=newest_id)
            if not catchup["ok"]:
                progress.channels[channel.id] = 1.0
                return False
            newest_id = catchup["newest_id"] or newest_id
            timed_out = catchup["timed_out"]
            await asyncio.to_thread(
                self.store.mark_channel, channel.guild.id, channel.id, newest_id, backfill_done, oldest_id,
            )
            if timed_out:
                progress.partial = True
                return True

        if backfill_done:
            progress.channels[channel.id] = 1.0
            return True

        backfill = await self._fetch_history(channel, progress, deadline, before=oldest_id)
        if backfill["newest_id"]:
            newest_id = max(newest_id or 0, backfill["newest_id"])
        if backfill["oldest_id"]:
            oldest_id = backfill["oldest_id"] if oldest_id is None else min(oldest_id, backfill["oldest_id"])
        done = backfill["ok"] and not backfill["timed_out"]
        if backfill["timed_out"]:
            progress.partial = True
        await asyncio.to_thread(
            self.store.mark_channel,
            channel.guild.id,
            channel.id,
            newest_id,
            done,
            oldest_id,
        )
        progress.channels[channel.id] = 1.0 if done else channel_scan_progress(
            backfill["fetched"], last_page_full=backfill["last_page_full"],
        )
        return backfill["ok"]

    async def ensure_scope_index(self, guild, target, progress, deadline):
        skipped = []
        async with self._lock_for(guild.id):
            channels, skipped_channels = await self._discover_scope(guild, target, progress)
            skipped.extend(skipped_channels)
            semaphore = asyncio.Semaphore(SCAN_CONCURRENCY)

            async def worker(channel):
                if time.monotonic() >= deadline:
                    progress.partial = True
                    return
                async with semaphore:
                    if time.monotonic() >= deadline:
                        progress.partial = True
                        return
                    ok = await self._sync_channel(channel, progress, deadline)
                    if not ok:
                        skipped.append(channel)

            await asyncio.gather(*(worker(channel) for channel in channels))
            if time.monotonic() >= deadline and any(value < 1 for value in progress.channels.values()):
                progress.partial = True
        return skipped

    async def _progress_loop(self, interaction, progress, stop_event):
        last_text = None
        while not stop_event.is_set():
            text = progress.text()
            if text != last_text:
                try:
                    await interaction.edit_original_response(
                        content=text,
                        attachments=[],
                        view=None,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    last_text = text
                except discord.HTTPException:
                    log.info("A szófelhő folyamatjelzőjét nem sikerült frissíteni")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=PROGRESS_EDIT_SECONDS)
            except asyncio.TimeoutError:
                continue

    def _result_note(self, job, message_count, drawn, skipped, partial):
        mentions = " ".join(f"<@{user_id}>" for user_id in job["user_ids"]) or "mindenki"
        period = "összes eddigi év" if job["year"] is None else str(job["year"])
        where = "minden csatorna" if not job["target_channel_id"] else f"<#{job['target_channel_id']}>"
        note = (
            f"{where} • {mentions} • {period} • "
            f"{message_count} üzenet • {len(drawn)} szó"
        )
        if skipped:
            note += f" • {len(skipped)} szálat nem tudtam olvasni"
        if partial:
            note += " • 5 perc alatt nem értem a végére, a felhő az eddig beolvasott üzenetekből készült"
        return note

    async def _finish_job(self, interaction, job, progress, skipped):
        progress.rendering = True
        channel_ids = None
        if job["target_channel_id"]:
            channel_ids = await asyncio.to_thread(
                self.store.scope_channel_ids, job["guild_id"], job["target_channel_id"],
            )
        try:
            buffer, drawn, message_count = await asyncio.to_thread(
                query_and_render, self.store, job["guild_id"], job["user_ids"], job["year"], channel_ids,
            )
        except WordcloudError as exc:
            extra = ""
            view = None
            if progress.partial:
                extra = " A keresés elérte az 5 perces plafont, ezért ez még nem a teljes előzmény."
                view = continue_view(job["id"])
                await asyncio.to_thread(self.store.set_job_partial, job["id"], True)
            await interaction.edit_original_response(
                content=str(exc) + extra,
                attachments=[],
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        progress.finished = True
        partial = progress.partial
        await asyncio.to_thread(self.store.set_job_partial, job["id"], partial)
        file = discord.File(buffer, filename="wordcloud.png")
        await interaction.edit_original_response(
            content=self._result_note(job, message_count, drawn, skipped, partial),
            attachments=[file],
            view=continue_view(job["id"]) if partial else None,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def _run_job(self, interaction, job, target):
        progress = ScanProgress()
        stop_event = asyncio.Event()
        progress_task = asyncio.create_task(self._progress_loop(interaction, progress, stop_event))
        deadline = time.monotonic() + SCAN_DEADLINE_SECONDS
        try:
            skipped = await self.ensure_scope_index(interaction.guild, target, progress, deadline)
            stop_event.set()
            await progress_task
            await self._finish_job(interaction, job, progress, skipped)
        except Exception:
            log.exception("A szófelhő nem készült el")
            stop_event.set()
            await progress_task
            await interaction.edit_original_response(
                content="A szófelhő most elakadt. Próbáld újra később.",
                attachments=[],
                view=continue_view(job["id"]) if job.get("partial") else None,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        finally:
            stop_event.set()
            if not progress_task.done():
                await progress_task
            self.running_jobs.discard(job["id"])

    async def handle_continue(self, interaction, job_id):
        job = await asyncio.to_thread(self.store.get_job, job_id)
        if job is None:
            await interaction.response.send_message("Ez a szófelhő-kérés már nincs meg.", ephemeral=True)
            return
        if interaction.guild_id != job["guild_id"]:
            await interaction.response.send_message("Ez a gomb másik szerverhez tartozik.", ephemeral=True)
            return
        if job_id in self.running_jobs:
            await interaction.response.send_message("Már töltöm tovább, várj egy kicsit.", ephemeral=True)
            return
        if not job["partial"]:
            await interaction.response.send_message("Ez a keresés már a végére ért.", ephemeral=True)
            return

        target = None
        if job["target_channel_id"]:
            target = interaction.guild.get_channel_or_thread(job["target_channel_id"])
            if target is None:
                try:
                    target = await interaction.guild.fetch_channel(job["target_channel_id"])
                except (discord.HTTPException, discord.NotFound):
                    await interaction.response.send_message("A csatornát már nem találom.", ephemeral=True)
                    return

        self.running_jobs.add(job_id)
        await interaction.response.edit_message(
            content=ScanProgress().text(),
            attachments=[],
            view=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await self._run_job(interaction, job, target)

    @app_commands.command(
        name="wordcloud",
        description="Szófelhő. Üresen hagyva mindenki, minden csatorna, összes év.",
    )
    @app_commands.guild_only()
    @app_commands.describe(
        csatorna="Opcionális. Üresen minden olvasható csatorna; megadva a szálait is nézem.",
        userek="Opcionális. Egy vagy több user, pl. @példa1 @példa2. Üresen mindenki.",
        ev="Opcionális. Év 2025-től, vagy all. Üresen összes eddigi év.",
    )
    @app_commands.autocomplete(ev=year_autocomplete)
    async def wordcloud(
        self,
        interaction: discord.Interaction,
        csatorna: discord.TextChannel | discord.VoiceChannel | discord.Thread | discord.ForumChannel | None = None,
        userek: str | None = None,
        ev: str | None = None,
    ):
        try:
            user_ids = parse_users(userek)
            year = parse_year(ev)
        except WordcloudError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        if csatorna is not None and getattr(csatorna, "id", None) is None:
            await interaction.response.send_message("Ehhez szöveges csatorna, hangcsatorna, fórum vagy szál kell.", ephemeral=True)
            return

        job_id = await asyncio.to_thread(
            self.store.create_job,
            interaction.guild_id,
            None if csatorna is None else csatorna.id,
            user_ids,
            year,
            interaction.user.id,
        )
        job = await asyncio.to_thread(self.store.get_job, job_id)
        self.running_jobs.add(job_id)
        await interaction.response.send_message(
            ScanProgress().text(),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await self._run_job(interaction, job, csatorna)


async def setup(bot: commands.Bot):
    await bot.add_cog(Wordcloud(bot))
