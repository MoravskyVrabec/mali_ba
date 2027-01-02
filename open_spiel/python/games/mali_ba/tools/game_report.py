"""How the games play out: length, endings, dry boards, paying with goods, scoring.

Replays the last N desktop games of one or more training logs and prints one column
per log. Laptop games log no moves, so they are left out. analyze_log.py --game-stats N
prints the same report for its log.

    python open_spiel/python/games/mali_ba/tools/game_report.py LOG [LOG ...]
        [--games 300] [--procs 8] [--ini FILE] [--json OUT.json]

Rules: runs since 2027-01-01 write their whole ini into the log, and it is used. For older
logs a few games are tried with today's mali_ba.ini and then with its earlier versions in
git, newest first, until the rules version is the log's and every game ends as logged, with
the same winner. --ini skips both.
With several logs, the settings that differ are listed at the end.

Words used in the report:
  round          one turn for each of the three players
  board ran dry  from some point, at least half of the next 12 mancala moves start on an
                 empty hex (the definition of cost_trial_report.py)
  decided by sets  with every player's points for sets of goods taken away, somebody
                 else would have been ahead
  maxed out      the most points the rules allow for sets of goods
  short          an upgrade or route found fewer meeples nearby than it must remove, so
                 the missing ones were paid for, with goods or points (see the settings)
"""
import argparse
import configparser
import contextlib
import json
import multiprocessing as mp
import os
import re
import statistics as st
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.realpath(__file__))   # .../mali_ba/tools
GAME_DIR = os.path.dirname(HERE)
CATEGORIES = (("build", "Posts and centers"), ("sets", "Sets of goods"),
              ("crossed", "Regions crossed"), ("control", "Region control"),
              ("longest", "Longest route"))
LENGTHS = ((0, 20), (20, 30), (30, 40), (40, 10 ** 6))
BYTES_PER_GAME = 60_000
TEST_GAMES = 24


def _find_pyspiel():
    """Makes pyspiel and mali_ba importable without PYTHONPATH."""
    near = os.path.abspath(__file__)
    for _ in range(6):
        near = os.path.dirname(near)
    beside = os.path.join(os.path.realpath(GAME_DIR).split("/mali_ba/")[0], "open_spiel")
    for root in (os.getcwd(), near, beside):
        if os.path.isdir(os.path.join(root, "build", "python")):
            for p in (os.path.join(root, "open_spiel", "python", "games"), root,
                      os.path.join(root, "build", "python")):
                if p not in sys.path:
                    sys.path.insert(0, p)
            break


def _quiet_import():
    """Imports what the replays need without the libraries' start-up messages."""
    os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
    with open(os.devnull, "w") as null, contextlib.redirect_stdout(null):
        import mali_ba.replay_games  # noqa: F401  (also loads pyspiel)


def _ending(reason):
    """'timbuktu', 'rare', 'limit' or the text itself: older logs word the endings differently."""
    for word, kind in (("Timbuktu", "timbuktu"), ("Rare good", "rare"), ("Max game length", "limit")):
        if word in reason:
            return kind
    return reason


# ── replay ────────────────────────────────────────────────────────────────────
_GAMES = {}


def _load(ini):
    import pyspiel
    if ini not in _GAMES:
        pyspiel.mali_ba.set_log_level(pyspiel.mali_ba.LogLevel.WARN)
        _GAMES[ini] = pyspiel.load_game("mali_ba", {"config_file": ini})
    return _GAMES[ini]


def _scores(text):
    """Per player: total and points by category, from the engine's score breakdown."""
    players = []
    for line in text.splitlines():
        m = re.match(r"Player \d+ \(\w+\)\s+TOTAL:\s+(-?\d+)", line)
        if m:
            players.append({"total": int(m[1])})
            continue
        m = re.match(r"\s+(Posts \(|Unique goods sets|Longest route ranking|Regions crossed|"
                     r"Region control|Missing meeples).*:\s+(-?\d+) pts", line)
        if m and players:
            key = {"Posts (": "build", "Unique goods sets": "sets", "Longest route ranking": "longest",
                   "Regions crossed": "crossed", "Region control": "control",
                   "Missing meeples": "missing"}[m[1]]
            players[-1][key] = int(m[2])
    return players


def _count(goods):
    return sum(goods.values()) if isinstance(goods, dict) else sum(goods)


