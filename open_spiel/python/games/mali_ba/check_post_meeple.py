"""Checks mancala_post_requires_meeple (honoured from the 2026-12-23 engine) by playing
random games with it off and on:

  * off (the default): a post may go on a hex with no meeple, paid with one common good
    (phase OPTIONAL_POST_PAYMENT comes up);
  * on: PlacePost is never offered on a hex with no meeple, so that phase never comes up.

Also checks the goods are named "Palm oil" (2026-12-23 rename).

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. \\
      python -m mali_ba.check_post_meeple --games 30
"""
import argparse
import json
import os
import random
import re
import tempfile

import pyspiel

INI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mali_ba.ini")


def ini_with(value):
    with open(INI, encoding="utf-8") as f:
        text = f.read()
    text, n = re.subn(r"(?m)^mancala_post_requires_meeple\s*=.*$",
                      f"mancala_post_requires_meeple = {value}", text)
    if not n:
        text = text.replace("[Rules]\n", f"[Rules]\nmancala_post_requires_meeple = {value}\n", 1)
    fd, out = tempfile.mkstemp(suffix=".ini")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return out


def run(value, games, max_moves, seed):
    path = ini_with(value)
    try:
        game = pyspiel.load_game("mali_ba", {"config_file": path})
        rng = random.Random(seed)
        stats = {"posts_offered": 0, "posts_without_meeple": 0, "post_payments": 0}
        for _ in range(games):
            state = game.new_initial_state()
            for _ in range(max_moves):
                if state.is_terminal():
                    break
                if state.is_chance_node():
                    acts, probs = zip(*state.chance_outcomes())
                    state.apply_action(rng.choices(acts, probs)[0])
                    continue
                ms = pyspiel.mali_ba.downcast_state(state)
                phase = str(ms.current_phase()).split(".")[-1]
                legal = state.legal_actions()
                p = state.current_player()
                names = {a: state.action_to_string(p, a) for a in legal}
                if phase == "OPTIONAL_POST_PAYMENT":
                    stats["post_payments"] += 1
                if "PlacePost" in names.values():
                    stats["posts_offered"] += 1
                    hexk = json.loads(ms.serialize()).get("midTurnState", {}).get("lastActionHex")
                    if not (json.loads(ms.serialize()).get("hexMeeples") or {}).get(hexk):
                        stats["posts_without_meeple"] += 1
                # favour posts so the question comes up often
                post = [a for a, n in names.items() if n == "PlacePost"]
                state.apply_action(post[0] if post and rng.random() < 0.8 else rng.choice(legal))
        return game, stats
    finally:
        os.unlink(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", type=int, default=30)
    ap.add_argument("--max_moves", type=int, default=600)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    ok = True
    game, off = run("false", args.games, args.max_moves, args.seed)
    print(f"requires_meeple = false: {off}")
    if not (off["posts_without_meeple"] and off["post_payments"]):
        print("  FAIL: posts on hexes with no meeple (paid with a good) should come up")
        ok = False
    _, on = run("true", args.games, args.max_moves, args.seed)
    print(f"requires_meeple = true:  {on}")
    if on["posts_without_meeple"] or on["post_payments"]:
        print("  FAIL: a post was offered on a hex with no meeple (old engine build?)")
        ok = False
    goods = {c.common_good for c in pyspiel.mali_ba.downcast_game(game).get_cities()}
    if "Palm oil" not in goods:
        print(f"  FAIL: no 'Palm oil' among the goods ({sorted(goods)}): rebuild the engine")
        ok = False
    print("OK" if ok else "FAILED")


if __name__ == "__main__":
    main()
