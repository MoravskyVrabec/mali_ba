"""Checks the 0.9E01 engine switches: meeple_removal = traders and the set scoring.

  A. Defaults (the 0.8D rules): random games never enter the new phases, and every
     player's set points equal the 0.8D rule recomputed here.
  B. traders, bots removing (no seat chooses): every turn removes exactly the meeples
     the rules ask for, or fewer only when the current hex and its neighbours are left
     empty; goods never go negative; set points (set_max_kinds 8, sets_scored 2)
     equal the best split recomputed here.
  C. traders, every seat choosing (as humans do in the game server): the meeple
     choices are exactly the hexes around with meeples, each choice phase offers a
     real choice, and the turn totals hold as in B.
  D. Staged upgrades with too few meeples around: the goods paid for the missing
     meeples (2 common goods or 1 rare good each, or all goods when too few).
  E. Staged goods: the engine's set points for holdings where the cap on kinds leaves
     goods for further sets (ten single goods, cap 8: sets of 8 and 2 = 63), the
     rules document's example (90), and other points from the ini
     (score_unique_goods, score_unique_goods_bonus).
  F. traders_shortfall_points: in random games every upgrade and route adds exactly its
     missing meeples to the player's count and takes no goods for them; each costs the
     points, in the breakdown and in who wins; copies and saved games keep the count.

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. \\
      python -m mali_ba.check_traders --games 20
"""
import argparse
import json
import os
import random
import re

import pyspiel

from mali_ba.check_route_and_limit import ini_with, ms_phase

DIRS = [(1, -1, 0), (1, 0, -1), (0, 1, -1), (-1, 1, 0), (-1, 0, 1), (0, -1, 1)]
TABLE = {1: 1, 2: 3, 3: 6, 4: 11, 5: 19, 6: 30, 7: 45, 8: 60, 9: 75, 10: 90, 11: 110}
# The 0.8D rules for every setting this script depends on, whatever mali_ba.ini holds now.
BASE = dict(meeple_removal="classic", set_max_kinds=0, sets_scored=0, sets_include_rare="true",
            score_unique_goods="1,3,6,11,19,30,45,60,75,90,110", score_unique_goods_bonus=20,
            max_centers_per_route=5, allow_route_extension="false", max_active_routes=-1,
            end_game_finish_round="false", end_game_last_turn_each="false",
            end_game_trigger_bonus=0, traders_remove_mancala_end=1, traders_remove_post=2,
            traders_remove_upgrade=2, traders_remove_route="2,3,4,5", traders_shortfall_common=2,
            traders_shortfall_rare=1, traders_shortfall_actions="upgrade,route",
            traders_shortfall_points=0)
TRADERS = dict(meeple_removal="traders", max_centers_per_route=6, set_max_kinds=8,
               sets_scored=2, end_game_finish_round="true")
FAILS = []


def fail(msg):
    FAILS.append(msg)
    if len(FAILS) <= 15:
        print("  FAIL:", msg)


def key(h):
    return tuple(int(v) for v in h.strip("()").split(","))


def load(values):
    path = ini_with(**{**BASE, **values})
    try:
        return pyspiel.load_game("mali_ba", {"config_file": path})
    finally:
        os.unlink(path)


def snap(state):
    return json.loads(pyspiel.mali_ba.downcast_state(state).serialize())


def meeples(j):
    return {key(h): len(v) for h, v in j["hexMeeples"].items()}


def pool(j, hexkey):
    m = meeples(j)
    x, y, z = hexkey
    return m.get(hexkey, 0) + sum(m.get((x + a, y + b, z + c), 0) for a, b, c in DIRS)


def routes(j, owner):
    return [frozenset(key(h) for h in r["hexes"]) for r in j["tradeRoutes"]
            if r["owner"] == owner and r.get("active", True)]


def set_points(counts, max_kinds=0, sets_scored=0, table=None, more=20):
    """The best split: set t takes as many types as are left (G(t) = sum min(c, t)),
    at most max_kinds; with a cap the goods left out make further sets."""
    table = table or TABLE
    counts = [c for c in counts if c > 0]
    if not counts:
        return 0
    n = min(sets_scored, sum(counts)) if sets_scored else sum(counts)
    total = used = 0
    for t in range(1, n + 1):
        size = sum(min(c, t) for c in counts) - used
        if max_kinds:
            size = min(size, max_kinds)
        if size <= 0:
            break
        total += table[size] if size <= len(table) else table[len(table)] + more * (size - len(table))
        used += size
    return total


