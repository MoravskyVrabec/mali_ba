"""Each player's goods, as a front end shows them: what they hold, the sets those goods
make and what the sets score, and which regions their rare goods come from.

goods_summary() works from the board JSON alone (serialize()); it needs no engine
calls, so it costs nothing per view. The set scoring mirrors the engine's
(GoodsSetPoints, mali_ba_state_core.cc): common and rare goods count together (unless
sets_include_rare = false); each set takes one of as many distinct goods as it can (at
most set_max_kinds, if set) and scores its size (ini score_unique_goods; by default 1, 3, 6,
11, 19, 30, 45, 60, 75, 90, 110 points for 1-11 kinds, 20 more per kind after 11); only the best sets_scored sets count
(0 = all). play/test_goods checks it against the engine.

    {"seat": 0, "total": 9, "kinds": 6, "set_points": 44,
     "sets": [{"size": 6, "points": 30}, {"size": 2, "points": 3}, ...],
     "goods": [{"name": "Kora", "kind": "rare", "count": 1, "city": "Sikasso",
                "culture": "Senoufo", "region": 3, "spend_cost": 19}, ...],
     "regions": {"have": 3, "needed": 5, "list": [{"id": 1, "name": "Desert West",
                 "have": true, "goods": ["Silver cross"]}, ...]},
     "routes": {"active": 1, "needed": 2}}

"spend_cost" is what paying one of that good would cost in set points now (0 for a
duplicate that only sits in a small set's top layer, more for the last of a kind).
"""
import configparser
import re

# The engine's default points for a set of 1, 2, 3, ... kinds (ini score_unique_goods).
SET_POINTS = [1, 3, 6, 11, 19, 30, 45, 60, 75, 90, 110]
SET_BONUS_PER_KIND = 20      # each kind past the list (ini score_unique_goods_bonus)


def set_score(size, rules=None):
    r = rules or SET_RULES0
    table = r.get("points") or SET_POINTS
    if size <= 0:
        return 0
    if size > len(table):
        return table[-1] + (size - len(table)) * r.get("points_more", SET_BONUS_PER_KIND)
    return table[size - 1]


# The set rules ([Rules] in the ini; set_rules_from_ini). The defaults are the 0.8D rule:
# no cap on kinds, every set scores, rare goods count, and the default points.
SET_RULES0 = {"max_kinds": 0, "sets_scored": 0, "include_rare": True,
              "points": SET_POINTS, "points_more": SET_BONUS_PER_KIND}


def set_sizes(counts, rules=None):
    """{good: count} -> the sizes of the sets that score, largest first: the best split,
    as the engine finds it. Set t takes G(t) - (goods already in sets) kinds, where G(t) =
    sum of min(count, t), capped at max_kinds; with a cap the goods it leaves out make
    further sets."""
    r = rules or SET_RULES0
    cs = [c for c in counts.values() if c > 0]
    total = sum(cs)
    n = min(r["sets_scored"], total) if r["sets_scored"] > 0 else total
    sizes, used = [], 0
    for t in range(1, n + 1):
        size = sum(min(c, t) for c in cs) - used
        if r["max_kinds"] > 0:
            size = min(size, r["max_kinds"])
        if size <= 0:
            break
        sizes.append(size)
        used += size
    return sizes


def split_sets(counts, rules=None):
    """{good: count} -> ([[goods in set 1], [set 2], ...], {good: count left over, not
    scored}). Each set takes the kinds with the most goods still unplaced (ties in
    name order), which always fills the sizes set_sizes() gives."""
    left = {g: c for g, c in counts.items() if c > 0}
    sets = []
    for size in set_sizes(counts, rules):
        members = sorted(left, key=lambda g: (-left[g], g))[:size]
        sets.append(sorted(members))
        for g in members:
            left[g] -= 1
            if not left[g]:
                del left[g]
    return sets, left


def sets_of(counts, rules=None):
    """{good: count} -> [set sizes] of the sets that score, largest first."""
    return set_sizes(counts, rules)


def set_points(counts, rules=None):
    return sum(set_score(s, rules) for s in set_sizes(counts, rules))


