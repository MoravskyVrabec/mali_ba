"""Checks rank_tie_scoring (added for rules 0.8D) by playing random games to the end and
recomputing the longest-route and region-control points from the final board under
each setting:

  * full (the 0.8D rule): each player tied for a place gets that place's points, and the
    places they would take are skipped;
  * share: the tied players split the points of the places they cover, rounded down.

The engine's points (its score breakdown) must match the recomputed ones in every game,
and some games must have a tie (so the two settings are really compared).

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. \\
      python -m mali_ba.check_rank_ties --games 30
"""
import argparse
import json
import os
import random
import re
import tempfile
from collections import Counter

import pyspiel

INI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mali_ba.ini")
POINTS = [11, 7, 4]   # score_longest_routes and score_region_control (engine defaults)


def ini_with(value):
    with open(INI, encoding="utf-8") as f:
        text = f.read()
    text, n = re.subn(r"(?m)^rank_tie_scoring\s*=.*$", f"rank_tie_scoring = {value}", text)
    if not n:
        text = text.replace("[Rules]\n", f"[Rules]\nrank_tie_scoring = {value}\n", 1)
    fd, out = tempfile.mkstemp(suffix=".ini")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return out


def rank_points(values, share):
    """values: one number per player -> points per player (0 scores nothing)."""
    order = sorted(range(len(values)), key=lambda p: -values[p])
    out = [0] * len(values)
    i = 0
    while i < len(order) and i < len(POINTS):
        if values[order[i]] == 0:
            break
        j = i + 1
        while j < len(order) and values[order[j]] == values[order[i]]:
            j += 1
        award = sum(POINTS[i:j]) // (j - i) if share else POINTS[i]
        for k in range(i, j):
            out[order[k]] += award
        i = j
    return out


def breakdown(ms):
    """Engine points per player: (longest route ranking, region control)."""
    text = ms.get_score_breakdown_string()
    lr = [int(x) for x in re.findall(r"Longest route ranking:\s+(\d+)", text)]
    rc = [int(x) for x in re.findall(r"Region control:\s+(\d+)", text)]
    return lr, rc


def run(value, games, max_moves, seed):
    path = ini_with(value)
    try:
        game = pyspiel.load_game("mali_ba", {"config_file": path})
    finally:
        os.unlink(path)
    mg = pyspiel.mali_ba.downcast_game(game)
    region = {f"{h.x},{h.y},{h.z}": mg.get_region_for_hex(h) for h in mg.get_valid_hexes()}
    n = game.num_players()
    rng = random.Random(seed)
    stats = Counter()
    for _ in range(games):
        state = game.new_initial_state()
        for _ in range(max_moves):
            if state.is_terminal():
                break
            if state.is_chance_node():
                acts, probs = zip(*state.chance_outcomes())
                state.apply_action(rng.choices(acts, probs)[0])
            else:
                p = state.current_player()
                legal = state.legal_actions()
                names = {a: state.action_to_string(p, a) for a in legal}
                good = [a for a, s in names.items() if s.startswith(("DeclareRoute", "UpgradePost"))]
                state.apply_action(rng.choice(good) if good and rng.random() < 0.7 else rng.choice(legal))
        ms = pyspiel.mali_ba.downcast_state(state)
        board = json.loads(ms.serialize())
        longest = [0] * n
        for r in board.get("tradeRoutes", []):
            longest[r["owner"]] = max(longest[r["owner"]], len(r["hexes"]))
        want_lr = rank_points(longest, value == "share")
        want_rc = [0] * n
        for rid in mg.get_valid_region_ids():
            centers = [0] * n
            for hexk, posts in board.get("tradePosts", {}).items():
                if region.get(hexk) == rid:
                    for post in posts:
                        if post["type"] == 2:
                            centers[post["owner"]] += 1
            for p, pts in enumerate(rank_points(centers, value == "share")):
                want_rc[p] += pts
            stats["region ties"] += len([c for c, k in Counter(centers).items() if c and k > 1])
        lr, rc = breakdown(ms)
        stats["games"] += 1
        stats["route ties"] += len([v for v, k in Counter(longest).items() if v and k > 1])
        if lr != want_lr or rc != want_rc:
            stats["mismatches"] += 1
            if stats["mismatches"] <= 3:
                print(f"  {value}: engine longest {lr} region {rc}; expected {want_lr} {want_rc}"
                      f" (longest routes {longest})")
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", type=int, default=30)
    ap.add_argument("--max_moves", type=int, default=900)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    ok = True
    for value in ("full", "share"):
        stats = run(value, args.games, args.max_moves, args.seed)
        print(f"rank_tie_scoring = {value}: {dict(stats)}")
        if stats["mismatches"]:
            print(f"  FAIL: the engine's points differ from the {value} rule"
                  + (" (old engine build?)" if value == "share" else ""))
            ok = False
        if not (stats["route ties"] + stats["region ties"]):
            print("  FAIL: no ties came up, so the rule was not tested (try more games)")
            ok = False
    print("OK" if ok else "FAILED")


if __name__ == "__main__":
    main()
