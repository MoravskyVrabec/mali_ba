"""Checks two route settings added for rules 0.8D, by playing random games that favour
trade routes:

  * max_active_routes (default -1, no limit): with 2, no player ever has more than 2
    active routes; declaring at the limit replaces one of the player's routes, and the
    new route takes that route's place in the route list (so front ends keep its marker);
  * allow_route_extension (default false): when true, a route holding every center of
    one of the player's routes, and more, may replace (extend) it.

Also: with the defaults no route is ever replaced, and in every mode no two of a
player's active routes share more than max_shared_centers_between_routes centers;
max_active_routes = 0 is refused.

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. \\
      python -m mali_ba.check_route_options --games 30
"""
import argparse
import json
import os
import random

import pyspiel

from mali_ba.check_route_and_limit import ini_with, ms_phase

MAX_SHARED = 2


def routes_of(state):
    return json.loads(pyspiel.mali_ba.downcast_state(state).serialize()).get("tradeRoutes", [])


def mine(routes, owner):
    return [r for r in routes if r["owner"] == owner and r.get("active", True)]


def load(values):
    path = ini_with(**values)
    try:
        return pyspiel.load_game("mali_ba", {"config_file": path})
    finally:
        os.unlink(path)


def play(values, games, seed, prefer_replace):
    """Random games; returns stats and the problems found."""
    game = load(values)
    rng = random.Random(seed)
    st = {"declared": 0, "replaced": 0, "extended": 0, "most_routes": 0, "problems": []}
    for _ in range(games):
        state = game.new_initial_state()
        for _ in range(900):
            if state.is_terminal():
                break
            if state.is_chance_node():
                acts, probs = zip(*state.chance_outcomes())
                state.apply_action(rng.choices(acts, probs)[0])
                continue
            p = state.current_player()
            legal = state.legal_actions()
            names = {a: state.action_to_string(p, a) for a in legal}
            routes = [a for a, n in names.items() if n.startswith("DeclareRoute")]
            ups = [a for a, n in names.items() if n.startswith("UpgradePost")]
            if routes and ms_phase(state) == "OPTIONAL_ROUTE":
                before = routes_of(state)
                # what each option does: the id of the route it replaces, or None
                effect = {}
                for a in routes:
                    c = state.clone()
                    c.apply_action(a)
                    gone = {r["id"] for r in before} - {r["id"] for r in routes_of(c)}
                    effect[a] = next(iter(gone)) if gone else None
                repl = [a for a in routes if effect[a] is not None]
                a = rng.choice(repl) if repl and rng.random() < prefer_replace else rng.choice(routes)
                state.apply_action(a)
                after = routes_of(state)
                new = [r for r in after if r["id"] not in {b["id"] for b in before}]
                if len(new) != 1:
                    st["problems"].append(f"{names[a]}: {len(new)} new routes")
                    continue
                new = new[0]
                st["declared"] += 1
                old_id = effect[a]
                if old_id is not None:
                    st["replaced"] += 1
                    old = next(r for r in before if r["id"] == old_id)
                    if set(old["hexes"]) < set(new["hexes"]):
                        st["extended"] += 1
                    # the new route sits where the old one was
                    if [r["id"] for r in before].index(old_id) != [r["id"] for r in after].index(new["id"]):
                        st["problems"].append("a replacing route did not take the old route's place")
                own = mine(after, new["owner"])
                st["most_routes"] = max(st["most_routes"], len(own))
                for i in range(len(own)):
                    for j in range(i + 1, len(own)):
                        shared = len(set(own[i]["hexes"]) & set(own[j]["hexes"]))
                        if shared > MAX_SHARED:
                            st["problems"].append(f"two routes share {shared} centers")
                continue
            if routes:
                a = rng.choice(routes)
            elif ups and rng.random() < 0.7:
                a = rng.choice(ups)
            else:
                a = rng.choice(legal)
            state.apply_action(a)
    return st


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", type=int, default=30)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    ok = True

    def report(label, st):
        print(f"{label}: {st['declared']} routes declared, {st['replaced']} replaced "
              f"({st['extended']} extensions), most active routes for one player {st['most_routes']}")
        for p in sorted(set(st["problems"])):
            print("  FAIL:", p)
        return not st["problems"]

    d = play({}, args.games, args.seed, 0.0)
    ok &= report("defaults (no limit, no extension)", d)
    if d["replaced"]:
        print("  FAIL: a route was replaced with the defaults")
        ok = False

    lim = play({"max_active_routes": 2}, args.games, args.seed, 0.0)
    ok &= report("max_active_routes = 2", lim)
    if lim["most_routes"] > 2:
        print("  FAIL: a player had more than 2 routes")
        ok = False
    if not lim["replaced"]:
        print("  FAIL: no route was given up at the limit (old engine build? try more games)")
        ok = False

    ext = play({"allow_route_extension": "true"}, args.games, args.seed, 0.8)
    ok &= report("allow_route_extension = true", ext)
    if ext["replaced"] != ext["extended"]:
        print("  FAIL: with no limit, a route was replaced by one that does not extend it")
        ok = False
    if not ext["extended"]:
        print("  FAIL: no route was extended (old engine build? try more games)")
        ok = False

    both = play({"max_active_routes": 2, "allow_route_extension": "true"}, args.games, args.seed, 0.5)
    ok &= report("both", both)
    if both["most_routes"] > 2:
        print("  FAIL: a player had more than 2 routes")
        ok = False

    try:
        load({"max_active_routes": 0})
        print("max_active_routes = 0: loaded\n  FAIL: it should be refused (old engine build?)")
        ok = False
    except Exception as e:                    # SpielFatalError
        print(f"max_active_routes = 0: refused ({str(e).splitlines()[0][:70]})")
    print("OK" if ok else "FAILED")


if __name__ == "__main__":
    main()
