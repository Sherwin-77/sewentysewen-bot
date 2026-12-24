# NOTE: Re-check the balance whenever you add or change a mechanic (move, skill, effect, passive,
# weapon, monster, relic, or any number here, in weapons.py or in effects.py):
#   1. Teach sim.py about it first. New moves must be added to the move list in `lookahead` and to a
#      scripted style, and camp or loot choices to `delve`, or the simulator will never use them.
#   2. Run `python -m games.delve.sim 120` and tune until these hold:
#      - Meta weapon wins 55-60% of duels, every other weapon 40-55%.
#      - The first player wins at most 55% of duels.
#      - Median dungeon depth (the floor where a run ends) is about 5-10 with `react` and
#        `skilled`, and `stall` never gets further than that.
#   3. If `lookahead` is far from `scripted`, or many more duels reach the deathmatch (16% now), look
#      for a stalling trick. Fix the rule itself, since weapon numbers rarely help.
#   4. Run `python -m pytest games/delve`.

from __future__ import annotations

from dataclasses import dataclass
from random import Random
from typing import NamedTuple

from .effects import (
    BLEED,
    DEBUFFS,
    EFFECTS,
    EXPOSED,
    RECHARGE,
    STRONG,
    WARD,
    WEAK,
    start_timer,
    tick_timers,
    turns_left,
)
from .weapons import HERO_HP, PLAYER_WEAPONS, WEAPONS, Weapon

# region Constants & Types

START_DIST = 3
ROOM_DIST = 2  # monsters start closer, so ranged weapons get fewer free shots
ROOM_HEAL = 2  # HP restored after each dungeon room
MAX_DIST = 4
MAX_MOMENTUM = 3
GUARD_DIVISOR = 4  # guarding blocks 75% of an attack
BACK_OFF_MOMENTUM = 2  # needed to back off, so retreating can't dodge every hit
SKILL_COOLDOWN = 5  # own turns before a skill is ready again
DEATHMATCH_TURN = 30  # from here on, no backing off and acting costs HP

# The whole match is stored in its button IDs. After adding a field or reordering WEAPONS, KINDS
# or EFFECTS, bump the prefix so that old buttons stop working instead of loading the wrong data.
# Numbers are written in hex to stay under Discord's limit of 100 characters.
ID_PREFIX = "001"
ID_PATTERN = rf"{ID_PREFIX}:(?P<state>[0-9a-f]+(?::[0-9a-f]+){{20}}):(?P<move>[1-9A-Zabmsgkfdpwx])"
# One button code per player weapon, in order. Letters are uppercase because moves use lowercase ones.
PICKS = "123456789ABCDEFGHIJ"[: len(PLAYER_WEAPONS)]


class Kind(NamedTuple):
    name: str
    hp: int  # before the bonus for depth
    weapon: int
    guard: int = 0  # % chance to guard against a charged hit
    back: int = 0  # % chance to back off when adjacent


KINDS: list[Kind] = [
    Kind("Hero", HERO_HP, 0),
    Kind("🟢 Slime", 5, 13),
    Kind("👺 Goblin", 6, 14, back=50),
    Kind("💀 Skeleton", 7, 15, guard=20),
    Kind("🗿 Golem", 9, 16, guard=60),
    Kind("🐉 Dragon", 9, 17, guard=30),
]
DRAGON = 5


# endregion


# region Models & Engine


@dataclass(slots=True)
class Fighter:
    """One side of a battle: a player, or a monster when ``uid`` is 0."""

    uid: int
    kind: int = 0
    hp: int = HERO_HP
    weapon: int = 0
    momentum: int = 0
    guard: int = 0
    stack: int = 0  # spare counter for passives
    timers: int = 0  # turns left on each effect and the skill cooldown, see effects.py

    @property
    def name(self) -> str:
        return f"<@{self.uid}>" if self.uid else KINDS[self.kind].name

    @property
    def arm(self) -> Weapon:
        return WEAPONS[self.weapon]

    def charge(self) -> None:
        self.momentum = min(MAX_MOMENTUM, self.momentum + 1)

    def left(self, i: int) -> int:
        """Turns left on an effect, or on the skill cooldown for ``RECHARGE``."""
        return turns_left(self.timers, i)

    def give(self, i: int, turns: int) -> str:
        self.timers = start_timer(self.timers, i, turns)
        return f" {EFFECTS[i]}!" if i < len(EFFECTS) else ""

    def boost(self, foe: Fighter) -> int:
        """Damage that effects on both sides add to an attack against ``foe``."""
        up = bool(self.left(STRONG)) + bool(foe.left(EXPOSED))
        down = bool(self.left(WEAK)) + bool(foe.left(WARD))
        return 2 * (up - down)


