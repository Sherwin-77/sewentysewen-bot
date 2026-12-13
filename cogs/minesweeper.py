from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional

import discord
from discord import app_commands
from discord.ext import commands

from games.minesweeper import (
    GRID_SIZE,
    MAX_MINES,
    MIN_MINES,
    Cell,
    Difficulty,
    GameStatus,
    MinesweeperGame,
    resolve_mine_count,
)
from utils.logger import get_logger

if TYPE_CHECKING:
    from bot import SewentyBot, SewentyContext

# Braille blank ensures Discord accepts empty square labels without trimming whitespace.
BLANK_LABEL = "\u2800"
DEFAULT_GAME_TIMEOUT = 300.0


# region UI Components


class TileButton(discord.ui.Button["MinesweeperView"]):
    """Grid button representing a single tile on the 5x5 Minesweeper board."""

    def __init__(self, row_idx: int, col_idx: int) -> None:
        super().__init__(
            style=discord.ButtonStyle.primary,
            label=BLANK_LABEL,
            custom_id=f"ms_tile_{row_idx}_{col_idx}",
        )
        self.row_idx = row_idx
        self.col_idx = col_idx

    async def callback(self, interaction: discord.Interaction[Any]) -> None:
        if self.view is not None:
            await self.view.handle_tile_click(interaction, self.row_idx, self.col_idx)


class ControlButton(discord.ui.Button["MinesweeperView"]):
    """Action button in the bottom control bar delegating to a view handler."""

    def __init__(
        self,
        *,
        label: str,
        emoji: str,
        style: discord.ButtonStyle,
        custom_id: str,
        handler: Callable[[discord.Interaction[Any]], Awaitable[None]],
    ) -> None:
        super().__init__(
            label=label,
            emoji=emoji,
            style=style,
            custom_id=custom_id,
        )
        self._handler = handler

    async def callback(self, interaction: discord.Interaction[Any]) -> None:
        await self._handler(interaction)


