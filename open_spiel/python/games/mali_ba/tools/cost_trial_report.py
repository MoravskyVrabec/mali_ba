"""Replays the games of a cost_trial.py folder and compares its rule variants.

Shows when the board runs dry against when the games end: meeples left, how many
meeples a mancala move picks up and how often it starts on an empty hex, shortfalls,
outcomes. "Dry" = the first round from which at least half of the next 12 mancala
moves start on an empty hex. Every replay must end as the game did; mismatches are
counted. Usage:
    python -m mali_ba.tools.cost_trial_report OUT_DIR [--procs 8]
"""
import argparse
import json
import multiprocessing as mp
import os
import statistics as st
from collections import Counter

import pyspiel

M = pyspiel.mali_ba
_G = {}


def replay(job):
    folder, g = job
    v = g["variant"]
    if v not in _G:
        M.set_log_level(M.LogLevel.WARN)
        path = os.path.join(folder, v + ".ini")
        conf = dict(ln.split("=", 1) for ln in open(path, encoding="utf-8") if ln.startswith("traders_remove_"))
        cost = {k.strip(): [int(x) for x in c.split(",")] for k, c in conf.items()}
        _G[v] = pyspiel.load_game("mali_ba", {"config_file": path}), cost
    game, cost = _G[v]
    s = game.new_initial_state()

    def look():
        j = json.loads(M.downcast_state(s).serialize())
        hm = {k: len(x) for k, x in j["hexMeeples"].items() if x}
        return j, hm, sum(hm.values()) + len(j.get("midTurnState", {}).get("meeplesInHand", []))
    r = dict(v=v, seed=g["seed"], board=[], lifts=[], opts=[], short=[], acts=Counter(), first={})
    norm = lambda k: k.strip("()").replace(" ", "")
    turn, j, hm, tot = 0, None, {}, 0
    for a in g["history"]:
        d = M.downcast_state(s)
        if s.is_chance_node() or d.current_phase() == M.Phase.PLACE_TOKEN:
            s.apply_action(a)
            j, hm, tot = look()
            continue
        p, mv = s.current_player(), s.action_to_string(s.current_player(), a)
        kind = mv.split("_")[0]
        if d.current_phase() == M.Phase.PLAY:
            if turn % 3 == 0:
                r["board"].append((tot, len(hm)))
            r["opts"].append(len(s.legal_actions()))
            if kind == "StartMancala":
                here = {norm(k): n for k, n in hm.items()}
                r["lifts"].append((turn // 3, here.get(norm(mv.split("_")[1]), 0)))
            turn += 1
        r["acts"][kind] += 1
        r["first"].setdefault(kind, (turn - 1) // 3)
        before = Counter(tuple(sorted(x["hexes"])) for x in j["tradeRoutes"]
                         if x.get("active", True) and x["owner"] == p)
        s.apply_action(a)
        j, hm, new = look()
        due = None
        if kind == "UpgradePost":
            due = cost["traders_remove_upgrade"][0]
        elif kind == "DeclareRoute":
            made = Counter(tuple(sorted(x["hexes"])) for x in j["tradeRoutes"]
                           if x.get("active", True) and x["owner"] == p) - before
            if made:
                due = cost["traders_remove_route"][len(next(iter(made))) - 3]
        if due is not None:
            r["short"].append((kind, (turn - 1) // 3, due - (tot - new)))
        tot = new
    d = M.downcast_state(s)
    r["ok"] = s.is_terminal() and d.get_game_end_reason() == g["reason"]
    r["board"].append((tot, len(hm)))
    j, rounds = look()[0], turn / 3
    r.update(rounds=rounds, natural=g["winner"] is not None, winner=g["winner"], trigger=g["trigger"],
             timb="Timbuktu" in g["reason"], reason=g["reason"], moves=g["moves"],
             rare=sum(sum(x.values()) if isinstance(x, dict) else sum(x) for x in j["rareGoods"]) / 3)
    dry, L = None, r["lifts"]
    for i in range(len(L) - 11):
        if sum(n == 0 for _, n in L[i:i + 12]) >= 6:
            dry = L[i][0]
            break
    r["dry"] = dry
    return r


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--procs", type=int, default=8)
    args = ap.parse_args()
    games = [json.loads(x) for x in open(os.path.join(args.folder, "games.jsonl"))]
    with mp.Pool(args.procs) as pool:
        recs = pool.map(replay, [(args.folder, g) for g in games], chunksize=4)
    print(f"{len(recs)} games; replay mismatches: {sum(not r['ok'] for r in recs)}")
    names = list(dict.fromkeys(g["variant"] for g in games))
    names.sort(key=lambda v: os.path.getmtime(os.path.join(args.folder, v + ".ini")))
    print(f"{'':50s}" + "".join(f"{v:>12s}" for v in names))
    mean = lambda x: st.mean(x) if x else float("nan")
    med = lambda x: st.median(x) if x else float("nan")

    def row(label, f, fmt="{:.1f}", natural=True):
        cells = [fmt.format(f([r for r in recs if r["v"] == v and (r["natural"] or not natural)])) for v in names]
        print(f"{label:50s}" + "".join(f"{c:>12s}" for c in cells))
    row("games", len, "{:.0f}", False)
    row("ended naturally %", lambda R: 100 * mean([r["natural"] for r in R]), natural=False)
    row("meeples left, median, timeouts included", lambda R: med([r["board"][-1][0] for r in R]), natural=False)
    print("Games that ended naturally:")
    row("games", len, "{:.0f}")
    row("rounds, median", lambda R: med([r["rounds"] for r in R]))
    row("board dry from round, median (never = end)", lambda R: med([r["rounds"] if r["dry"] is None else r["dry"] for r in R]))
    row("dry share of the game %, mean", lambda R: 100 * mean([0 if r["dry"] is None else 1 - r["dry"] / r["rounds"] for r in R]))
    row("games that never ran dry %", lambda R: 100 * mean([r["dry"] is None for r in R]))
    row("meeples left at the end, median", lambda R: med([r["board"][-1][0] for r in R]))
    row("hexes with meeples at the end, median", lambda R: med([r["board"][-1][1] for r in R]))
    for q in range(10, 41, 5):
        row(f"meeples at round {q} (games still running)", lambda R: med([r["board"][q][0] for r in R if len(r["board"]) > q + 1]))
    for a in range(5):
        in_q = lambda r, rd: a / 5 <= rd / r["rounds"] < (a + 1) / 5
        row(f"mancala from an empty hex %, {20*a}-{20*a+20}% of the game",
            lambda R: 100 * mean([n == 0 for r in R for rd, n in r["lifts"] if in_q(r, rd)]))
    row("meeples lifted per mancala, last fifth", lambda R: mean([n for r in R for rd, n in r["lifts"] if rd / r["rounds"] >= .8]), "{:.2f}")
    row("legal options per turn, last fifth", lambda R: mean([x for r in R for x in r["opts"][int(.8 * len(r["opts"])):]]))
    for k in ("UpgradePost", "DeclareRoute"):
        row(f"{k}: short of meeples %", lambda R: 100 * mean([m > 0 for r in R for kk, _, m in r["short"] if kk == k]))
    for k in ("PlacePost", "UpgradePost", "DeclareRoute", "TakeIncome", "StartMancala"):
        row(f"{k} per player per game", lambda R: mean([r["acts"][k] / 3 for r in R]))
    row("rare goods held at the end per player", lambda R: mean([r["rare"] for r in R]))
    row("Timbuktu endings %", lambda R: 100 * mean([r["timb"] for r in R]))
    row("ender won %", lambda R: 100 * mean([r["trigger"] == r["winner"] for r in R]))
    for p in range(3):
        row(f"wins from seat {p + 1} %", lambda R: 100 * mean([r["winner"] == p for r in R]))


if __name__ == "__main__":
    main()
