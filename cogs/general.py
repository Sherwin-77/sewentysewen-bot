from __future__ import annotations

import platform
import time
from typing import TYPE_CHECKING

import discord
from discord.ext import commands

if TYPE_CHECKING:
    from bot import SewentyBot, SewentyContext

MAX_PREFIX_LENGTH = 16


class General(commands.Cog):
    """Core utility and configuration commands."""

    def __init__(self, bot: SewentyBot) -> None:
        self.bot = bot

    @commands.hybrid_command(name="ping", description="Check the bot's gateway and response latency.")
    @commands.cooldown(1, 3.0, commands.BucketType.user)
    async def ping(self, ctx: SewentyContext) -> None:
        """Show WebSocket heartbeat latency and message roundtrip time."""
        ws_ms = round(self.bot.latency * 1000)
        start = time.perf_counter()
        embed = ctx.make_embed(title="Pong!", description=f"Gateway latency: **{ws_ms}ms**")
        msg = await ctx.send(embed=embed)
        roundtrip_ms = round((time.perf_counter() - start) * 1000)

        embed.description = f"Gateway latency: **{ws_ms}ms**\nResponse latency: **{roundtrip_ms}ms**"
        await msg.edit(embed=embed)

    @commands.hybrid_command(name="stat", aliases=["info"], description="Show bot information and uptime.")
    @commands.cooldown(1, 5.0, commands.BucketType.user)
    async def stat(self, ctx: SewentyContext) -> None:
        """Display runtime statistics, versions, and active prefixes."""
        prefixes = await self.bot.get_display_prefixes(ctx.message)
        uptime_ts = discord.utils.format_dt(self.bot.start_time, style="R")

        embed = ctx.make_embed(title=f"Stat {self.bot.user.display_name if self.bot.user else 'SewentyBot'}")
        embed.add_field(name="Uptime", value=f"Since {uptime_ts}", inline=True)
        embed.add_field(name="Guilds", value=str(len(self.bot.guilds)), inline=True)
        embed.add_field(name="Latency", value=f"{round(self.bot.latency * 1000)}ms", inline=True)
        embed.add_field(name="Prefixes", value=", ".join(f"`{p}`" for p in prefixes), inline=True)
        embed.add_field(name="discord.py", value=discord.__version__, inline=True)
        embed.add_field(name="Python", value=platform.python_version(), inline=True)
        await ctx.send(embed=embed)


async def setup(bot: SewentyBot) -> None:
    await bot.add_cog(General(bot))
