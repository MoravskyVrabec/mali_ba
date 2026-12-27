"""Rob's five observations, measured on one directory of AI games. python obs_cmp.py DIR"""
import glob, json, re, collections, sys, statistics as st
import pyspiel
pyspiel.mali_ba.set_log_level(pyspiel.mali_ba.LogLevel.WARN)
D = "/media/robp/UD/Projects/mali_ba/open_spiel/python/games/mali_ba"
game = pyspiel.load_game("mali_ba", {"config_file": D + "/mali_ba.ini"})
cities = {f"{c.location.x},{c.location.y},{c.location.z}" for c in pyspiel.mali_ba.downcast_game(game).get_cities()}
games = [json.load(open(p)) for p in sorted(glob.glob(sys.argv[1] + "/game_*.json"))]
key = lambda k: k.strip("()").replace(" ", "")
sets = [[int(v) for v in re.findall(r"Unique goods sets:\s+(\d+) pts", g["score"])] for g in games]
allv = [v for s in sets for v in s]
print(f"set points per player: median {st.median(allv)}, min {min(allv)}, max {max(allv)}; most common {collections.Counter(allv).most_common(4)}")
print("players tied on set points per game (largest tie):",
      dict(sorted(collections.Counter(max(collections.Counter(s).values()) for s in sets).items())))
print("players at 120 set points per game:", dict(sorted(collections.Counter(sum(v == 120 for v in s) for s in sets).items())))
spread = [max(s) - min(s) for s in sets]
print(f"set points spread (max - min) per game: median {st.median(spread)}")
cc = co = 0
for g in games:
    for k, posts in (g["posts"] or {}).items():
        for p in posts:
            if p["type"] == 2:
                if key(k) in cities: cc += 1
                else: co += 1
print(f"centers in cities {cc} of {cc + co} ({100 * cc / max(1, cc + co):.0f}%)")
reuse = collections.Counter(); rh = rc = 0
for g in games:
    for s in range(3):
        mine = [r for r in (g["routes"] or []) if r["owner"] == s and r.get("active", True)]
        for h, n in collections.Counter(key(h) for r in mine for h in r["hexes"]).items():
            reuse[n] += 1
        for r in mine:
            for h in r["hexes"]:
                rh += 1; rc += key(h) in cities
multi = sum(v for k, v in reuse.items() if k >= 2)
print(f"route stops in cities {rc} of {rh} ({100 * rc / max(1, rh):.0f}%); centers on 2+ of the owner's routes "
      f"{multi} of {sum(reuse.values())} ({100 * multi / max(1, sum(reuse.values())):.0f}%); by count {dict(sorted(reuse.items()))}")
per = [sum(1 for r in (g["routes"] or []) if r["owner"] == s and r.get("active", True)) for g in games for s in range(3)]
print(f"active routes per player at the end: <=3: {sum(p <= 3 for p in per)}, 4: {sum(p == 4 for p in per)}, "
      f">4: {sum(p > 4 for p in per)} of {len(per)}; mean {st.mean(per):.1f}")