def check_sets(state, max_kinds, sets_scored, where):
    ms = pyspiel.mali_ba.downcast_state(state)
    got = [int(v) for v in re.findall(r"Unique goods sets:\s+(-?\d+) pts", ms.get_score_breakdown_string())]
    j = snap(state)
    for p in range(len(got)):
        counts = [c for c in j["commonGoods"][p].values()] + [c for c in j["rareGoods"][p].values()]
        want = set_points(counts, max_kinds, sets_scored)
        if got[p] != want:
            fail(f"{where}: player {p} set points {got[p]}, expected {want} (goods {sorted(counts)})")


def pick(rng, state, names):
    routes_ = [a for a, n in names.items() if n.startswith("DeclareRoute")]
    ups = [a for a, n in names.items() if n.startswith("UpgradePost")]
    posts = [a for a, n in names.items() if n == "PlacePost"]
    if routes_ and rng.random() < 0.8:
        return rng.choice(routes_)
    if ups and rng.random() < 0.6:
        return rng.choice(ups)
    if posts and rng.random() < 0.8:
        return posts[0]
    return rng.choice(list(names))


def play(game, games, seed, choosers, traders, max_kinds, sets_scored, label, max_moves=900):
    rng = random.Random(seed)
    stats = {"turns": 0, "short": 0, "choices": 0, "pay_choices": 0, "posts_on_empty": 0}
    rules = {"mancala": 1, "post": 2, "upgrade": 2}
    for g in range(games):
        state = game.new_initial_state()
        turn = None   # (player, meeples at start, actions)
        for _ in range(max_moves):
            if state.is_terminal():
                break
            if state.is_chance_node():
                acts, probs = zip(*state.chance_outcomes())
                state.apply_action(rng.choices(acts, probs)[0])
                if choosers:
                    pyspiel.mali_ba.downcast_state(state).set_goods_choice_seats(list(range(game.num_players())))
                continue
            phase = ms_phase(state)
            p = state.current_player()
            if phase == "PLAY":
                j = snap(state)
                if turn is not None:
                    check_turn(turn, j, traders, rules, stats, f"{label} game {g}")
                turn = (p, sum(meeples(j).values()), [], j)
            if not traders and phase in ("MEEPLE_REMOVAL", "SHORTFALL_PAYMENT"):
                fail(f"{label}: phase {phase} under the classic rules")
            legal = state.legal_actions()
            names = {a: state.action_to_string(p, a) for a in legal}
            if phase == "MEEPLE_REMOVAL":
                stats["choices"] += 1
                mid = snap(state)["midTurnState"]
                rh = key(mid["removalHex"])
                m = meeples(snap(state))
                around = {rh} | {(rh[0] + a, rh[1] + b, rh[2] + c) for a, b, c in DIRS}
                want = {h for h in around if m.get(h, 0) > 0}
                got = {key(n.split("_", 1)[1]) for n in names.values()}
                if got != want:
                    fail(f"{label} game {g}: removal choices {sorted(got)} != hexes with meeples {sorted(want)}")
                if len(legal) < 2:
                    fail(f"{label} game {g}: removal phase with only {len(legal)} choice")
                if not choosers:
                    fail(f"{label} game {g}: a removal choice for a seat that doesn't choose")
            if phase == "SHORTFALL_PAYMENT":
                stats["pay_choices"] += 1
                if len(legal) < 2:
                    fail(f"{label} game {g}: shortfall payment with only {len(legal)} choice")
                if not choosers:
                    fail(f"{label} game {g}: a payment choice for a seat that doesn't choose")
            a = pick(rng, state, names)
            if turn is not None:
                if names[a] == "PlacePost" and traders and meeples(snap(state)).get(
                        key(snap(state)["midTurnState"]["lastActionHex"]), 0) == 0:
                    stats["posts_on_empty"] += 1
                turn[2].append((names[a], phase))
            state.apply_action(a)
            j = snap(state)
            for pl in range(game.num_players()):
                for kind in ("commonGoods", "rareGoods"):
                    if any(v < 0 for v in j[kind][pl].values()):
                        fail(f"{label} game {g}: negative {kind} for player {pl}")
        check_sets(state, max_kinds, sets_scored, f"{label} game {g}")
    return stats