@dataclass(slots=True)
class Game:
    """Rules for dungeon runs and duels. Holds no Discord code and nothing outside its fields."""

    f: list[Fighter]
    dist: int = START_DIST
    turn: int = 0
    depth: int = 0
    gold: int = 0
    potions: int = 2

    # region Button ID state

    def pack(self) -> str:
        nums = [n for x in self.f for n in (x.uid, x.kind, x.hp, x.weapon, x.momentum, x.guard, x.stack, x.timers)]
        nums += [self.dist, self.turn, self.depth, self.gold, self.potions]
        return ":".join(f"{n:x}" for n in nums)

    @classmethod
    def unpack(cls, state: str) -> Game:
        n = [int(part, 16) for part in state.split(":")]
        return cls([Fighter(*n[:8]), Fighter(*n[8:16])], *n[16:])

    def custom_id(self, move: str) -> str:
        return f"{ID_PREFIX}:{self.pack()}:{move}"

    # endregion

    # region Status

    @property
    def actor(self) -> Fighter:
        return self.f[self.turn % 2]

    @property
    def target(self) -> Fighter:
        return self.f[1 - self.turn % 2]

    @property
    def solo(self) -> bool:
        return not self.f[1].uid

    @property
    def picking(self) -> bool:
        return not self.actor.weapon

    @property
    def fighting(self) -> bool:
        return all(x.hp for x in self.f)

    @property
    def over(self) -> bool:
        return not self.f[0].hp or (not self.solo and not self.f[1].hp)

    @property
    def round(self) -> int:
        """Current round of this fight, from 1. Duels spend their first two turns on picking weapons."""
        return self.turn // 2 + self.solo

    @property
    def burn(self) -> int:
        """HP lost for acting this turn: 0 before the deathmatch, then +1 every 4 turns."""
        return max(0, (self.turn - DEATHMATCH_TURN) // 4 + 1)

    @property
    def moves(self) -> str:
        """Moves to show as buttons, including ones that are not legal right now."""
        if self.over:
            return ""
        if self.picking:
            moves = PICKS
        elif self.fighting:
            moves = "abmsgk"
        else:
            return "dpwx"
        return moves if self.solo else moves + "f"

    def legal(self, move: str) -> bool:
        if move not in self.moves:
            return False
        me = self.actor
        if move == "a":
            return self.dist > 0
        if move == "b":
            return self.dist < MAX_DIST and me.momentum >= BACK_OFF_MOMENTUM and self.turn < DEATHMATCH_TURN
        if move == "g":
            return not me.guard  # still up from last turn: no guarding twice in a row
        if move == "m":
            return self.dist <= me.arm.reach
        if move == "s":
            return bool(me.arm.shot) and 1 <= self.dist <= me.arm.range
        if move == "k":
            skill = me.arm.skill
            if not skill or me.left(RECHARGE):
                return False
            return self.legal("m") or (skill.ranged and self.legal("s"))
        if move == "p":
            return self.potions > 0 and me.hp < HERO_HP
        return True

    # endregion

    # region Battle (same for players and monsters)

    def bonus(self, me: Fighter, foe: Fighter) -> int:
        """Damage added to an attack by effects, and by the weapon's dungeon bonus in solo runs."""
        return me.boost(foe) + (me.arm.delve if self.solo else 0)

    def strike(self, me: Fighter, foe: Fighter, base: int, ranged: bool, rng: Random) -> str:
        damage = base + self.bonus(me, foe) + rng.randint(-1, 1)
        damage = me.arm.passive.attack(self, me, foe, damage, ranged, rng)
        damage = foe.arm.passive.defend(self, foe, me, damage, rng)
        if foe.guard:
            damage //= GUARD_DIVISOR
        damage = max(0, damage)
        foe.hp = max(0, foe.hp - damage)
        log = f"🎯 {me.name} shoots {foe.name}" if ranged else f"💥 {me.name} hits {foe.name}"
        if not damage:
            return f"{log} but deals no damage"
        log += f" for {damage}{me.arm.passive.hit(self, me, foe, damage)}"
        inflict = me.arm.inflict
        if inflict and foe.hp and rng.randrange(100) < inflict.chance:
            log += foe.give(inflict.effect, inflict.turns)
        return log

    def play(self, move: str, rng: Random) -> str:
        me, foe = self.actor, self.target
        skill = me.arm.skill if move == "k" else None
        me.guard = 0
        if move == "a":
            self.dist -= 1
            me.charge()
            log = f"👣 {me.name} moves in"
        elif move == "b":
            self.dist += 1
            me.momentum = 0
            log = f"↩️ {me.name} backs off"
        elif move == "g":
            me.guard = 1
            me.charge()
            log = f"🛡️ {me.name} guards"
        elif move == "m":
            log = self.strike(me, foe, me.arm.melee + me.momentum, False, rng)
            if me.arm.push and me.momentum >= 2:
                self.dist = min(MAX_DIST, self.dist + me.arm.push)
                log += " and knocks them back"
            me.momentum = 0
        elif skill:
            ranged, before = self.dist > me.arm.reach, foe.hp
            base = (me.arm.shot if ranged else me.arm.melee) + skill.bonus
            if skill.prime:
                me.stack = 1
            log = f"✨ **{skill.name}!** {self.strike(me, foe, base, ranged, rng)}"
            # The foe only gets the effect from an attack that deals damage.
            if skill.turns and not skill.own and 0 < foe.hp < before:
                log += foe.give(rng.choice(DEBUFFS) if skill.effect is None else skill.effect, skill.turns)
        else:
            log = self.strike(me, foe, me.arm.shot, True, rng)

        if move in "msk" and foe.hp:
            log += me.arm.passive.after_attack(self, me, foe)
        # Only lose HP while the foe stands, so a match can never end in a draw.
        if foe.hp:
            if self.burn:
                me.hp = max(0, me.hp - self.burn)
                log += f" 🔥 -{self.burn} HP"
            if me.hp and me.left(BLEED):
                me.hp -= 1
                log += f" {EFFECTS[BLEED].icon} -1 HP"
        me.timers = tick_timers(me.timers)
        # These start after the tick, so using the skill doesn't cost them a turn.
        if skill:
            me.give(RECHARGE, SKILL_COOLDOWN)
            if skill.own and skill.effect is not None and me.hp:
                log += me.give(skill.effect, skill.turns)
        self.turn += 1
        return log

    def monster_move(self, rng: Random) -> str:
        kind, foe = KINDS[self.actor.kind], self.target
        if self.dist == 0 and self.legal("b") and rng.randrange(100) < kind.back:
            return "b"
        charged = foe.momentum >= 2 and self.dist <= foe.arm.reach
        if charged and self.legal("g") and rng.randrange(100) < kind.guard:
            return "g"
        if self.legal("m"):
            return "m"
        if self.legal("s") and rng.randrange(100) < 75:
            return "s"
        return "a"

    def forfeit(self, uid: int) -> str:
        """Give up a duel, or call it off while weapons are still being picked."""
        loser = next(x for x in self.f if x.uid == uid)
        called_off = self.picking
        loser.hp = 0
        return f"🏳️ {loser.name} backs out" if called_off else f"🏳️ {loser.name} forfeits"

    # endregion

    # region Dungeon

    def descend(self, rng: Random) -> str:
        self.depth += 1
        i = DRAGON if self.depth % 5 == 0 else rng.randint(1, min(DRAGON - 1, self.depth + 1))
        self.f[1] = Fighter(0, i, KINDS[i].hp + self.depth + self.depth**2 // 8, KINDS[i].weapon)
        self.dist, self.turn = ROOM_DIST, 0
        return f"🚪 Depth {self.depth}: {self.f[1].name} appears!"

    def win_room(self, rng: Random) -> str:
        hero, foe = self.f
        loot = self.depth * 5 + rng.randint(0, 5)
        self.gold += loot
        self.turn = hero.momentum = hero.guard = hero.stack = hero.timers = 0
        # The defeated monster's weapon slot holds the drop.
        foe.weapon = rng.choice([w for w in PLAYER_WEAPONS if w != hero.weapon])
        log = f"🏆 Victory! +{loot} gold. Found {foe.arm.describe(solo=True)}"
        heal = min(ROOM_HEAL, HERO_HP - hero.hp)
        if heal:
            hero.hp += heal
            log += f"\n❤️ You catch your breath: +{heal} HP"
        if self.depth % 3 == 0:
            self.potions += 1
            log += "\n🧪 You also found a potion!"
        return log

    def act(self, move: str, rng: Random) -> str:
        """Apply the acting player's move, plus the monster's answer in a dungeon run."""
        hero, foe = self.f
        if move in PICKS:
            me = self.actor
            me.weapon = PLAYER_WEAPONS[PICKS.index(move)]
            self.turn += 1
            return self.descend(rng) if self.solo else f"{me.name} picked {me.arm.name}"
        if move == "d":
            return self.descend(rng)
        if move == "p":
            self.potions -= 1
            hero.hp = min(HERO_HP, hero.hp + 10)
            return "🧪 You drink a potion."
        if move == "w":
            hero.weapon, foe.weapon = foe.weapon, hero.weapon
            return f"You equip {hero.arm.describe(solo=True)}"
        log = [self.play(move, rng)]
        if self.solo and self.fighting:
            log.append(self.play(self.monster_move(rng), rng))
        if self.solo and not foe.hp:
            log.append(self.win_room(rng))
        return "\n".join(log)

    # endregion

    # region Text

    def render(self) -> list[str]:
        """Describe the current state in Discord markdown, split into sections: fighters, distance, status."""
        if self.over and self.picking:
            return ["The duel was called off."]
        if self.picking:
            lines = [WEAPONS[i].describe(self.solo) for i in PLAYER_WEAPONS]
            lines.append(f"\n{self.actor.name}, choose your weapon!")
            return ["\n".join(lines)]

        fighters = []
        active = set()
        for dot, x in zip("🔵🔴", self.f):
            if not x.hp:
                continue
            line = f"{dot} {x.name} ❤️ {x.hp} · {x.arm.name} · ⚡{x.momentum}{' · 🛡️' if x.guard else ''}"
            status = x.arm.passive.status(self) if self.fighting else ""
            if status:
                line += f" · {status}"
            effects = [i for i in range(len(EFFECTS)) if x.left(i)] if self.fighting else []
            if effects:
                line += " · " + " ".join(f"{EFFECTS[i].icon}{x.left(i)}" for i in effects)
            active.update(effects)
            fighters.append(line)
        fighters += [f"-# {EFFECTS[i]}: {EFFECTS[i].text}" for i in sorted(active)]
        sections = ["\n".join(fighters)]
        if self.fighting:
            gap = f"{self.dist} step{'' if self.dist == 1 else 's'} apart" if self.dist else "Face to face"
            sections.append(f"📏 **{gap}**\n🔵{'▫️' * self.dist}🔴")

        lines = []
        if self.solo:
            lines.append(f"Depth {self.depth} · 🪙 {self.gold} · 🧪 {self.potions}")

        if self.over and self.solo:
            lines.append(f"💀 You fell and lost {self.gold} gold.")
        elif self.over:
            winner = self.f[0] if self.f[0].hp else self.f[1]
            lines.append(f"🏆 {winner.name} wins!")
        elif self.fighting:
            if self.burn:
                lines.append(f"🔥 **Deathmatch!** Acting now costs {self.burn} HP, and it keeps rising.")
            elif self.turn >= DEATHMATCH_TURN - 6:
                lines.append(f"🔥 Deathmatch in {DEATHMATCH_TURN - self.turn} turns")
            lines.append(f"Turn: {self.actor.name}")
            if self.actor.arm.skill:
                lines.append(f"-# ✨ {self.actor.arm.skill.describe()}")
        else:
            lines.append("🏕️ Go deeper, or leave with your gold?")
        sections.append("\n".join(lines))
        return sections

    def label(self, move: str) -> str:
        if move in PICKS:
            return WEAPONS[PLAYER_WEAPONS[PICKS.index(move)]].name
        me = self.actor
        boost = self.bonus(me, self.target)
        skill = me.arm.skill.name if me.arm.skill else "Skill"
        return {
            "a": "Move in",
            "b": f"Back off (⚡{BACK_OFF_MOMENTUM})",
            "g": "Guard",
            "m": f"Melee ({max(0, me.arm.melee + me.momentum + boost)})",
            "s": f"Shoot ({max(0, me.arm.shot + boost)})" if me.arm.shot else "Shoot",
            "k": f"{skill} (⏳{me.left(RECHARGE)})" if me.left(RECHARGE) else skill,
            "f": "Decline" if self.picking else "Forfeit",
            "d": "Descend",
            "p": "Potion (+10 HP)",
            "w": f"Take {self.f[1].arm.name}",
            "x": "Escape",
        }[move]

    # endregion


# endregion