def set_rules_from_ini(config_file):
    """The set rules from the ini's [Rules] (each default is the engine's)."""
    cp = configparser.ConfigParser(inline_comment_prefixes=("#", ";"), strict=False,
                                   interpolation=None)
    try:
        cp.read(config_file)
    except (configparser.Error, OSError):
        pass

    def get(key, default):
        try:
            return cp.get("Rules", key).strip()
        except (configparser.Error, KeyError):
            return default

    def num(key):
        try:
            return max(0, int(get(key, "0")))
        except ValueError:
            return 0
    try:
        points = [int(v) for v in get("score_unique_goods", "").split(",") if v.strip()]
        more = int(get("score_unique_goods_bonus", str(SET_BONUS_PER_KIND)))
    except ValueError:             # the engine refuses to load such an ini
        points, more = [], SET_BONUS_PER_KIND
    return {"max_kinds": num("set_max_kinds"), "sets_scored": num("sets_scored"),
            "include_rare": get("sets_include_rare", "true").lower() != "false",
            "points": points or SET_POINTS, "points_more": more}


HEX_NEIGHBOURS = [(0, 0, 0), (1, -1, 0), (1, 0, -1), (0, 1, -1), (-1, 1, 0), (-1, 0, 1), (0, -1, 1)]


def shortfall_rules_from_ini(config_file):
    """What a missing meeple costs in points, and how many meeples an upgrade and a route
    of each length must remove ([Rules], the engine's defaults); None when missing meeples
    don't cost points."""
    cp = configparser.ConfigParser(inline_comment_prefixes=("#", ";"), strict=False,
                                   interpolation=None)
    try:
        cp.read(config_file)
        r = dict(cp.items("Rules"))
    except (configparser.Error, OSError):
        return None
    points = int(r.get("traders_shortfall_points", 0))
    if points <= 0 or r.get("meeple_removal", "classic").strip().lower() != "traders":
        return None
    pays = [a.strip().lower() for a in r.get("traders_shortfall_actions", "upgrade,route").split(",")]
    return {"points": points,
            "upgrade": int(r.get("traders_remove_upgrade", 2)) if "upgrade" in pays else 0,
            "route": [int(v) for v in r.get("traders_remove_route", "2,3,4,5").split(",")]
            if "route" in pays else [0],
            "min_route": int(r.get("min_hexes_for_trade_route", 3)), "route_pays": "route" in pays}


def annotate_shortfall(moves, state_json, rules):
    """Adds to each upgrade and route what its missing meeples would cost: "missing" and
    "missing_points", and a note on the label. The engine removes meeples from the hex of
    the action and its neighbours; a route's is the hex of the move before it."""
    if not rules:
        return moves
    meeples = {tuple(int(v) for v in k.strip("()").split(",")): len(v)
               for k, v in (state_json.get("hexMeeples") or {}).items()}
    at = (state_json.get("midTurnState") or {}).get("lastActionHex")
    for m in moves:
        if m["kind"] == "upgrade":
            hx, due = tuple(m["hex"]), rules["upgrade"]
        elif m["kind"] == "declare_route" and m.get("hexes") and at and rules["route_pays"]:
            hx, costs = tuple(int(v) for v in at.strip("()").split(",")), rules["route"]
            i = max(0, len(m["hexes"]) - rules["min_route"])
            due = costs[i] if i < len(costs) else costs[-1] + i - len(costs) + 1
        else:
            continue
        near = sum(meeples.get(tuple(a + b for a, b in zip(hx, d)), 0) for d in HEX_NEIGHBOURS)
        m["missing"] = max(0, due - near)
        m["missing_points"] = m["missing"] * rules["points"]
        if m["missing"]:
            m["label"] += "  " + missing_text(m["missing"], rules["points"])
    return moves


def missing_text(n, points):
    return f"(\u2212{n * points} pts: {n} missing meeple{'' if n == 1 else 's'})"


def read_rules(config_file):
    """The [Rules] values the summary needs, from the ini the game was loaded with."""
    cp = configparser.ConfigParser(inline_comment_prefixes=("#", ";"), strict=False,
                                   interpolation=None)
    try:
        cp.read(config_file)
    except (configparser.Error, OSError):
        pass

    def get(key, default):
        try:
            return cp.get("Rules", key).strip()
        except (configparser.Error, KeyError):
            return default
    each_region = get("end_game_cond_rare_good_each_region", "false").lower() == "true"
    return {"regions_needed": int(get("end_game_cond_rare_good_num_regions", "5")) if each_region else None,
            # The engine reads end_game_req_num_routes (default 2); ini files before
            # 2026-12-25 misspelled it end_game_req_numroutes, which the engine ignored.
            "routes_needed": int(get("end_game_req_num_routes", "2")),
            "sets": set_rules_from_ini(config_file),
            "shortfall": shortfall_rules_from_ini(config_file)}