def check_turn(turn, j_after, traders, rules, stats, where):
    p, start, actions, j_before = turn
    stats["turns"] += 1
    names = [n for n, _ in actions]
    removed = start - sum(meeples(j_after).values())
    if not traders:
        return
    need = 0
    if names and names[0].startswith("StartMancala"):
        need += rules["mancala"] + (rules["post"] if "PlacePost" in names else 0)
    if names and names[0].startswith("UpgradePost"):
        need += rules["upgrade"]
    if any(n.startswith("DeclareRoute") for n in names):
        before, after = set(routes(j_before, p)), set(routes(j_after, p))
        new = list(after - before)
        if len(new) != 1:
            fail(f"{where}: a route was declared but {len(new)} new routes appeared")
            return
        need += len(new[0]) - 1          # traders_remove_route = 2,3,4,5
    hexkey = key(j_after["midTurnState"]["lastActionHex"])
    if removed > need:
        fail(f"{where}: {removed} meeples removed, only {need} due ({names[:3]}...)")
    elif removed < need:
        stats["short"] += 1
        if pool(j_after, hexkey) != 0:
            fail(f"{where}: {removed} of {need} meeples removed but {pool(j_after, hexkey)} left around {hexkey}")


def staged(game, seed):
    """Upgrades staged with too few meeples around; returns the number of cases run."""
    rng = random.Random(seed)
    cases = [
        # (meeples around, commons, rares, expected commons left, rares left)
        (0, {"Millet": 4, "Salt": 3}, {}, 0, 0),      # upgrade 3; 2 missing: 4 commons
        (0, {"Millet": 3, "Salt": 2}, {"Kora": 1}, 0, 0),  # upgrade 3; 2 commons + Kora
        (0, {"Millet": 4}, {}, 0, 0),                  # upgrade 3; 1 left, too few: all
        (1, {"Millet": 3, "Salt": 3}, {}, 1, 0),       # upgrade 3; 1 missing: 2 commons
        (2, {"Millet": 3, "Salt": 3}, {}, 3, 0),       # upgrade 3; none missing
    ]
    done = 0
    for _ in range(40):
        if done == len(cases):
            break
        state = game.new_initial_state()
        for _ in range(600):
            if state.is_terminal():
                break
            if state.is_chance_node():
                acts, probs = zip(*state.chance_outcomes())
                state.apply_action(rng.choices(acts, probs)[0])
                continue
            p = state.current_player()
            j = snap(state)
            mine = [key(h) for h, posts in j["tradePosts"].items()
                    if any(x["owner"] == p and x["type"] == 1 for x in posts)]
            if ms_phase(state) == "PLAY" and mine and done < len(cases):
                around_n, commons, rares, want_c, want_r = cases[done]
                hx = mine[0]
                fmt = next(iter(j["tradePosts"]))
                as_key = (lambda h: "(%d,%d,%d)" % h) if fmt.startswith("(") else (lambda h: "%d,%d,%d" % h)
                around = [hx] + [(hx[0] + a, hx[1] + b, hx[2] + c) for a, b, c in DIRS]
                for h in around:
                    j["hexMeeples"].pop(as_key(h), None)
                if around_n:
                    j["hexMeeples"][as_key(hx)] = [0] * around_n
                j["commonGoods"][p] = dict(commons)
                j["rareGoods"][p] = dict(rares)
                s2 = game.deserialize_state(json.dumps(j))
                ups = [a for a in s2.legal_actions()
                       if s2.action_to_string(p, a) == "UpgradePost_" + str(hx).replace(" ", "")]
                if not ups:
                    ups = [a for a in s2.legal_actions() if s2.action_to_string(p, a).startswith("UpgradePost_")
                           and key(s2.action_to_string(p, a).split("_", 1)[1]) == hx]
                if not ups:
                    break
                s2.apply_action(ups[0])
                if ms_phase(s2) == "OPTIONAL_ROUTE":
                    s2.apply_action(0)   # Pass: no route
                j2 = snap(s2)
                got_c = sum(j2["commonGoods"][p].values())
                got_r = sum(j2["rareGoods"][p].values())
                if (got_c, got_r) != (want_c, want_r):
                    fail(f"staged case {done}: {around_n} meeple(s) around, goods {commons} {rares}: "
                         f"left {got_c} common / {got_r} rare, expected {want_c} / {want_r}")
                done += 1
                break
            legal = state.legal_actions()
            state.apply_action(pick(rng, state, {a: state.action_to_string(p, a) for a in legal}))
    return done


