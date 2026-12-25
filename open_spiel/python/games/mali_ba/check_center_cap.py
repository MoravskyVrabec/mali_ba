"""Checks centers_per_player (added for rules 0.8D) by playing random games with the
limit off and on:

  * -1 (the default, the 0.8D rule): no limit; some players should get more than
    the test limit's number of centers;
  * a limit (default 2): no player ever has more centers than that, and once a player
    has that many, no upgrade is offered to them.

A center never leaves the board, so a player's centers are counted from their upgrades.

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. \\
      python -m mali_ba.check_center_cap --games 30
"""
import argparse
import os
import random
import re
import tempfile
from collections import Counter

import pyspiel

INI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mali_ba.ini")


def ini_with(value):
    with open(INI, encoding="utf-8") as f:
        text = f.read()
    text, n = re.subn(r"(?m)^centers_per_player\s*=.*$", f"centers_per_player = {value}", text)
    if not n:
        text = text.replace("[Rules]\n", f"[Rules]\ncenters_per_player = {value}\n", 1)
    fd, out = tempfile.mkstemp(suffix=".ini")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return out


def run(value, games, max_moves, seed):
    path = ini_with(value)
    try:
        game = pyspiel.load_game("mali_ba", {"config_file": path})
        rng = random.Random(seed)
        stats = {"most_centers": 0, "upgrades_offered_at_limit": 0, "upgrades": 0}
        for _ in range(games):
            state = game.new_initial_state()
            centers = Counter()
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
                ups = [a for a, n in names.items() if n.startswith("UpgradePost")]
                if ups and value >= 0 and centers[p] >= value:
                    stats["upgrades_offered_at_limit"] += 1
                # favour upgrades so the limit is reached often
                a = ups[0] if ups and rng.random() < 0.8 else rng.choice(legal)
                if names[a].startswith("UpgradePost"):
                    centers[p] += 1
                    stats["upgrades"] += 1
                state.apply_action(a)
            stats["most_centers"] = max(stats["most_centers"], max(centers.values(), default=0))
        return stats
    finally:
        os.unlink(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", type=int, default=30)
    ap.add_argument("--max_moves", type=int, default=600)
    ap.add_argument("--limit", type=int, default=2)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    ok = True
    off = run(-1, args.games, args.max_moves, args.seed)
    print(f"centers_per_player = -1: {off}")
    if off["most_centers"] <= args.limit:
        print(f"  FAIL: with no limit some player should pass {args.limit} centers "
              "(try more games)")
        ok = False
    on = run(args.limit, args.games, args.max_moves, args.seed)
    print(f"centers_per_player = {args.limit}:  {on}")
    if on["most_centers"] > args.limit or on["upgrades_offered_at_limit"]:
        print("  FAIL: the limit was not kept (old engine build?)")
        ok = False
    print("OK" if ok else "FAILED")


if __name__ == "__main__":
    main()
