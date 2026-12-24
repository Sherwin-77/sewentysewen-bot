import random
import re

import pytest

from .effects import BLEED, DEBUFFS, EFFECTS, EXPOSED, MAX_TURNS, RECHARGE, STRONG, TIMERS, WARD, WEAK
from .game import DEATHMATCH_TURN, ID_PATTERN, KINDS, PICKS, ROOM_HEAL, SKILL_COOLDOWN, Fighter, Game
from .weapons import HERO_HP, LORE, PLAYER_WEAPONS, WEAPONS, find_weapon

BOW, DAGGER, AXE, PICKAXE, DOOR, DICE, GUN, SATELLITE, FIRECRACKER = 1, 2, 3, 4, 6, 8, 10, 11, 12
SLAM, SPEAR = 13, 15  # monster weapons that can leave Weak and Bleed


class FlatRng:
    """No damage variance and no lucky dodges."""

    def randint(self, a, b):
        return 0

    def random(self):
        return 0.99

    def randrange(self, n):
        return 0

    def choice(self, options):
        return options[0]


def biggest_game():
    a, b = (Fighter(2**63 - 1, 5, 24, 17, 3, 1, 3, 8**TIMERS - 1) for _ in range(2))
    return Game([a, b], 4, 999, 999, 99999, 99)


def duel(**kwargs):
    return Game([Fighter(1, weapon=AXE), Fighter(2, weapon=AXE)], **{"dist": 0, "turn": 2, **kwargs})


# region Button IDs


def test_id_fits_discord_limit():
    assert len(biggest_game().custom_id("m")) <= 100


def test_pack_round_trip():
    game = biggest_game()
    assert Game.unpack(game.pack()) == game


def test_every_button_id_matches_the_pattern_during_random_play():
    for seed in range(300):
        rng = random.Random(seed)
        game = Game([Fighter(1), Fighter(0, 1) if seed % 2 else Fighter(2)])
        for _ in range(400):
            for move in game.moves:
                match = re.fullmatch(ID_PATTERN, game.custom_id(move))
                assert match and Game.unpack(match["state"]) == game
                assert game.label(move)
            assert all(game.render())
            legal = [m for m in game.moves if game.legal(m) and m not in "fx"]
            if not legal:
                break
            game.act(rng.choice(legal), rng)
        assert game.over


def test_every_weapon_can_be_picked_and_monsters_keep_their_own():
    assert len(PICKS) == len(PLAYER_WEAPONS)
    for code, weapon in zip(PICKS, PLAYER_WEAPONS):
        game = Game([Fighter(1), Fighter(2)])
        assert game.legal(code) and game.label(code) == WEAPONS[weapon].name
        game.act(code, FlatRng())
        assert game.f[0].weapon == weapon
        assert not game.f[0].arm.inflict
    assert [WEAPONS[kind.weapon].name for kind in KINDS[1:]] == [
        "Slam",
        "Shortbow",
        "Rusty spear",
        "Stone fists",
        "Dragonfire",
    ]


def test_same_seed_gives_same_result():
    start = Game([Fighter(1, weapon=DICE), Fighter(2, weapon=DAGGER)], dist=0, turn=2).pack()
    results = []
    for _ in range(2):
        game = Game.unpack(start)
        game.act("m", random.Random(7))
        results.append(game.pack())
    assert results[0] == results[1]


# endregion


# region Battle


def test_guard_blocks_three_quarters():
    game = duel()
    me, foe = game.f
    foe.guard = 1
    game.strike(me, foe, 8, False, FlatRng())
    assert foe.hp == HERO_HP - 2


def test_dead_monster_does_not_strike_back():
    game = Game([Fighter(1, weapon=AXE), Fighter(0, 1, 1, SLAM)], dist=0, depth=1)
    game.act("m", random.Random(1))
    assert not game.f[1].hp
    assert game.f[0].hp == HERO_HP
    assert game.gold >= 5


@pytest.mark.parametrize("weapon, solo, damage", [(PICKAXE, True, 7), (PICKAXE, False, 6), (AXE, True, 5)])
def test_dungeon_bonus_applies_only_in_dungeons(weapon, solo, damage):
    game = Game([Fighter(1, weapon=weapon), Fighter(0, 1, 24, SLAM) if solo else Fighter(2, weapon=AXE)], dist=0, turn=2)
    assert game.label("m") == f"Melee ({damage})"
    game.play("m", FlatRng())
    assert game.f[1].hp == 24 - damage


