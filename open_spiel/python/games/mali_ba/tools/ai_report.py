"""Summary of a directory of ai_games.py games: outcomes, scores, routes, meeples, goods.
python ai_report.py DIR   (RULESET=0.8D / MODEL / SIMS only label the header)"""
import os
import collections, glob, json, re, statistics as st, sys
games = [json.load(open(p)) for p in sorted(glob.glob(sys.argv[1] + "/game_*.json"))]
N = len(games)
mean = lambda xs: st.mean(xs) if xs else float("nan")
med = lambda xs: st.median(xs) if xs else float("nan")
pct = lambda a, b: f"{100 * a / b:.0f}%" if b else "-"
COST = {3: 2, 4: 3, 5: 4, 6: 5}

def parse_score(text):
    players, cur = [], None
    for line in text.splitlines():
        m = re.match(r"Player (\d+) \((\w+)\)\s+TOTAL:\s+(-?\d+)", line)
        if m:
            cur = {"total": int(m[3])}; players.append(cur); continue
        if cur is None: continue
        m = re.match(r"\s+Posts \((\d+)x\d+\) \+ Centers \((\d+)x\d+\):\s+(\d+) pts", line)
        if m: cur.update(posts=int(m[1]), centers=int(m[2]), build=int(m[3])); continue
        m = re.match(r"\s+Routes: (\d+)\s+\(longest=(\d+)", line)
        if m: cur.update(routes=int(m[1]), longest=int(m[2])); continue
        for key, label in (("sets", "Unique goods sets"), ("lr", "Longest route ranking"),
                           ("crossed", "Regions crossed"), ("control", "Region control"), ("trigger", "Ending the game")):
            m = re.match(rf"\s+{label}[^:]*:\s+(-?\d+) pts", line)
            if m: cur[key] = int(m[1])
        m = re.match(r"\s+Rare goods \((\d+) unique\)", line)
        if m: cur["rare_unique"] = int(m[1])
    return players

RULESET = os.environ.get("RULESET", "0.9E01")
print(f"=== {N} games, {os.environ.get('MODEL', 'D042')} @ {os.environ.get('SIMS', '300')} sims in all three seats, rules {RULESET} ===\n")
# ---- outcomes
wins = collections.Counter(g["result"]["winner"] for g in games)
reasons = collections.Counter(g["result"]["reason"] for g in games)
trig_won = sum(1 for g in games if g["result"]["triggered_by"] is not None and g["result"]["triggered_by"] == g["result"]["winner"])
trig_n = sum(1 for g in games if g["result"]["triggered_by"] is not None)
trig_seat = collections.Counter(g["result"]["triggered_by"] for g in games)
lens = [len(g["moves"]) for g in games]
turns = [sum(1 for m in g["moves"] if m["kind"] in ("start_mancala", "place_post", "take_income", "upgrade", "pass") and m["phase"] == "PLAY") for g in games]
print("OUTCOMES")
print("  wins by seat:", ", ".join(f"seat {s + 1}: {wins.get(s, 0)} ({pct(wins.get(s, 0), N)})" for s in range(3)),
      f"; no winner: {wins.get(None, 0)}")
print("  end reasons:", "; ".join(f"{r}: {n}" for r, n in reasons.most_common()))
print(f"  the player who triggered the end won {trig_won} of {trig_n} ({pct(trig_won, trig_n)})",
      "; triggered by seat:", ", ".join(f"{s + 1}: {trig_seat.get(s, 0)}" for s in range(3)))
print(f"  decisions per game: median {med(lens):.0f} (min {min(lens)}, max {max(lens)}); capped: {sum(g['capped'] for g in games)}")
sc = [parse_score(g["score"]) for g in games]
margins, rel = [], []
for g, ps in zip(games, sc):
    t = sorted((p["total"] for p in ps), reverse=True)
    margins.append(t[0] - t[1]); rel.append((t[0] - t[1]) / t[0] if t[0] else 0)
print(f"  winning margin: median {med(margins):.0f} pts ({100 * med(rel):.0f}% of the winner's score); "
      f"games won by <10 pts: {sum(m < 10 for m in margins)}")
print(f"  seconds per game: median {med([g['secs'] for g in games]):.0f}")
# ---- score breakdown
print("\nSCORE BREAKDOWN (points per player, mean; winners vs the others)")
cats = [("build", "posts + centers"), ("sets", "goods sets"), ("lr", "longest route"), ("crossed", "regions crossed"), ("control", "region control"), ("total", "TOTAL")]
for key, label in cats:
    allv = [p.get(key, 0) for ps in sc for p in ps]
    wv = [ps[g["result"]["winner"]].get(key, 0) for g, ps in zip(games, sc) if g["result"]["winner"] is not None]
    ov = [p.get(key, 0) for g, ps in zip(games, sc) for i, p in enumerate(ps) if i != g["result"]["winner"]]
    print(f"  {label:17s} all {mean(allv):6.1f}   winners {mean(wv):6.1f}   others {mean(ov):6.1f}   share of total {100 * mean(allv) / mean([p['total'] for ps in sc for p in ps]):4.0f}%")
lead = collections.Counter()
for g, ps in zip(games, sc):
    w = g["result"]["winner"]
    if w is None: continue
    best = max(cats[:-1], key=lambda c: ps[w].get(c[0], 0) - max(p.get(c[0], 0) for i, p in enumerate(ps) if i != w))
    lead[best[1]] += 1
