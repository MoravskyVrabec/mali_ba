"""Checks two settings added for rules 0.8D, by playing random games:

  * max_centers_per_route (default 5, as the engine always had): with 3, no declared
    trade route has more than 3 centers; with 5, some route has more than 3;
  * end_at_max_play_moves (default true, for training; the game server sets false):
    with max_play_moves = 60, true ends every game by move 60, false lets games go on.

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. \\
      python -m mali_ba.check_route_and_limit --games 30
"""
import argparse
import json
import os
import random
import re
import tempfile

import pyspiel

INI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mali_ba.ini")


def ini_with(**values):
    with open(INI, encoding="utf-8") as f:
        text = f.read()
    for k, v in values.items():
        text, n = re.subn(rf"(?m)^{k}\s*=.*$", f"{k} = {v}", text)
        if not n:
            text = text.replace("[Rules]\n", f"[Rules]\n{k} = {v}\n", 1)
    fd, out = tempfile.mkstemp(suffix=".ini")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return out


def ms_phase(state):
    return str(pyspiel.mali_ba.downcast_state(state).current_phase()).split(".")[-1]


def play(values, games, max_moves, seed, favour_routes):
    """Random games (favouring route declarations); returns (longest route, play moves
    at the end of each game)."""
    path = ini_with(**values)
    try:
        game = pyspiel.load_game("mali_ba", {"config_file": path})
    finally:
        os.unlink(path)
    rng = random.Random(seed)
    longest, lengths = 0, []
    for _ in range(games):
        state = game.new_initial_state()
        play_moves = 0
        for _ in range(max_moves):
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
            if favour_routes and routes:
                a = rng.choice(routes)
            elif favour_routes and ups and rng.random() < 0.7:
                a = rng.choice(ups)
            else:
                a = rng.choice(legal)
            if ms_phase(state) != "PLACE_TOKEN":
                play_moves += 1
            state.apply_action(a)
        ms = pyspiel.mali_ba.downcast_state(state)
        for r in json.loads(ms.serialize()).get("tradeRoutes", []):
            longest = max(longest, len(r["hexes"]))
        lengths.append((play_moves, state.is_terminal()))
    return longest, lengths


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", type=int, default=30)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    ok = True

    big, _ = play({}, args.games, 900, args.seed, True)
    small, _ = play({"max_centers_per_route": 3}, args.games, 900, args.seed, True)
    print(f"max_centers_per_route = 5 (default): longest route {big} centers")
    print(f"max_centers_per_route = 3:           longest route {small} centers")
    if small > 3:
        print("  FAIL: a route has more than 3 centers (old engine build?)")
        ok = False
    if big <= 3:
        print("  FAIL: with the default no route passed 3 centers (try more games)")
        ok = False

    # A short limit; max_play_moves is in [Training], so replace it there.
    _, on = play({"max_play_moves": 60, "end_at_max_play_moves": "true"}, args.games, 200, args.seed, False)
    _, off = play({"max_play_moves": 60, "end_at_max_play_moves": "false"}, args.games, 200, args.seed, False)
    on_long = sum(1 for n, t in on if n > 60)
    off_long = sum(1 for n, t in off if n > 60)
    print(f"end_at_max_play_moves = true,  max_play_moves = 60: games past move 60: {on_long} of {len(on)}")
    print(f"end_at_max_play_moves = false, max_play_moves = 60: games past move 60: {off_long} of {len(off)}")
    if on_long:
        print("  FAIL: a game went past the limit with the limit on")
        ok = False
    if not off_long:
        print("  FAIL: with the limit off no game went past it (old engine build?)")
        ok = False
    print("OK" if ok else "FAILED")


if __name__ == "__main__":
    main()
