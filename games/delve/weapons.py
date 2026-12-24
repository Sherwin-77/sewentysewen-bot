from __future__ import annotations

from random import Random
from typing import TYPE_CHECKING, NamedTuple

from .effects import BLEED, EFFECTS, EXPOSED, STRONG, WARD, WEAK

if TYPE_CHECKING:
    from .game import Fighter, Game

HERO_HP = 24


# region Passives


class Passive:
    """Weapon passive. Each hook is called by the engine at a fixed point of a turn."""

    text = ""

    def attack(self, game: Game, me: Fighter, foe: Fighter, damage: int, ranged: bool, rng: Random) -> int:
        """Change the damage ``me`` is about to deal."""
        return damage

    def defend(self, game: Game, me: Fighter, foe: Fighter, damage: int, rng: Random) -> int:
        """Change the damage ``me`` is about to take, before guard."""
        return damage

    def hit(self, game: Game, me: Fighter, foe: Fighter, damage: int) -> str:
        """React after ``me`` dealt damage."""
        return ""

    def after_attack(self, game: Game, me: Fighter, foe: Fighter) -> str:
        """React after ``me`` attacked, even for no damage, while the foe is still standing."""
        return ""


class Archery(Passive):
    text = "+1 ranged damage from 3 steps"

    def attack(self, game, me, foe, damage, ranged, rng):
        return damage + 1 if ranged and game.dist >= 3 else damage


class Dodge(Passive):
    text = "30% dodge chance, +5% per momentum"

    def defend(self, game, me, foe, damage, rng):
        return 0 if rng.random() < 0.30 + 0.05 * me.momentum else damage


class Lifesteal(Passive):
    text = "heal half the damage you deal (max 2)"

    def hit(self, game, me, foe, damage):
        heal = min(HERO_HP - me.hp, damage // 2, 2)
        me.hp += heal
        return f" 🩸 +{heal} HP" if heal else ""


class Crack(Passive):
    text = "after the first hit, later hits deal +1"

    def attack(self, game, me, foe, damage, ranged, rng):
        return damage + me.stack

    def hit(self, game, me, foe, damage):
        if me.stack:
            return ""
        me.stack = 1
        return " 🛠️ Cracked!"


class Drain(Passive):
    text = "each attack burns 1 HP through guard, and heals you 1 while your HP is lower"

    def after_attack(self, game, me, foe):
        drains = me.hp < foe.hp
        foe.hp -= 1
        if not drains:
            return " ☢️ Burns 1 HP"
        me.hp += 1
        return " ☢️ Drains 1 HP"


class Thicc(Passive):
    text = "take 1 less damage, or 3 less below half HP"

    def defend(self, game, me, foe, damage, rng):
        return damage - (3 if me.hp * 2 < HERO_HP else 1)


class Explosion(Passive):
    text = "every 4th attack explodes for 4 damage that ignores guard"

    def after_attack(self, game, me, foe):
        me.stack += 1
        if me.stack < 4:
            return f" 💣 {4 - me.stack}..."
        me.stack = 0
        foe.hp = max(0, foe.hp - 4)
        return f" 💥 Explosion hits {foe.name} for 4!"


class Lucc(Passive):
    text = "each attack gets -2 to +5 damage"

    def attack(self, game, me, foe, damage, ranged, rng):
        return damage + rng.randint(-2, 5)


class Motivesien(Passive):
    text = "+2 damage while your HP is lower"

    def attack(self, game, me, foe, damage, ranged, rng):
        return damage + 2 if me.hp < foe.hp else damage


# endregion


# region Weapons


class Skill(NamedTuple):
    """An attack that also applies an effect. Shared rules are in ``Game.play``."""

    name: str
    effect: int | None  # None = a random debuff
    turns: int
    bonus: int = 0  # added to the weapon's damage
    own: bool = False  # the effect goes to the user instead of the foe
    ranged: bool = False  # can also be used at shooting range

    def describe(self) -> str:
        text = "shoot or hit" if self.ranged else "hit"
        if self.bonus:
            text += f" for {abs(self.bonus)} {'more' if self.bonus > 0 else 'less'}"
        effect = "a random debuff" if self.effect is None else str(EFFECTS[self.effect])
        turns = f"{self.turns} turn{'' if self.turns == 1 else 's'}"
        return f"**{self.name}**: {text}, {'you get' if self.own else 'foe gets'} {effect} for {turns}"


class Inflict(NamedTuple):
    """Effect a monster's weapon may leave when it deals damage."""

    effect: int
    turns: int
    chance: int  # in %


class Weapon(NamedTuple):
    name: str
    melee: int
    passive: Passive = Passive()
    reach: int = 0  # farthest distance for melee
    shot: int = 0  # 0 = melee only
    range: int = 0
    push: int = 0  # knockback when hitting with 2+ momentum
    skill: Skill | None = None
    inflict: Inflict | None = None

    def describe(self) -> str:
        text = f"**{self.name}**: melee {self.melee}"
        if self.shot:
            text += f", ranged {self.shot} (up to {self.range} step{'' if self.range == 1 else 's'})"
        text += f". {self.passive.text}"
        return f"{text}\n-# ✨ {self.skill.describe()}" if self.skill else text


# Button IDs store positions in this list: see ID_PREFIX in game.py before reordering it.
WEAPONS: list[Weapon] = [
    Weapon("None", 0),  # not picked yet
    Weapon("🏹 Bow", 5, Archery(), shot=3, range=3, skill=Skill("Mark", EXPOSED, 3, -1, ranged=True)),
    Weapon("🗡️ Dagger", 5, Dodge(), skill=Skill("Poison", BLEED, 3)),
    Weapon("🪓 Axe", 5, Lifesteal(), skill=Skill("Cripple", WEAK, 2)),
    Weapon("⛏️ Pickaxe", 6, Crack(), skill=Skill("Sunder", EXPOSED, 3)),
    Weapon("🪄 Wand", 4, Drain(), shot=2, range=2, skill=Skill("Hex", WEAK, 2, ranged=True)),
    Weapon("🚪 Door", 4, Thicc(), skill=Skill("Barricade", WARD, 2, own=True)),
    Weapon("💣 Bomb", 5, Explosion(), shot=3, range=1, skill=Skill("Ignite", BLEED, 5, ranged=True)),
    Weapon("🎲 Dice", 5, Lucc(), skill=Skill("Gamble", None, 3, 1)),
    Weapon("📢 Loudspeaker", 5, Motivesien(), skill=Skill("Hype", STRONG, 2, 1, own=True)),
    # monsters only
    Weapon("Slam", 3, reach=1, inflict=Inflict(WEAK, 2, 30)),
    Weapon("Shortbow", 3, shot=3, range=3),
    Weapon("Rusty spear", 4, reach=1, inflict=Inflict(BLEED, 3, 40)),
    Weapon("Stone fists", 5, push=1, inflict=Inflict(EXPOSED, 3, 40)),
    Weapon("Dragonfire", 6, shot=3, range=3, inflict=Inflict(BLEED, 3, 50)),
]
PLAYER_WEAPONS = range(1, 10)

# endregion