# Default region colours, by region (1st, 2nd, ...): colour-blind-safe (Okabe-Ito), with
# yellow late since it is close to the playable-hex highlight. The ini's [RegionColors]
# (color1 = #E69F00, ...; keyed by region number) overrides them.
DEFAULT_REGION_COLORS = ["#E69F00", "#56B4E9", "#009E73", "#CC79A7", "#0072B2", "#D55E00",
                         "#F0E442", "#999933"]


def region_colors_from_ini(config_file):
    """{region id: "#rrggbb"} from the ini's [RegionColors] colorN lines (bad values are
    skipped). No inline comments here: the values themselves start with "#"."""
    cp = configparser.ConfigParser(inline_comment_prefixes=None, strict=False,
                                   interpolation=None)
    try:
        cp.read(config_file)
        items = cp.items("RegionColors")
    except (configparser.Error, OSError, KeyError):
        return {}
    out = {}
    for k, v in items:
        v = v.strip()
        if k.startswith("color") and k[5:].isdigit() and re.fullmatch(r"#[0-9A-Fa-f]{6}", v):
            out[int(k[5:])] = v.upper()
    return out


# Route marker shapes, one per route of a player in order (the route chooser and, later,
# the board); the ini's [Display] route_shapes overrides them. Routes past the list are
# numbered instead.
DEFAULT_ROUTE_SHAPES = ["square", "star", "hexagon", "triangle", "circle", "diamond"]
ROUTE_SHAPES = set(DEFAULT_ROUTE_SHAPES)


def route_rules_from_ini(config_file):
    """The route rules a front end checks a route against while it is built, from the
    ini's [Rules] (each default is the engine's): min/max centers in a route (max -1 = no
    limit), most centers shared with each of the player's routes, most routes per player
    (-1 = no limit) and whether routes may be extended; and the marker shapes."""
    cp = configparser.ConfigParser(inline_comment_prefixes=("#",), strict=False,
                                   interpolation=None)
    try:
        cp.read(config_file)
    except (configparser.Error, OSError):
        pass

    def get(section, key, default):
        try:
            return cp.get(section, key).strip()
        except (configparser.Error, KeyError):
            return default

    def num(key, default):
        try:
            return int(get("Rules", key, str(default)))
        except ValueError:
            return default
    shapes = [t.strip().lower() for t in get("Display", "route_shapes", "").split(",") if t.strip()]
    shapes = [t for t in shapes if t in ROUTE_SHAPES] or list(DEFAULT_ROUTE_SHAPES)
    lo = num("min_hexes_for_trade_route", 3)
    hi = num("max_centers_per_route", 5)
    return {"min_centers": lo, "max_centers": -1 if hi < 0 else max(lo, hi),
            "max_shared": num("max_shared_centers_between_routes", 2),
            "max_routes": num("max_active_routes", -1),
            "extension": get("Rules", "allow_route_extension", "false").lower() == "true",
            "shapes": shapes}


def regions_from_ini(config_file):
    """[{"id", "name", "hexes"}] from the ini's custom_hexesN / regionN lines: the same
    regions the engine reads, for engines built before the region bindings."""
    cp = configparser.ConfigParser(inline_comment_prefixes=("#",), strict=False,
                                   interpolation=None)
    try:
        cp.read(config_file)
    except (configparser.Error, OSError):
        return []
    out = []
    for n in range(1, 21):
        try:
            raw = cp.get("Board", f"custom_hexes{n}")
        except (configparser.Error, KeyError):
            continue
        hexes = sorted([int(v) for v in t.split(",")] for t in raw.split(":") if t.strip())
        try:
            name = cp.get("Regions", f"region{n}").strip()
        except (configparser.Error, KeyError):
            name = f"Region {n}"
        out.append({"id": n, "name": name, "hexes": hexes})
    return out


