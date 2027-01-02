"""Route lengths in a training log's games, replayed through the engine.

For every route declared: its length (centers), the lengths the player could have
chosen (each offered route applied to a copy of the state), and the meeples on the
route's required hex (the center just upgraded or landed on) and its six neighbours,
to see how often a length-based meeple cost would run short. At the end of each game:
each player's longest route, and how many players tie for the longest.

Needs the ini the run used (--config_file), e.g. D042's from git:
    git show 3f668fc:open_spiel/python/games/mali_ba/mali_ba.ini > d042.ini
Run from open_spiel:
    PYTHONPATH=build/python:open_spiel/python/games:. python -m mali_ba.tools.route_lengths \\
        train_runD042.log --config_file d042.ini --max_games 3000 --json out.json
"""
import argparse
import json
import sys
import time
from collections import Counter, defaultdict

import pyspiel

from mali_ba.replay_games import (RE_FINISHED, RE_KEY, RE_PLAY, RE_SETUP, ReplayMismatch, is_play_line,
                                  apply_string)

DIRS = [(1, -1, 0), (1, 0, -1), (0, 1, -1), (-1, 1, 0), (-1, 0, 1), (0, -1, 1)]


def snap(state):
    return json.loads(pyspiel.mali_ba.downcast_state(state).serialize())


def key(h):
    return tuple(int(v) for v in h.strip("()").split(","))


def routes_of(j):
    return [(r["owner"], frozenset(key(h) for h in r["hexes"]))
            for r in j["tradeRoutes"] if r.get("active", True)]


def declare_info(state):
    """Offered route lengths and the required hex, by applying each offer to a clone."""
    player = state.current_player()
    before = Counter(routes_of(snap(state)))
    lengths, sets = [], []
    for a in state.legal_actions():
        if not state.action_to_string(player, a).startswith("DeclareRoute"):
            continue
        c = state.clone()
        c.apply_action(a)
        new = [h for (o, h), n in (Counter(routes_of(snap(c))) - before).items() if o == player]
        if new:
            lengths.append(len(new[0]))
            sets.append(new[0])
    required = frozenset.intersection(*sets) if sets else frozenset()
    return lengths, (next(iter(required)) if len(required) == 1 else None)


def nearby_meeples(j, hexkey):
    hm = {key(h): len(v) for h, v in j["hexMeeples"].items()}
    x, y, z = hexkey
    return hm.get(hexkey, 0) + sum(hm.get((x + d[0], y + d[1], z + d[2]), 0) for d in DIRS)


def replay(game, setup, tokens, moves):
    place = pyspiel.mali_ba.Phase.PLACE_TOKEN
    state = game.new_initial_state()
    apply_string(state, setup, "setup")
    queues = {p: list(t) for p, t in tokens.items()}
    while not state.is_terminal() and pyspiel.mali_ba.downcast_state(state).current_phase() == place:
        p = state.current_player()
        if not queues.get(p):
            raise ReplayMismatch("token missing", "no token left")
        apply_string(state, "PlaceToken_" + queues[p].pop(0), "token placement")
    decls, prev_move, prev_full = [], {}, {}
    for i, (player, move) in enumerate(moves):
        if state.current_player() != player:
            raise ReplayMismatch("wrong player", f"move {i}")
        if move.startswith("DeclareRoute"):
            offered, req = declare_info(state)
            if prev_full.get(player, "").startswith("UpgradePost_"):
                req = key(prev_full[player].split("_", 1)[1])
            before = Counter(routes_of(snap(state)))
            apply_string(state, move, f"move {i}")
            j = snap(state)
            new = [h for (o, h), n in (Counter(routes_of(j)) - before).items() if o == player]
            decls.append({"len": len(new[0]) if new else None, "offered": offered,
                          "after": prev_move.get(player, ""), "move": i,
                          "nearby": nearby_meeples(j, req) if req else None})
        else:
            apply_string(state, move, f"move {i}")
        prev_move[player] = move.split("_")[0]
        prev_full[player] = move
    j = snap(state)
    longest = defaultdict(int)
    for o, h in routes_of(j):
        longest[o] = max(longest[o], len(h))
    return {"decls": decls, "longest": [longest.get(p, 0) for p in range(game.num_players())],
            "moves": len(moves)}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("log")
    ap.add_argument("--config_file", required=True)
    ap.add_argument("--max_games", type=int, default=10 ** 9)
    ap.add_argument("--json")
    args = ap.parse_args()
    game = pyspiel.load_game("mali_ba", {"config_file": args.config_file})
    setups, moves, recs, fails = {}, defaultdict(list), [], Counter()
    t0 = time.time()
    with open(args.log, errors="replace") as f:
        for line in f:
            if is_play_line(line):
                m = RE_PLAY.search(line)
                if m:
                    moves[(m[1], m[2])].append((int(m[4]), m[5]))
            elif "Starting token placement" in line:
                m = RE_KEY.search(line)
                if m:
                    moves.pop((m[1], m[2]), None); setups.pop((m[1], m[2]), None)
            elif "SETUP layout=" in line:
                m = RE_SETUP.search(line)
                if m:
                    try:
                        tokens = {}
                        for part in m[4].split():
                            seat, _, coords = part.partition("=")
                            tokens[int(seat[1:])] = [c for c in coords.split(";") if c]
                        setups[(m[1], m[2])] = (m[3], tokens)
                    except ValueError:
                        # Garbled by another process's output on the same line.
                        fails["garbled SETUP line"] += 1
            elif "FINISHED in" in line:
                m = RE_FINISHED.search(line)
                if not m:
                    continue
                k = (m[1], m[2])
                gm, st = moves.pop(k, []), setups.pop(k, None)
                if not gm or st is None:
                    fails["no moves/setup"] += 1
                    continue
                try:
                    r = replay(game, st[0], st[1], gm)
                except (ReplayMismatch, pyspiel.SpielError) as e:
                    fails[getattr(e, "kind", "engine error")] += 1
                    continue
                r["timeout"] = "Max game length" in m[4]
                recs.append(r)
                if len(recs) % 250 == 0:
                    print(f"  {len(recs)} games, {time.time() - t0:.0f}s", flush=True)
                if len(recs) >= args.max_games:
                    break
    print(f"{len(recs)} games replayed; not replayed: {dict(fails)}")
    report(recs)
    if args.json:
        with open(args.json, "w") as f:
            json.dump(recs, f)


