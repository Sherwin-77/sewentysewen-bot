from __future__ import annotations

from typing import NamedTuple


class Effect(NamedTuple):
    icon: str
    name: str
    text: str

    def __str__(self) -> str:
        return f"{self.icon} {self.name}"


# Button IDs store one timer per position: see ID_PREFIX in game.py before reordering this list.
EFFECTS: list[Effect] = [
    Effect("🩸", "Bleed", "lose 1 HP after acting"),
    Effect("💢", "Weak", "attacks deal 2 less"),
    Effect("💔", "Exposed", "take 2 more from attacks"),
    Effect("💪", "Strong", "attacks deal 2 more"),
    Effect("🧱", "Ward", "take 2 less from attacks"),
]
BLEED, WEAK, EXPOSED, STRONG, WARD = range(len(EFFECTS))
DEBUFFS = (BLEED, WEAK, EXPOSED)

RECHARGE = len(EFFECTS)  # the skill cooldown is stored as one more timer
TIMERS = len(EFFECTS) + 1
TIMER_BITS = 3
MAX_TURNS = (1 << TIMER_BITS) - 1


# Timers are packed into one whole number, so they fit in a button ID and copying a fighter copies them.


def turns_left(timers: int, i: int) -> int:
    return timers >> i * TIMER_BITS & MAX_TURNS


def start_timer(timers: int, i: int, turns: int) -> int:
    """Set a timer, unless it already runs for longer. Effects refresh, they never stack."""
    if turns > MAX_TURNS:
        raise ValueError(f"Timers hold at most {MAX_TURNS} turns")
    return timers + (max(0, turns - turns_left(timers, i)) << i * TIMER_BITS)


def tick_timers(timers: int) -> int:
    """Take one turn off every running timer."""
    return timers - sum(1 << i * TIMER_BITS for i in range(TIMERS) if turns_left(timers, i))
