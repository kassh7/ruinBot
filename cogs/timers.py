"""Mióta nem történt meg? /timer"""

import asyncio
import logging
import sqlite3
import time

import discord
from discord import app_commands
from discord.ext import commands

from utils.timers import Timer, TimerError, TimerStore


log = logging.getLogger(__name__)


def safe_name(name):
    return discord.utils.escape_markdown(discord.utils.escape_mentions(name))


def duration_text(seconds):
    seconds = max(0, int(seconds))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return " ".join(f"{value} {unit}" for value, unit in
                    ((days, "nap"), (hours, "óra"), (minutes, "perc"), (seconds, "mp")) if value) or "0 mp"


def timer_embed(timer: Timer, *, show_current=True):
    embed = discord.Embed(title="⏱️ Mióta nem történt meg?", description=f"**{safe_name(timer.name)}**",
                          colour=0xD4A23A)
    if show_current:
        embed.add_field(name="Mostani széria", value=duration_text(timer.elapsed()), inline=False)
    embed.add_field(name="Legutóbbi indulás / nullázás",
                    value=f"<t:{int(timer.last_reset_at)}:F> (<t:{int(timer.last_reset_at)}:R>)\n"
                          f"<@{timer.last_reset_by}>", inline=False)
    embed.add_field(name="Nullázások", value=str(timer.reset_count))
    if timer.reset_count:
        embed.add_field(name="Átlagos idő", value=duration_text(timer.average))
        embed.add_field(name="Legrövidebb széria", value=duration_text(timer.shortest))
        embed.add_field(name="Leghosszabb széria", value=duration_text(timer.longest))
    else:
        embed.add_field(name="Statisztika", value="Még nem nulláztátok. Az első lezárt széria után lesz stat.",
                        inline=False)
    embed.add_field(name="Óra létrehozva", value=f"<t:{int(timer.created_at)}:F> • <@{timer.creator_id}>",
                    inline=False)
    footer = "A statisztika csak a lezárt szériákat számolja; az első az indítástól az első nullázásig tart."
    if show_current:
        footer += " A mostani széria a lekérés pillanatában érvényes."
    embed.set_footer(text=footer)
    return embed


@app_commands.guild_only()
class Timers(commands.GroupCog, group_name="timer", group_description="Mióta nem történt meg? Közös szerverórák."):
    def __init__(self, bot: commands.Bot, store=None):
        self.bot = bot
        self.store = store

    async def cog_load(self):
        if self.store is None:
            self.store = await asyncio.to_thread(TimerStore)

    async def run_timer(self, interaction, operation, *args):
        try:
            return await asyncio.to_thread(operation, *args)
        except TimerError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
        except (sqlite3.Error, OSError):
            log.exception("Az órák adatbázisa nem elérhető")
            await interaction.followup.send("Elakadt az óramű. Próbáld újra később.", ephemeral=True)
        return None

    async def timer_autocomplete(self, interaction: discord.Interaction, current: str):
        if interaction.guild_id is None:
            return []
        try:
            names = await asyncio.to_thread(self.store.names, interaction.guild_id, current)
        except (sqlite3.Error, OSError):
            log.exception("Nem sikerült betölteni az óraneveket")
            return []
        return [app_commands.Choice(name=name, value=name) for name in names]

    @app_commands.command(name="indit", description="Indíts egy új közös órát; most történt meg, innen számolunk.")
    @app_commands.describe(nev="Mit mérünk? Pl.: Cserna megint elkésett (1–80 karakter)")
    async def indit(self, interaction: discord.Interaction, nev: app_commands.Range[str, 1, 80]):
        await interaction.response.defer(thinking=True)
        timer = await self.run_timer(interaction, self.store.create, interaction.guild_id, interaction.user.id, nev)
        if timer is not None:
            await interaction.followup.send("Na, ketyeg. Nullázás: `/timer nullaz`.", embed=timer_embed(timer),
                                            allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="nullaz", description="Megint megtörtént? Lezárja a szériát, és az óra újraindul.")
    @app_commands.autocomplete(nev=timer_autocomplete)
    async def nullaz(self, interaction: discord.Interaction, nev: str):
        await interaction.response.defer(thinking=True)
        result = await self.run_timer(interaction, self.store.reset, interaction.guild_id, interaction.user.id, nev)
        if result is not None:
            timer, duration = result
            await interaction.followup.send(f"Na, megint. Az előző széria: **{duration_text(duration)}**.",
                                            embed=timer_embed(timer, show_current=False),
                                            allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="allapot", description="Mostani széria, átlag, legrövidebb és leghosszabb idő.")
    @app_commands.autocomplete(nev=timer_autocomplete)
    async def allapot(self, interaction: discord.Interaction, nev: str):
        await interaction.response.defer(thinking=True)
        timer = await self.run_timer(interaction, self.store.get, interaction.guild_id, nev)
        if timer is not None:
            await interaction.followup.send(embed=timer_embed(timer), allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="lista", description="A szerver összes órája, tízesével.")
    @app_commands.describe(oldal="Oldalszám, alapból 1")
    async def lista(self, interaction: discord.Interaction, oldal: app_commands.Range[int, 1] = 1):
        await interaction.response.defer(thinking=True)
        result = await self.run_timer(interaction, self.store.list_page, interaction.guild_id, oldal)
        if result is None:
            return
        timers, pages = result
        now = time.time()
        embed = discord.Embed(title="⏱️ Ketyegő órák", colour=0xD4A23A)
        if not timers:
            embed.description = "Még nincs óra. Indíts egyet: `/timer indit`."
        for timer in timers:
            embed.add_field(name=safe_name(timer.name),
                            value=f"**{duration_text(timer.elapsed(now))}** • {timer.reset_count} nullázás",
                            inline=False)
        embed.set_footer(text=f"{oldal}/{pages}. oldal • Részletek: /timer allapot • Nullázás: /timer nullaz")
        await interaction.followup.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="torles", description="Óra és minden stat törlése. Csak az indító vagy Manage Server joggal.")
    @app_commands.autocomplete(nev=timer_autocomplete)
    @app_commands.describe(megerosites="Igazra állítva végleg törli az órát és a nullázási előzményeket")
    async def torles(self, interaction: discord.Interaction, nev: str, megerosites: bool = False):
        if not megerosites:
            await interaction.response.send_message(
                "Az óra és minden statisztikája törlődik. Ha biztos vagy benne, add meg: `megerosites:True`.",
                ephemeral=True)
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        can_manage = interaction.permissions.manage_guild
        timer = await self.run_timer(interaction, self.store.delete, interaction.guild_id, interaction.user.id,
                                     nev, can_manage)
        if timer is not None:
            await interaction.followup.send(f"A(z) **{safe_name(timer.name)}** óra és a statjai törölve.",
                                            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: commands.Bot):
    await bot.add_cog(Timers(bot))
