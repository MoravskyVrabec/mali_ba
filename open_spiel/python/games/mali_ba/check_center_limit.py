"""Checks the trading-center rule (rules 0.8, "Trading Posts & Centers") by playing
random games and testing every position:

  * a non-city hex never holds more than n-1 trading centers (n = number of players);
  * a player may still place a trading post on a hex that already has n-1 centers
    (any number of players may have posts in a hex).

Before the 2026-12-22 engine fix the limit was checked when placing a post, not when
upgrading, so the first check fails on an old build and the second never happens.

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. \\
      python -m mali_ba.check_center_limit --games 40
"""
import argparse
import json
import os
import random

import pyspiel

INI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mali_ba.ini")


def centers_and_posts(state):
    """hex key -> (number of centers, set of players with a post or center)."""
    board = json.loads(pyspiel.mali_ba.downcast_state(state).serialize())
    out = {}
    for k, posts in (board.get("tradePosts") or {}).items():
        out[k] = (sum(1 for p in posts if p.get("type") == 2), {p.get("owner") for p in posts})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", type=int, default=40)
    ap.add_argument("--max_moves", type=int, default=600)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--config_file", default=INI)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    game = pyspiel.load_game("mali_ba", {"config_file": args.config_file})
    n = game.num_players()
    g = pyspiel.mali_ba.downcast_game(game)
    cities = {",".join(map(str, (c.location.x, c.location.y, c.location.z))) for c in g.get_cities()}
    limit = n - 1

    too_many, posts_on_full, full_hexes = [], 0, 0
    for gi in range(args.games):
        state = game.new_initial_state()
        before = centers_and_posts(state)
        for _ in range(args.max_moves):
            if state.is_terminal():
                break
            if state.is_chance_node():
                acts, probs = zip(*state.chance_outcomes())
                state.apply_action(rng.choices(acts, probs)[0])
            else:
                state.apply_action(rng.choice(state.legal_actions()))
            after = centers_and_posts(state)
            for k, (c, owners) in after.items():
                if k in cities:
                    continue
                if c > limit:
                    too_many.append((gi, k, c))
                was_c, was_owners = before.get(k, (0, set()))
                if was_c >= limit and owners - was_owners:
                    posts_on_full += 1           # a new player's post on a hex already at the limit
                if c >= limit and was_c < limit:
                    full_hexes += 1
            before = after
    print(f"{args.games} random games, {n} players: a non-city hex may hold {limit} centers")
    print(f"  hexes that reached {limit} centers: {full_hexes}")
    print(f"  posts placed on a hex already at {limit} centers: {posts_on_full}"
          + ("" if posts_on_full else "  (expected > 0 if such hexes came up)"))
    if too_many:
        print(f"  FAIL: {len(too_many)} positions with more than {limit} centers on a non-city hex,"
              f" e.g. game {too_many[0][0]} hex {too_many[0][1]}: {too_many[0][2]} centers")
    else:
        print(f"  OK: no non-city hex ever had more than {limit} centers")


if __name__ == "__main__":
    main()