print("  category where the winner's lead over the runner-up was largest:", ", ".join(f"{k}: {v}" for k, v in lead.most_common()))
print(f"  posts/centers at the end: posts {mean([p.get('posts', 0) for ps in sc for p in ps]):.1f}, centers {mean([p.get('centers', 0) for ps in sc for p in ps]):.1f} per player")
# ---- routes
print("\nROUTES")
decl = [[m for m in g["moves"] if m["kind"] == "declare_route"] for g in games]
nd = [len(d) for d in decl]
act = [sum(1 for r in (g["routes"] or []) if r.get("active", True)) for g in games]
lengths = collections.Counter(len(m.get("hexes") or []) for d in decl for m in d)
print(f"  declared per game: mean {mean(nd):.1f} ({mean(nd) / 3:.1f} per player); active at the end {mean(act) / 3:.1f} per player"
      f"; replaced or extended: {sum(nd) - sum(act)} of {sum(nd)}")
print("  centers per declared route:", ", ".join(f"{k}: {v} ({pct(v, sum(lengths.values()))})" for k, v in sorted(lengths.items())))
per_player = collections.Counter(sum(1 for r in (g['routes'] or []) if r['owner'] == s and r.get('active', True)) for g in games for s in range(3))
print("  active routes per player at the end:", ", ".join(f"{k}: {v}" for k, v in sorted(per_player.items())))
when = [m["n"] / len(g["moves"]) for g, d in zip(games, decl) for m in d]
first = [d[0]["n"] / len(g["moves"]) for g, d in zip(games, decl) if d]
print(f"  when routes are declared (fraction of the game): first route median {med(first):.2f}; all routes median {med(when):.2f}")
print(f"  longest route at the end per player: mean {mean([p.get('longest', 0) for ps in sc for p in ps]):.1f} centers")
# ---- meeples and goods
print("\nMEEPLES AND GOODS")
start = [g["moves"][0]["meeples"] - g["moves"][0]["d_meeples"] for g in games]
end = [g["meeples_left"] for g in games]
print(f"  meeples on the board: start {mean(start):.0f}, end {mean(end):.0f} (drained {100 * (1 - mean(end) / mean(start)):.0f}%)")
# A mancala picks meeples up (start) and drops them (steps); its end removal and the
# post's happen on the last step or the post decision: count the whole move as one.
GROUP = {"start_mancala": "mancala move (with its post)", "mancala_step": "mancala move (with its post)",
         "place_post": "mancala move (with its post)", "pass": "mancala move (with its post)",
         "upgrade": "upgrade", "declare_route": "route"}
by_kind = collections.defaultdict(list)
for g in games:
    for m in g["moves"]:
        if m["d_meeples"]:
            by_kind[GROUP.get(m["kind"], m["kind"])].append(-m["d_meeples"])
tot_removed = sum(sum(v) for v in by_kind.values())
print("  meeples removed, by action:", ", ".join(f"{k} {sum(v)} ({pct(sum(v), tot_removed)})" for k, v in sorted(by_kind.items(), key=lambda kv: -sum(kv[1]))))
up_short = up_n = rt_short = rt_n = 0
paid_route = []
for g in games:
    for m in g["moves"]:
        if m["kind"] == "upgrade":
            up_n += 1; up_short += -m["d_meeples"] < 2
        if m["kind"] == "declare_route":
            rt_n += 1
            due = COST.get(len(m.get("hexes") or []), 5)
            if -m["d_meeples"] < due:
                rt_short += 1
                i = g["moves"].index(m)
                prev = g["moves"][i - 1] if i else m
                paid_route.append((sum(prev["goods"]) + sum(prev["rare"])) - (sum(m["goods"]) + sum(m["rare"])))
if RULESET != "0.8D": print(f"  too few meeples around: upgrades {up_short} of {up_n} ({pct(up_short, up_n)}), routes {rt_short} of {rt_n} ({pct(rt_short, rt_n)})"
      + (f"; goods paid for a short route: mean {mean(paid_route):.1f}" if paid_route else ""))
inc = [sum(1 for m in g["moves"] if m["kind"] == "take_income") / 3 for g in games]
ups = [sum(1 for m in g["moves"] if m["kind"] == "upgrade") / 3 for g in games]
posts = [sum(1 for m in g["moves"] if m["kind"] == "place_post") / 3 for g in games]
mancs = [sum(1 for m in g["moves"] if m["kind"] == "start_mancala") / 3 for g in games]
print(f"  per player per game: mancala moves {mean(mancs):.1f}, posts placed {mean(posts):.1f}, incomes {mean(inc):.1f}, upgrades {mean(ups):.1f}")
endc = [sum(g["common"][s].values()) for g in games for s in range(3)]
endr = [sum(g["rareGoods"][s].values()) for g in games for s in range(3)]
print(f"  goods held at the end per player: common {mean(endc):.1f}, rare {mean(endr):.1f}; unique rare kinds {mean([p.get('rare_unique', 0) for ps in sc for p in ps]):.1f}")
kinds_ = [len([1 for v in list(g['common'][s].values()) + list(g['rareGoods'][s].values()) if v > 0]) for g in games for s in range(3)]
print(f"  kinds of goods held at the end: mean {mean(kinds_):.1f}; players with more than 8 kinds (the set cap matters): {sum(k > 8 for k in kinds_)} of {len(kinds_)}")