def report(recs):
    decls = [d for r in recs for d in r["decls"] if d["len"]]
    n = len(decls)
    if not n:
        print("no routes declared"); return
    print(f"\nroutes declared: {n} ({n / len(recs):.1f} per game)")
    c = Counter(d["len"] for d in decls)
    print("length chosen:", ", ".join(f"{k}: {100 * v / n:.1f}%" for k, v in sorted(c.items())))
    for after in ("UpgradePost", "MancalaDir"):
        sub = [d for d in decls if d["after"] == after]
        if sub:
            cc = Counter(d["len"] for d in sub)
            print(f"  after {after} ({len(sub)}):", ", ".join(f"{k}: {100 * v / len(sub):.1f}%" for k, v in sorted(cc.items())))
    print("\nwhen the longest offered route had L centers, the length chosen:")
    by_max = defaultdict(Counter)
    for d in decls:
        if d["offered"]:
            by_max[max(d["offered"])][d["len"]] += 1
    for L, cc in sorted(by_max.items()):
        tot = sum(cc.values())
        print(f"  longest offered {L} ({tot} routes, {100 * tot / n:.0f}%):",
              ", ".join(f"{k}: {100 * v / tot:.0f}%" for k, v in sorted(cc.items())))
    print("\nby game stage (move number), the share of 5-center routes:")
    for lo, hi in ((0, 150), (150, 300), (300, 10 ** 9)):
        sub = [d for d in decls if lo <= d["move"] < hi]
        if sub:
            print(f"  moves {lo}-{hi if hi < 10 ** 9 else 'end'}: {len(sub)} routes, "
                  f"{100 * sum(d['len'] == 5 for d in sub) / len(sub):.0f}% at 5")
    # Proposed cost: (length - 1) meeples for the route, plus 2 for an upgrade or 1 for
    # the mancala move, from the required hex and its neighbours. The counts are after
    # D042's own removals, so this is only a rough guide.
    print("\nmeeples on the required hex and its 6 neighbours, after the declaration:")
    for L in sorted(c):
        sub = [d["nearby"] for d in decls if d["len"] == L and d["nearby"] is not None]
        if not sub:
            continue
        sub.sort()
        for after, base in (("UpgradePost", 2), ("MancalaDir", 1)):
            s2 = sorted(d["nearby"] for d in decls if d["len"] == L and d["nearby"] is not None and d["after"] == after)
            if s2:
                need = base + L - 1
                short = sum(v < need for v in s2)
                print(f"  {L} centers after {after}: median {s2[len(s2) // 2]} meeples; "
                      f"needs {need} (route {L - 1} + {base}): short in {100 * short / len(s2):.0f}% of {len(s2)}")
    print("\nlongest route at game end, per player:")
    lp = Counter(x for r in recs for x in r["longest"])
    tp = sum(lp.values())
    print("  " + ", ".join(f"{k}: {100 * v / tp:.1f}%" for k, v in sorted(lp.items())))
    ties = Counter()
    for r in recs:
        best = max(r["longest"])
        if best:
            ties[(best, r["longest"].count(best))] += 1
    print("games by (longest length, players tied at it):")
    print("  " + ", ".join(f"{k}: {100 * v / len(recs):.1f}%" for k, v in sorted(ties.items())))


if __name__ == "__main__":
    main()