class MinesweeperView(discord.ui.LayoutView):
    """Interactive Discord Components v2 LayoutView for 5x5 Minesweeper."""

    def __init__(
        self,
        *,
        author_id: int,
        difficulty: Difficulty = "normal",
        explicit_mines: int | None = None,
        multiplayer: bool = False,
        timeout: float | None = DEFAULT_GAME_TIMEOUT,
    ) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.difficulty: Difficulty = difficulty
        self.explicit_mines: int | None = explicit_mines
        self.multiplayer = multiplayer
        self.flag_mode: bool = False
        self.message: discord.Message | None = None
        self._closed_status: str | None = None
        self._lock = asyncio.Lock()

        initial_mines = resolve_mine_count(difficulty, explicit_mines)
        self.game = MinesweeperGame(mine_count=initial_mines, difficulty=difficulty)

        self.status_display = discord.ui.TextDisplay("")
        self.tile_buttons: list[list[TileButton]] = [
            [TileButton(r, c) for c in range(GRID_SIZE)] for r in range(GRID_SIZE)
        ]
        grid_rows = [discord.ui.ActionRow(*row) for row in self.tile_buttons]

        self.flag_button = ControlButton(
            label="Mode: Reveal",
            emoji="🔍",
            style=discord.ButtonStyle.secondary,
            custom_id="ms_ctrl_flag",
            handler=self._on_toggle_flag_mode,
        )
        self.new_game_button = ControlButton(
            label="New Game",
            emoji="🔄",
            style=discord.ButtonStyle.success,
            custom_id="ms_ctrl_new",
            handler=self._on_new_game,
        )
        self.quit_button = ControlButton(
            label="Quit",
            emoji="⏹️",
            style=discord.ButtonStyle.secondary,
            custom_id="ms_ctrl_quit",
            handler=self._on_quit,
        )
        control_row = discord.ui.ActionRow(
            self.flag_button,
            self.new_game_button,
            self.quit_button,
        )

        self.container = discord.ui.Container(
            self.status_display,
            discord.ui.Separator(spacing=discord.SeparatorSpacing.small),
            *grid_rows,
            discord.ui.Separator(spacing=discord.SeparatorSpacing.small),
            control_row,
            accent_color=discord.Color.blurple(),
        )
        self.add_item(self.container)
        self._sync_ui()

    def _difficulty_label(self) -> str:
        if self.explicit_mines is not None:
            return f"Custom ({self.game.mine_count} mines)"
        return f"{self.difficulty.title()} ({self.game.mine_count} mines)"

    def _build_header_text(self) -> str:
        mode_text = "🚩 **Flag**" if self.flag_mode else "🔍 **Reveal**"
        players_text = "Anyone (Multiplayer)" if self.multiplayer else f"<@{self.author_id}>"
        lines = [
            f"### 💣 Minesweeper (5×5) — {self._difficulty_label()}",
            (
                f"Flags: **{self.game.flag_count}/{self.game.mine_count}** • "
                f"Safe left: **{self.game.safe_remaining}** • "
                f"Moves: **{self.game.moves}**"
            ),
            f"Mode: {mode_text} • Player: {players_text}",
        ]

        if self._closed_status is not None:
            lines.append(self._closed_status)
        elif self.game.status is GameStatus.READY:
            lines.append("Click any tile to start — your first click is always safe!")
        elif self.game.status is GameStatus.WON:
            lines.append(f"🎉 **You win!** Cleared the board in **{self.game.moves}** move(s).")
        elif self.game.status is GameStatus.LOST:
            if self.game.triggered_mine is not None:
                r, c = self.game.triggered_mine
                lines.append(f"💥 **Boom!** You hit a mine at row **{r + 1}**, column **{c + 1}**.")
            else:
                lines.append("💥 **Boom!** You hit a mine.")

        return "\n".join(lines)

    @staticmethod
    def _apply_cell_style(button: TileButton, cell: Cell, game: MinesweeperGame) -> None:
        if game.status is GameStatus.LOST:
            button.disabled = True
            if game.triggered_mine == (cell.row, cell.col):
                button.style = discord.ButtonStyle.danger
                button.label = None
                button.emoji = "💥"
            elif cell.is_mine and cell.is_flagged:
                button.style = discord.ButtonStyle.success
                button.label = None
                button.emoji = "🚩"
            elif cell.is_mine:
                button.style = discord.ButtonStyle.danger
                button.label = None
                button.emoji = "💣"
            elif cell.is_flagged:
                button.style = discord.ButtonStyle.secondary
                button.label = None
                button.emoji = "❌"
            else:
                button.style = discord.ButtonStyle.secondary
                button.label = str(cell.adjacent_mines) if cell.adjacent_mines > 0 else BLANK_LABEL
                button.emoji = None
            return

        if game.status is GameStatus.WON:
            button.disabled = True
            if cell.is_mine:
                button.style = discord.ButtonStyle.success
                button.label = None
                button.emoji = "🚩"
            else:
                button.style = discord.ButtonStyle.secondary
                button.label = str(cell.adjacent_mines) if cell.adjacent_mines > 0 else BLANK_LABEL
                button.emoji = None
            return

        if cell.is_revealed:
            button.disabled = True
            button.style = discord.ButtonStyle.secondary
            button.label = str(cell.adjacent_mines) if cell.adjacent_mines > 0 else BLANK_LABEL
            button.emoji = None
        elif cell.is_flagged:
            button.disabled = False
            button.style = discord.ButtonStyle.secondary
            button.label = None
            button.emoji = "🚩"
        else:
            button.disabled = False
            button.style = discord.ButtonStyle.primary
            button.label = BLANK_LABEL
            button.emoji = None

    def _sync_ui(self, *, disable_all: bool = False) -> None:
        if self._closed_status is not None:
            self.container.accent_color = discord.Color.dark_grey()
        elif self.game.status is GameStatus.WON:
            self.container.accent_color = discord.Color.green()
        elif self.game.status is GameStatus.LOST:
            self.container.accent_color = discord.Color.red()
        else:
            self.container.accent_color = discord.Color.blurple()

        self.status_display.content = self._build_header_text()

        for r in range(GRID_SIZE):
            for c in range(GRID_SIZE):
                btn = self.tile_buttons[r][c]
                self._apply_cell_style(btn, self.game.grid[r][c], self.game)
                if disable_all:
                    btn.disabled = True

        if self.flag_mode:
            self.flag_button.label = "Mode: Flag"
            self.flag_button.emoji = "🚩"
            self.flag_button.style = discord.ButtonStyle.danger
        else:
            self.flag_button.label = "Mode: Reveal"
            self.flag_button.emoji = "🔍"
            self.flag_button.style = discord.ButtonStyle.secondary

        self.flag_button.disabled = disable_all or self.game.is_over
        self.new_game_button.disabled = disable_all
        self.quit_button.disabled = disable_all or self.game.is_over

    async def interaction_check(self, interaction: discord.Interaction[Any]) -> bool:
        if self.multiplayer or interaction.user.id == self.author_id:
            return True

        await interaction.response.send_message(
            "Only the game host can use these controls.",
            ephemeral=True,
        )
        return False

    async def handle_tile_click(
        self,
        interaction: discord.Interaction[Any],
        row: int,
        col: int,
    ) -> None:
        async with self._lock:
            if self.game.is_over or self._closed_status is not None:
                await interaction.response.defer()
                return

            cell = self.game.grid[row][col]
            if self.flag_mode:
                changed = self.game.toggle_flag(row, col)
            else:
                if cell.is_flagged:
                    await interaction.response.send_message(
                        "That tile is flagged. Switch to **Flag Mode** to remove the flag first.",
                        ephemeral=True,
                    )
                    return
                changed = self.game.reveal(row, col)

            if not changed:
                await interaction.response.defer()
                return

            self._sync_ui()
            await interaction.response.edit_message(view=self)

    async def _on_toggle_flag_mode(self, interaction: discord.Interaction[Any]) -> None:
        async with self._lock:
            if self.game.is_over or self._closed_status is not None:
                await interaction.response.defer()
                return

            self.flag_mode = not self.flag_mode
            self._sync_ui()
            await interaction.response.edit_message(view=self)

    async def _on_new_game(self, interaction: discord.Interaction[Any]) -> None:
        async with self._lock:
            if self._closed_status is not None:
                await interaction.response.defer()
                return

            next_mines = resolve_mine_count(self.difficulty, self.explicit_mines)
            self.game.reset(mine_count=next_mines)
            self.flag_mode = False
            self._sync_ui()
            await interaction.response.edit_message(view=self)

    async def _on_quit(self, interaction: discord.Interaction[Any]) -> None:
        async with self._lock:
            if self._closed_status is not None:
                await interaction.response.defer()
                return

            self._closed_status = f"⏹️ Game ended by {interaction.user.mention}."
            self.stop()
            self._sync_ui(disable_all=True)
            await interaction.response.edit_message(view=self)

    async def on_timeout(self) -> None:
        async with self._lock:
            if self._closed_status is None and not self.game.is_over:
                self._closed_status = "⏱️ Game timed out due to inactivity."
            self._sync_ui(disable_all=True)

            if self.message is not None:
                try:
                    await self.message.edit(view=self)
                except discord.HTTPException:
                    pass