def staged_sets():
    """Set points for staged holdings; returns the number of cases checked."""
    cities = pyspiel.mali_ba.downcast_game(load({})).get_cities()
    commons = sorted({c.common_good for c in cities})
    rares = sorted({c.rare_good for c in cities})
    singles = lambda n: [1] * n
    slower = dict(TRADERS, set_max_kinds=12, score_unique_goods="1,3,6,10,15,21,28,36,44",
                  score_unique_goods_bonus=8)
    cases = [
        # (rule values, common counts, rare counts, set points; each checked here too)
        (TRADERS, singles(10), [], 63),                    # sets of 8 and 2
        (TRADERS, [3, 3, 2, 1, 1, 1, 1], [2, 1, 1], 90),   # the rules document's example
        ({}, singles(10), [], 90),                         # 0.8D: one set of 10
        (dict(TRADERS, sets_include_rare="false"), singles(9), singles(3), 61),
        (TRADERS, singles(15), singles(2), 120),           # 8 + 8; the 17th not scored
        (dict(TRADERS, sets_scored=0), singles(15), singles(2), 121),   # 8 + 8 + 1
        # 12 + 5 types; 12 is past the list: 44 + 3 x 8 = 68, and 15
        (slower, singles(15), singles(2), 83),
        (slower, [2] * 9, [], 88),                         # 9 + 9, the last in the list
    ]
    for i, (values, cc, rc, want) in enumerate(cases):
        game = load(values)
        state = game.new_initial_state()
        while state.is_chance_node():
            acts, probs = zip(*state.chance_outcomes())
            state.apply_action(acts[0])
        j = snap(state)
        j["commonGoods"][0] = {commons[k]: n for k, n in enumerate(cc)}
        j["rareGoods"][0] = {rares[k]: n for k, n in enumerate(rc)}
        s2 = game.deserialize_state(json.dumps(j))
        got = [int(v) for v in re.findall(r"Unique goods sets:\s+(-?\d+) pts",
                                          pyspiel.mali_ba.downcast_state(s2).get_score_breakdown_string())]
        mk, ss = int(values.get("set_max_kinds", 0)), int(values.get("sets_scored", 0))
        listed = values.get("score_unique_goods")
        table = {n: int(v) for n, v in enumerate(listed.split(","), 1)} if listed else None
        mine = set_points(cc + ([] if values.get("sets_include_rare") == "false" else rc), mk, ss,
                          table, int(values.get("score_unique_goods_bonus", 20)))
        if mine != want:
            fail(f"staged sets case {i}: this script's set points {mine}, expected {want}")
        if not got or got[0] != want:
            fail(f"staged sets case {i}: engine set points {got[:1]}, expected {want}")
    return len(cases)