class GoodsSummarizer:
    """Built once per game from board_config(); summary(state_json) per view."""

    def __init__(self, cities, regions, rules):
        region_at = {tuple(h): r["id"] for r in regions for h in r["hexes"]}
        self.regions = [{"id": r["id"], "name": r["name"]} for r in regions]
        self.rules = rules
        self.source = {}             # good name -> (kind, city, culture, region id)
        for c in cities:
            loc = tuple(c["location"])
            self.source[c["rare_good"]] = ("rare", c["name"], c["culture"], region_at.get(loc))
            self.source.setdefault(c["common_good"], ("common", c["name"], c["culture"], None))

    def summary(self, state_json):
        common = state_json.get("commonGoods") or []
        rare = state_json.get("rareGoods") or []
        routes = state_json.get("tradeRoutes") or []
        return [self._one(i, common[i] if i < len(common) else {},
                          rare[i] if i < len(rare) else {}, routes,
                          state_json.get("missingMeeples") or [])
                for i in range(max(len(common), len(rare)))]

    def _one(self, seat, common, rare, routes, missing=()):
        sr = self.rules.get("sets") or SET_RULES0
        counts = set_counts(common, rare, sr)
        points = set_points(counts, sr)
        goods = []
        for kind, held in (("rare", rare), ("common", common)):
            for g, c in sorted(held.items()):
                if c <= 0:
                    continue
                _, city, culture, region = self.source.get(g, (kind, None, None, None))
                less = dict(counts)
                if g in less:
                    less[g] -= 1
                goods.append({"name": g, "kind": kind, "count": c, "city": city,
                              "culture": culture, "region": region if kind == "rare" else None,
                              "spend_cost": points - set_points(less, sr)})
        rare_by_region = {}
        for g in goods:
            if g["kind"] == "rare" and g["region"] is not None:
                rare_by_region.setdefault(g["region"], []).append(g["name"])
        active = sum(1 for r in routes if r.get("owner") == seat and r.get("active", True))
        held = set_counts(common, rare, SET_RULES0)
        owed = missing[seat] if seat < len(missing) else 0
        price = (self.rules.get("shortfall") or {}).get("points", 0)
        return {
            # Missing meeples paid for with points so far, and the points they cost.
            "missing": owed, "missing_points": owed * price,
            "seat": seat,
            "total": sum(held.values()),
            "kinds": len(held),
            "set_points": points,
            "sets": [{"size": s, "points": set_score(s, sr)} for s in set_sizes(counts, sr)],
            "goods": goods,
            "regions": {"have": len(rare_by_region), "needed": self.rules.get("regions_needed"),
                        "list": [{"id": r["id"], "name": r["name"], "have": r["id"] in rare_by_region,
                                  "goods": rare_by_region.get(r["id"], [])} for r in self.regions]},
            "routes": {"active": active, "needed": self.rules.get("routes_needed")},
        }


def set_counts(common, rare, rules=None):
    """{good: count} of the goods that make sets: common goods, and rare goods unless the
    rules leave them out."""
    counts = {}
    sides = [common] + ([rare] if (rules or SET_RULES0)["include_rare"] else [])
    for held in sides:
        for g, c in held.items():
            if c > 0:
                counts[g] = counts.get(g, 0) + c
    return counts


def annotate_choices(moves, state_json, seat, set_rules=None):
    """Adds set-point effects to a seat's goods choices, in place: "spend_cost" on
    payments (pay_good, pay_rare) and "set_gain" on income choices, each also appended to
    the label. Income choices count the goods already chosen this income (held back by
    the engine until the last choice, midTurnState.incomePending*)."""
    if seat is None or not any(m["kind"] in ("pay_good", "pay_rare", "income_choice") for m in moves):
        return moves
    sr = set_rules or SET_RULES0
    side = lambda k: (state_json.get(k) or [])[seat] if seat < len(state_json.get(k) or []) else {}
    counts = set_counts(side("commonGoods"), side("rareGoods"), sr)
    mid = state_json.get("midTurnState") or {}
    pending = dict(counts)
    for k in ("incomePendingCommon",) + (("incomePendingRare",) if sr["include_rare"] else ()):
        for g, c in (mid.get(k) or {}).items():
            pending[g] = pending.get(g, 0) + c
    now, base = set_points(counts, sr), set_points(pending, sr)
    for m in moves:
        if m["kind"] in ("pay_good", "pay_rare"):
            less = dict(counts)
            if less.get(m.get("good"), 0) > 0:
                less[m["good"]] -= 1
            m["spend_cost"] = now - set_points(less, sr)
            m["label"] += f"  (−{m['spend_cost']} set pts)" if m["spend_cost"] else "  (no set points lost)"
        elif m["kind"] == "income_choice" and m.get("gain"):
            more = dict(pending)
            for k in ("rare", "common"):
                if k == "rare" and not sr["include_rare"]:
                    continue
                for g, c in m["gain"][k].items():
                    more[g] = more.get(g, 0) + c
            m["set_gain"] = set_points(more, sr) - base
            m["label"] += f"  (+{m['set_gain']} set pts)"
    return moves
