"""Checks GameSession with meeple_removal = traders (rules 0.9E01), every seat human:
the meeple choices (choice "meeple_removal": only RemoveMeeple_ moves, always a real
choice) and the shortfall payments (choice "shortfall_payment") sent whole with pay(),
including a meeple partly paid one good at a time first; a wrong payment is refused and
changes nothing.

    PYTHONPATH=build/python:open_spiel/python/games:. python -m mali_ba.play.test_traders [games]
"""
import collections
import os
import random
import sys
import tempfile

import pyspiel

from mali_ba.play.server import PLAY_RULES, play_config
from mali_ba.play.session import GameSession, IllegalMove

INI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mali_ba.ini")
RULES = dict(PLAY_RULES, meeple_removal="traders", max_centers_per_route="6", set_max_kinds="8",
             sets_scored="2", end_game_finish_round="true")


def a_payment(rng, c, goods):
    """A random whole payment for shortfall choice c from goods (players[seat]["goods"])."""
    held = {g["name"]: g["count"] for g in goods}
    rare = [g["name"] for g in goods if g["kind"] == "rare"]
    chosen, units, part = {}, c["units"], c["paid"]
    while units:
        ok_rare = [r for r in rare if held[r] >= c["rare"]] if not part and c["rare"] > 0 else []
        if ok_rare and rng.random() < 0.4:
            r = rng.choice(ok_rare)
            held[r] -= c["rare"]
            chosen[r] = chosen.get(r, 0) + c["rare"]
            units -= 1
            continue
        com = [g["name"] for g in goods if g["kind"] == "common" and held[g["name"]] > 0]
        if not com:
            return None
        k = rng.choice(com)
        held[k] -= 1
        chosen[k] = chosen.get(k, 0) + 1
        part += 1
        if part >= c["common"]:
            part, units = 0, units - 1
    return chosen


def main():
    games = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    pyspiel.mali_ba.set_log_level(pyspiel.mali_ba.LogLevel.WARN)
    ini = play_config(INI, RULES, tempfile.mkdtemp(), "test_traders.ini")
    seen = collections.Counter()
    for g in range(games):
        rng = random.Random(g)
        s = GameSession(ini, [{"type": "human"}] * 3, seed=g)
        for _ in range(1500):
            if s.is_over():
                break
            if s.awaiting_complete is not None:
                s.complete_turn()
                continue
            v = s.view()
            c, moves = v["choice"], v["legal_moves"]
            if c and c["kind"] == "meeple_removal":
                seen["removal"] += 1
                assert all(m["kind"] == "remove_meeple" for m in moves), moves
                assert c["left"] > 0 and len(moves) >= 2, (c, len(moves))
            elif c and c["kind"] == "shortfall_payment":
                seen["shortfall"] += 1
                before = s.state.serialize()
                try:
                    s.pay({})
                    raise AssertionError("an empty payment was accepted")
                except IllegalMove:
                    pass
                assert s.state.serialize() == before, "a refused payment changed the game"
                if not c["paid"] and rng.random() < 0.3:
                    one = [m for m in moves if m["kind"] == "pay_good"]
                    if one:
                        s.apply(rng.choice(one)["action"])     # part of a meeple, one good
                        seen["partly paid"] += 1
                        continue
                for _ in range(200):
                    chosen = a_payment(rng, c, v["players"][v["current_seat"]]["goods"])
                    if chosen is None:
                        continue
                    s.pay(chosen)
                    seen["paid"] += 1
                    break
                else:
                    raise AssertionError(f"no payment found for {c}")
                continue
            s.apply(rng.choice(moves)["action"])
    print(f"{games} games: {dict(seen)}")
    assert seen["removal"] and seen["paid"], "no meeple choice or shortfall payment came up"
    print("OK")


if __name__ == "__main__":
    main()
