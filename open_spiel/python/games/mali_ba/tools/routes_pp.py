"""Trade routes declared per player per game, from a training log (0.9E01 point 3).

Shows how often a cap of 4 active routes would apply. Assumes 3-player games. Used
for the D042 numbers in docs/handoffs/HANDOFF-20261225.html, section 3.

Usage: python routes_pp.py train_runD042.log
"""
import re, sys, statistics as st
from collections import defaultdict, Counter
RE_PLAY = re.compile(r"(?:Actor|Act) (\d+), (?:Game|Gm) (\d+), (?:Move|Mv) (\d+): (?:Player|Plyr) (\d+)(?: plays|:) 'DeclareRoute")
RE_FIN = re.compile(r"(?:Actor|Act) (\d+), (?:Game|Gm) (\d+): FINISHED in (\d+) moves.*?Reason: '([^']*)'")
cur = defaultdict(Counter); per_player = []; per_game_max = []; reasons = []
for line in open(sys.argv[1], errors="replace"):
    if "DeclareRoute" in line:
        m = RE_PLAY.search(line)
        if m: cur[(m[1], m[2])][int(m[4])] += 1
    elif "Starting token placement" in line:
        m = re.search(r"(?:Actor|Act) (\d+), (?:Game|Gm) (\d+)", line)
        if m: cur.pop((m[1], m[2]), None)
    elif "FINISHED in" in line:
        m = RE_FIN.search(line)
        if not m: continue
        c = cur.pop((m[1], m[2]), Counter())
        vals = [c.get(p, 0) for p in range(3)]
        per_player += vals; per_game_max.append(max(vals)); reasons.append("Max game" in m[4])
print("routes per player:", sorted(Counter(per_player).items()))
print("players with >4 routes: %.1f%%" % (100 * sum(v > 4 for v in per_player) / len(per_player)))
print("games where someone has >4: %.1f%%" % (100 * sum(v > 4 for v in per_game_max) / len(per_game_max)))
nt = [v for v, t in zip(per_game_max, reasons) if not t]
print("  excluding timeouts: %.1f%%" % (100 * sum(v > 4 for v in nt) / len(nt)))
print("max routes by one player, median %.0f" % st.median(per_game_max))
