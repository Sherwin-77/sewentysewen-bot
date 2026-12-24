from __future__ import annotations

import hmac
import os
import random
import re
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from games.delve import ID_PATTERN, Fighter, Game
from utils.component import DEFAULT_COMPONENT_COLOR, LayoutPage, TextBlock, populate_layout_container

if TYPE_CHECKING:
    from bot import SewentyBot, SewentyContext

BUTTONS_PER_ROW = 5
# Random at each start, so there is no secret to configure.
ROLL_KEY = os.urandom(32)

MOVE_STYLES: dict[str, discord.ButtonStyle] = {
    "a": discord.ButtonStyle.primary,
    "m": discord.ButtonStyle.danger,
    "s": discord.ButtonStyle.danger,
    "k": discord.ButtonStyle.success,
    "d": discord.ButtonStyle.primary,
    "p": discord.ButtonStyle.success,
}


def make_rng(message_id: int, state: str) -> random.Random:
    """Seed rolls from the message and state, so double-clicking a button can't reroll."""
    return random.Random(hmac.digest(ROLL_KEY, f"{message_id}:{state}".encode(), "sha256"))


# region UI Components


class ActionButton(discord.ui.DynamicItem[discord.ui.Button[Any]], template=ID_PATTERN):
    """Button carrying the whole match in its custom ID, so the bot stores nothing between clicks."""

    def __init__(self, game: Game, move: str) -> None:
        super().__init__(
            discord.ui.Button(
                label=game.label(move),
                style=MOVE_STYLES.get(move, discord.ButtonStyle.secondary),
                disabled=not game.legal(move),
                custom_id=game.custom_id(move),
            )
        )
        self.game = game
        self.move = move

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction[Any],
        item: discord.ui.Item[Any],
        match: re.Match[str],
        /,
    ) -> ActionButton:
        return cls(Game.unpack(match["state"]), match["move"])

    async def interaction_check(self, interaction: discord.Interaction[Any]) -> bool:
        game = self.game
        if interaction.user.id not in {x.uid for x in game.f}:
            message = "This isn't your game."
        elif self.move != "f" and interaction.user.id != game.actor.uid:
            message = "It's not your turn."
        elif not game.legal(self.move):
            message = "You can't do that right now."
        else:
            return True
        await interaction.response.send_message(message, ephemeral=True)
        return False

    async def callback(self, interaction: discord.Interaction[Any]) -> None:
        game = self.game
        if self.move == "x":
            log = f"🏃 {game.f[0].name} escaped from depth {game.depth} with **{game.gold} gold**!"
            view = build_board(game, log, escaped=True)
        else:
            if self.move == "f":
                log = game.forfeit(interaction.user.id)
            else:
                assert interaction.message is not None
                log = game.act(self.move, make_rng(interaction.message.id, game.pack()))
            view = build_board(game, log)
        await interaction.response.edit_message(view=view)


def _accent_color(game: Game, escaped: bool) -> discord.Color | int:
    if escaped:
        return discord.Color.green()
    if not game.over:
        return DEFAULT_COMPONENT_COLOR
    if game.solo:
        return discord.Color.red()
    return discord.Color.dark_grey() if game.picking else discord.Color.green()


def build_board(game: Game, log: str, *, escaped: bool = False) -> discord.ui.LayoutView:
    """Draw the match as a new Components v2 view.

    Every button must be an :class:`ActionButton`: discord.py keeps the view in memory as soon as
    it holds one regular button.
    """
    blocks = [TextBlock(log)]
    if not escaped:
        blocks.extend(map(TextBlock, game.render()))
    page = LayoutPage(
        header="### 🏰 Dungeon run" if game.solo else "### ⚔️ Duel",
        blocks=tuple(blocks),
        accent_color=_accent_color(game, escaped),
    )
    container: discord.ui.Container[Any] = discord.ui.Container()
    populate_layout_container(container, page)

    moves = "" if escaped else game.moves
    if moves:
        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
    for start in range(0, len(moves), BUTTONS_PER_ROW):
        row = moves[start : start + BUTTONS_PER_ROW]
        container.add_item(discord.ui.ActionRow(*(ActionButton(game, move) for move in row)))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    return view


# endregion


# region Cog


class Delve(commands.Cog):
    """Turn-based dungeon runs and duels."""

    def __init__(self, bot: SewentyBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(ActionButton)

    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(ActionButton)

    @commands.hybrid_command(name="delve", description="Start a solo dungeon run.")
    @commands.cooldown(1, 3.0, commands.BucketType.user)
    async def delve(self, ctx: SewentyContext) -> None:
        """Fight deeper into the dungeon and escape before you lose your gold."""
        game = Game([Fighter(ctx.author.id), Fighter(0, 1)])
        await ctx.send(
            view=build_board(game, "The gate creaks open. Pick a weapon to enter."),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.hybrid_command(name="duel", description="Challenge another player to a duel.")
    @app_commands.describe(opponent="The player to challenge.")
    @commands.guild_only()
    @commands.cooldown(1, 3.0, commands.BucketType.user)
    async def duel(self, ctx: SewentyContext, opponent: discord.User) -> None:
        """Challenge another player to a turn-based duel."""
        if opponent.bot or opponent.id == ctx.author.id:
            await ctx.error("Pick another player.")
            return
        # The challenged player acts first, so picking a weapon accepts the duel.
        game = Game([Fighter(opponent.id), Fighter(ctx.author.id)])
        await ctx.send(
            view=build_board(game, f"{ctx.author.mention} challenges {opponent.mention}! Picking a weapon accepts."),
            allowed_mentions=discord.AllowedMentions(users=[opponent]),
        )


# endregion


async def setup(bot: SewentyBot) -> None:
    await bot.add_cog(Delve(bot))
