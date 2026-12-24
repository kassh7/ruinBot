"""Éves, szerver-szintű összefoglaló a nyilvános Discord előzményekből."""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import re
from io import BytesIO

import discord
from discord import app_commands
from discord.ext import commands

from utils.wrapped import CUSTOM_EMOJI, DAYS, MONTHS, Sample, WrappedStats, ranked
from utils.wrapped_cards import render_cards
from utils.wrapped_extras import load_config, excluded_ids, approved_ids
from utils.wrapped_extra_scan import scan_extras
from utils.wrapped_extra_cards import render_extra_cards
from utils.wrapped_checkpoint import load_checkpoint, save_checkpoint
from utils.wrapped_gifs import collect_gif_frames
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
    """No private/age-restricted sources; both owner and bot must read history."""
    if channel is None:
        return False
    if isinstance(channel, discord.Thread):
        if channel.is_private():
            return False
        parent=guild.get_channel(channel.parent_id)
        if not eligible_channel(parent,guild,requester):
            return False
    elif getattr(channel,"is_nsfw",lambda:False)() is True:
        return False
    return readable(channel,guild.me) and readable(channel,current_member(guild,requester))


def fresh_channel(guild,channel):
    if channel is None:
        return None
    if isinstance(channel,discord.Thread):
        return guild.get_thread(channel.id) or channel
    return guild.get_channel(channel.id)


def current_audience(guild,requester,target):
    """Current human viewers of the intended posting channel, not @everyone.

    View Channel is sufficient to see a newly posted message. Each source
    additionally requires Read Message History for every such viewer.
    """
    if target is None:
        return None  # conservative universal scope for legacy callers
    target=fresh_channel(guild,target)
    if isinstance(requester,discord.Member) and guild.chunked and guild.get_member(requester.id) is None:
        raise PermissionError("Requester is no longer a cached guild member")
    requester=current_member(guild,requester)
    if not eligible_channel(target,guild,requester):
        raise PermissionError("Unreadable target channel")
    if not guild.chunked:
        raise PermissionError("Incomplete guild member cache")
    # Include the requesting member even if their cache entry was transiently
    # unavailable. Bot accounts are not the audience for the final recap.
    viewers={m.id:m for m in guild.members if not m.bot and target.permissions_for(m).view_channel}
    viewers[requester.id]=requester
    return tuple(viewers.values())


async def ensure_audience(guild,requester,target):
    if target is None:
        return None
    if not guild.chunked:
        # Intents.members is enabled by the bot; do not silently mistake an
        # incomplete cache for the actual audience.
        await asyncio.wait_for(guild.chunk(cache=True),timeout=45)
    return current_audience(guild,requester,target)


def public_channel(channel, guild, requester, audience=None):
    """Shared with all actual destination viewers; universal scope as fallback."""
    if not eligible_channel(channel,guild,requester):
        return False
    if isinstance(channel,discord.Thread):
        parent=guild.get_channel(channel.parent_id)
        if not public_channel(parent,guild,requester,audience):
            return False
    if audience is not None:
        return all(readable(channel,member) for member in audience)
    # Backwards-compatible conservative test for callers without a destination.
    if not isinstance(channel,discord.Thread):
        everyone=channel.permissions_for(guild.default_role)
        if not(everyone.view_channel and everyone.read_message_history):
            return False
        if any(o.view_channel is False or o.read_message_history is False
               for o in channel.overwrites.values()):
            return False
    return True


def scope_excluded(channel,guild,excluded):
    if channel.id in excluded:
        return True
    if isinstance(channel,discord.Thread):
        if channel.parent_id in excluded:
            return True
        parent=guild.get_channel(channel.parent_id)
        return parent is not None and getattr(parent,"category_id",None) in excluded
    return getattr(channel,"category_id",None) in excluded