# endregion


# region Cog


class Minesweeper(commands.Cog):
    """Interactive 5x5 Minesweeper minigame."""

    def __init__(self, bot: SewentyBot) -> None:
        self.bot = bot
        self.logger = get_logger("cogs.minesweeper")

    @commands.hybrid_command(
        name="minesweeper",
        aliases=["ms", "mine"],
        description="Play a 5x5 interactive Minesweeper game.",
    )
    @app_commands.describe(
        difficulty="Mine density preset (easy: 7, normal: 9, hard: 12, random: 7-12).",
        mines=f"Optional exact mine count ({MIN_MINES}-{MAX_MINES}); overrides difficulty.",
        multiplayer="Allow anyone in the channel to click tiles on this board.",
    )
    @commands.cooldown(1, 3.0, commands.BucketType.user)
    async def minesweeper(
        self,
        ctx: SewentyContext,
        difficulty: Difficulty = "normal",
        mines: Optional[commands.Range[int, MIN_MINES, MAX_MINES]] = None,
        multiplayer: bool = False,
    ) -> None:
        """Start an interactive 5x5 Minesweeper board with 30-50% mines."""
        view = MinesweeperView(
            author_id=ctx.author.id,
            difficulty=difficulty,
            explicit_mines=mines,
            multiplayer=multiplayer,
        )
        view.message = await ctx.send(view=view)


# endregion


async def setup(bot: SewentyBot) -> None:
    await bot.add_cog(Minesweeper(bot))
