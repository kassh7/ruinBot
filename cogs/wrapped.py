"""Éves, szerver-szintű összefoglaló a nyilvános Discord előzményekből."""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import re
from io import BytesIO

import discord
from discord import app_commands
from discord.ext import commands

from utils.wrapped import CUSTOM_EMOJI, DAYS, MONTHS, MAX_HALL_CANDIDATES, Sample, WrappedStats, ranked
from utils.wrapped_cards import render_cards, wrapped_scope_label, hall_page_groups
from utils.wrapped_extras import load_config, excluded_ids, approved_ids
from utils.wrapped_extra_scan import scan_extras, resolve_channel
from utils.wrapped_screenshot_review import send_screenshot_review
from utils.wrapped_extra_cards import render_extra_cards
from utils.wrapped_checkpoint import load_checkpoint, save_checkpoint
from utils.wrapped_gifs import collect_gif_frames
from utils.wrapped_hall import collect_hall_entries
from utils.wrapped_hall_review import HallReview, change_hall_exclusions, load_hall_exclusions, parse_hall_ids
from utils.wrapped_names import current_names
from utils.wrapped_emoji import collect_asset_frames, emoji_rankings, sticker_rankings
from utils.wordcloud import BUDAPEST

log = logging.getLogger(__name__)
CONCURRENCY = 4
PROGRESS_INTERVAL = 10
NO_MENTIONS = discord.AllowedMentions.none()


def readable(channel, member):
    if channel is None or member is None:
        return False
    permissions=channel.permissions_for(member)
    return permissions.view_channel and permissions.read_message_history


def current_member(guild,requester):
    cached=guild.get_member(requester.id)
    return cached if isinstance(cached,discord.Member) else requester


def eligible_channel(channel, guild, requester):
    """Only real read permissions matter; other members' roles do not."""
    if channel is None:
        return False
    if isinstance(requester,discord.Member) and guild.chunked and guild.get_member(requester.id) is None:
        return False
    if isinstance(channel,discord.Thread):
        parent=guild.get_channel(channel.parent_id)
        if not eligible_channel(parent,guild,requester):
            return False
    return readable(channel,guild.me) and readable(channel,current_member(guild,requester))


def fresh_channel(guild,channel):
    if channel is None:
        return None
    if isinstance(channel,discord.Thread):
        return guild.get_thread(channel.id) or channel
    return guild.get_channel(channel.id)


async def can_scan_channel(channel,guild,requester):
    if not eligible_channel(channel,guild,requester):
        return False
    if isinstance(channel,discord.Thread) and channel.is_private():
        # A private thread requires membership or Manage Threads in addition
        # to parent channel permissions. Never infer membership from role perms.
        for member in (guild.me,current_member(guild,requester)):
            if channel.permissions_for(member).manage_threads:
                continue
            try:
                await channel.fetch_member(member.id)
            except (discord.NotFound,discord.Forbidden):
                return False
    return True


def public_channel(channel,guild,requester,audience=None):
    """Compatibility helper: test bot/owner read permissions only."""
    return eligible_channel(channel,guild,requester)


def age_restricted(channel,guild):
    if isinstance(channel,discord.Thread):
        channel=guild.get_channel(channel.parent_id)
    return channel is not None and getattr(channel,"is_nsfw",lambda:False)() is True


def gif_preview_channel(channel,guild,requester):
    # All selected sources contribute to aggregate counts. Do not copy raw
    # age-restricted/private-thread GIF imagery onto a shareable recap.
    return (eligible_channel(channel,guild,requester) and not age_restricted(channel,guild)
            and not (isinstance(channel,discord.Thread) and channel.is_private()))


def scope_excluded(channel,guild,excluded):
    if channel.id in excluded:
        return True
    if isinstance(channel,discord.Thread):
        if channel.parent_id in excluded:
            return True
        parent=guild.get_channel(channel.parent_id)
        return parent is not None and getattr(parent,"category_id",None) in excluded
    return getattr(channel,"category_id",None) in excluded


async def scope_candidates(guild,requester,excluded):
    """Enumerate channels plus discoverable active/archived threads; no messages."""
    parents=[*guild.text_channels,*guild.voice_channels,*guild.forums]
    seen={channel.id:channel for channel in parents}
    for thread in await guild.active_threads():
        seen[thread.id]=thread
    for channel in parents:
        if (scope_excluded(channel,guild,excluded) or not eligible_channel(channel,guild,requester)
                or not hasattr(channel,"archived_threads")):
            continue
        async for thread in channel.archived_threads(limit=None):
            seen[thread.id]=thread
        if isinstance(channel,discord.TextChannel):
            # Manage Threads can enumerate all private archives; otherwise
            # only archives the bot actually joined are visible to it.
            joined=not channel.permissions_for(guild.me).manage_threads
            try:
                async for thread in channel.archived_threads(limit=None,private=True,joined=joined):
                    seen[thread.id]=thread
            except discord.Forbidden:
                pass  # The bot cannot enumerate inaccessible private archives.
    return list(seen.values())


async def exclusion_reason(channel,guild,requester,excluded):
    if scope_excluded(channel,guild,excluded):
        return "Kizárva a konfigurációban"
    if not readable(channel,guild.me):
        return "A bot nem láthatja vagy nem olvashatja az előzményeket"
    if not readable(channel,current_member(guild,requester)):
        return "A tulajdonos nem láthatja vagy nem olvashatja az előzményeket"
    if not eligible_channel(channel,guild,requester):
        return "Nem olvasható szülőcsatorna"
    if not await can_scan_channel(channel,guild,requester):
        return "Privát szálhoz nincs igazolt hozzáférés"
    if not hasattr(channel,"history"):
        return "Fórum (az olvasható szálak külön szerepelnek)"
    return "Bevonva"