def _replay(job):
    """One logged game -> its record, or {"error": why}."""
    import pyspiel
    from mali_ba.replay_games import ReplayMismatch, apply_string
    ini, costs, g = job
    M = pyspiel.mali_ba
    try:
        s = _load(ini).new_initial_state()
        apply_string(s, g["setup"], "setup")
        queue = {p: list(t) for p, t in g["tokens"].items()}
        while M.downcast_state(s).current_phase() == M.Phase.PLACE_TOKEN:
            apply_string(s, "PlaceToken_" + queue[s.current_player()].pop(0), "token")

        def look():
            j = json.loads(M.downcast_state(s).serialize())
            hexes = {k.strip("()").replace(" ", ""): len(v) for k, v in j["hexMeeples"].items() if v}
            return j, hexes, sum(hexes.values()) + len(j.get("midTurnState", {}).get("meeplesInHand", []))

        j, hexes, total = look()
        n = s.num_players()
        r = dict(start=total, lifts=[], stuck=0, turns=0, kinds=Counter(),
                 builds=Counter(), pays=[])
        for p, move in g["moves"]:
            if s.is_terminal() or s.current_player() != p:
                raise ReplayMismatch("turns differ", "")
            kind, _, rest = move.partition("_")
            rd = r["turns"] // n
            if M.downcast_state(s).current_phase() == M.Phase.PLAY:
                r["turns"] += 1
                r["kinds"][kind] += 1
                own = [h.strip("()").replace(" ", "") for h, v in j["playerTokens"].items()
                       if p in (v if isinstance(v, list) else [v])]
                r["stuck"] += bool(own) and not any(hexes.get(h) for h in own)
                if kind == "StartMancala":
                    r["lifts"].append((rd, hexes.get(rest.strip("()").replace(" ", ""), 0)))
            r["builds"][kind] += 1
            routes = ({tuple(sorted(x["hexes"])) for x in j["tradeRoutes"]
                       if x.get("active", True) and x["owner"] == p} if kind == "DeclareRoute" else None)
            before = (_count(j["commonGoods"][p]), _count(j["rareGoods"][p]))
            apply_string(s, move, "move")
            j, hexes, now = look()
            due = None
            if costs and kind == "UpgradePost":
                due = costs["upgrade"]
            elif costs and kind == "DeclareRoute":
                new = [x for x in j["tradeRoutes"] if x.get("active", True) and x["owner"] == p
                       and tuple(sorted(x["hexes"])) not in routes]
                if new:
                    i = len(new[0]["hexes"]) - costs["min_route"]
                    c = costs["route"]
                    due = c[i] if i < len(c) else c[-1] + i - len(c) + 1
            if due is not None:
                after = (_count(j["commonGoods"][p]), _count(j["rareGoods"][p]))
                r["pays"].append((rd, kind, max(0, due - (total - now)),
                                  before[0] - after[0], before[1] - after[1]))
            total = now
        d = M.downcast_state(s)
        scores = _scores(d.get_score_breakdown_string())
        best = max(x["total"] for x in scores)
        leaders = [i for i, x in enumerate(scores) if x["total"] == best]
        if not s.is_terminal() or _ending(d.get_game_end_reason()) != g["ending"]:
            raise ReplayMismatch("ending differs", "")
        if g["winner"] is not None and g["winner"] not in leaders:
            raise ReplayMismatch("winner differs", "")
        dry = None
        lifts = r.pop("lifts")
        for i in range(len(lifts) - 11):
            if sum(k == 0 for _, k in lifts[i:i + 12]) >= 6:
                dry = lifts[i][0]
                break
        r["goods"] = [[{k: v for k, v in j[kind][p].items() if v > 0}
                       for kind in ("commonGoods", "rareGoods")] for p in range(n)]
        r.update(dry=dry, rounds=r["turns"] / n, decisions=len(g["moves"]), end=total, scores=scores,
                 natural=g["ending"] != "limit", winner=g["winner"], players=n,
                 trigger=d.get_game_end_triggering_player(), ending=g["ending"])
        return r
    except (ReplayMismatch, pyspiel.SpielError, KeyError, IndexError) as e:
        return {"error": str(getattr(e, "kind", "") or type(e).__name__)}