def shortfall_points(games, seed, price=5):
    """Section F; returns (upgrades and routes checked, those with missing meeples)."""
    game = load(dict(TRADERS, traders_shortfall_points=price))
    rng = random.Random(seed)
    checked = short = 0
    total = lambda s: [int(v) for v in re.findall(r"TOTAL:\s+(-?\d+)", s.get_score_breakdown_string())]
    down = pyspiel.mali_ba.downcast_state
    for g in range(games):
        state = game.new_initial_state()
        if not hasattr(down(state), "get_missing_meeples"):
            fail("F: this engine was built without traders_shortfall_points")
            return 0, 0
        for _ in range(900):
            if state.is_terminal():
                break
            if state.is_chance_node():
                acts, probs = zip(*state.chance_outcomes())
                state.apply_action(rng.choices(acts, probs)[0])
                continue
            p = state.current_player()
            names = {a: state.action_to_string(p, a) for a in state.legal_actions()}
            a = pick(rng, state, names)
            j, was = snap(state), down(state).get_missing_meeples()
            near = lambda h: sum(len(j["hexMeeples"].get("%d,%d,%d" % (h[0] + x, h[1] + y, h[2] + z), []))
                                 for x, y, z in [(0, 0, 0)] + DIRS)
            before = state.clone()
            state.apply_action(a)
            k, now = snap(state), down(state).get_missing_meeples()
            added = now[p] - was[p]
            where = f"F game {g}, {names[a]}"
            goods = [sum(x[c][p].values()) for x in (j, k) for c in ("commonGoods", "rareGoods")]
            if [v for i, v in enumerate(now) if i != p] != [v for i, v in enumerate(was) if i != p]:
                fail(f"{where}: another player's missing meeples changed")
            if names[a].startswith("UpgradePost_"):
                want = max(0, 2 - near(key(names[a].split("_", 1)[1])))
                if (goods[0] - goods[2], goods[1] - goods[3]) not in ((3, 0), (0, 1)):
                    fail(f"{where}: paid {goods[0] - goods[2]} common, {goods[1] - goods[3]} rare goods")
            elif names[a].startswith("DeclareRoute_"):
                old = {x["id"] for x in j["tradeRoutes"]}
                new = [x for x in k["tradeRoutes"] if x["id"] not in old]
                want = max(0, [2, 3, 4, 5][len(new[0]["hexes"]) - 3]
                           - near(key(j["midTurnState"]["lastActionHex"]))) if new else added
                if goods[:2] != goods[2:]:
                    fail(f"{where}: a route took goods: {goods}")
            else:
                want = 0
            if names[a].startswith(("UpgradePost_", "DeclareRoute_")):
                checked += 1
                short += added > 0
            if added != want:
                fail(f"{where}: {added} missing meeples counted, expected {want}")
            if before.clone().is_terminal() is False and down(before.clone()).get_missing_meeples() != was:
                fail(f"{where}: a copy lost the missing meeples")
            if added:
                text = down(state).get_score_breakdown_string()
                parts = [int(v) for v in re.findall(r"(-?\d+) pts", text.split("Player ")[p + 1])]
                if sum(parts) != total(down(state))[p] or -price * now[p] not in parts:
                    fail(f"{where}: the breakdown {parts} does not add up to {total(down(state))[p]}")
                again = game.deserialize_state(json.dumps(k))
                if down(again).get_missing_meeples() != now or total(down(again)) != total(down(state)):
                    fail(f"{where}: a saved game lost the missing meeples")
        if state.is_terminal():
            t, ret = total(down(state)), state.returns()
            if t[ret.index(max(ret))] != max(t):
                fail(f"F game {g}: totals {t}, but returns {ret}")
    return checked, short


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--games", type=int, default=20)
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()

    print("A. defaults (0.8D rules)")
    st = play(load({}), args.games, args.seed, choosers=False, traders=False,
              max_kinds=0, sets_scored=0, label="A")
    print(f"  {st['turns']} turns")

    print("B. traders, bots removing; sets 8 kinds, best 2")
    st = play(load(TRADERS), args.games, args.seed + 1, choosers=False, traders=True,
              max_kinds=8, sets_scored=2, label="B")
    print(f"  {st['turns']} turns, {st['short']} with too few meeples, "
          f"{st['posts_on_empty']} posts on a hex with no meeple")
    if st["short"] == 0:
        fail("B: no turn had too few meeples (run more games)")
    if st["posts_on_empty"] == 0:
        print("  (no post was placed on an empty hex in these games)")

    print("C. traders, every seat choosing")
    st = play(load(TRADERS), max(4, args.games // 2), args.seed + 2, choosers=True, traders=True,
              max_kinds=8, sets_scored=2, label="C")
    print(f"  {st['turns']} turns, {st['choices']} meeple choices, {st['pay_choices']} payment choices, "
          f"{st['short']} with too few meeples")
    if st["choices"] == 0:
        fail("C: no meeple choice was offered")

    print("D. staged upgrades with too few meeples")
    n = staged(load(TRADERS), args.seed + 3)
    print(f"  {n} of 5 cases run")
    if n < 5:
        fail(f"D: only {n} of 5 staged cases could be set up")

    print("E. staged goods: set points with a cap on kinds")
    print(f"  {staged_sets()} cases")

    print("F. points for missing meeples")
    n, short = shortfall_points(args.games, args.seed + 4)
    print(f"  {n} upgrades and routes, {short} with missing meeples")
    if not short:
        fail("F: no upgrade or route was short of meeples (run more games)")

    print("OK" if not FAILS else f"FAILED ({len(FAILS)} problems)")


if __name__ == "__main__":
    main()