async def scope_diagnostic(guild,requester,target,excluded):
    channels=await scope_candidates(guild,requester,excluded)
    lines=["Wrapped szűrés: csak a konfigurációban kizárt csatornák és a ténylegesen nem olvasható előzmények maradnak ki.",
           "Ellenőrizd a listát közzététel előtt; a szerepkörrel korlátozott vagy korhatáros csatornák is szerepelhetnek.",
           "A csatornákon kívül az elérhető aktív és archivált szálak is szerepelnek.", ""]
    counts={}
    for channel in channels:
        reason=await exclusion_reason(channel,guild,requester,excluded)
        counts[reason]=counts.get(reason,0)+1
        allowed=(reason=="Bevonva")
        private=isinstance(channel,discord.Thread) and channel.is_private()
        can_view=channel.permissions_for(current_member(guild,requester)).view_channel and (not private or allowed)
        name=channel.name if can_view else "[nem látható csatorna]"
        tags=[]
        if age_restricted(channel,guild):
            tags.append("korhatáros")
        if private:
            tags.append("privát szál")
        if not isinstance(channel,discord.Thread) and not channel.permissions_for(guild.default_role).view_channel:
            tags.append("szerepkörrel korlátozott")
        suffix=" | "+", ".join(tags) if tags else ""
        lines.append(f"#{name} ({channel.id}) | {reason}{suffix}")
    lines[3:3]=[f"{n} × {reason}" for reason,n in sorted(counts.items())]
    return "\n".join(lines)


async def discover_channels(guild,requester,excluded=()):
    """Every readable history source except configured exclusions."""
    excluded=set(excluded)
    result=[]
    for channel in await scope_candidates(guild,requester,excluded):
        if (hasattr(channel,"history") and not scope_excluded(channel,guild,excluded)
                and await can_scan_channel(channel,guild,requester)):
            result.append(channel)
    return result


def sample_from_message(message, channel):
    reference = message.reference
    # Ignore cross-channel/ cross-guild references; only the scanned target ID counts.
    reply = (reference.message_id if reference and reference.channel_id == channel.id
             and message.type == discord.MessageType.reply else None)
    return Sample(
        id=message.id, author=message.author.id, channel=channel.id,
        parent=channel.parent_id if isinstance(channel, discord.Thread) else None,
        created=message.created_at, text=message.content or "", bot=(message.author.bot or message.webhook_id is not None or
                          message.type not in (discord.MessageType.default, discord.MessageType.reply)),
        reactions=tuple((str(r.emoji), r.count) for r in message.reactions),
        attachments=tuple((a.filename, a.content_type) for a in message.attachments),
        stickers=tuple((s.name, s.id, s.format.value) for s in message.stickers),
        reply_to=reply,
    )


def jump(guild_id, channel_id, message_id):
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


def _safe(value):
    return discord.utils.escape_mentions(discord.utils.escape_markdown(str(value)))[:80]


def _lines(rows):
    return "\n".join(rows) if rows else "Nincs adat."


def _num(value):
    return f"{value:,}".replace(",", " ")


def build_embed(stats, guild_id, channel_count, author_names=None, hall_previews=None, hall_entries=None):
    """Ten sections in a single Discord embed, plus optional PNG attachments."""
    year = stats.year
    def user(uid):
        return f"<@{uid}>"

    def change(current, previous):
        return f"{(current-previous)/previous:+.1%}" if previous else "n/a"

    incomplete_year = stats.end < datetime(year + 1, 1, 1, tzinfo=BUDAPEST)
    comparison_end = f" • {stats.end:%m.%d. %H:%M}-ig" if incomplete_year else ""
    embed = discord.Embed(
        title=f"🎉 Szerver Wrapped {year}",
        description=(f"A konfiguráció szerint bevont csatornák és szálak • "
                     f"{channel_count} előzmény • budapesti idő szerint{comparison_end}\n"
                     "A jelenleg elérhető üzenetek alapján, a botok nélkül."),
        colour=0xE848D6,
    )
    def field(name, value):
        embed.add_field(name=name, value=value[:1024] or "Nincs adat.", inline=False)

    field("1 • Az év számokban",
          f"**{_num(stats.messages)}** üzenet • **{_num(stats.total_words)}** szó\n"
          f"**{_num(len(stats.authors))}** aktív tag • **{_num(stats.images)}** feltöltött kép • "
          f"**{_num(stats.links)}** link")

    words = ", ".join(f"{_safe(word)} ({_num(n)})" for word, n in ranked(stats.words))
    trends = ", ".join(f"{_safe(word)} (+{increase:.0f}/10k)" for word, increase, _ in stats.trends())
    field("2 • Szerver szókincse",
          f"Leggyakoribb: {words or 'nincs adat'}\n"
          f"A tavalyinál gyakoribb szavak {year-1}-hez képest: {trends or 'nincs elég adat'}")

    hall_hits=stats.reaction_hall() if hall_entries is None else [entry.hit for entry in hall_entries]
    hall_authors={}
    if hall_entries is not None:
        hall_previews={entry.message_id:entry.excerpt for entry in hall_entries}
        hall_authors={entry.message_id:entry.author_name for entry in hall_entries}
    field("3 • Hall of Fame",
          _lines([f"{i}. [Üzenet]({jump(guild_id, channel, msg)}) • {_num(n)} reakció"
                  + (f" • {_safe(hall_authors[msg])}" if msg in hall_authors else "")
                  + (f" • {_safe(hall_previews[msg])}" if hall_previews and msg in hall_previews else "")
                  for i, (n, msg, channel) in enumerate(hall_hits, 1)]))

    busy = stats.busiest_day()
    field("4 • A legkaotikusabb nap",
          "Nincs adat." if busy is None else
          f"**{busy[0]:%Y.%m.%d.}** • {_num(busy[1])} üzenet\n"
          f"Legpörgősebb: <#{busy[2]}> • [Az aznapi beszélgetés eleje]({jump(guild_id,busy[4],busy[3])})")

    def tokens(rows):
        return " • ".join(f"{token if CUSTOM_EMOJI.fullmatch(token) else _safe(token)} ×{_num(n)}"
                          for token, n, _ in rows) or "–"
    gif_rows = [f"[GIF]({jump(guild_id, stats.gif_example[key][1], stats.gif_example[key][0])}) ×{n}"
                for key, n in ranked(stats.gifs, 3) if n > 1]
    field("5 • Az év mémjei",
          f"Írt emojik: {tokens(emoji_rankings(stats.emojis))}\nReakciók: {tokens(emoji_rankings(stats.reaction_emojis))}\n"
          f"Matricák: {tokens(sticker_rankings(stats))}\nIsmételt GIF-linkek: {' • '.join(gif_rows) or '–'}")

    field("6 • Csatornarangsor",
          _lines([f"<#{cid}> • {_num(n)} üzenet ({n/stats.messages:.1%}), "
                  f"{len(stats.channel_members[cid])} tag"
                  for cid, n in ranked(stats.channels)]) + "\nLegtöbb különböző tag: " +
          (", ".join(f"<#{cid}> ({_num(n)})" for cid,n in ranked(
              {cid: len(members) for cid,members in stats.channel_members.items()},3)) or "–"))

    peak = ranked(stats.hours, 1)
    field("7 • A szerver sosem alszik",
          f"Legforgalmasabb: {DAYS[peak[0][0][0]]} {peak[0][0][1]:02}:00–{peak[0][0][1]:02}:59 "
          f"({_num(peak[0][1])} üzenet az évben)\nHőtérkép a csatolmányban."
          if peak else "Nincs adat.")

    # Keywords are an explicitly lexical proxy, not inferred semantic topics.
    month_terms = [f"{MONTHS[m-1]}: " + ", ".join(_safe(w) for w, _ in ranked(stats.month_words[m], 2))
                   for m in range(1,13) if stats.month_words.get(m)]
    phrases = ", ".join(f"{_safe(p)} ({n})" for p,n in ranked(stats.phrases,3) if n >= 3)
    # Keep within the embed field limit without cutting off an individual month.
    phrase_line = "Visszatérő kifejezések: " + (phrases or "–")
    if stats.phrases_truncated:
        phrase_line += " (korlátozott, memóriahatár)"
    field("8 • Hónapról hónapra (kulcsszavak)",
          phrase_line + "\n" + _lines([line[:62] for line in month_terms]))

    eligible = lambda uid: author_names is None or uid in author_names
    posters = _lines([f"{user(uid)} • {_num(n)} üzenet" for uid,n in ranked(
        {uid:n for uid,n in stats.authors.items() if eligible(uid)},3)])
    average = {uid: stats.author_words[uid]/count for uid,count in stats.authors.items() if count >= 10 and eligible(uid)}
    avg = ranked(average, 1)
    reacted = ranked({uid: n for uid,n in stats.reactions_received.items() if n and eligible(uid)}, 1)
    replies = ranked({uid:n for uid,n in stats.replies_received().items() if eligible(uid)}, 1)
    field("9 • A szerver szószátyárai",
          f"Legtöbb üzenet:\n{posters}\n"
          f"Leghosszabb üzenetek átlagosan (min. 10 üzenet): {user(avg[0][0])+' • '+format(avg[0][1],'.1f')+' szó' if avg else '–'}\n"
          f"Aki a legtöbb reakciót kapta: {user(reacted[0][0])+' • '+_num(reacted[0][1]) if reacted else '–'}\n"
          f"Aki a legtöbb választ kapta: {user(replies[0][0])+' • '+_num(replies[0][1]) if replies else '–'}")

    rows = [f"{MONTHS[m-1]}: {_num(stats.month_messages[m])} üzenet / {len(stats.month_members[m])} tag"
            f" (tavaly {_num(stats.previous_month_messages[m])})"
            for m in range(1,13) if datetime(year,m,1,tzinfo=BUDAPEST) < stats.end]
    peak_month = ranked(stats.month_messages, 1)
    field("10 • Az év alakulása",
          f"{year-1} teljes év: {_num(stats.previous_messages)} üzenet, {len(stats.previous_authors)} aktív tag\n"
          f"Változás{' (eddigi év / tavaly egész év)' if incomplete_year else ''}: "
          f"{change(stats.messages,stats.previous_messages)} üzenet, "
          f"{change(len(stats.authors),len(stats.previous_authors))} aktív tag\n"
          f"A legpörgősebb hónap: {MONTHS[peak_month[0][0]-1] if peak_month else '–'}\n" + "\n".join(rows))
    embed.set_footer(text="A reakciók a lekéréskor látható darabszámok. A törölt üzenetek kimaradnak. "
                          "A téma- és emoji-statisztika közelítő.")
    return embed


