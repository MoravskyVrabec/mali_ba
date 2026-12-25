"""Checks the player-count settings (added for rules 0.8D):

  * NumPlayers = 2 loads and plays without a player_types setting (engines before 0.8D
    defaulted player_types to "ai,ai,ai" and refused any other count);
  * NumPlayers above max_players is refused (max_players = 3 in the 0.8D ini).

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. python -m mali_ba.check_players
"""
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
            text = text.replace("[GameSettings]\n", f"[GameSettings]\n{k} = {v}\n", 1)
    text = re.sub(r"(?m)^player_types\s*=.*\n", "", text)
    fd, out = tempfile.mkstemp(suffix=".ini")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return out


def load(**values):
    path = ini_with(**values)
    try:
        return pyspiel.load_game("mali_ba", {"config_file": path})
    finally:
        os.unlink(path)


def main():
    ok = True
    try:
        game = load(NumPlayers=2, max_players=3)
        rng = random.Random(1)
        state = game.new_initial_state()
        for _ in range(300):
            if state.is_terminal():
                break
            if state.is_chance_node():
                acts, probs = zip(*state.chance_outcomes())
                state.apply_action(rng.choices(acts, probs)[0])
            else:
                state.apply_action(rng.choice(state.legal_actions()))
        print(f"2 players: loaded and played ({game.num_players()} players)")
    except pyspiel.SpielError as e:
        print(f"2 players: FAIL ({e}) - old engine build?")
        ok = False
    try:
        load(NumPlayers=4, max_players=3)
        print("4 players with max_players = 3: FAIL, it loaded (old engine build?)")
        ok = False
    except pyspiel.SpielError as e:
        if "max_players" in str(e):
            print(f"4 players with max_players = 3: refused, as it should be ({e})")
        else:
            print(f"4 players with max_players = 3: FAIL, refused for another reason ({e}) - old engine build?")
            ok = False
    print("OK" if ok else "FAILED")


if __name__ == "__main__":
    main()