def exclusion_reason(channel,guild,requester,excluded,audience):
    if scope_excluded(channel,guild,excluded):
        return "Kizárva a konfigurációban"
    if isinstance(channel,discord.Thread):
        if channel.is_private():
            return "Privát szál"
        parent=guild.get_channel(channel.parent_id)
        if parent is None:
            return "Nem elérhető szülőcsatorna"
        if getattr(parent,"is_nsfw",lambda:False)() is True:
            return "Korhatáros szülőcsatorna"
    elif getattr(channel,"is_nsfw",lambda:False)() is True:
        return "Korhatáros csatorna"
    if not readable(channel,guild.me):
        return "A bot nem láthatja vagy nem olvashatja az előzményeket"
    if not readable(channel,requester):
        return "A tulajdonos nem láthatja vagy nem olvashatja az előzményeket"
    blocked=sum(not readable(channel,m) for m in audience)
    if blocked:
        return f"{blocked} célcsatornai olvasó nem fér hozzá az előzményekhez"
    if not public_channel(channel,guild,requester,audience):
        return "Nem olvasható szülőcsatorna"
    return "Bevonva" if hasattr(channel,"history") else "Bevonva (a nyilvános fórumszálak)"


async def scope_diagnostic(guild,requester,target,excluded):
    audience=await ensure_audience(guild,requester,target)
    channels=[*guild.text_channels,*guild.voice_channels,*guild.forums]
    try:
        channels+=await asyncio.wait_for(guild.active_threads(),timeout=20)
        active_note="Az aktív szálak is szerepelnek. Az archív szálak a beolvasáskor derülnek fel."
    except (discord.HTTPException,asyncio.TimeoutError):
        active_note="Az aktív szálak listája nem volt elérhető."
    lines=[f"Wrapped célcsatorna: #{target.name} ({target.id})",
           f"Jelenlegi emberi olvasók: {len(audience)}",active_note,
           "@everyone: megtekintés / előzmények olvasása; felülírás = bármely tiltás",
           "A régi szűrő minden egyes tiltás miatt kizárta a csatornát.", "",]
    counts={}
    for channel in channels:
        reason=exclusion_reason(channel,guild,requester,excluded,audience)
        counts[reason]=counts.get(reason,0)+1
        # The owner may not personally be entitled to know a hidden name.
        can_view=channel.permissions_for(requester).view_channel
        name=channel.name if can_view else "[nem látható csatorna]"
        everyone=channel.permissions_for(guild.default_role)
        source=guild.get_channel(channel.parent_id) if isinstance(channel,discord.Thread) else channel
        overwrites=getattr(source,"overwrites",{})
        denies=sum(o.view_channel is False or o.read_message_history is False for o in overwrites.values())
        lines.append(f"#{name} ({channel.id}) | {reason} | "
                     f"@everyone: {'igen' if everyone.view_channel else 'nem'} / "
                     f"{'igen' if everyone.read_message_history else 'nem'} | tiltó felülírások: {denies}")
    lines[5:5]=[f"{n} × {reason}" for reason,n in sorted(counts.items())]
    return "\n".join(lines)


async def discover_channels(guild, requester, excluded=(), audience=None):
    """Discover only public text/voice chats and public forum/thread posts."""
    seen = {}
    excluded = set(excluded)

    def allowed(channel):
        return not scope_excluded(channel,guild,excluded) and public_channel(channel,guild,requester,audience)

    def add(channel):
        if hasattr(channel, "history") and allowed(channel):
            seen[channel.id] = channel

    parents = [*guild.text_channels, *guild.voice_channels, *guild.forums]
    for channel in parents:
        add(channel)
    for thread in await guild.active_threads():
        add(thread)
    for channel in parents:
        if not hasattr(channel, "archived_threads") or not allowed(channel):
            continue
        # The default enumerates public archived threads; forums have no private argument.
        async for thread in channel.archived_threads(limit=None):
            add(thread)
    return list(seen.values())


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
        stickers=tuple(s.name for s in message.stickers),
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


