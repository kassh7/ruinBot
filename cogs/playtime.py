"""Szerverenként bekapcsolható játékidő-napló a Wrappedhez. Csak a bot tulajdonosa kapcsolhatja."""

import asyncio
import logging
import sqlite3

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.playtime import INTERVAL, Playing, PlaytimeStore


log = logging.getLogger(__name__)
OWNER_ONLY = "Ezt csak a bot tulajdonosa használhatja."


def snapshot(guilds, enabled):
    """Aki most épp játszik a bekapcsolt szervereken. Több közös szerveren mindegyikben külön számít."""
    result = []
    for guild in guilds:
        if guild.id not in enabled:
            continue
        for member in guild.members:
            if member.bot:
                continue
            for activity in member.activities:
                name = (getattr(activity, "name", None) or "").strip()
                if activity.type != discord.ActivityType.playing or not name:
                    continue
                start = getattr(activity, "start", None)
                result.append(Playing(guild.id, member.id, name, getattr(activity, "application_id", None),
                                      start.timestamp() if start else None))
    return result


@app_commands.guild_only()
@app_commands.default_permissions()
class Playtime(commands.GroupCog, group_name="jatekido",
               group_description="Játékidő-napló a Wrappedhez (csak bottulajdonos)."):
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
            enabled = await asyncio.to_thread(self.store.enabled_guilds)
            if not enabled:
                return
            playing = snapshot(self.bot.guilds, enabled)
            await asyncio.to_thread(self.store.record_snapshot, playing)
        except Exception:
            log.exception("Elakadt a játékidő-mérés")

    @track.before_loop
    async def before_track(self):
        await self.bot.wait_until_ready()

    async def owner_call(self, interaction, operation, *args):
        """Tulajdonos-ellenőrzés + DB-hívás; None, ha már válaszoltunk hibával."""
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message(OWNER_ONLY, ephemeral=True)
            return None
        try:
            return await asyncio.to_thread(operation, *args)
        except (sqlite3.Error, OSError):
            log.exception("A játékidő adatbázisa nem elérhető")
            await interaction.response.send_message("Elakadt a napló. Próbáld újra később.", ephemeral=True)
            return None

    @app_commands.command(name="bekapcs", description="Játékidő-mérés bekapcsolása ezen a szerveren.")
    async def enable(self, interaction: discord.Interaction):
        result = await self.owner_call(interaction, self.store.enable, interaction.guild_id, interaction.user.id)
        if result is None:
            return
        text = ("Bekapcsolva. Mostantól 5 percenként feljegyzem, ki mivel játszik ezen a szerveren."
                if result else "Ezen a szerveren már eddig is ment a mérés.")
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(name="kikapcs", description="Játékidő-mérés leállítása ezen a szerveren (az eddigi adat megmarad).")
    async def disable(self, interaction: discord.Interaction):
        result = await self.owner_call(interaction, self.store.disable, interaction.guild_id)
        if result is None:
            return
        text = ("Leállítva. A futó menetek lezárultak, az eddigi adat megmaradt."
                if result else "Ezen a szerveren nem is ment a mérés.")
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(name="allapot", description="Megy-e a játékidő-mérés ezen a szerveren?")
    async def status(self, interaction: discord.Interaction):
        result = await self.owner_call(interaction, self.store.status, interaction.guild_id)
        if result is None:
            return
        row, total, running = result
        if row:
            text = f"Bekapcsolva <t:{int(row['enabled_at'])}:F> óta (<@{row['enabled_by']}>)."
        else:
            text = "Kikapcsolva."
        text += f"\nEddig {total} menet, most {running} fut."
        await interaction.response.send_message(text, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Playtime(bot))
