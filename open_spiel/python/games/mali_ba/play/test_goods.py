"""Checks goods.py against the engine: set points must equal the engine's "Unique goods
sets" score for every player, over random games, and split_sets() must make sets of
distinct goods with the sizes that score.

    PYTHONPATH=build/python:open_spiel/python/games:. python -m mali_ba.play.test_goods [games]
        [--rule KEY=VALUE ...]

--rule changes an ini value for the run, e.g. --rule set_max_kinds=8 --rule sets_scored=2
(the 0.9E01 set rules).
"""
import json
import os
import random
import re
import sys

import pyspiel

from mali_ba.play.goods import GoodsSummarizer, read_rules, set_counts, set_points, set_sizes, split_sets
from mali_ba.play.session import board_config

INI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mali_ba.ini")
RE_SETS = re.compile(r"Unique goods sets:\s+(-?[\d.]+) pts")


def main():
    args = sys.argv[1:]
    overrides = dict(a.split("=", 1) for a in args[args.index("--rule") + 1::2]) if "--rule" in args else {}
    nums = [a for a in args if a.isdigit()]
    games = int(nums[0]) if nums else 20
    ini = INI
    if overrides:
        import tempfile
        from mali_ba.play.server import play_config
        ini = play_config(INI, overrides, tempfile.mkdtemp(), "test_goods.ini")
        print("with " + ", ".join(f"{k} = {v}" for k, v in overrides.items()))
    pyspiel.mali_ba.set_log_level(pyspiel.mali_ba.LogLevel.WARN)
    game = pyspiel.load_game("mali_ba", {"config_file": ini})
    cfg = board_config(game, ini)
    rules = read_rules(ini)
    sr = rules["sets"]
    summ = GoodsSummarizer(cfg["cities"], cfg["regions"], rules)
    rng = random.Random(1)
    checked = 0
    for g in range(games):
        state = game.new_initial_state()
        moves = 0
        while not state.is_terminal() and moves < 600:
            state.apply_action(rng.choice(state.legal_actions()))
            moves += 1
            if moves % 25 or state.is_chance_node():
                continue
            ms = pyspiel.mali_ba.downcast_state(state)
            engine = [float(x) for x in RE_SETS.findall(ms.get_score_breakdown_string())]
            sj = json.loads(ms.serialize())
            mine = [p["set_points"] for p in summ.summary(sj)]
            assert engine == mine, f"game {g} move {moves}: engine {engine}, goods.py {mine}"
            for p in summ.summary(sj):
                counts = set_counts(sj["commonGoods"][p["seat"]], sj["rareGoods"][p["seat"]], sr)
                for d in p["goods"]:
                    less = dict(counts)
                    if d["name"] in less:
                        less[d["name"]] -= 1
                    assert d["spend_cost"] == p["set_points"] - set_points(less, sr)
                sets, left = split_sets(counts, sr)
                assert [len(x) for x in sets] == set_sizes(counts, sr)
                assert all(len(set(x)) == len(x) for x in sets)
                placed = dict(left)
                for x in sets:
                    for good in x:
                        placed[good] = placed.get(good, 0) + 1
                assert placed == {g: c for g, c in counts.items() if c > 0}
            checked += 1
    print(f"ok: {checked} positions in {games} random games; set points match the engine")


if __name__ == "__main__":
    main()