class Wrapped(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.jobs = {}

    async def cog_unload(self):
        running = [task for task in self.jobs.values() if task is not None]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    async def scan(self, guild, requester, stats, progress, channels=None, previous_ids=(), cutoff=None):
        if channels is None:
            channels = await discover_channels(guild, requester, excluded_ids(load_config()))
        progress["total"] = len(channels)
        semaphore = asyncio.Semaphore(CONCURRENCY)

        async def worker(channel):
            async with semaphore:
                # Read only requested + previous year. A one-ms margin captures the lower
                # boundary, then the aggregator enforces exact half-open local dates.
                lower = cutoff if channel.id in previous_ids else stats.previous_start
                if lower >= stats.end:
                    progress["done"] += 1
                    return
                async for message in channel.history(
                    limit=None, after=lower - timedelta(milliseconds=1),
                    before=stats.end, oldest_first=False,
                ):
                    if message.created_at >= lower:
                        stats.add(sample_from_message(message, channel))
                    progress["messages"] += 1
                    if progress["messages"] % 100 == 0:
                        await asyncio.sleep(0)
                progress["done"] += 1

        # TaskGroup cancels sibling scans if one fails; never publish partial as complete.
        async with asyncio.TaskGroup() as group:
            for channel in channels:
                group.create_task(worker(channel))
        return channels

    async def calculate(self, guild, requester, year, now, progress, use_cache=True, target=None):
        excluded = excluded_ids(load_config())
        channels = await discover_channels(guild, requester, excluded)
        ids = {c.id for c in channels}
        cached = await asyncio.to_thread(load_checkpoint, guild.id, year, now, ids, excluded) if use_cache else None
        stats, previous_ids, cutoff = cached if cached else (WrappedStats(year, now), set(), None)
        progress["mode"]=(f"mentés folytatása {cutoff.astimezone(BUDAPEST):%m.%d. %H:%M}-tól"
                          if cached else "teljes beolvasás (nincs használható mentés)" if use_cache
                          else "teljes beolvasás (ujra)")
        await self.scan(guild, requester, stats, progress, channels, previous_ids, cutoff)
        return stats, channels, excluded, cutoff

    @staticmethod
    async def scope_unchanged(guild,requester,channels,excluded,target=None):
        if excluded!=excluded_ids(load_config()):
            return False
        for c in channels:
            fresh=fresh_channel(guild,c)
            if (fresh is None or scope_excluded(fresh,guild,excluded)
                    or not await can_scan_channel(fresh,guild,requester)):
                return False
        return True

    @staticmethod
    def scope_callbacks(target=None):
        return discover_channels,can_scan_channel

    async def run_prepare(self, guild, requester, status, year, now, fresh, target=None):
        progress = {"total": None, "done": 0, "messages": 0}
        progress_task = asyncio.create_task(self.progress_loop(status, progress))
        try:
            stats, channels, excluded, cutoff = await self.calculate(guild, requester, year, now, progress, not fresh,target)
            progress_task.cancel()
            await asyncio.gather(progress_task, return_exceptions=True)
            if not await self.scope_unchanged(guild, requester, channels, excluded,target):
                await status.edit(content="A csatornajogok változtak. Nem mentettem az új állapotot.")
                return
            if not stats.messages:
                await status.edit(content=f"⚠️ 0 üzenet a(z) {len(channels)} vizsgált csatornában/szálban. "
                                  "Nem mentettem üres összesítést. Futtasd a /wrapped_scope parancsot a kizárások okának ellenőrzéséhez.")
                return
            await status.edit(content="📊 Beolvasva, mentem az összesítést…")
            await asyncio.to_thread(save_checkpoint, guild.id, stats, {c.id for c in channels}, excluded)
            config=load_config()
            extra_note=""
            if config and config["year"]==year:
                try:
                    discover,allowed=self.scope_callbacks(target)
                    await scan_extras(guild,requester,config,now,set(),discover,allowed,status,
                                      prepare=True,fresh=fresh,
                                      precomputed_chat=stats.days if excluded_ids(config)==excluded else None,
                                      precomputed_channels=channels if excluded_ids(config)==excluded else None)
                    extra_note=" A voice/forrás/utazás összesítése is mentve. A képernyőképek később kerülnek ellenőrzésre."
                except Exception as exc:
                    log.warning("Kiegészítő előkészítés sikertelen: %s",type(exc).__name__)
                    extra_note=" Az alapkártyák mentése sikerült, a bónuszok előkészítése nem; ellenőrizd a konfigurációt/jogokat."
            await status.edit(content=f"✅ {year} Wrapped összesítés mentve {stats.end:%Y.%m.%d. %H:%M}-ig (Budapest). "
                              f"{_num(stats.messages)} üzenet; {len(channels)} csatorna/szál. "
                              + (f"Célcsatorna: #{_safe(target.name)}. " if target is not None else "")
                              + f"Az eredmény nem lett közzétéve. /wrapped ev:{year} csak az új előzményt olvassa. "
                              "A régi üzenetek szerkesztései, törlései és reakcióváltozásai nem frissülnek a gyors futásban."+extra_note)
        except asyncio.CancelledError:
            await status.edit(content="Az előkészítés megszakadt; nem marad félkész mentés.")
            raise
        except (PermissionError,asyncio.TimeoutError):
            await status.edit(content="Nem sikerült ellenőrizni a csatornák hozzáférését. Próbáld a /wrapped_scope parancsot.")
        except Exception:
            log.exception("Wrapped előkészítés sikertelen")
            await status.edit(content="Az előkészítés sikertelen; a korábbi kész mentés megmarad.")
        finally:
            progress_task.cancel()
            await asyncio.gather(progress_task, return_exceptions=True)
            self.jobs.pop(guild.id, None)

    @app_commands.command(name="wrapped_prepare", description="Privát éves előkészítés és mentés, közzététel nélkül.")
    @app_commands.guild_only()
    @app_commands.default_permissions()
    @app_commands.describe(ev="Év (üresen az aktuális).", ujra="Teljes előzmény újraolvasása.", cel="Korábbi kompatibilitási mező; nem szűri a csatornákat.")
    async def wrapped_prepare(self, interaction: discord.Interaction, ev: int | None = None, ujra: bool = False, cel: discord.TextChannel | None = None):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Ezt csak a bot tulajdonosa használhatja.", ephemeral=True)
            return
        now = datetime.now(timezone.utc)
        year = ev if ev is not None else now.astimezone(BUDAPEST).year
        if not 2016 <= year <= now.astimezone(BUDAPEST).year:
            await interaction.response.send_message("Érvénytelen év.", ephemeral=True)
            return
        guild = interaction.guild
        target=None
        if guild.id in self.jobs:
            await interaction.response.send_message("Már készül egy Wrapped ezen a szerveren.", ephemeral=True)
            return
        self.jobs[guild.id] = None
        try:
            await interaction.response.defer(ephemeral=True)
            status = await interaction.user.send(f"📊 {year} Wrapped előkészítése (privát)…", allowed_mentions=NO_MENTIONS)
            self.jobs[guild.id] = asyncio.create_task(self.run_prepare(guild,interaction.user,status,year,now,ujra,target))
        except Exception:
            self.jobs.pop(guild.id,None)
            await interaction.edit_original_response(content="Nem tudtam privát üzenetet küldeni. Engedélyezd a DM-eket.")
            return
        await interaction.edit_original_response(content="Elindult a privát előkészítés. A folyamatot DM-ben követheted.")

    async def progress_loop(self, message, progress):
        while True:
            await asyncio.sleep(PROGRESS_INTERVAL)
            text = (f"📊 Wrapped készül… {progress['done']}/{progress['total']} csatorna/szál • "
                    f"{_num(progress['messages'])} beolvasott üzenet"
                    if progress["total"] is not None else "📊 Olvasható csatornák és szálak felderítése…")
            if progress.get("mode"):
                text+=" • "+progress["mode"]
            try:
                await message.edit(content=text, allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                log.info("Wrapped folyamatjelző nem frissíthető")

    async def run(self, guild, requester, destination, status, year, now, fresh_scan=False, private=False, keep_job=False, package=False):
        progress = {"total": None, "done": 0, "messages": 0}
        progress_task = asyncio.create_task(self.progress_loop(status, progress))
        try:
            stats, channels, excluded, cutoff = await self.calculate(guild, requester, year, now, progress, not fresh_scan,destination)
            progress_task.cancel()
            await asyncio.gather(progress_task, return_exceptions=True)
            if not channels or not stats.messages:
                await status.edit(content="Nincs üzenet a megadott évben a kiválasztott olvasható csatornákon.")
                return
            # A private preview is a real aggregation; commit the completed
            # snapshot before media retrieval/rendering. A later render or
            # screenshot-review failure must not throw away the history scan.
            if private:
                if not await self.scope_unchanged(guild,requester,channels,excluded,destination):
                    await status.edit(content="A csatornajogok változtak. Nem mentettem az új állapotot.")
                    return
                await status.edit(content="📊 Beolvasva, mentem az összesítést…")
                try:
                    await asyncio.to_thread(save_checkpoint,guild.id,stats,{c.id for c in channels},excluded)
                except (OSError,ValueError,TypeError):
                    log.exception("Wrapped előnézeti mentése sikertelen")
                    await status.edit(content="Az összesítés elkészült, de a mentés sikertelen. Ellenőrizd a tárhelyet és az írási jogokat.")
                    return
            await status.edit(content="📊 Beolvasva, előkészítem a GIF-eket és az infografikákat…")
            # Render current members only in individual leaderboards; keep
            # everyone's historical traffic in the server-wide aggregates.
            channel_names = {c.id:c.name for c in channels if isinstance(c.name,str)}
            for cid in stats.channels:
                ch = guild.get_channel(cid) or guild.get_thread(cid)
                if ch is not None and isinstance(ch.name, str):
                    channel_names[cid] = ch.name
            author_names = await current_names(guild,stats.authors)
            hall_candidates=stats.reaction_hall(MAX_HALL_CANDIDATES)
            hall_exclusions=load_hall_exclusions(guild.id,year)
            hall_entries, gif_frames, asset_frames = await asyncio.gather(
                collect_hall_entries(hall_candidates,guild,requester,channels,can_scan_channel,hall_exclusions),
                collect_gif_frames(stats,guild,requester,channels,gif_preview_channel),
                collect_asset_frames(stats),
            )
            if package and hall_entries:
                async def unchanged():
                    return await self.scope_unchanged(guild,requester,channels,excluded,destination)
                review=HallReview(guild,requester,year,wrapped_scope_label(stats,len(channels),cutoff),
                    channel_names,hall_candidates,channels,cutoff,can_scan_channel,unchanged,
                    require_confirmation=True,initial_exclusions=hall_exclusions)
                await status.edit(content="📊 Hall of Fame: ellenőrizd és hagyd jóvá a válogatást a következő DM-ben.")
                await review.send(hall_entries)
                hall_entries,hall_exclusions=await review.wait_confirmation()
                await status.edit(content="📊 Rajzolom a végleges infografikákat…")
            cards = await asyncio.to_thread(
                render_cards, stats, guild.id, len(channels), channel_names, author_names, cutoff,
                gif_frames=gif_frames, hall_entries=hall_entries, asset_frames=asset_frames,
                expanded_hall=package
            )
            # Recheck the same configured scope and bot/owner read permissions
            # immediately before publication, and respect current Hall exclusions.
            if (not await self.scope_unchanged(guild,requester,channels,excluded,destination)
                    or hall_exclusions!=load_hall_exclusions(guild.id,year)):
                await status.edit(content="A csatornajogok változtak, vagy módosultak a Hall of Fame kizárásai. Nem teszem közzé az eredményt; indítsd újra.")
                return
            # The prior text representation doubles as accessible image descriptions;
            # only the infographic cards and clickable references appear in the chat.
            alt = build_embed(stats, guild.id, len(channels), author_names, hall_entries=hall_entries)
            bundles = []
            hall_groups=hall_page_groups(hall_entries) if package else []
            descriptions=[f"{field.name}: {field.value}" for field in alt.fields]
            if package:
                descriptions[2:3]=[
                    "Hall of Fame: "+_lines([f"H{rank} • {_safe(entry.author_name)} • "
                        f"{_num(entry.count)} reakció • {_safe(entry.excerpt)}" for rank,entry in group])
                    for group in hall_groups]
            for i, (card,desc) in enumerate(zip(cards,descriptions,strict=True), 1):
                desc = re.sub(r"<@(\d+)>", lambda match: _safe(
                    author_names.get(int(match.group(1)), f"tag {match.group(1)}")), desc)
                desc = re.sub(r"<#(\d+)>", lambda match: "#" + _safe(
                    channel_names.get(int(match.group(1)), f"csatorna {match.group(1)}")), desc)
                bundles.append((f"wrapped-{i:02}.png",card.getvalue(),desc[:1024]))
            links = []
            for i, (_, mid, cid) in enumerate((entry.hit for entry in hall_entries), 1):
                links.append(f"[H{i}]({jump(guild.id, cid, mid)})")
            busy = stats.busiest_day()
            if busy:
                links.append(f"[D1]({jump(guild.id, busy[4], busy[3])})")
            for i, (key, n) in enumerate([(k,n) for k,n in ranked(stats.gifs,3) if n>1], 1):
                mid, cid = stats.gif_example[key]
                links.append(f"[G{i}]({jump(guild.id, cid, mid)})")
            content = f"**Szerver Wrapped {year}**"
            if package:
                if links:
                    content += "\nUgrólinkek: " + " · ".join(links)
                return stats,channels,excluded,content,bundles,hall_exclusions
            if private:
                content+=" (privát előnézet)"
            if links:
                content += "\nUgrólinkek: " + " · ".join(links)
            attachments=[discord.File(BytesIO(data),filename=name,description=desc) for name,data,desc in bundles]
            if cutoff is not None:
                content += f"\nElőzetes összesítés: {cutoff:%Y.%m.%d. %H:%M}; a régi törlések, szerkesztések és reakcióváltozások nem frissültek."
            if private:
                content+=f"\n✅ Összesítés mentve {stats.end:%Y.%m.%d. %H:%M}-ig (Budapest)."
            try:
                await status.edit(content=content, attachments=attachments,
                                  suppress=True, allowed_mentions=NO_MENTIONS)
            finally:
                for attachment in attachments:
                    attachment.close()
            if private and hall_entries:
                try:
                    async def unchanged():
                        return await self.scope_unchanged(guild,requester,channels,excluded,destination)
                    review=HallReview(guild,requester,year,wrapped_scope_label(stats,len(channels),cutoff),
                                      channel_names,hall_candidates,channels,cutoff,can_scan_channel,unchanged)
                    await review.send(hall_entries)
                except (discord.HTTPException,PermissionError,ValueError):
                    log.warning("Hall of Fame ellenőrzőnézet nem küldhető")
            return stats,channels,excluded
        except TimeoutError:
            await status.edit(content="Az ellenőrzés lejárt. Nem tettem közzé a Wrappedet.")
        except asyncio.CancelledError:
            try:
                await status.edit(content="A Wrapped beolvasása megszakadt. Nem készült részleges eredmény.")
            except discord.HTTPException:
                pass
            raise
        except Exception:
            log.exception("Wrapped nem készült el")
            try:
                await status.edit(content="A Wrapped beolvasása vagy rajzolása nem sikerült. "
                                          "Nem teszek közzé hiányos eredményt. Próbáld újra később.")
            except discord.HTTPException:
                pass
        finally:
            progress_task.cancel()
            await asyncio.gather(progress_task, return_exceptions=True)
            if not keep_job:
                self.jobs.pop(guild.id, None)

    @app_commands.command(name="wrapped", description="Szerver Wrapped: éves statisztika a nyilvános csatornákból.")
    @app_commands.guild_only()
    @app_commands.default_permissions()
    @app_commands.describe(ev="Év (üresen az aktuális év).", ujra="Teljes előzmény újraolvasása, gyorsítótár nélkül.")
    async def wrapped(self, interaction: discord.Interaction, ev: int | None = None, ujra: bool = False):
        guild, requester, destination = interaction.guild, interaction.user, interaction.channel
        if not await self.bot.is_owner(requester):
            await interaction.response.send_message("Ezt csak a bot tulajdonosa használhatja.", ephemeral=True)
            return
        now = datetime.now(timezone.utc)
        year = ev if ev is not None else now.astimezone(BUDAPEST).year
        if not 2016 <= year <= now.astimezone(BUDAPEST).year:
            await interaction.response.send_message("2016 és az aktuális év között válassz évet.", ephemeral=True)
            return
        if not isinstance(destination, (discord.TextChannel, discord.Thread)) or not eligible_channel(destination,guild,requester):
            await interaction.response.send_message("A Wrappedet olyan csatornában indítsd, ahol a bot és te is hozzáfértek.", ephemeral=True)
            return
        perms = destination.permissions_for(guild.me)
        can_send = perms.send_messages_in_threads if isinstance(destination, discord.Thread) else perms.send_messages
        if not (can_send and perms.attach_files):
            await interaction.response.send_message("Üzenetküldés és csatolmány jog kell a botnak itt.", ephemeral=True)
            return
        if guild.id in self.jobs:
            await interaction.response.send_message("Már készül egy Wrapped ezen a szerveren.", ephemeral=True)
            return
        self.jobs[guild.id] = None  # reserve before first await
        try:
            await interaction.response.defer(ephemeral=True)
            config=load_config()
            config=config if config and config["year"]==year else None
            # Progress and approvals are always ordinary bot DMs, not public posts.
            status = await requester.send(f"📊 {year} Wrapped készül… a végleges kártyákat a(z) #{destination.name} csatornába küldöm.",
                                            allowed_mentions=NO_MENTIONS)
            self.jobs[guild.id] = asyncio.create_task(self.run_package(guild,requester,status,year,now,config,set(),ujra,destination))
        except Exception:
            self.jobs.pop(guild.id, None)
            log.exception("Wrapped indítása sikertelen")
            await interaction.edit_original_response(content="Nem sikerült elindítani a Wrappedet.")
            return
        await interaction.edit_original_response(content="Elindult. A folyamatot és a jóváhagyást DM-ben kapod; a csatornába csak a végleges Wrapped kerül.")

    async def run_extras(self, guild, requester, status, config, now, approved, fresh=False,
                         precomputed_chat=None, precomputed_channels=None, target=None, persist=False, package=False):
        try:
            discover,allowed=self.scope_callbacks(target)
            voice,creators,chat_days,names,members,screenshots,shortlist,cutoff = await scan_extras(
                guild,requester,config,now,approved,discover,allowed,status,fresh=fresh,
                precomputed_chat=precomputed_chat,precomputed_channels=precomputed_channels,persist=persist)
            if package:
                if config.get("screenshot_thread") and not approved and shortlist:
                    await status.edit(content="📊 Képernyőképek: hagyd jóvá vagy utasítsd el a következő DM-ekben.")
                    review=await send_screenshot_review(guild,requester,config,now,shortlist,resolve_channel,
                                                        return_selection=True)
                    if review is not None:
                        screenshots=await review.wait_selection()
                # Assemble all bonus cards in one pass so pagination includes
                # the approved screenshot card and never contains the original crop.
                await status.edit(content="📊 Rajzolom a végleges bónuszkártyákat…")
                bundles=await asyncio.to_thread(render_extra_cards,config,now,voice,creators,chat_days,
                                                names,members,screenshots,cutoff)
                return [(name,buf.getvalue(),alt) for name,buf,alt in bundles]
            # All optional cards are delivered to the verified bot owner's DM;
            # never into the invoking guild or a different channel.
            await status.edit(content="📊 Privát Wrapped: rajzolom a kártyákat…")
            bundles=await asyncio.to_thread(render_extra_cards,config,now,voice,creators,chat_days,names,members,screenshots,cutoff)
            files=[discord.File(buf,filename=name,description=alt) for name,buf,alt in bundles]
            content="**Privát Wrapped bónuszkártyák** — ellenőrzésre, kézi megosztásra."
            if cutoff is not None:
                content+=f"\nMentett összesítés: {cutoff:%Y.%m.%d. %H:%M}; a régi törlések és szerkesztések nem frissültek."
            if persist:
                end=min(datetime(config["year"]+1,1,1,tzinfo=BUDAPEST),now).astimezone(BUDAPEST)
                content+=f"\n✅ A bónuszok összesítése mentve {end:%Y.%m.%d. %H:%M}-ig (Budapest)."
            if config.get("voice_log") and voice is None:
                content+="\nNem találtam felismerhető voice belépést. A voice kártyák kimaradtak."
            if config.get("screenshot_thread"):
                if not approved and shortlist:
                    content+="\nA képernyőképek előnézetét külön DM-ben küldöm ellenőrzésre."
                elif not shortlist:
                    content+="\nNincs megfelelő képernyőkép-jelölt."
                elif approved and not screenshots:
                    content+="\nA jóváhagyott képernyőképeket nem sikerült betölteni."
            try:
                await status.edit(content=content,attachments=files,suppress=True,allowed_mentions=NO_MENTIONS)
            finally:
                for f in files:
                    f.close()
            if config.get("screenshot_thread") and not approved and shortlist:
                try:
                    await send_screenshot_review(guild,requester,config,now,shortlist,resolve_channel)
                except (ValueError,PermissionError,discord.HTTPException):
                    await requester.send("Nem sikerült a képernyőkép-előnézet. Ellenőrizd a szál hozzáférését.",
                                         allowed_mentions=NO_MENTIONS)
        except asyncio.CancelledError:
            await status.edit(content="A privát Wrapped megszakadt.")
            raise
        except Exception as exc:
            # No raw/private content, URLs or attachment names in logs.
            log.warning("Privát Wrapped sikertelen: %s",type(exc).__name__)
            if package:
                raise
            await status.edit(content="A privát Wrapped nem készült el. Ellenőrizd a csatorna-ID-ket, jogokat és a jóváhagyott üzenet-ID-ket.")
        finally:
            if not package:
                self.jobs.pop(guild.id,None)

    async def run_dry_run(self,guild,requester,status,year,now,config,approved,fresh,target=None):
        await self.run_package(guild,requester,status,year,now,config,approved,fresh,None)

    async def run_package(self,guild,requester,status,year,now,config,approved,fresh,destination):
        """One private review flow. The sole destination difference is final delivery."""
        extra_status=None
        published=0
        try:
            result=await self.run(guild,requester,destination,status,year,now,fresh,
                                  private=True,keep_job=True,package=True)
            if result is None:
                return
            stats,channels,excluded,content,main,hall_exclusions=result
            extras=[]
            if config:
                extra_status=await requester.send("📊 Privát Wrapped: bónuszkártyák készülnek…",allowed_mentions=NO_MENTIONS)
                same_scope=excluded_ids(config)==excluded
                extras=await self.run_extras(guild,requester,extra_status,config,now,approved,fresh,
                        precomputed_chat=stats.days if same_scope else None,
                        precomputed_channels=channels if same_scope else None,target=destination,persist=True,package=True)
            # Do not publish a stale reviewed package if the source, config,
            # exclusions or destination permissions changed during DM review.
            async def verify():
                current=load_config()
                current=current if current and current["year"]==year else None
                if current!=config or not await self.scope_unchanged(guild,requester,channels,excluded,destination):
                    raise PermissionError("Wrapped source scope changed")
                if hall_exclusions!=load_hall_exclusions(guild.id,year):
                    raise PermissionError("Hall exclusions changed")
                if config:
                    for key in ("voice_log","source_channel","screenshot_thread"):
                        if key in config:
                            await resolve_channel(guild,requester,config[key])
                if destination is not None:
                    ch=fresh_channel(guild,destination)
                    if not eligible_channel(ch,guild,requester):
                        raise PermissionError("Destination no longer readable")
                    perms=ch.permissions_for(guild.me)
                    if not perms.attach_files or not (perms.send_messages_in_threads if isinstance(ch,discord.Thread) else perms.send_messages):
                        raise PermissionError("Destination no longer writable")

            await verify()
            # Each Hall media page may expand the base set, but the complete
            # package still fits at most 17 cards (11 base + 6 bonus).
            # Discord allows ten attachments per message. Dry-run and public
            # delivery use the exact same titles, cards, order and links.
            target=requester if destination is None else destination
            posts=[(content,main[:10])]
            remainder=main[10:]+extras
            if remainder:
                caption="Folytatás" if len(main)>10 else "Bónusz"
                posts.append((f"**Szerver Wrapped {year} | {caption}**",remainder))
            for title,bundles in posts:
                await verify()
                files=[discord.File(BytesIO(data),filename=name,description=alt) for name,data,alt in bundles]
                try:
                    await target.send(title,files=files,suppress_embeds=True,allowed_mentions=NO_MENTIONS)
                    published+=1
                finally:
                    for file in files:
                        file.close()
            done=("✅ A végleges szerverposzt előnézete elkészült (csak neked)." if destination is None
                  else "✅ A végleges Wrapped közzétéve a kiválasztott csatornában.")
            await status.edit(content=done+f" Összesítés mentve {stats.end:%Y.%m.%d. %H:%M}-ig (Budapest).")
            if extra_status:
                await extra_status.edit(content="✅ A bónuszkártyák a végleges Wrapped részei.")
        except asyncio.CancelledError:
            await status.edit(content="A Wrapped megszakadt." if not published else "A Wrapped megszakadt; ellenőrizd a már elküldött kártyákat.")
            raise
        except Exception as exc:
            log.warning("Wrapped véglegesítés sikertelen: %s",type(exc).__name__)
            msg=("A végleges Wrapped nem készült el; nem küldtem ki a kártyákat."
                 if not published else "A Wrapped küldése részben sikerült; ellenőrizd a már elküldött kártyákat.")
            await status.edit(content=msg)
            if extra_status:
                await extra_status.edit(content=msg)
        finally:
            self.jobs.pop(guild.id,None)

    @app_commands.command(name="wrapped_dry_run", description="Teljes Wrapped előnézet és mentés DM-ben, szerverre posztolás nélkül.")
    @app_commands.guild_only()
    @app_commands.default_permissions()
    @app_commands.describe(ev="Év (üresen az aktuális).", ujra="Teljes előzmény, gyorsítótár nélkül.",
                           jovahagyott="Kézzel ellenőrzött screenshot üzenet-ID-k, vesszővel elválasztva.",
                           cel="Korábbi kompatibilitási mező; nem szűri a csatornákat.")
    async def wrapped_dry_run(self,interaction: discord.Interaction,ev: int | None=None,
                              ujra: bool=False,jovahagyott: str | None=None,cel: discord.TextChannel | None=None):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Ezt csak a bot tulajdonosa használhatja.",ephemeral=True)
            return
        now=datetime.now(timezone.utc)
        year=ev if ev is not None else now.astimezone(BUDAPEST).year
        if not 2016<=year<=now.astimezone(BUDAPEST).year:
            await interaction.response.send_message("Érvénytelen év.",ephemeral=True)
            return
        try:
            config=load_config()
            config=config if config and config["year"]==year else None
            approved=approved_ids(jovahagyott)
            if approved and (not config or not config.get("screenshot_thread")):
                raise ValueError("No matching screenshot config")
        except (ValueError,TypeError,KeyError,OSError):
            await interaction.response.send_message("Hibás Wrapped konfiguráció vagy üzenet-ID.",ephemeral=True)
            return
        guild=interaction.guild
        target=None
        if guild.id in self.jobs:
            await interaction.response.send_message("Már készül egy Wrapped ezen a szerveren.",ephemeral=True)
            return
        self.jobs[guild.id]=None
        try:
            await interaction.response.defer(ephemeral=True)
            status=await interaction.user.send(f"📊 {year} Wrapped előnézete készül… (Csak neked.)",allowed_mentions=NO_MENTIONS)
            self.jobs[guild.id]=asyncio.create_task(self.run_dry_run(guild,interaction.user,status,year,now,config,approved,ujra,target))
        except Exception:
            self.jobs.pop(guild.id,None)
            await interaction.edit_original_response(content="Nem tudtam DM-et küldeni. Engedélyezd a privát üzeneteket.")
            return
        await interaction.edit_original_response(content="Elindult. A teljes előnézetet DM-ben kapod meg, a szerverre nem posztolok.")

    @app_commands.command(name="wrapped_extras", description="Privát bónusz infografikák a konfigurált forrásokból.")
    @app_commands.guild_only()
    @app_commands.default_permissions()
    @app_commands.describe(ev="Év (a konfiguráció éve).", jovahagyott="Kézzel ellenőrzött screenshot üzenet-ID-k, vesszővel elválasztva.", ujra="Teljes előzmény, gyorsítótár nélkül.", cel="Korábbi kompatibilitási mező; nem szűri a csatornákat.")
    async def wrapped_extras(self, interaction: discord.Interaction, ev: int | None = None, jovahagyott: str | None = None, ujra: bool = False, cel: discord.TextChannel | None = None):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Ezt csak a bot tulajdonosa használhatja.",ephemeral=True)
            return
        try:
            config=load_config()
            approved=approved_ids(jovahagyott)
            if not config or (ev is not None and ev!=config["year"]):
                raise ValueError("Missing or mismatched config")
            if approved and not config.get("screenshot_thread"):
                raise ValueError("No screenshot source")
        except (ValueError,TypeError,KeyError,OSError):
            await interaction.response.send_message("Hiányzó/hibás usr/wrapped_extras.json vagy üzenet-ID.",ephemeral=True)
            return
        now=datetime.now(timezone.utc)
        if config["year"]>now.astimezone(BUDAPEST).year:
            await interaction.response.send_message("Jövőbeli év.",ephemeral=True)
            return
        guild=interaction.guild
        target=None
        if guild.id in self.jobs:
            await interaction.response.send_message("Már készül egy Wrapped ezen a szerveren.",ephemeral=True)
            return
        self.jobs[guild.id]=None
        try:
            await interaction.response.defer(ephemeral=True)
            status=await interaction.user.send("📊 Privát Wrapped bónuszkártyák készülnek…",allowed_mentions=NO_MENTIONS)
            self.jobs[guild.id]=asyncio.create_task(self.run_extras(guild,interaction.user,status,config,now,approved,ujra,target=target))
        except Exception:
            self.jobs.pop(guild.id,None)
            await interaction.edit_original_response(content="Nem tudtam DM-et küldeni. Engedélyezd a privát üzeneteket.")
            return
        await interaction.edit_original_response(content="Elindult. A kártyákat csak te kapod meg DM-ben.")

    @app_commands.command(name="wrapped_hall_exclude",description="Hall of Fame kizárások mentése, listázása vagy visszavonása.")
    @app_commands.guild_only()
    @app_commands.default_permissions()
    @app_commands.describe(ev="Év (üresen az aktuális).",
                           uzenetek="Üzenet-ID-k vagy Discord üzenetlinkek, vesszővel elválasztva.",
                           visszaallit="A megadott üzenetek visszaengedése.")
    async def wrapped_hall_exclude(self,interaction:discord.Interaction,ev:int|None=None,
                                   uzenetek:str|None=None,visszaallit:bool=False):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Ezt csak a bot tulajdonosa használhatja.",ephemeral=True)
            return
        current=datetime.now(BUDAPEST).year
        year=ev if ev is not None else current
        if not 2016<=year<=current:
            await interaction.response.send_message("Érvénytelen év.",ephemeral=True)
            return
        try:
            if uzenetek:
                ids=parse_hall_ids(uzenetek,interaction.guild.id)
                excluded=change_hall_exclusions(interaction.guild.id,year,ids,visszaallit)
            else:
                excluded=load_hall_exclusions(interaction.guild.id,year)
            # IDs only, no raw private content; ephemeral even when listing.
            text=f"{year} Hall of Fame: {len(excluded)} kizárt üzenet."
            if excluded:
                text+="\n"+", ".join(str(mid) for mid in sorted(excluded))
            if len(text)>1900:
                with BytesIO(text.encode("utf-8")) as buf:
                    file=discord.File(buf,filename="hall-kizart.txt")
                    try:
                        await interaction.response.send_message("Kizárások listája:",file=file,ephemeral=True)
                    finally:
                        file.close()
            else:
                await interaction.response.send_message(text,ephemeral=True,allowed_mentions=NO_MENTIONS)
        except (OSError,ValueError,EOFError):
            await interaction.response.send_message("Hibás üzenet-ID/link, túl sok kizárás vagy sérült mentés.",ephemeral=True)

    @app_commands.command(name="wrapped_scope",description="Privát csatornalista és kizárási okok, üzenetbeolvasás nélkül.")
    @app_commands.guild_only()
    @app_commands.default_permissions()
    @app_commands.describe(cel="Korábbi kompatibilitási mező; nem szűri a csatornákat.")
    async def wrapped_scope(self,interaction:discord.Interaction,cel:discord.TextChannel | None=None):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Ezt csak a bot tulajdonosa használhatja.",ephemeral=True)
            return
        target=None
        await interaction.response.defer(ephemeral=True)
        try:
            report=await scope_diagnostic(interaction.guild,interaction.user,target,excluded_ids(load_config()))
            with BytesIO(report.encode("utf-8")) as buf:
                attachment=discord.File(buf,filename="wrapped-scope.txt")
                try:
                    await interaction.user.send("A Wrapped csatornaszűrésének részletei. Egyetlen üzenetet sem olvastam be.",
                                                file=attachment,allowed_mentions=NO_MENTIONS)
                finally:
                    attachment.close()
        except (discord.HTTPException,PermissionError,asyncio.TimeoutError,ValueError,TypeError,KeyError,OSError):
            await interaction.edit_original_response(content="A lista nem készült el; ellenőrizd a bot csatornajogait és engedélyezd a DM-eket.")
            return
        await interaction.edit_original_response(content="A csatornák és kizárási okok listáját DM-ben küldtem.")

    @app_commands.command(name="wrapped_cancel", description="Folyamatban lévő éves összefoglaló leállítása.")
    @app_commands.guild_only()
    @app_commands.default_permissions()
    async def wrapped_cancel(self, interaction: discord.Interaction):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Ezt csak a bot tulajdonosa használhatja.", ephemeral=True)
            return
        task = self.jobs.get(interaction.guild_id)
        if task is None:
            await interaction.response.send_message("Nincs leállítható Wrapped.", ephemeral=True)
            return
        task.cancel()
        await interaction.response.send_message("A Wrapped leállítása folyamatban.", ephemeral=True)
        await asyncio.gather(task, return_exceptions=True)
        if self.jobs.get(interaction.guild_id) is task:
            self.jobs.pop(interaction.guild_id, None)


async def setup(bot: commands.Bot):
    await bot.add_cog(Wrapped(bot))