def build_embed(stats, guild_id, channel_count):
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
        description=(f"A célcsatorna olvasói számára hozzáférhető közös csatornák és szálak • "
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

    field("3 • Hall of Fame",
          _lines([f"{i}. [Üzenet]({jump(guild_id, channel, msg)}) • {_num(n)} reakció"
                  for i, (n, msg, channel) in enumerate(stats.reaction_hall(), 1)]))

    busy = stats.busiest_day()
    field("4 • A legkaotikusabb nap",
          "Nincs adat." if busy is None else
          f"**{busy[0]:%Y.%m.%d.}** • {_num(busy[1])} üzenet\n"
          f"Legpörgősebb: <#{busy[2]}> • [Az aznapi beszélgetés eleje]({jump(guild_id,busy[4],busy[3])})")

    def tokens(counter, limit=3):
        return " • ".join(f"{token if CUSTOM_EMOJI.fullmatch(token) else _safe(token)} ×{_num(n)}"
                          for token, n in ranked(counter, limit)) or "–"
    gif_rows = [f"[GIF]({jump(guild_id, stats.gif_example[key][1], stats.gif_example[key][0])}) ×{n}"
                for key, n in ranked(stats.gifs, 3) if n > 1]
    field("5 • Az év mémjei",
          f"Írt emojik: {tokens(stats.emojis)}\nReakciók: {tokens(stats.reaction_emojis)}\n"
          f"Matricák: {tokens(stats.stickers)}\nIsmételt GIF-linkek: {' • '.join(gif_rows) or '–'}")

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

    posters = _lines([f"{user(uid)} • {_num(n)} üzenet" for uid,n in ranked(stats.authors,3)])
    average = {uid: stats.author_words[uid]/count for uid,count in stats.authors.items() if count >= 10}
    avg = ranked(average, 1)
    reacted = ranked({uid: n for uid,n in stats.reactions_received.items() if n}, 1)
    replies = ranked(stats.replies_received(), 1)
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
        audience = await ensure_audience(guild,requester,target)
        channels = await discover_channels(guild, requester, excluded, audience)
        ids = {c.id for c in channels}
        cached = await asyncio.to_thread(load_checkpoint, guild.id, year, now, ids, excluded) if use_cache else None
        stats, previous_ids, cutoff = cached if cached else (WrappedStats(year, now), set(), None)
        await self.scan(guild, requester, stats, progress, channels, previous_ids, cutoff)
        return stats, channels, excluded, cutoff

    @staticmethod
    def scope_unchanged(guild, requester, channels, excluded, target=None):
        if excluded != excluded_ids(load_config()):
            return False
        try:
            audience=current_audience(guild,requester,target)
        except PermissionError:
            return False
        return all((fresh:=fresh_channel(guild,c)) is not None and not scope_excluded(fresh,guild,excluded)
                   and public_channel(fresh,guild,requester,audience) for c in channels)

    @staticmethod
    def scope_callbacks(target):
        async def discover(guild,requester,excluded):
            audience=await ensure_audience(guild,requester,target)
            return await discover_channels(guild,requester,excluded,audience)
        def allowed(channel,guild,requester):
            try:
                return public_channel(channel,guild,requester,current_audience(guild,requester,target))
            except PermissionError:
                return False
        return discover,allowed

    async def run_prepare(self, guild, requester, status, year, now, fresh, target=None):
        progress = {"total": None, "done": 0, "messages": 0}
        progress_task = asyncio.create_task(self.progress_loop(status, progress))
        try:
            stats, channels, excluded, cutoff = await self.calculate(guild, requester, year, now, progress, not fresh,target)
            progress_task.cancel()
            await asyncio.gather(progress_task, return_exceptions=True)
            if not self.scope_unchanged(guild, requester, channels, excluded,target):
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
            await status.edit(content="Nem sikerült ellenőrizni a célcsatorna összes olvasóját. Ellenőrizd a bot Members Intentjét és jogosultságait; próbáld a /wrapped_scope parancsot.")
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
    @app_commands.describe(ev="Év (üresen az aktuális).", ujra="Teljes előzmény újraolvasása.", cel="A tervezett közzétételi csatorna (alapból ez).")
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
        target=cel or interaction.channel
        if not isinstance(target,(discord.TextChannel,discord.Thread)) or not eligible_channel(target,guild,interaction.user):
            await interaction.response.send_message("Válassz egy olvasható, nem korhatáros célcsatornát.",ephemeral=True)
            return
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
                    if progress["total"] is not None else "📊 Célközönség jogosultságainak ellenőrzése és csatornák felderítése…")
            try:
                await message.edit(content=text, allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                log.info("Wrapped folyamatjelző nem frissíthető")

    async def run(self, guild, requester, destination, status, year, now, fresh_scan=False, private=False, keep_job=False):
        progress = {"total": None, "done": 0, "messages": 0}
        progress_task = asyncio.create_task(self.progress_loop(status, progress))
        try:
            stats, channels, excluded, cutoff = await self.calculate(guild, requester, year, now, progress, not fresh_scan,destination)
            progress_task.cancel()
            await asyncio.gather(progress_task, return_exceptions=True)
            if not channels or not stats.messages:
                await status.edit(content="Nincs üzenet a megadott évben a kiválasztott közös csatornákon.")
                return
            await status.edit(content="📊 Beolvasva, előkészítem a GIF-eket és az infografikákat…")
            # Resolve current names on the event loop; do not make network requests or
            # fetch avatars. Departed members fall back to their IDs.
            channel_names = {}
            for cid in stats.channels:
                ch = guild.get_channel(cid) or guild.get_thread(cid)
                if ch is not None and isinstance(ch.name, str):
                    channel_names[cid] = ch.name
            author_names = {}
            for uid in stats.authors:
                member = guild.get_member(uid)
                if member is not None and isinstance(member.display_name, str):
                    author_names[uid] = member.display_name
            _,allowed=self.scope_callbacks(destination)
            gif_frames=await collect_gif_frames(stats,guild,requester,channels,allowed)
            cards = await asyncio.to_thread(
                render_cards, stats, guild.id, len(channels), channel_names, author_names, cutoff,
                gif_frames=gif_frames
            )
            # Recheck current permissions immediately before publishing; do not use
            # previously cached data if a channel has since become restricted.
            if not self.scope_unchanged(guild,requester,channels,excluded,destination):
                await status.edit(content="A csatornajogok változtak. Nem teszem közzé az eredményt; indítsd újra.")
                return
            # The prior text representation doubles as accessible image descriptions;
            # only the infographic cards and clickable references appear in the chat.
            alt = build_embed(stats, guild.id, len(channels))
            attachments = []
            for i, card in enumerate(cards, 1):
                field = alt.fields[i-1]
                desc = f"{field.name}: {field.value}"
                desc = re.sub(r"<@(\d+)>", lambda match: _safe(
                    author_names.get(int(match.group(1)), f"tag {match.group(1)}")), desc)
                desc = re.sub(r"<#(\d+)>", lambda match: "#" + _safe(
                    channel_names.get(int(match.group(1)), f"csatorna {match.group(1)}")), desc)
                attachments.append(discord.File(card, filename=f"wrapped-{i:02}.png",
                                                description=desc[:1024]))
            links = []
            for i, (_, mid, cid) in enumerate(stats.reaction_hall(), 1):
                links.append(f"[H{i}]({jump(guild.id, cid, mid)})")
            busy = stats.busiest_day()
            if busy:
                links.append(f"[D1]({jump(guild.id, busy[4], busy[3])})")
            for i, (key, n) in enumerate([(k,n) for k,n in ranked(stats.gifs,3) if n>1], 1):
                mid, cid = stats.gif_example[key]
                links.append(f"[G{i}]({jump(guild.id, cid, mid)})")
            content = f"**Szerver Wrapped {year}**" + (" (privát előnézet)" if private else "")
            if links:
                content += "\nUgrólinkek: " + " · ".join(links)
            if cutoff is not None:
                content += f"\nElőzetes összesítés: {cutoff:%Y.%m.%d. %H:%M}; a régi törlések, szerkesztések és reakcióváltozások nem frissültek."
            try:
                await status.edit(content=content, attachments=attachments,
                                  suppress=True, allowed_mentions=NO_MENTIONS)
            finally:
                for attachment in attachments:
                    attachment.close()
            return stats,channels,excluded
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
            await interaction.response.send_message("A Wrappedet az olvasható, nem korhatáros célcsatornában indítsd.", ephemeral=True)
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
            # Ordinary bot message (not interaction webhook): edits work after 15 min.
            status = await destination.send(f"📊 {year} Wrapped készül… csatornák felderítése.",
                                            allowed_mentions=NO_MENTIONS)
            self.jobs[guild.id] = asyncio.create_task(self.run(guild,requester,destination,status,year,now,ujra))
        except Exception:
            self.jobs.pop(guild.id, None)
            log.exception("Wrapped indítása sikertelen")
            await interaction.edit_original_response(content="Nem sikerült elindítani a Wrappedet.")
            return
        await interaction.edit_original_response(content=f"Elindult a Wrapped: {status.jump_url}")

    async def run_extras(self, guild, requester, status, config, now, approved, fresh=False,
                         precomputed_chat=None, precomputed_channels=None, target=None):
        try:
            discover,allowed=self.scope_callbacks(target)
            voice,creators,chat_days,names,members,screenshots,shortlist,cutoff = await scan_extras(
                guild,requester,config,now,approved,discover,allowed,status,fresh=fresh,
                precomputed_chat=precomputed_chat,precomputed_channels=precomputed_channels)
            # All optional cards are delivered to the verified bot owner's DM;
            # never into the invoking guild or a different channel.
            await status.edit(content="📊 Privát Wrapped: rajzolom a kártyákat…")
            bundles=await asyncio.to_thread(render_extra_cards,config,now,voice,creators,chat_days,names,members,screenshots,cutoff)
            files=[discord.File(buf,filename=name,description=alt) for name,buf,alt in bundles]
            content="**Privát Wrapped bónuszkártyák** — ellenőrzésre, kézi megosztásra."
            if cutoff is not None:
                content+=f"\nMentett összesítés: {cutoff:%Y.%m.%d. %H:%M}; a régi törlések és szerkesztések nem frissültek."
            if config.get("voice_log") and voice is None:
                content+="\nNem találtam felismerhető voice belépést. A voice kártyák kimaradtak."
            if config.get("screenshot_thread"):
                if not approved:
                    content+="\nKépernyőképek: ellenőrizd az alábbi jelölteket (személyes adatok is!), majd futtasd újra a parancsot a jóváhagyott üzenet-ID-kkel."
                if shortlist:
                    rows=[f"[{mid}]({jump(guild.id,config['screenshot_thread'],mid)}) · {count} reakció"
                          for mid,count in shortlist]
                    content+="\n"+ "\n".join(rows)
                else:
                    content+="\nNincs megfelelő képernyőkép-jelölt."
            try:
                # Long shortlist is sent separately, still owner-only; Discord has
                # a 2000-character message limit.
                if len(content)>1900:
                    await status.edit(content="**Privát Wrapped bónuszkártyák**", attachments=files, allowed_mentions=NO_MENTIONS)
                    for i in range(0,len(content.splitlines()),10):
                        await requester.send("\n".join(content.splitlines()[i:i+10]),allowed_mentions=NO_MENTIONS,suppress_embeds=True)
                else:
                    await status.edit(content=content,attachments=files,suppress=True,allowed_mentions=NO_MENTIONS)
            finally:
                for f in files:
                    f.close()
        except asyncio.CancelledError:
            await status.edit(content="A privát Wrapped megszakadt.")
            raise
        except Exception as exc:
            # No raw/private content, URLs or attachment names in logs.
            log.warning("Privát Wrapped sikertelen: %s",type(exc).__name__)
            await status.edit(content="A privát Wrapped nem készült el. Ellenőrizd a csatorna-ID-ket, jogokat és a jóváhagyott üzenet-ID-ket.")
        finally:
            self.jobs.pop(guild.id,None)

    async def run_dry_run(self,guild,requester,status,year,now,config,approved,fresh,target=None):
        """One reserved job, only ordinary bot DMs, never posts to the guild."""
        try:
            result=await self.run(guild,requester,target,status,year,now,fresh,private=True,keep_job=True)
            if result is None or config is None:
                return
            stats,channels,excluded=result
            extra_status=await requester.send("📊 Privát Wrapped: bónuszkártyák készülnek…",allowed_mentions=NO_MENTIONS)
            # Reuse the already computed public chat activity in the trip card.
            same_scope=excluded_ids(config)==excluded
            await self.run_extras(guild,requester,extra_status,config,now,approved,fresh,
                                  precomputed_chat=stats.days if same_scope else None,
                                  precomputed_channels=channels if same_scope else None,target=target)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Privát Wrapped előnézet sikertelen: %s",type(exc).__name__)
        finally:
            self.jobs.pop(guild.id,None)

    @app_commands.command(name="wrapped_dry_run", description="Teljes Wrapped előnézet DM-ben, szerverre posztolás nélkül.")
    @app_commands.guild_only()
    @app_commands.default_permissions()
    @app_commands.describe(ev="Év (üresen az aktuális).", ujra="Teljes előzmény, gyorsítótár nélkül.",
                           jovahagyott="Kézzel ellenőrzött screenshot üzenet-ID-k, vesszővel elválasztva.",
                           cel="A tervezett közzétételi csatorna (alapból ez).")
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
        target=cel or interaction.channel
        if not isinstance(target,(discord.TextChannel,discord.Thread)) or not eligible_channel(target,guild,interaction.user):
            await interaction.response.send_message("Válassz egy olvasható, nem korhatáros célcsatornát.",ephemeral=True)
            return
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
    @app_commands.describe(ev="Év (a konfiguráció éve).", jovahagyott="Kézzel ellenőrzött screenshot üzenet-ID-k, vesszővel elválasztva.", ujra="Teljes előzmény, gyorsítótár nélkül.", cel="A tervezett közzétételi csatorna (alapból ez).")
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
        target=cel or interaction.channel
        if not isinstance(target,(discord.TextChannel,discord.Thread)) or not eligible_channel(target,guild,interaction.user):
            await interaction.response.send_message("Válassz egy olvasható, nem korhatáros célcsatornát.",ephemeral=True)
            return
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

    @app_commands.command(name="wrapped_scope",description="Privát csatornalista és kizárási okok, üzenetbeolvasás nélkül.")
    @app_commands.guild_only()
    @app_commands.default_permissions()
    @app_commands.describe(cel="A tervezett közzétételi csatorna (alapból ez).")
    async def wrapped_scope(self,interaction:discord.Interaction,cel:discord.TextChannel | None=None):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Ezt csak a bot tulajdonosa használhatja.",ephemeral=True)
            return
        target=cel or interaction.channel
        if not isinstance(target,(discord.TextChannel,discord.Thread)) or not eligible_channel(target,interaction.guild,interaction.user):
            await interaction.response.send_message("Válassz egy olvasható, nem korhatáros célcsatornát.",ephemeral=True)
            return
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
            await interaction.edit_original_response(content="A lista nem készült el; ellenőrizd a bot taglistához való hozzáférését és engedélyezd a DM-eket.")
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
