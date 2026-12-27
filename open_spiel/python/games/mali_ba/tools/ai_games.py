"""Plays AI-only games (one network in every seat) and saves one JSON per game, for
ai_report.py and ai_observations.py. Written 2026-12-26 for the 0.9E01 study (D042 at 300
sims, seeds 1000-1039; results in ai_study_20261226/ and ROADMAP-0.9E01.md G1-G7, H1-H6).

Run from the open_spiel tree (mali_ba env):
    PYTHONPATH=build/python:open_spiel/python/games:. OMP_NUM_THREADS=1 \
        python <this file> OUT_DIR SEED [SEED ...]
Environment: RULESET=0.9E01 (default) or 0.8D; MODEL=D042 (any mali_ba_agent_v<MODEL>
weights; mover-relative networks only); SIMS=300. Run several processes with different
seeds in parallel; only one may use the GPU (others: CUDA_VISIBLE_DEVICES=-1).
"""
import json, os, sys, time
import pyspiel
from mali_ba.play.session import GameSession
from mali_ba.play.server import play_config, PLAY_RULES

pyspiel.mali_ba.set_log_level(pyspiel.mali_ba.LogLevel.WARN)
D = "/media/robp/UD/Projects/mali_ba/open_spiel/python/games/mali_ba"
E01 = dict(rules_version="0.9E01", max_centers_per_route="6", max_active_routes="4",
           allow_route_extension="true", meeple_removal="traders", set_max_kinds="8",
           sets_scored="2", end_game_finish_round="true",
           starting_common_goods_by_seat="0,1,2,3,4")
# The ini holds 0.9E01 since 2026-12-26, so 0.8D is set explicitly (values from tag rules-0.8D).
D08 = dict(rules_version="0.8D", max_centers_per_route="5", max_active_routes="-1",
           allow_route_extension="false", meeple_removal="classic", set_max_kinds="0",
           sets_scored="0", end_game_finish_round="false",
           starting_common_goods_by_seat="0,1,2")
RULES = dict(PLAY_RULES, **(D08 if os.environ.get("RULESET") == "0.8D" else E01))
out = sys.argv[1]
ini = play_config(os.path.join(D, "mali_ba.ini"), RULES, out, f"play_{os.getpid()}.ini")
spec = {"type": "network",
        "weights": os.path.join(D, f"mali_ba_agent_v{os.environ.get('MODEL', 'D042')}.weights.h5"),
        "sims": int(os.environ.get("SIMS", "300")), "mover_relative": True}
CAP = 2500


def snap(sj):
    meeples = sum(len(v) for v in (sj.get("hexMeeples") or {}).values())
    goods = [sum(sj["commonGoods"][p].values()) for p in range(3)]
    rare = [sum(sj["rareGoods"][p].values()) for p in range(3)]
    return meeples, goods, rare


for seed in map(int, sys.argv[2:]):
    path = os.path.join(out, f"game_{seed}.json")
    if os.path.exists(path):
        continue
    t0 = time.time()
    s = GameSession(ini, [spec] * 3, seed=seed)
    moves = []
    while not s.is_over() and len(moves) < CAP:
        before = snap(s.state_json())
        phase = s.phase()
        rec = s.bot_move()
        after = snap(s.state_json())
        m = {"n": rec["n"], "seat": rec["seat"], "kind": rec["kind"], "name": rec["name"], "phase": phase,
             "meeples": after[0], "d_meeples": after[0] - before[0],
             "goods": after[1], "rare": after[2]}
        for k in ("hex", "hexes"):
            if k in rec:
                m[k] = rec[k]
        moves.append(m)
    sj = s.state_json()
    res = s.result() or {}
    ms = s._ms()
    g = {"seed": seed, "secs": round(time.time() - t0, 1), "capped": not s.is_over(),
         "moves": moves, "result": {k: res.get(k) for k in ("winner", "reason", "triggered_by", "returns")},
         "score": ms.get_score_breakdown_string(),
         "routes": sj.get("tradeRoutes"), "posts": sj.get("tradePosts"),
         "common": sj.get("commonGoods"), "rareGoods": sj.get("rareGoods"),
         "meeples_left": snap(sj)[0]}
    with open(path + ".tmp", "w") as f:
        json.dump(g, f)
    os.replace(path + ".tmp", path)
    print(f"seed {seed}: {len(moves)} moves, {g['secs']}s, winner {g['result']['winner']}, "
          f"{g['result']['reason']}", flush=True)