# ── logs and rules ────────────────────────────────────────────────────────────
def read_games(path, wanted):
    """The last `wanted` complete desktop games, reading only the end of a big log."""
    from mali_ba.replay_games import RE_FINISHED, RE_KEY, RE_PLAY, RE_SETUP, is_play_line
    size, span = os.path.getsize(path), 20_000_000 + wanted * BYTES_PER_GAME
    while True:
        setups, moves, games = {}, defaultdict(list), []
        with open(path, "rb") as f:
            if size > span:
                f.seek(size - span)
                f.readline()
            for raw in f:
                line = raw.decode(errors="replace")
                if is_play_line(line):
                    m = RE_PLAY.search(line)
                    if m:
                        moves[m[1], m[2]].append((int(m[3]), int(m[4]), m[5]))
                elif "Starting token placement" in line:
                    m = RE_KEY.search(line)
                    if m:
                        moves.pop((m[1], m[2]), None)
                        setups.pop((m[1], m[2]), None)
                elif "SETUP layout=" in line:
                    m = RE_SETUP.search(line)
                    if m:
                        try:
                            setups[m[1], m[2]] = (m[3], {
                                int(x.partition("=")[0][1:]): [c for c in x.partition("=")[2].split(";") if c]
                                for x in m[4].split()},
                                (re.search(r" rules=(\S+)", line) or [None, None])[1])
                        except ValueError:
                            pass   # another process wrote on the same line
                elif "FINISHED in" in line:
                    m = RE_FINISHED.search(line)
                    if not m:
                        continue
                    mv, su = moves.pop((m[1], m[2]), []), setups.pop((m[1], m[2]), None)
                    if su is None or [x[0] for x in mv] != list(range(int(m[3]))):
                        continue   # laptop game, or started before the part we read
                    w = re.search(r"Winner: (?:Player|Plyr) (\d+)", line)
                    games.append(dict(setup=su[0], tokens=su[1], version=su[2], moves=[x[1:] for x in mv], ending=_ending(m[4]),
                                      winner=int(w[1]) if w and _ending(m[4]) != "limit" else None))
        if len(games) >= wanted or span >= size:
            return games[-wanted:]
        span *= 2


def _settings(ini):
    c = configparser.ConfigParser(strict=False, interpolation=None)
    c.read(ini)
    return {k: v for s in c.sections() for k, v in c.items(s)}


def set_rules(ini):
    """play/goods.py's set rules for this ini, plus the most points sets can give (None
    without limits)."""
    from mali_ba.play.goods import set_rules_from_ini, set_score
    r = set_rules_from_ini(ini)
    r["top"] = (r["sets_scored"] * set_score(r["max_kinds"], r)
                if r["max_kinds"] and r["sets_scored"] else None)
    return r


def add_sets(r, rules):
    """Adds each player's scoring sets to a record; False if the engine scored otherwise."""
    from mali_ba.play.goods import set_counts, set_score, set_sizes
    r["sets"] = [set_sizes(set_counts(common, rare, rules), rules) for common, rare in r["goods"]]
    return all(sum(set_score(z, rules) for z in sizes) == x.get("sets", 0)
               for sizes, x in zip(r["sets"], r["scores"]))


def removal_costs(ini):
    """Meeples an upgrade and a route must remove; None under rules without that."""
    flat = _settings(ini)
    if flat.get("meeple_removal", "classic").strip() != "traders":
        return None
    return dict(upgrade=int(flat.get("traders_remove_upgrade", 2)),
                route=[int(x) for x in flat.get("traders_remove_route", "2,3,4,5").split(",")],
                min_route=int(flat.get("min_hexes_for_trade_route", 3)),
                post=int(flat.get("traders_remove_post", 2)),
                points=int(flat.get("traders_shortfall_points", 0)))


def logged_ini(path, tmp):
    """The ini a run wrote into its log at the start (train_mali_ba.settings_lines), as a
    file; None for logs without it (before 2027-01-01)."""
    lines, expected = [], None
    with open(path, errors="replace") as f:
        for n, line in enumerate(f):
            if line.startswith("SETTINGS ini: "):
                m = re.search(r", (\d+) lines$", line.rstrip())
                lines, expected = [], int(m[1]) if m else None
            elif line.startswith("INI| "):
                lines.append(line[5:])
            elif line.startswith("SETTINGS end") or n > 20_000:
                break
    if not lines or len(lines) != expected:
        return None
    out = os.path.join(tmp, os.path.basename(path) + ".ini")
    with open(out, "w") as f:
        f.writelines(lines)
    return out


def _by_section(ini):
    c = configparser.ConfigParser(strict=False, interpolation=None)
    c.read(ini)
    return {s: dict(c.items(s)) for s in c.sections()}