@pytest.mark.parametrize("weapon", PLAYER_WEAPONS)
def test_weapon_description_has_lore_and_rules(weapon):
    arm = WEAPONS[weapon]
    lore, rules = arm.describe()
    assert LORE[arm.title] in lore
    assert arm.passive.text in rules and arm.skill.name in rules
    assert ("in dungeons" in rules) == bool(arm.delve)
    assert len(arm.stats) <= 100  # shown as a dropdown description


def test_weapon_description_explains_its_effects():
    assert EFFECTS[EXPOSED].text in WEAPONS[BOW].describe()[1]
    assert EFFECTS[BLEED].text not in WEAPONS[BOW].describe()[1]
    assert all(EFFECTS[i].text in WEAPONS[DICE].describe()[1] for i in DEBUFFS)
    assert not any(EFFECTS[i].text in WEAPONS[FIRECRACKER].describe()[1] for i in (BLEED, WEAK))


@pytest.mark.parametrize(
    "query, weapon",
    [("axe", AXE), ("PICK", PICKAXE), (" bow ", BOW), ("cracker", FIRECRACKER), ("slam", None), ("", None)],
)
def test_find_weapon(query, weapon):
    assert find_weapon(query) == weapon


@pytest.mark.parametrize("hp, healed", [(10, ROOM_HEAL), (HERO_HP - 1, 1), (HERO_HP, 0)])
def test_clearing_a_room_heals_up_to_full(hp, healed):
    game = Game([Fighter(1, hp=hp, weapon=PICKAXE), Fighter(0, 1, 1, SLAM)], dist=0, depth=1)
    log = game.act("m", FlatRng())
    assert game.f[0].hp == hp + healed
    assert ("catch your breath" in log) is bool(healed)


def test_deathmatch_cost_rises_every_four_turns():
    costs = [duel(turn=DEATHMATCH_TURN + i).burn for i in (-1, 0, 3, 4, 8)]
    assert costs == [0, 1, 1, 2, 3]


def test_deathmatch_blocks_backing_off():
    for turn, allowed in ((DEATHMATCH_TURN - 1, True), (DEATHMATCH_TURN, False)):
        game = duel(turn=turn)
        game.actor.momentum = 3
        assert game.legal("b") is allowed


def test_backing_off_needs_and_spends_momentum():
    game = duel()
    game.f[0].momentum = 1
    assert not game.legal("b")
    game.f[0].momentum = 2
    assert game.legal("b")
    game.act("b", FlatRng())
    assert game.dist == 1 and game.f[0].momentum == 0


def test_no_guarding_twice_in_a_row():
    game = duel()
    game.act("g", FlatRng())
    game.act("m", FlatRng())
    assert game.actor.guard and not game.legal("g")
    game.act("m", FlatRng())
    game.act("m", FlatRng())
    assert game.legal("g")


@pytest.mark.parametrize("weapon", PLAYER_WEAPONS)
def test_stalling_earns_no_passive_damage(weapon):
    game = duel()
    game.f[0].weapon = weapon
    for _ in range(8):
        game.act("g" if game.legal("g") else "a" if game.legal("a") else "b", FlatRng())
        game.turn += 1  # skip the foe's turn
        game.f[0].momentum = 3
    assert game.f[1].hp == HERO_HP


@pytest.mark.parametrize("weapon", PLAYER_WEAPONS)
def test_stalling_forever_still_ends(weapon):
    game = Game([Fighter(1, weapon=weapon), Fighter(2, weapon=weapon)], dist=1, turn=2)
    while game.fighting:
        assert game.turn < 60
        game.act(next(m for m in "gbams" if game.legal(m)), FlatRng())
    assert game.over
    assert sum(1 for x in game.f if x.hp) == 1


@pytest.mark.parametrize("solo, turn, chance", [(True, 0, 5), (True, 4, 15), (False, 2, 5), (False, 7, 15)])
def test_precision_chance_grows_each_round(solo, turn, chance):
    for roll, damage in ((chance - 1, 8), (chance, 3)):
        game = Game([Fighter(1, weapon=GUN), Fighter(0, 1, 24, SLAM) if solo else Fighter(2, weapon=AXE)], turn=turn)
        rng = type("Roll", (FlatRng,), {"randrange": lambda self, n, roll=roll: roll})()
        game.strike(game.f[0], game.f[1], 4, True, rng)
        assert game.f[1].hp == 24 - damage


