from __future__ import annotations

from random import Random
from typing import TYPE_CHECKING, NamedTuple

from .effects import BLEED, DEBUFFS, EFFECTS, EXPOSED, STRONG, WARD, WEAK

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

    def status(self, game: Game) -> str:
        """Text for the fighter's line on the board, for passives that are only on at times."""
        return ""


class Archery(Passive):
    text = "+1 ranged damage from 3 steps"

    def attack(self, game, me, foe, damage, ranged, rng):
        return damage + 1 if ranged and game.dist >= 3 else damage


class Dodge(Passive):
    text = "26% dodge chance, +5% per momentum"

    def defend(self, game, me, foe, damage, rng):
        return 0 if rng.random() < 0.26 + 0.05 * me.momentum else damage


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


class Precision(Passive):
    text = "5% chance to deal double damage, +5% each round, otherwise 1 less"

    def attack(self, game, me, foe, damage, ranged, rng):
        return damage * 2 if rng.randrange(100) < 5 * game.round else damage - 1


class Radar(Passive):
    text = "take a third less attack damage on odd rounds (📡)"

    def defend(self, game, me, foe, damage, rng):
        return damage - (damage + 1) // 3 if game.round % 2 else damage  # rounds the cut to the nearest number

    def status(self, game):
        return "📡 Radar on" if game.round % 2 else ""


class Fataliti(Passive):
    text = (
        "30% chance (45% while your HP is lower) for Fataliti: +3 damage, "
        f"foe gets {EFFECTS[EXPOSED]} for 2 turns and you for 1. "
        f"Otherwise -2 damage, and you get {EFFECTS[WARD]} for 1 turn"
    )

    # ``me.stack`` is 1 while an attack triggers Fataliti. Grand Finale sets it in advance.
    def attack(self, game, me, foe, damage, ranged, rng):
        if not me.stack and rng.randrange(100) < (45 if me.hp < foe.hp else 30):
            me.stack = 1
        return damage + 3 if me.stack else damage - 2

    def hit(self, game, me, foe, damage):
        if not me.stack:
            return ""
        return " 🧨 Fataliti!" + (foe.give(EXPOSED, 2) if foe.hp else "")

    def after_attack(self, game, me, foe):
        # 2 turns, because this turn's tick takes one off right away.
        effect = EXPOSED if me.stack else WARD
        me.stack = 0
        return f" {me.name} gets{me.give(effect, 2)}"


# endregion


# region Weapons


class Skill(NamedTuple):
    """An attack that also applies an effect. Shared rules are in ``Game.play``."""

    name: str
    effect: int | None  # None = a random debuff
    turns: int  # 0 = no effect
    bonus: int = 0  # added to the weapon's damage
    own: bool = False  # the effect goes to the user instead of the foe
    ranged: bool = False  # can also be used at shooting range
    prime: bool = False  # sets the user's ``stack`` to 1 first, so that Fataliti always triggers

    def describe(self) -> str:
        text = "shoot or hit" if self.ranged else "hit"
        if self.bonus:
            text += f" for {abs(self.bonus)} {'more' if self.bonus > 0 else 'less'}"
        if self.prime:
            text += ", always triggers Fataliti"
        if not self.turns:
            return f"**{self.name}**: {text}"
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
    delve: int = 0  # extra damage in dungeon runs only, to balance them apart from duels

    @property
    def title(self) -> str:
        """Name without the icon."""
        return self.name.split(" ", 1)[-1]

    @property
    def stats(self) -> str:
        text = f"Melee {self.melee}"
        if self.shot:
            text += f", ranged {self.shot} (up to {self.range} step{'' if self.range == 1 else 's'})"
        return text

    def describe(self) -> list[str]:
        """Full description in Discord markdown, split into sections: lore, then rules."""
        lines = [f"⚔️ {self.stats}"]
        if self.delve:
            lines.append(f"🏰 +{self.delve} damage in dungeons")
        lines.append(f"🌀 **Passive**: {self.passive.text}")
        if self.skill:
            lines.append(f"✨ {self.skill.describe()}")
        text = "\n".join(lines)
        # Also explain every effect the weapon can cause.
        random_debuff = self.skill and self.skill.turns and self.skill.effect is None
        for i, effect in enumerate(EFFECTS):
            if str(effect) in text or (random_debuff and i in DEBUFFS):
                text += f"\n-# {effect}: {effect.text}"
        return [f"> *{LORE[self.title]}*", text] if self.title in LORE else [text]


