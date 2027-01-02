"""Meeple drain estimate for the "traders" rule (0.9E01 point 2), from a training log.

Counts mancala moves, posts, upgrades and routes per game straight from the log lines
(no engine needed) and totals the meeples the rule would remove, using the costs in
COST. Used for the D042 numbers in docs/handoffs/HANDOFF-20261225.html, section 2.

Usage: python drain.py train_runD042.log [more logs...]
"""
import re, sys, statistics as st
from collections import defaultdict, Counter
RE_PLAY = re.compile(r"(?:Actor|Act) (\d+), (?:Game|Gm) (\d+), (?:Move|Mv) (\d+): (?:Player|Plyr) (\d+)(?: plays|:) '([A-Za-z]+)")
RE_FIN = re.compile(r"(?:Actor|Act) (\d+), (?:Game|Gm) (\d+): FINISHED in (\d+) moves.*?Reason: '([^']*)'")
COST = {"StartMancala": 1, "PlacePost": 2, "UpgradePost": 2, "DeclareRoute": 2}
games = defaultdict(list); out = []
for path in sys.argv[1:]:
    for line in open(path, errors="replace"):
        if " plays '" in line or ", Mv " in line:
            m = RE_PLAY.search(line)
            if m: games[(m[1], m[2])].append(m[5])
        elif "Starting token placement" in line:
            m = re.search(r"(?:Actor|Act) (\d+), (?:Game|Gm) (\d+)", line)
            if m: games.pop((m[1], m[2]), None)
        elif "FINISHED in" in line:
            m = RE_FIN.search(line)
            if not m: continue
            mv = games.pop((m[1], m[2]), [])
            if not mv: continue
            c = Counter(mv)
            # cumulative demand by quarter of the game
            run, q = 0, []
            for i, a in enumerate(mv):
                run += COST.get(a, 0)
                q.append(run)
            quarters = [q[int(len(q) * f) - 1] for f in (.25, .5, .75, 1.0)]
            out.append((m[4], c, quarters, len(mv)))
print(len(out), "games")
reasons = Counter(r for r, *_ in out)
for r, n in reasons.most_common(): print(f"  {n:6d}  {r}")
def show(name, rows):
    print(f"\n== {name}: {len(rows)} games")
    for k in COST:
        xs = [c[k] for _, c, _, _ in rows]
        print(f"  {k:13s} per game  median {st.median(xs):.0f}  p10 {sorted(xs)[len(xs)//10]}  p90 {sorted(xs)[9*len(xs)//10]}")
    tot = [qs[-1] for _, _, qs, _ in rows]
    print(f"  NEW RULE removals  median {st.median(tot):.0f}  p10 {sorted(tot)[len(tot)//10]}  p90 {sorted(tot)[9*len(tot)//10]}")
    for i, f in enumerate(("25%", "50%", "75%", "100%")):
        print(f"    by {f} of the game: median {st.median(qs[i] for _, _, qs, _ in rows):.0f}")
    turns = [c["StartMancala"] + c["TakeIncome"] + c["UpgradePost"] for _, c, _, _ in rows]
    print(f"  turns (mancala+income+upgrade, all players) median {st.median(turns):.0f}")
show("all", out)
show("ended by rule (not timeout)", [r for r in out if "Max game length" not in r[0]])
show("timeouts", [r for r in out if "Max game length" in r[0]])