def print_differences(columns):
    """Rules and training settings that are not the same in every log's ini."""
    inis = [c[5] for c in columns]
    print("\n  SETTINGS THAT DIFFER")
    boards = [{s: v for s, v in i.items() if s in ("Board", "Cities", "Regions")} for i in inis]
    rows = 0
    if any(b != boards[0] for b in boards):
        print("    the board (hexes, regions or cities)")
        rows += 1
    for section in ("Rules", "Training", "MLTraining"):
        values = [i.get(section, {}) for i in inis]
        for k in dict.fromkeys(k for v in values for k in v):
            if len({v.get(k) for v in values}) > 1:
                shown = [v.get(k, "not set") for v in values]
                print(f"    {k}: " + "  |  ".join(f"{c[0]} {x[:40]}{'...' if len(x) > 40 else ''}"
                                                for c, x in zip(columns, shown)))
                rows += 1
    print("    (command-line flags can override training settings)" if rows else "    none")


def find_rules(games, tmp):
    """(ini path, label) of the newest mali_ba.ini that replays a few of these games."""
    # Games with a winner say most: a change in scoring shows up in who wins.
    won = [g for g in games if g["winner"] is not None] or games
    step = max(1, len(won) // TEST_GAMES)
    tests = won[::step][:TEST_GAMES]
    version = games[-1]["version"]

    def works(ini):
        if version and _settings(ini).get("rules_version", version) != version:
            return False
        # A few games of some logs never replay; another winner or ending means other rules.
        odd = 0
        for g in tests:
            why = _replay((ini, None, g)).get("error")
            odd += why is not None
            if why in ("winner differs", "ending differs") or odd > len(tests) // 10:
                return False
        return True

    now = os.path.join(GAME_DIR, "mali_ba.ini")
    if works(now):
        return now, "today's ini"
    git = ["git", "-C", GAME_DIR]
    try:
        log = subprocess.run(git + ["log", "-40", "--format=%h %ad", "--date=short", "--", "mali_ba.ini"],
                             capture_output=True, text=True, check=True).stdout.split("\n")
    except (OSError, subprocess.CalledProcessError):
        log = []
    for entry in filter(None, log):
        commit, day = entry.split()
        text = subprocess.run(git + ["show", f"{commit}:./mali_ba.ini"], capture_output=True, text=True).stdout
        path = os.path.join(tmp, f"{commit}.ini")
        with open(path, "w") as f:
            f.write(text)
        if text and works(path):
            return path, f"ini of {day} ({commit})"
    return None, None


# ── the report ────────────────────────────────────────────────────────────────
def _mean(x):
    return st.mean(x) if x else None


def _med(x):
    return st.median(x) if x else None


def _pct(x):
    x = list(x)
    return 100 * sum(map(bool, x)) / len(x) if x else None


def _short(r):
    return [x for x in r["pays"] if x[2] > 0]


def print_report(columns):
    """columns: [(name, records, rules label, costs, set rules, all settings)]."""
    wide = 46

    def head(title):
        print(f"\n  {title}")

    def row(label, f, fmt="{:.0f}"):
        out = []
        for _, recs, _, costs, *_ in columns:
            v = f(recs, costs)
            out.append("-" if v is None else v if isinstance(v, str) else fmt.format(v))
        print(f"    {label:{wide}s}" + "".join(f"{v:>12s}" for v in out))

    def natural(f, when=lambda c: True):
        return lambda R, c: f([r for r in R if r["natural"]]) if when(c) else None

    pay = bool   # rows that only make sense with removal costs
    print("    " + " " * wide + "".join(f"{name[-11:]:>12s}" for name, *_ in columns))
    row("Games replayed", lambda R, c: len(R))

    head("HOW GAMES END")
    row("Ended naturally %", lambda R, c: _pct(r["natural"] for r in R))
    row("  by rare goods %", lambda R, c: _pct(r["ending"] == "rare" for r in R))
    row("  by Timbuktu to the coast %", lambda R, c: _pct(r["ending"] == "timbuktu" for r in R))
    row("Stopped at the move limit %", lambda R, c: _pct(not r["natural"] for r in R))

    print("\n  Everything below is for games that ended naturally, unless it says otherwise.")
    head("LENGTH")
    row("Rounds, typical (median)", natural(lambda R: _med([r["rounds"] for r in R])), "{:.1f}")
    row("Rounds, average", natural(lambda R: _mean([r["rounds"] for r in R])), "{:.1f}")
    row("Decisions, typical", natural(lambda R: _med([r["decisions"] for r in R])))

    head("PAYING FOR MISSING MEEPLES (upgrades and routes)")
    row("Games where nobody had to %", natural(lambda R: _pct(not _short(r) for r in R), pay))
    row("  number of such games", natural(lambda R: sum(not _short(r) for r in R), pay))
    row("  their average length, rounds",
        natural(lambda R: _mean([r["rounds"] for r in R if not _short(r)]), pay), "{:.1f}")
    row("Average length when somebody had to",
        natural(lambda R: _mean([r["rounds"] for r in R if _short(r)]), pay), "{:.1f}")
    row("First time it happens, typical round",
        natural(lambda R: _med([_short(r)[0][0] + 1 for r in R if _short(r)]), pay))
    row("Upgrades short of meeples %",
        natural(lambda R: _pct(x[2] > 0 for r in R for x in r["pays"] if x[1] == "UpgradePost"), pay))
    row("Routes short of meeples %",
        natural(lambda R: _pct(x[2] > 0 for r in R for x in r["pays"] if x[1] == "DeclareRoute"), pay))
    row("Missing meeples per player per game",
        natural(lambda R: _mean([sum(x[2] for x in r["pays"]) / r["players"] for r in R]), pay), "{:.1f}")

    in_points = lambda c: bool(c and c["points"])

    def lost(r, p):
        return -r["scores"][p].get("missing", 0)

    def penalty_decided(r):
        t = [x["total"] - x.get("missing", 0) for x in r["scores"]]
        return r["winner"] is not None and t[r["winner"]] < max(t)
    row("Points lost for them per player", natural(lambda R: _mean(
        [lost(r, p) for r in R for p in range(r["players"])]), in_points), "{:.1f}")
    row("  by the winner", natural(lambda R: _mean(
        [lost(r, r["winner"]) for r in R if r["winner"] is not None]), in_points), "{:.1f}")
    row("  by the others", natural(lambda R: _mean(
        [lost(r, p) for r in R for p in range(r["players"]) if p != r["winner"]]), in_points), "{:.1f}")
    row("  most by one player in a game, typical", natural(lambda R: _med(
        [max(lost(r, p) for p in range(r["players"])) for r in R]), in_points))
    row("Players who lost none %", natural(lambda R: _pct(
        lost(r, p) == 0 for r in R for p in range(r["players"])), in_points))
    row("Games where the lost points decided who won %", natural(lambda R: _pct(
        penalty_decided(r) for r in R), in_points))
    row("At the move limit: points lost per player", lambda R, c: _mean(
        [lost(r, p) for r in R if not r["natural"] for p in range(r["players"])]) if in_points(c) else None,
        "{:.1f}")

    head("MEEPLES ON THE BOARD")
    row("Left at the end, typical", natural(lambda R: _med([r["end"] for r in R])))
    row("  as % of the start", natural(lambda R: _med([100 * r["end"] / r["start"] for r in R])))
    row("Board ran dry before the end %", natural(lambda R: _pct(r["dry"] is not None for r in R)))
    row("  from round, typical", natural(lambda R: _med([r["dry"] + 1 for r in R if r["dry"] is not None])))
    row("Share of play on a dry board %",
        natural(lambda R: _mean([0 if r["dry"] is None else 100 * (1 - r["dry"] / r["rounds"]) for r in R])))
    row("Turns with all own tokens on empty hexes %",
        natural(lambda R: 100 * sum(r["stuck"] for r in R) / sum(r["turns"] for r in R) if R else None))

    head("BY LENGTH: games / % that ran dry / % where nobody paid for meeples")
    for lo, hi in LENGTHS:
        label = f"Ended after {lo}-{hi} rounds" if hi < 1000 else f"Ended after more than {lo} rounds"

        def cell(R, c, lo=lo, hi=hi):
            b = [r for r in R if r["natural"] and lo < r["rounds"] <= hi]
            return None if not b else (f"{len(b)}/{_pct(r['dry'] is not None for r in b):.0f}/"
                                       + (f"{_pct(not _short(r) for r in b):.0f}" if c else "-"))
        row(label, cell)

    def limit(R, c):
        b = [r for r in R if not r["natural"]]
        return None if not b else (f"{len(b)}/{_pct(r['dry'] is not None for r in b):.0f}/"
                                   + (f"{_pct(not _short(r) for r in b):.0f}" if c else "-"))
    row("Stopped at the move limit", limit)

    head("WHAT PLAYERS DO")
    for key, label in (("StartMancala", "Mancala"), ("TakeIncome", "Income"), ("UpgradePost", "Upgrade")):
        row(f"Turns spent on {label.lower()} %", natural(lambda R, key=key: 100 * sum(
            r["kinds"].get(key, 0) for r in R) / sum(r["turns"] for r in R) if R else None))
    for key, label in (("PlacePost", "Posts placed"), ("UpgradePost", "Centers built"),
                       ("DeclareRoute", "Routes declared")):
        row(f"{label} per player", natural(lambda R, key=key: _mean(
            [r["builds"].get(key, 0) / r["players"] for r in R])), "{:.1f}")

    def margin(r):
        t = sorted((x["total"] for x in r["scores"]), reverse=True)
        return t[0] - t[1]
    head("SCORING")
    row("Winning score, typical", natural(lambda R: _med([max(x["total"] for x in r["scores"]) for r in R])))
    row("Winning margin, typical", natural(lambda R: _med([margin(r) for r in R])))
    row("Won by fewer than 10 points %", natural(lambda R: _pct(margin(r) < 10 for r in R)))
    for key, label in CATEGORIES:
        row(f"Points from: {label.lower()} %", natural(lambda R, key=key: 100 * sum(
            x.get(key, 0) for r in R for x in r["scores"]) / sum(x["total"] for r in R for x in r["scores"])
            if R else None))

    def hands(R):
        return [h for r in R for h in r["goods"]]

    def seats(R, won):
        return [(r, p) for r in R if r["winner"] is not None
                for p in range(r["players"]) if (p == r["winner"]) == won]

    def pile(hand):
        return list(hand[0].values()) + list(hand[1].values())
    head("GOODS HELD AT THE END, per player")
    row("Different common goods (of 15)", natural(lambda R: _mean([len(h[0]) for h in hands(R)])), "{:.1f}")
    row("Different rare goods (of 15)", natural(lambda R: _mean([len(h[1]) for h in hands(R)])), "{:.1f}")
    row("Common goods in all", natural(lambda R: _mean([sum(h[0].values()) for h in hands(R)])), "{:.1f}")
    row("Rare goods in all", natural(lambda R: _mean([sum(h[1].values()) for h in hands(R)])), "{:.1f}")
    for i, label in ((0, "common"), (1, "rare")):
        row(f"Of each {label} good they have", natural(lambda R, i=i: _mean(
            [n for h in hands(R) for n in h[i].values()])), "{:.1f}")
    row("Kinds they have only one of", natural(lambda R: _mean(
        [sum(n == 1 for n in pile(h)) for h in hands(R)])), "{:.1f}")
    row("Goods that score in no set %", lambda R, c: (lambda N: None if not N else 100 * (
        1 - sum(sum(z) for r in N for z in r["sets"]) / max(1, sum(sum(pile(h)) for h in hands(N)))))(
            [r for r in R if r["natural"]]))

    def size(z, i):
        return z[i] if len(z) > i else 0
    head("WHAT THAT MAKES IN SETS: winner / the others")

    def both(f, fmt):
        def cell(R, c):
            N = [r for r in R if r["natural"]]
            a, b = f(seats(N, True)), f(seats(N, False))
            return None if a is None or b is None else f"{a:{fmt}} / {b:{fmt}}"
        return cell
    row("Types in the best set", both(lambda S: _mean([size(r["sets"][p], 0) for r, p in S]), ".1f"))
    row("Types in the second set", both(lambda S: _mean([size(r["sets"][p], 1) for r, p in S]), ".1f"))
    row("Points from sets", both(lambda S: _mean([r["scores"][p].get("sets", 0) for r, p in S]), ".0f"))
    row("Maxed out on sets %", both(lambda S: _pct(r["maxed"][p] for r, p in S)
                                    if S and S[0][0]["maxed"] else None, ".0f"))

    def without(r):
        t = [x["total"] - x.get("sets", 0) for x in r["scores"]]
        return r["winner"] is not None and t[r["winner"]] < max(t)
    head("HOW MUCH SETS MATTER")
    row("Games decided by sets of goods %", natural(lambda R: _pct(without(r) for r in R)))
    row("Everybody maxed out %", natural(lambda R: _pct(all(r["maxed"]) for r in R)
                                         if R and R[0]["maxed"] else None))
    row("Nobody maxed out %", natural(lambda R: _pct(not any(r["maxed"]) for r in R)
                                      if R and R[0]["maxed"] else None))
    row("All players scored the same for sets %", natural(lambda R: _pct(
        len({x.get("sets", 0) for x in r["scores"]}) == 1 for r in R)))

    head("EACH GOOD: average held per player / % of players who have any")
    for i, label in ((0, "common"), (1, "rare")):
        total = Counter()
        for _, R, *_ in columns:
            for h in hands([r for r in R if r["natural"]]):
                total.update(h[i])
        for good, _ in total.most_common():
            row(f"{good} ({label})", natural(lambda R, i=i, good=good: (lambda H: None if not H else
                f"{_mean([h[i].get(good, 0) for h in H]):.1f} / {_pct(good in h[i] for h in H):.0f}")(hands(R))))

    head("WHO WINS")
    row("Player who ended the game won it %", natural(lambda R: _pct(r["trigger"] == r["winner"] for r in R)))
    for seat in range(max((r["players"] for _, R, *_ in columns for r in R), default=3)):
        row(f"Seat {seat + 1} won %", natural(lambda R, seat=seat: _pct(r["winner"] == seat for r in R)))

    print()
    for name, R, label, costs, *_ in columns:
        took = f"post {costs['post']}, upgrade {costs['upgrade']}, routes {costs['route']}, missing meeple " \
               + (f"{costs['points']} points" if costs["points"] else "paid in goods") if costs \
            else "no removal costs"
        few = sum(r["natural"] for r in R)
        print(f"  {name}: {label}; {took}. Percentages from {few} natural games can be off by about "
              f"{98 / max(1, few) ** .5:.0f} points by chance.")


def run(logs, games=300, procs=8, ini=None, json_out=None):
    _find_pyspiel()
    _quiet_import()
    columns, t0 = [], time.time()
    with tempfile.TemporaryDirectory() as tmp, mp.get_context("spawn").Pool(
            procs, initializer=_quiet_import) as pool:
        for path in logs:
            name = re.sub(r"^train_(run)?|\.log$", "", os.path.basename(path))
            found = read_games(path, games)
            if not found:
                print(f"  {name}: no complete desktop games with logged moves")
                continue
            own = None if ini else logged_ini(path, tmp)
            if ini or own:
                rules, label = ini or own, os.path.basename(ini) if ini else "rules from its log"
            else:
                rules, label = find_rules(found, tmp)
            if rules is None:
                print(f"  {name}: no version of mali_ba.ini replays these games; give one with --ini")
                continue
            costs = removal_costs(rules)
            out = pool.map(_replay, [(rules, costs, g) for g in found], chunksize=4)
            good = [r for r in out if "error" not in r]
            bad = Counter(r["error"] for r in out if "error" in r)
            if bad:
                print(f"  {name}: {sum(bad.values())} of {len(out)} games did not replay and are left out: {dict(bad)}")
            if good:
                sets = set_rules(rules)
                if not all([add_sets(r, sets) for r in good]):
                    print(f"  {name}: the set points here differ from the engine's; don't trust the set rows")
                for r in good:
                    r["maxed"] = [x.get("sets", 0) >= sets["top"] for x in r["scores"]] if sets["top"] else []
                columns.append((name, good, label, costs, sets, _by_section(rules)))
    if columns:
        print_report(columns)
        if len(columns) > 1:
            print_differences(columns)
        print(f"  ({time.time() - t0:.0f} seconds)")
    if json_out:
        with open(json_out, "w") as f:
            json.dump({c[0]: c[1] for c in columns}, f)
    return columns


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("logs", nargs="+", help="training logs, one column each")
    ap.add_argument("--games", type=int, default=300, help="last games of each log to replay (default 300)")
    ap.add_argument("--procs", type=int, default=8, help="processes (default 8)")
    ap.add_argument("--ini", default=None, help="rules for every log (default: found automatically)")
    ap.add_argument("--json", default=None, metavar="OUT", help="also write the per-game records")
    a = ap.parse_args()
    if a.games < 1:
        ap.error("--games must be at least 1")
    print("GAME REPORT: how the games play out")
    run(a.logs, a.games, max(1, a.procs), a.ini, a.json)


if __name__ == "__main__":
    main()