@pytest.mark.parametrize("base, reduced", [(1, 1), (2, 1), (5, 3), (8, 5)])
def test_radar_cuts_a_third_on_odd_rounds_and_shows_on_the_board(base, reduced):
    # Turns 2 and 3 are round 1, turns 4 and 5 are round 2.
    for turn, damage in ((2, reduced), (3, reduced), (4, base), (5, base), (6, reduced)):
        game = duel(turn=turn)
        game.f[1].weapon = SATELLITE
        blue, red = game.render()[0].splitlines()
        assert "📡" not in blue and ("📡" in red) is (turn not in (4, 5))
        game.strike(game.f[0], game.f[1], base, False, FlatRng())
        assert game.f[1].hp == HERO_HP - damage


@pytest.mark.parametrize(
    "move, hp, roll, triggers",
    [("m", 24, 29, True), ("m", 24, 30, False), ("m", 23, 44, True), ("m", 23, 45, False), ("k", 24, 99, True)],
)
def test_fataliti_swings_damage_and_defense(move, hp, roll, triggers):
    game = duel()
    me, foe = game.f
    me.weapon, me.hp = FIRECRACKER, hp
    log = game.act(move, type("Roll", (FlatRng,), {"randrange": lambda self, n: roll})())
    assert foe.hp == HERO_HP - (8 if triggers else 3)
    assert foe.left(EXPOSED) == (2 if triggers else 0)
    assert (me.left(EXPOSED), me.left(WARD)) == ((1, 0) if triggers else (0, 1))
    assert me.stack == 0  # the next attack rolls again
    assert ("Fataliti!" in log) is triggers


def test_killing_blow_in_deathmatch_costs_nothing():
    game = Game([Fighter(1, hp=1, weapon=DAGGER), Fighter(2, hp=1, weapon=DAGGER)], dist=0, turn=DEATHMATCH_TURN + 8)
    game.act("m", FlatRng())
    assert [x.hp for x in game.f] == [1, 0]


# endregion


# region Effects & skills


@pytest.mark.parametrize("effect, on_foe, change", [(WEAK, 0, -2), (STRONG, 0, 2), (EXPOSED, 1, 2), (WARD, 1, -2)])
def test_effects_change_attack_damage_and_labels(effect, on_foe, change):
    game = duel()
    game.f[on_foe].give(effect, 2)
    assert game.label("m") == f"Melee ({5 + change})"
    game.act("m", FlatRng())
    assert game.f[1].hp == HERO_HP - 5 - change


def test_opposite_effects_cancel_out():
    game = duel()
    game.f[0].give(WEAK, 2)
    game.f[1].give(EXPOSED, 2)
    assert game.label("m") == "Melee (5)"


def test_bleed_costs_hp_after_acting_until_it_runs_out():
    game = duel()
    game.f[0].give(BLEED, 2)
    hp = []
    for _ in range(3):
        game.act("g" if game.legal("g") else "m", FlatRng())
        game.f[0].hp, seen = HERO_HP, game.f[0].hp
        hp.append(seen)
        game.turn += 1  # skip the foe's turn
    assert hp == [HERO_HP - 1, HERO_HP - 1, HERO_HP]


def test_same_effect_refreshes_without_stacking():
    fighter = Fighter(1)
    fighter.give(WEAK, 3)
    fighter.give(WEAK, 2)
    assert fighter.left(WEAK) == 3
    fighter.give(WEAK, 4)
    assert fighter.left(WEAK) == 4
    assert not any(fighter.left(i) for i in range(TIMERS) if i != WEAK)


def test_timers_reject_too_many_turns():
    with pytest.raises(ValueError):
        Fighter(1).give(BLEED, MAX_TURNS + 1)
    skills = [WEAPONS[i].skill for i in PLAYER_WEAPONS]
    assert all(skill and (skill.prime or skill.turns > 0) and skill.turns <= MAX_TURNS for skill in skills)
    assert all(0 < w.inflict.turns <= MAX_TURNS for w in WEAPONS if w.inflict)


@pytest.mark.parametrize("weapon", PLAYER_WEAPONS)
def test_every_skill_applies_its_effect_and_recharges(weapon):
    game = duel()
    me, foe = game.f
    me.weapon, me.momentum, skill = weapon, 2, WEAPONS[weapon].skill
    game.act("k", FlatRng())
    effect = DEBUFFS[0] if skill.effect is None else skill.effect
    assert (me if skill.own else foe).left(effect) == skill.turns
    assert me.momentum == 2  # kept for the next melee
    waited = 0
    while not (game.actor is me and game.legal("k")):
        assert waited <= SKILL_COOLDOWN
        waited += game.actor is me
        foe.hp = me.hp = HERO_HP
        game.act("m", FlatRng())
    assert waited == SKILL_COOLDOWN