# Button IDs store positions in this list: see ID_PREFIX in game.py before reordering it.
WEAPONS: list[Weapon] = [
    Weapon("None", 0),  # not picked yet
    Weapon("🏹 Bow", 5, Archery(), shot=3, range=3, skill=Skill("Mark Berg", EXPOSED, 3, -1, ranged=True)),
    Weapon("🗡️ Dagger", 5, Dodge(), skill=Skill("Backstack", BLEED, 3)),
    Weapon("🪓 Axe", 5, Lifesteal(), skill=Skill("Mangaxe", WEAK, 2)),
    Weapon("⛏️ Pickaxe", 6, Crack(), skill=Skill("Pixiv", EXPOSED, 3), delve=1),
    Weapon("🪄 Wand", 4, Drain(), shot=2, range=2, skill=Skill("Abrakabruh", WEAK, 2, ranged=True)),
    Weapon("🚪 Door", 4, Thicc(), skill=Skill("Closed", WARD, 2, own=True)),
    Weapon("💣 Bomb", 5, Explosion(), shot=3, range=1, skill=Skill("Kabum", BLEED, 5, ranged=True), delve=1),
    Weapon("🎲 Dice", 5, Lucc(), skill=Skill("Gamblecore", None, 3, 1), delve=1),
    Weapon("📢 Loudspeaker", 5, Motivesien(), skill=Skill("Yap", STRONG, 2, 1, own=True), delve=1),
    Weapon("🔫 Gun", 4, Precision(), shot=4, range=2, skill=Skill("Aimbot", STRONG, 2, -1, own=True, ranged=True)),
    Weapon("🛰️ Satellite", 5, Radar(), shot=2, range=4, skill=Skill("Biimu", BLEED, 3, -1, ranged=True), delve=1),
    Weapon("🧨 Firecracker", 5, Fataliti(), shot=2, range=2, skill=Skill("Finishu", None, 0, ranged=True, prime=True)),
    # monsters only
    Weapon("Slam", 3, reach=1, inflict=Inflict(WEAK, 2, 30)),
    Weapon("Shortbow", 3, shot=3, range=3),
    Weapon("Rusty spear", 4, reach=1, inflict=Inflict(BLEED, 3, 40)),
    Weapon("Stone fists", 5, push=1, inflict=Inflict(EXPOSED, 3, 40)),
    Weapon("Dragonfire", 5, shot=3, range=3, inflict=Inflict(BLEED, 3, 50)),
]
PLAYER_WEAPONS = range(1, 13)


def find_weapon(query: str) -> int | None:
    """Number of the player weapon that best matches a typed name: exact, then its start, then any part."""
    query = query.strip().lower()
    names = {i: WEAPONS[i].title.lower() for i in PLAYER_WEAPONS}
    for match in (str.__eq__, str.startswith, str.__contains__):
        for i, name in names.items():
            if query and match(name, query):
                return i
    return None


# endregion


# region Lore

# Flavor text for the /weapon command, by weapon name. Keep balance hints out of it.
LORE: dict[str, str] = {
    "Bow": "Good ol' RPG standard. Just what you expect from a bow.",
    "Dagger": "I don't want to get hurt, so i dodgemaxxing my way to win.",
    "Axe": "Zero thoughts, just swing. If it moves, it's firewood.",
    "Pickaxe": "Yearns for the mines. Will settle for the dungeon.",
    "Wand": "Suspiciously cool stick I found outside. Kinda tingly.",
    "Door": "You're supposed to open these, not introduce them to someone's face.",
    "Bomb": "Instructions unclear. Light it, throw it, and sprint.",
    "Dice": "99% of gamblers quit right before they hit it big.",
    "Loudspeaker": "Weaponized yap. Bring earplugs.",
    "Gun": "Magic is cool and all. Counterpoint: this.",
    "Satellite": "Bro brought the entire space program to a sword fight.",
    "Firecracker": "Smells like sulfur and terrible ideas.",
}

# endregion
