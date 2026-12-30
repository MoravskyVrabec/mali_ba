"""Checks who still gets a turn after a player triggers the end of the game, under the
three finish rules, by playing random games:

  * at once      (both settings off): nobody plays after the trigger;
  * finish round (end_game_finish_round): only the seats after the trigger in the round;
  * last turn    (end_game_last_turn_each): every other seat, exactly once each.

The end condition is made easy (rare goods from 2 regions) so random games reach it. The
settings go in temporary copies of the ini; the live file is only read.

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. \\
      python -m mali_ba.check_finish_rule --games 60
"""
import argparse
import os
import random
import re
import sys
import tempfile
from collections import Counter

import pyspiel

INI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mali_ba.ini")
EASY = {"end_game_cond_rare_good_each_region": "true", "end_game_cond_rare_good_num_regions": "2",
        "main_play_start_seat": "0"}
RULES = {
    "at once": dict(end_game_finish_round="false", end_game_last_turn_each="false"),
    "finish round": dict(end_game_finish_round="true", end_game_last_turn_each="false"),
    # Both on, as when the new setting is simply added to today's ini: it must win.
    "last turn": dict(end_game_finish_round="true", end_game_last_turn_each="true"),
}


def write_ini(text, settings, path):
    for k, v in settings.items():
        text, n = re.subn(rf"(?m)^{k}\s*=.*$", f"{k} = {v}", text)
        if not n:
            text = re.sub(r"(?m)^\[Rules\]\s*$", f"[Rules]\n{k} = {v}", text, count=1)
    with open(path, "w") as f:
        f.write(text)


def expected(rule, trigger, n):
    if rule == "at once":
        return []
    if rule == "finish round":
        return list(range(trigger + 1, n))
    return [(trigger + i) % n for i in range(1, n)]


def play(game, rng, max_moves):
    """(trigger seat, seats that began a turn after the trigger's turn), or None."""
    state = game.new_initial_state()
    after, trigger, last = [], None, None
    for _ in range(max_moves):
        ms = pyspiel.mali_ba.downcast_state(state)
        if state.is_terminal():
            t = ms.get_game_end_triggering_player()
            return None if t < 0 or "end-game condition" not in ms.get_game_end_reason() \
                or "No legal moves" in ms.get_game_end_reason() else (t, after)
        if state.is_chance_node():
            acts, probs = zip(*state.chance_outcomes())
            state.apply_action(rng.choices(acts, probs)[0])
            continue
        if ms.is_final_round():
            if trigger is None:
                trigger = last = ms.get_game_end_triggering_player()
            p = state.current_player()
            if p != last:           # a new player's turn begins
                after.append(p)
                last = p
        state.apply_action(rng.choice(state.legal_actions()))
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", type=int, default=60, help="Per rule")
    ap.add_argument("--max_moves", type=int, default=1500)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--config_file", default=INI)
    args = ap.parse_args()

    text = open(args.config_file).read()
    failed = False
    with tempfile.TemporaryDirectory() as tmp:
        for rule, settings in RULES.items():
            path = os.path.join(tmp, rule.replace(" ", "_") + ".ini")
            write_ini(text, {**EASY, **settings}, path)
            game = pyspiel.load_game("mali_ba", {"config_file": path})
            n, rng = game.num_players(), random.Random(args.seed)
            seen, bad = Counter(), []
            for g in range(args.games):
                res = play(game, rng, args.max_moves)
                if res is None:
                    continue
                trigger, after = res
                seen[trigger] += 1
                if after != expected(rule, trigger, n):
                    bad.append(f"game {g}: seat {trigger} ended it, then {after} played, "
                               f"expected {expected(rule, trigger, n)}")
            untested = [s for s in range(n) if not seen[s]]
            ok = not bad and not untested
            failed |= not ok
            print(f"{rule:<13} {'PASS' if ok else 'FAIL'}  ended by seat: "
                  + "  ".join(f"{s}: {seen[s]}" for s in range(n)))
            for line in bad[:5]:
                print("   " + line)
            if untested:
                print(f"   seat(s) {untested} never ended a game; raise --games")
            if rule == "last turn" and bad:
                print("   (an engine built before 2026-12-29 ignores end_game_last_turn_each)")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