def test_dodge_and_full_block_stop_a_debuff_but_not_a_buff():
    game = duel()
    game.f[0].weapon, game.f[1].weapon = AXE, DAGGER
    game.act("k", type("Lucky", (FlatRng,), {"random": lambda self: 0.0})())
    assert game.f[1].hp == HERO_HP and not game.f[1].left(WEAK)
    game = duel()
    game.f[0].weapon, game.f[1].guard = BOW, 1
    game.f[1].give(WARD, 2)
    game.act("k", FlatRng())
    assert game.f[1].hp == HERO_HP and not game.f[1].left(EXPOSED)
    game = duel()
    game.f[0].weapon, game.f[1].weapon = DOOR, DAGGER
    game.act("k", type("Lucky", (FlatRng,), {"random": lambda self: 0.0})())
    assert game.f[1].hp == HERO_HP and game.f[0].left(WARD) == 2


def test_skill_range():
    for weapon, dist, allowed in ((AXE, 1, False), (AXE, 0, True), (BOW, 3, True), (BOW, 0, True), (BOW, 4, False)):
        game = duel(dist=dist)
        game.f[0].weapon = weapon
        assert game.legal("k") is allowed


def test_monster_hits_can_leave_an_effect():
    game = Game([Fighter(1, weapon=AXE), Fighter(0, 3, 9, SPEAR)], dist=0, turn=1, depth=1)
    game.play("m", FlatRng())
    assert game.f[0].left(BLEED) == 3


def test_effects_and_cooldown_clear_after_a_room():
    game = Game([Fighter(1, weapon=AXE), Fighter(0, 1, 1, SLAM)], dist=0, depth=1)
    game.f[0].give(BLEED, 5)
    game.f[0].give(RECHARGE, 5)
    game.act("m", FlatRng())
    assert not game.f[1].hp and not game.f[0].timers


def test_bleed_and_deathmatch_never_end_in_a_draw():
    for hp in (1, 2):
        game = duel(turn=DEATHMATCH_TURN)
        for x in game.f:
            x.hp, x.weapon = hp, DAGGER
            x.give(BLEED, 5)
        game.act("m", FlatRng())
        assert [x.hp for x in game.f] == [hp, 0]
        game = duel(turn=DEATHMATCH_TURN)
        game.f[0].hp = hp
        game.f[0].give(BLEED, 5)
        game.act("g", FlatRng())
        assert game.over and game.f[1].hp


def test_every_state_has_a_legal_move():
    for weapon in PLAYER_WEAPONS:
        for dist in range(5):
            for turn in (2, DEATHMATCH_TURN):
                game = duel(dist=dist, turn=turn)
                game.f[0].weapon, game.f[0].guard, game.f[0].timers = weapon, 1, 8**TIMERS - 1
                assert any(game.legal(m) for m in "abmsgk")


def test_board_explains_active_effects_and_the_skill():
    game = duel()
    game.f[0].give(BLEED, 2)
    fighters, _, status = game.render()
    assert "🩸2" in fighters and EFFECTS[BLEED].text in fighters and EFFECTS[WEAK].text not in fighters
    assert "**Cripple**" in status
    game.act("k", FlatRng())
    game.act("m", FlatRng())
    assert game.label("k") == f"Cripple (⏳{SKILL_COOLDOWN})"


# endregion


# region Forfeit


@pytest.mark.parametrize("uid, winner", [(1, 2), (2, 1)])
def test_either_player_can_forfeit(uid, winner):
    game = duel()
    assert game.legal("f")
    game.forfeit(uid)
    assert game.over and not game.moves
    assert f"<@{winner}> wins" in game.render()[-1]


@pytest.mark.parametrize("uid", [1, 2])
@pytest.mark.parametrize("picked", [False, True])
def test_duel_can_be_called_off_while_picking(uid, picked):
    game = Game([Fighter(1), Fighter(2)])
    if picked:
        game.act("3", FlatRng())
    assert game.label("f") == "Decline"
    game.forfeit(uid)
    assert game.over and not game.moves
    assert game.render() == ["The duel was called off."]


@pytest.mark.parametrize("dist, text", [(0, "Face to face"), (1, "1 step apart"), (2, "2 steps apart")])
def test_distance_has_its_own_section(dist, text):
    game = Game([Fighter(1, weapon=DAGGER), Fighter(2, weapon=DAGGER)], dist=dist, turn=2)
    fighters, distance, status = game.render()
    assert text in distance and text not in fighters + status


def test_no_forfeit_in_dungeon():
    game = Game([Fighter(1), Fighter(0, 1)])
    assert not game.legal("f")
    game.act("3", random.Random(1))
    assert not game.legal("f")


# endregion
