"""Checks the per-seat income block (SetIncomeBlockSeats, 2026-12-22) by playing random
games the way the game server sets them up: block_consecutive_income off in the ini,
and only some seats blocked (bots, in human play). In every position it checks:

  * a blocked seat that took income on its last turn is not offered income again,
    neither in the game nor in a copy of it (bots search copies; before 2026-12-22 a
    copy forgot who had just taken income);
  * an unblocked seat may take income twice in a row (the block is not a game rule).

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. \\
      python -m mali_ba.check_income_block --games 20
"""
import argparse
import os
import random
import re
import sys
import tempfile

import pyspiel

INI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mali_ba.ini")


def ini_without_block(path):
    """A copy of the ini with block_consecutive_income = false (as the server uses)."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    text, n = re.subn(r"(?m)^block_consecutive_income\s*=.*$", "block_consecutive_income = false", text)
    if not n:
        text += "\n[Rules]\nblock_consecutive_income = false\n"
    fd, out = tempfile.mkstemp(suffix=".ini")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", type=int, default=20)
    ap.add_argument("--max_moves", type=int, default=600)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--blocked", default="1,2", help="seats to block (comma-separated)")
    args = ap.parse_args()

    ini = ini_without_block(INI)
    try:
        game = pyspiel.load_game("mali_ba", {"config_file": ini})
        probe = pyspiel.mali_ba.downcast_state(game.new_initial_state())
        if not hasattr(probe, "set_income_block_seats"):
            sys.exit("this engine build has no set_income_block_seats: build first")
        blocked = {int(s) for s in args.blocked.split(",") if s.strip()}
        rng = random.Random(args.seed)
        fails, blocked_ok, free_repeats = [], 0, 0
        for gi in range(args.games):
            state = game.new_initial_state()
            pyspiel.mali_ba.downcast_state(state).set_income_block_seats(sorted(blocked))
            last_income = {}
            for _ in range(args.max_moves):
                if state.is_terminal():
                    break
                if state.is_chance_node():
                    acts, probs = zip(*state.chance_outcomes())
                    state.apply_action(rng.choices(acts, probs)[0])
                    continue
                p = state.current_player()
                ms = pyspiel.mali_ba.downcast_state(state)
                in_play = str(ms.current_phase()).split(".")[-1].upper() in ("PLAY", "KPLAY")
                legal = state.legal_actions()
                income = [a for a in legal if state.action_to_string(p, a) == "TakeIncome"]
                if in_play and last_income.get(p):
                    copy_has = any(state.clone().action_to_string(p, a) == "TakeIncome"
                                   for a in state.clone().legal_actions())
                    if p in blocked:
                        if income or copy_has:
                            fails.append((gi, p, "game" if income else "copy"))
                        else:
                            blocked_ok += 1
                    elif income:
                        free_repeats += 1
                a = rng.choice(income) if income and rng.random() < 0.5 else rng.choice(legal)
                if in_play:
                    last_income[p] = state.action_to_string(p, a) == "TakeIncome"
                state.apply_action(a)
    finally:
        os.unlink(ini)
    print(f"{args.games} random games, block_consecutive_income off, seats {sorted(blocked)} blocked")
    print(f"  blocked seat after its income turn, income correctly not offered: {blocked_ok}")
    print(f"  unblocked seat after its income turn, income offered again: {free_repeats}"
          + ("" if free_repeats else "  (expected > 0)"))
    if fails:
        print(f"  FAIL: {len(fails)} times a blocked seat was offered income again,"
              f" e.g. game {fails[0][0]} seat {fails[0][1]} (in the {fails[0][2]})")
    else:
        print("  OK: blocked seats were never offered income twice in a row")


if __name__ == "__main__":
    main()
