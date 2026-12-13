from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
import random
from typing import Literal

# region Constants & Types

GRID_SIZE = 5
TOTAL_CELLS = GRID_SIZE * GRID_SIZE

# 3-8 mines corresponds to ~12%-32% of the 25-tile grid.
MIN_MINES = 3
MAX_MINES = 8

Difficulty = Literal["easy", "normal", "hard", "random"]

DIFFICULTY_MINES: dict[str, int] = {
    "easy": 3,
    "normal": 5,
    "hard": 8,
}


def resolve_mine_count(difficulty: Difficulty = "normal", mines: int | None = None) -> int:
    """Resolve the mine count from an explicit override or difficulty preset."""
    if mines is not None:
        if not (MIN_MINES <= mines <= MAX_MINES):
            raise ValueError(f"Mine count must be between {MIN_MINES} and {MAX_MINES}.")
        return mines

    if difficulty == "random":
        return random.randint(MIN_MINES, MAX_MINES)

    if difficulty in DIFFICULTY_MINES:
        return DIFFICULTY_MINES[difficulty]

    raise ValueError(f"Unsupported difficulty: {difficulty!r}")


# endregion


# region Models & Engine


class GameStatus(Enum):
    """Lifecycle states of a Minesweeper match."""

    READY = "ready"
    PLAYING = "playing"
    WON = "won"
    LOST = "lost"


@dataclass(slots=True)
class Cell:
    """Single tile on the 5x5 Minesweeper board."""

    row: int
    col: int
    is_mine: bool = False
    is_revealed: bool = False
    is_flagged: bool = False
    adjacent_mines: int = 0


class MinesweeperGame:
    """Pure 5x5 Minesweeper game state and rule engine."""

    def __init__(self, *, mine_count: int = 9, difficulty: Difficulty = "normal") -> None:
        if not (1 <= mine_count < TOTAL_CELLS):
            raise ValueError(f"Mine count must be between 1 and {TOTAL_CELLS - 1}.")

        self.size: int = GRID_SIZE
        self.difficulty: Difficulty = difficulty
        self.mine_count: int = mine_count
        self.status: GameStatus = GameStatus.READY
        self.moves: int = 0
        self.triggered_mine: tuple[int, int] | None = None
        self.grid: list[list[Cell]] = self._create_empty_grid()

    def _create_empty_grid(self) -> list[list[Cell]]:
        return [[Cell(row=r, col=c) for c in range(self.size)] for r in range(self.size)]

    def _in_bounds(self, row: int, col: int) -> bool:
        return 0 <= row < self.size and 0 <= col < self.size

    def _neighbors(self, row: int, col: int) -> list[Cell]:
        neighbors: list[Cell] = []
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                nr, nc = row + dr, col + dc
                if self._in_bounds(nr, nc):
                    neighbors.append(self.grid[nr][nc])
        return neighbors

    @property
    def is_over(self) -> bool:
        return self.status in (GameStatus.WON, GameStatus.LOST)

    @property
    def flag_count(self) -> int:
        return sum(1 for row in self.grid for cell in row if cell.is_flagged)

    @property
    def revealed_safe_count(self) -> int:
        return sum(1 for row in self.grid for cell in row if cell.is_revealed and not cell.is_mine)

    @property
    def safe_remaining(self) -> int:
        return (TOTAL_CELLS - self.mine_count) - self.revealed_safe_count

    def _place_mines(self, safe_row: int, safe_col: int) -> None:
        """Place mines after the first reveal, keeping the opening neighborhood safe when possible."""
        safe_zone = {(safe_row, safe_col)} | {(n.row, n.col) for n in self._neighbors(safe_row, safe_col)}
        # On a 5x5 board with <= 16 mines, excluding the 3x3 neighborhood guarantees a 0-tile opening.
        excluded = safe_zone if (TOTAL_CELLS - len(safe_zone)) >= self.mine_count else {(safe_row, safe_col)}

        candidates = [
            (r, c)
            for r in range(self.size)
            for c in range(self.size)
            if (r, c) not in excluded
        ]
        for r, c in random.sample(candidates, self.mine_count):
            self.grid[r][c].is_mine = True

        for r in range(self.size):
            for c in range(self.size):
                cell = self.grid[r][c]
                if not cell.is_mine:
                    cell.adjacent_mines = sum(1 for n in self._neighbors(r, c) if n.is_mine)

    def reveal(self, row: int, col: int) -> bool:
        """Reveal a tile and flood-fill empty neighbors. Returns True if state changed."""
        if not self._in_bounds(row, col) or self.is_over:
            return False

        cell = self.grid[row][col]
        if cell.is_revealed or cell.is_flagged:
            return False

        if self.status is GameStatus.READY:
            self._place_mines(row, col)
            self.status = GameStatus.PLAYING

        self.moves += 1

        if cell.is_mine:
            cell.is_revealed = True
            self.triggered_mine = (row, col)
            self.status = GameStatus.LOST
            return True

        queue: deque[Cell] = deque([cell])
        while queue:
            current = queue.popleft()
            if current.is_revealed or current.is_flagged or current.is_mine:
                continue

            current.is_revealed = True
            if current.adjacent_mines == 0:
                for neighbor in self._neighbors(current.row, current.col):
                    if not neighbor.is_revealed and not neighbor.is_flagged and not neighbor.is_mine:
                        queue.append(neighbor)

        if self.safe_remaining == 0:
            self.status = GameStatus.WON
            for grid_row in self.grid:
                for grid_cell in grid_row:
                    if grid_cell.is_mine:
                        grid_cell.is_flagged = True

        return True

    def toggle_flag(self, row: int, col: int) -> bool:
        """Toggle a flag on an unrevealed tile. Returns True if state changed."""
        if not self._in_bounds(row, col) or self.is_over:
            return False

        cell = self.grid[row][col]
        if cell.is_revealed:
            return False

        cell.is_flagged = not cell.is_flagged
        return True

    def reset(self, *, mine_count: int | None = None) -> None:
        """Reset the board to a fresh READY state."""
        if mine_count is not None:
            if not (1 <= mine_count < TOTAL_CELLS):
                raise ValueError(f"Mine count must be between 1 and {TOTAL_CELLS - 1}.")
            self.mine_count = mine_count

        self.status = GameStatus.READY
        self.moves = 0
        self.triggered_mine = None
        self.grid = self._create_empty_grid()


# endregion
