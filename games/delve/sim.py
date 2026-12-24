"""Balance simulator. Run from the project root with: python -m games.delve.sim [rounds]

Scripted styles stand in for casual players. The lookahead style tries out every move before
picking one, so it finds stalling tricks and other exploits that the scripts miss.
"""

from __future__ import annotations

import random
import sys
from collections import Counter
from dataclasses import replace
from multiprocessing import Pool
from statistics import median
from typing import Callable

from .game import DEATHMATCH_TURN, MAX_MOMENTUM, Fighter, Game
from .weapons import HERO_HP, PLAYER_WEAPONS, WEAPONS

Style = Callable[[Game, random.Random], str]
Build = tuple[int, str]  # weapon, style name

# region Play styles


def attack(game: Game, rng: random.Random) -> str:
    """Always attack, or walk in when nothing reaches."""
    return next(move for move in "msa" if game.legal(move))


def react(game: Game, rng: random.Random) -> str:
    """Attack, but guard when the foe is about to land a charged hit."""
    me, foe = game.actor, game.target
    threatened = foe.momentum >= 2 and game.dist <= foe.arm.reach
    return "g" if threatened and me.momentum < MAX_MOMENTUM and game.legal("g") else attack(game, rng)


def mixed(game: Game, rng: random.Random) -> str:
    """Play like react, but sometimes charge up first."""
    me = game.actor
    if game.dist <= me.arm.reach and me.momentum < 2 and game.legal("g") and rng.random() < 0.35:
        return "g"
    return react(game, rng)


def charge(game: Game, rng: random.Random) -> str:
    """Guard before every hit, so each one is charged."""
    if game.dist > game.actor.arm.reach:
        return "a"
    return "g" if game.legal("g") else "m"


def kite(game: Game, rng: random.Random) -> str:
    """Shoot from a distance and back off when cornered."""
    if game.legal("s"):
        return "s"
    if game.actor.arm.shot and game.dist == 0 and game.legal("b"):
        return "b"
    return attack(game, rng)


def skilled(game: Game, rng: random.Random) -> str:
    """Play like react, but use the skill whenever its effect isn't active yet."""
    skill = game.actor.arm.skill
    if skill and game.legal("k"):
        holder = game.actor if skill.own else game.target
        if skill.effect is None or not holder.left(skill.effect):
            return "k"
    return react(game, rng)


def patient(game: Game, rng: random.Random) -> str:
    """Play like skilled, but sometimes charge up first."""
    me = game.actor
    if game.dist <= me.arm.reach and me.momentum < 2 and game.legal("g") and rng.random() < 0.35:
        return "g"
    return skilled(game, rng)


def casual(game: Game, rng: random.Random) -> str:
    """Remember the skill only half of the time."""
    return (skilled if rng.random() < 0.5 else react)(game, rng)


def stall(game: Game, rng: random.Random) -> str:
    """Never attack unless nothing else is possible."""
    return next(move for move in "gbams" if game.legal(move))


def lookahead(game: Game, rng: random.Random, tries: int = 12) -> str:
    """Finish the fight ``tries`` times after each legal move and pick the best one."""
    seat = game.turn % 2
    scores: dict[str, float] = {}
    for move in filter(game.legal, "abmsgk"):
        score = 0.0
        for _ in range(tries):
            trial = replace(game, f=[replace(x) for x in game.f])
            trial.play(move, rng)
            while trial.fighting:
                trial.play(casual(trial, rng) if trial.actor.uid else trial.monster_move(rng), rng)
            if trial.f[seat].hp:
                score += 1 + trial.f[seat].hp / HERO_HP / 4
        scores[move] = score
    return max(scores, key=scores.__getitem__)


SCRIPTED: tuple[Style, ...] = (attack, react, mixed, charge, kite, skilled, patient)

# endregion


# region Matches


def duel(a: int, b: int, style_a: Style, style_b: Style, rng: random.Random, uses: Counter | None = None) -> tuple[int, int]:
    """Play one duel between two weapons and return the winning seat (0 moves first) and last turn.

    Skills used are added to ``uses`` by weapon.
    """
    game = Game([Fighter(1, weapon=a), Fighter(2, weapon=b)], turn=2)
    while game.fighting:
        move = (style_a, style_b)[game.turn % 2](game, rng)
        if uses is not None and move == "k":
            uses[game.actor.weapon] += 1
        game.play(move, rng)
    return (0 if game.f[0].hp else 1), game.turn


def delve(weapon: int, style: Style, rng: random.Random, max_depth: int = 60) -> int:
    """Return the depth where a run ended. Never swaps weapon or escapes."""
    game = Game([Fighter(1, weapon=weapon), Fighter(0, 1)])
    game.descend(rng)
    while game.f[0].hp and game.depth < max_depth:
        if game.fighting:
            game.act(style(game, rng), rng)
        elif game.legal("p") and game.f[0].hp <= HERO_HP - 10:
            game.act("p", rng)
        else:
            game.act("d", rng)
    return game.depth


# endregion


def _run_batch(seed: int) -> tuple[Counter, Counter, list[tuple[int, int]], dict[tuple[int, str], int]]:
    """Play every weapon pairing once per seat, plus one dungeon run per weapon and style."""
    rng = random.Random(seed)
    wins: Counter = Counter()
    uses: Counter = Counter()
    results = []
    for a in PLAYER_WEAPONS:
        for b in PLAYER_WEAPONS:
            if a == b:
                continue
            result = duel(a, b, lookahead, lookahead, rng, uses)
            results.append(result)
            wins["lookahead", (a, b)[result[0]]] += 1
            for style_a in SCRIPTED:
                for style_b in SCRIPTED:
                    seat, _ = duel(a, b, style_a, style_b, rng)
                    wins["scripted", (a, b)[seat]] += 1
    styles = (lookahead, skilled, react, stall)
    depths = {(w, style.__name__): delve(w, style, rng) for w in PLAYER_WEAPONS for style in styles}
    return wins, uses, results, depths


def main(rounds: int = 40) -> None:
    with Pool() as pool:
        batches = pool.map(_run_batch, range(rounds))
    wins = sum((batch[0] for batch in batches), Counter())
    uses = sum((batch[1] for batch in batches), Counter())
    results = [result for batch in batches for result in batch[2]]
    duels = rounds * 2 * (len(PLAYER_WEAPONS) - 1)

    print(f"{'':<13}{'duels won':^22}{'skills':>8}{'median dungeon depth':^40}")
    print(f"{'Weapon':<13}{'lookahead':>11}{'scripted':>11}{'/duel':>8}", end="")
    print(f"{'lookahead':>12}{'skilled':>10}{'react':>8}{'stall':>8}")
    for w in PLAYER_WEAPONS:
        row = f"{WEAPONS[w].name.split()[1]:<13}{wins['lookahead', w] / duels:>11.0%}"
        row += f"{wins['scripted', w] / (duels * len(SCRIPTED) ** 2):>11.0%}"
        row += f"{uses[w] / duels:>8.1f}"
        for style, width in (("lookahead", 12), ("skilled", 10), ("react", 8), ("stall", 8)):
            row += f"{median(batch[3][w, style] for batch in batches):>{width}g}"
        print(row)

    first = sum(seat == 0 for seat, _ in results) / len(results)
    late = sum(turn > DEATHMATCH_TURN for _, turn in results) / len(results)
    print(f"Lookahead duels: first player wins {first:.0%}, median length {median(t for _, t in results):g} turns,")
    print(f"{late:.0%} reach the deathmatch")


if __name__ == "__main__":
    main(*map(int, sys.argv[1:]))
