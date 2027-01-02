"""GameSession: one game of Mali-Ba with any mix of human and bot seats.

The engine is the single source of truth. A front end asks for view() (the board, whose
turn it is, and -- on a human's turn -- the legal moves, described for display), sends
one choice with apply(), and lets bots move with bot_move(). It needs no rules: every
move it can send comes from legal_moves().

    s = GameSession("mali_ba.ini", seats=[
            {"type": "human", "name": "Rob"},
            {"type": "network", "weights": "mali_ba_agent_vD039.weights.h5", "sims": 300},
            {"type": "heuristic"}], seed=7)
    while not s.is_over():
        if s.awaiting_complete is not None:
            s.complete_turn()                 # the human confirms the finished turn
        elif s.is_human_turn():
            moves = s.legal_moves()           # [{"action", "name", "kind", "label", ...}]
            s.apply(moves[0]["action"])       # or the move's name, e.g. "MancalaDir_2"
        else:
            s.bot_move()
    print(s.result())

A human's turn runs until play passes to another seat, or is one token placement (each
placement is a turn, also two in a row at a serpentine bend); the game then waits on
that human's complete_turn(). Until then restart_turn() puts the game back to the start of
the turn (any number of times).

Human seats choose their own goods (choose_goods, default on; needs an engine built with
SetGoodsChoiceSeats, 2026-10-20): which goods pay for an upgrade, and which goods to take
from an income source that offers a choice. Those are extra decisions in the turn
(phases UPGRADE_PAYMENT and INCOME_CHOICE; view()["choice"] says which). Bots never see
them: they choose on a copy of the state with the choices off, where the engine pays and
collects as in training. A human's payment (an upgrade, or a post on a hex with no meeple,
phase OPTIONAL_POST_PAYMENT) can be sent whole with pay({good: n}) and taken back with
cancel_payment() (the clients' goods popup).

With meeple_removal = traders (rules 0.9E01) a human also chooses which meeples to remove
after a mancala, post, upgrade or route (phase MEEPLE_REMOVAL, choice "meeple_removal":
one RemoveMeeple_ move per meeple, from the hex or its neighbours) and, when too few are
left there for an upgrade or route, which goods pay for the missing ones (phase
SHORTFALL_PAYMENT, choice "shortfall_payment", also sent whole with pay()).

Not thread-safe by itself: a server holds one lock per session (bot_move can take
seconds; run it off the event loop).
"""
import json
import random
import time

from mali_ba.play.bots import make_bot
from mali_ba.play.describe import common_goods_list, describe_action, parse_hex, rare_goods_list
from mali_ba.play.goods import (DEFAULT_REGION_COLORS, GoodsSummarizer, annotate_choices,
                                 annotate_shortfall, missing_text,
                                 read_rules, region_colors_from_ini, regions_from_ini,
                                 route_rules_from_ini, set_rules_from_ini)


class IllegalMove(ValueError):
    pass


# Goods choices that are payments (choice_info kinds), and the phases they happen in.
PAYMENT_KINDS = ("upgrade_payment", "post_payment")
PAYMENT_PHASES = ("UPGRADE_PAYMENT", "OPTIONAL_POST_PAYMENT")
# Moves that can lead to a payment: cancel_payment() goes back to just before one.
PAYMENT_STARTS = ("upgrade", "place_post")
# What a meeple removal (meeple_removal = traders) is for: the turn's last move of these
# kinds, read back from the history (removals and payments skipped).
REMOVAL_REASONS = {"declare_route": "route", "upgrade": "upgrade", "place_post": "post",
                   "start_mancala": "mancala", "mancala_step": "mancala", "pass": "mancala"}


# Engine enums (mali_ba_common.h): seats are PlayerColor 0..; meeples in board JSON
# are MeepleColor ints; trade post "type" 1 = post, 2 = center.
PLAYER_COLORS = ["Red", "Green", "Blue", "Violet", "Pink"]
# Where the background map (ui/mali_ba_map.jpg) sits relative to the hexes: x, y, width,
# height in hex radii from the centre of hex (0,0,0), screen axes (y down, flat-top hexes:
# centre x = 1.5*q, y = sqrt(3)*(y-z)/2). Measured from the original visualizer's layout,
# whose nudges were tuned to line the map up with the board. 2026-12-21, at the user's
# request: the grid moved down and left against the map by 1/3 of a hex side, then back
# up and right by 3 board units (0.15 of a hex radius; the web board's radius is 20).
# Original: [-11.214, -7.147, ...]. The map moves opposite to the grid.
MAP_RECT = [-11.214 + 1 / 3 - 0.15, -7.147 - 1 / 3 + 0.15, 21.824, 16.034]
MEEPLE_COLORS = ["solid black", "clear black", "solid silver", "clear silver", "clear white",
                 "solid gold", "clear gold", "solid bronze", "clear bronze", "clear tan"]


def board_config(game, config_file=None):
    """The board's fixed parts, which never change during a game: the hexes, the
    cities, the regions, and the names behind the board JSON's numbers."""
    import pyspiel
    g = pyspiel.mali_ba.downcast_game(game)
    regions, source = _regions(g), "engine"
    if not regions and config_file:
        regions, source = regions_from_ini(config_file), "ini"
    # Each region's colour: the ini's [RegionColors], else the default palette in order.
    colors = region_colors_from_ini(config_file) if config_file else {}
    for i, r in enumerate(regions):
        r["color"] = colors.get(r["id"], DEFAULT_REGION_COLORS[i % len(DEFAULT_REGION_COLORS)])
    return {
        "grid_radius": g.get_grid_radius(),
        "valid_hexes": sorted([h.x, h.y, h.z] for h in g.get_valid_hexes()),
        "cities": [{"id": c.id, "name": c.name, "culture": c.culture,
                    "location": [c.location.x, c.location.y, c.location.z],
                    "common_good": c.common_good, "rare_good": c.rare_good}
                   for c in g.get_cities()],
        "player_colors": PLAYER_COLORS[:game.num_players()],
        "meeple_colors": MEEPLE_COLORS,
        "post_types": {"1": "post", "2": "center"},
        "map_rect": MAP_RECT,
        "regions": regions,
        # What the route chooser checks a route against, and its marker shapes.
        "route_rules": route_rules_from_ini(config_file or ""),
        # How goods make sets: {"max_kinds", "sets_scored", "include_rare",
        # "points" for 1, 2, ... kinds, "points_more" per kind past that list} (goods.py)
        "set_rules": set_rules_from_ini(config_file or ""),
        # "ini" until the engine is built with its region bindings (5d65fc7); same regions
        "regions_source": source if regions else None,
    }


def _regions(g):
    """[{"id", "name", "hexes"}] from the engine; [] with an engine built before the
    region bindings (2026-10-19); board_config then reads them from the ini."""
    if not hasattr(g, "get_region_for_hex"):
        return []
    by_id = {}
    for h in g.get_valid_hexes():
        rid = g.get_region_for_hex(h)
        if rid >= 0:
            by_id.setdefault(rid, []).append([h.x, h.y, h.z])
    return [{"id": rid, "name": g.get_region_name(rid), "hexes": sorted(by_id.get(rid, []))}
            for rid in g.get_valid_region_ids()]


class GameSession:

    def __init__(self, config_file, seats, seed=None, game=None, choose_goods=True):
        import pyspiel
        self._pyspiel = pyspiel
        self.config_file = config_file
        self.game = game or pyspiel.load_game("mali_ba", {"config_file": config_file})
        n = self.game.num_players()
        if len(seats) != n:
            raise ValueError(f"this game has {n} seats; got {len(seats)} seat specs")
        self.seed = random.randrange(2**31) if seed is None else int(seed)
        self._rng = random.Random(self.seed)
        self.goods_list = common_goods_list(self.game)
        self.rare_list = rare_goods_list(self.game)
        cfg = board_config(self.game, config_file)
        self._city_names = {tuple(c["location"]): c["name"] for c in cfg["cities"]}
        rules = read_rules(config_file)
        self._goods = GoodsSummarizer(cfg["cities"], cfg["regions"], rules)
        self._shortfall = rules["shortfall"]   # points for missing meeples, or None
        self._set_rules = cfg["set_rules"]

        self.seats = []
        self._bots = {}
        for i, spec in enumerate(seats):
            spec = dict(spec)
            if spec.get("type") == "human":
                self.seats.append({"seat": i, "type": "human",
                                   "name": spec.get("name") or f"Player {i + 1}"})
            else:
                bot = make_bot(self.game, spec)
                self._bots[i] = bot
                # A bot seat may be given a display name ("AI Bot", "Program Bot"); the
                # bot's own name (its model and sims) is then the seat's "detail".
                name = spec.get("name") or bot.name
                self.seats.append({"seat": i, "type": bot.kind, "name": name,
                                   "detail": bot.name if name != bot.name and bot.kind == "network" else None})

        self.state = self.game.new_initial_state()
        self._ms().seed_rng(self.seed & 0xFFFFFFFF)   # the heuristic's own randomness
        # Human seats choose their own goods, where the engine supports it.
        self.choice_seats = ([s["seat"] for s in self.seats if s["type"] == "human"]
                             if choose_goods and hasattr(self._ms(), "set_goods_choice_seats") else [])
        if self.choice_seats:
            self._ms().set_goods_choice_seats(self.choice_seats)
        # Bots may not take income twice in a row, as in all their training (the server
        # turns block_consecutive_income off so humans are not bound by it). Invisible to
        # the players; needs an engine with set_income_block_seats (2026-12-22).
        self.income_block_seats = sorted(self._bots) if hasattr(self._ms(), "set_income_block_seats") else []
        if self.income_block_seats:
            self._ms().set_income_block_seats(self.income_block_seats)
        self.history = []          # [{"n", "seat", "action", "name", "label", "t"}]
        # A human's turn: a copy of the game from its start (for Restart Turn), and, once
        # their moves have passed play on, the seat waiting to press Complete Turn. Until
        # then the game stays with them: bots don't move and nothing else is legal.
        self._turn = None          # {"seat", "state", "history_len"}
        self.awaiting_complete = None
        self.ended_by = None       # a human seat that ended the game early (None: a spectator)
        self.ended_early = False   # stopped with end_game
        # While a human pays (PAYMENT_PHASES): the game just before the move that asked
        # for the payment (an upgrade, or a post on a hex with no meeple), for
        # cancel_payment(). {"state", "history_len"}; None otherwise.
        self._before_payment = None
        self._resolve_chance()
        self._start_turn()

    # ---- queries -------------------------------------------------------------------

    def _ms(self):
        return self._pyspiel.mali_ba.downcast_state(self.state)

    def state_json(self):
        return json.loads(self._ms().serialize())

    def phase(self):
        return str(self._ms().current_phase()).split(".")[-1]

    def is_over(self):
        if self.ended_early:
            return True
        return self.state.is_terminal() and self.awaiting_complete is None

    def current_seat(self):
        """The seat to move, or None when the game is over. A human whose turn is done
        but not yet completed is still the seat to move."""
        if self.ended_early:
            return None
        if self.awaiting_complete is not None:
            return self.awaiting_complete
        if self.state.is_terminal():
            return None
        p = self.state.current_player()
        return p if p >= 0 else None

    def is_human_turn(self):
        s = self.current_seat()
        return s is not None and s not in self._bots

    def is_bot_turn(self):
        s = self.current_seat()
        return s is not None and s in self._bots

    def legal_moves(self, state_json=None):
        """The current seat's legal moves, described (see describe.py). None while a
        finished turn waits for Complete Turn."""
        if self.current_seat() is None or self.awaiting_complete is not None:
            return []
        sj = state_json if state_json is not None else self.state_json()
        moves = [describe_action(self._ms(), a, sj, self.goods_list, self.rare_list)
                 for a in self.state.legal_actions()]
        if any(m["kind"] == "declare_route" for m in moves):
            self._add_route_hexes(moves, sj)
        annotate_shortfall(moves, sj, self._shortfall)
        return annotate_choices(moves, sj, self.current_seat(), self._set_rules)

    def choice_info(self, state_json=None):
        """The goods choice in progress, for the prompt and the board highlight:
        {"kind": "upgrade_payment", "hex", "paid", "cost"} (common goods paid so far, of
        cost; or one rare good), {"kind": "post_payment", "hex", "paid": 0, "cost": 1} (a
        post on a hex with no meeple: one common good), or {"kind": "income", "hex",
        "left"} (sources still to decide, this one included); None otherwise. A payment
        also has "can_cancel": cancel_payment() can take back the move that asked for it."""
        sj = state_json if state_json is not None else self.state_json()
        mid = sj.get("midTurnState") or {}
        phase = self.phase()
        if phase == "UPGRADE_PAYMENT" and mid.get("upgradeHex"):
            return {"kind": "upgrade_payment", "hex": list(parse_hex(mid["upgradeHex"])),
                    "paid": mid.get("upgradeCommonPaid", 0), "cost": mid.get("upgradeCostCommon", 3)}
        if phase == "OPTIONAL_POST_PAYMENT" and mid.get("lastActionHex"):
            # A post on a hex with no meeple: one common good pays for it.
            return {"kind": "post_payment", "hex": list(parse_hex(mid["lastActionHex"])),
                    "paid": 0, "cost": 1}
        if phase == "INCOME_CHOICE" and mid.get("incomeChoiceHex"):
            return {"kind": "income", "hex": list(parse_hex(mid["incomeChoiceHex"])),
                    "left": mid.get("incomeChoicesLeft", 1)}
        if phase == "MEEPLE_REMOVAL" and mid.get("removalHex"):
            # "left": meeples still to remove now; "more": due after these (a post after
            # a mancala); "pays": too few here costs goods (else it is waived).
            more = sum(seg[0] for seg in mid.get("removalQueue") or [])
            reason = self._removal_reason()
            # After a mancala that placed a post: the mancala's meeples first, then the
            # post's (queued, "more").
            return {"kind": "meeple_removal", "hex": list(parse_hex(mid["removalHex"])),
                    "left": mid.get("removalLeft", 0), "more": more,
                    "pays": bool(mid.get("removalPays")),
                    "points": mid.get("shortfallPoints", 0),   # each costs points, not goods
                    "reason": "mancala" if reason == "post" and more else reason,
                    "more_reason": "post" if reason == "post" and more else None}
        if phase == "SHORTFALL_PAYMENT" and mid.get("removalHex"):
            # "units": meeples still to pay for (one partly paid, if "paid" > 0): each
            # costs "common" common goods or "rare" rare goods of one kind.
            return {"kind": "shortfall_payment", "hex": list(parse_hex(mid["removalHex"])),
                    "units": mid.get("shortfallUnits", 0), "paid": mid.get("shortfallCommonPaid", 0),
                    "common": mid.get("shortfallCommon", 2), "rare": mid.get("shortfallRare", 1),
                    "reason": self._removal_reason()}
        return None

    def _removal_reason(self):
        """route, upgrade, post or mancala: what the meeple removal in progress pays for."""
        for rec in reversed(self.history):
            if rec["kind"] in REMOVAL_REASONS:
                return REMOVAL_REASONS[rec["kind"]]
        return None

    def _add_route_hexes(self, moves, sj):
        """Each DeclareRoute_k names the k-th route the engine found. Its hexes come from
        the engine itself: apply the move to a copy of the state and read the new route
        from the copy's JSON. (About 0.25 ms per option.) "replaces": the index, among the
        player's active routes in order, of the route it gives up or extends (a route
        limit, or extension), else None."""
        import pyspiel
        routes = sj.get("tradeRoutes", [])
        before = {r["id"] for r in routes}
        seat = self.current_seat()
        mine = [r["id"] for r in routes if r["owner"] == seat and r.get("active", True)]
        for m in moves:
            if m["kind"] != "declare_route":
                continue
            c = self.state.clone()
            c.apply_action(m["action"])
            after = json.loads(pyspiel.mali_ba.downcast_state(c).serialize()).get("tradeRoutes", [])
            new = [r for r in after if r["id"] not in before]
            if not new:
                continue
            hexes = [[int(v) for v in h.split(",")] for h in new[0]["hexes"]]
            cities = [self._city_names[tuple(h)] for h in hexes if tuple(h) in self._city_names]
            after_ids = {r["id"] for r in after}
            gone = [i for i, rid in enumerate(mine) if rid not in after_ids]
            m["hexes"] = hexes
            m["cities"] = cities
            m["replaces"] = gone[0] if gone else None
            where = (" - ".join(cities) if len(cities) > 1 else f"through {cities[0]}" if cities
                     else f"from ({new[0]['hexes'][0]}) to ({new[0]['hexes'][-1]})")
            m["label"] = (f"Route {where} ({len(hexes)} hexes)"
                          + (f", replacing route {gone[0] + 1}" if gone else ""))

    def result(self):
        """None while playing; then winner (None if the move cap ended it), reason,
        triggered_by (the seat whose move met the end-game condition, else None),
        returns, the score breakdown and the number of moves."""
        if not self.is_over():
            return None
        ms = self._ms()
        if self.ended_early:
            name = "a spectator" if self.ended_by is None else self.seats[self.ended_by]["name"]
            return {"winner": None, "reason": f"Ended early by {name}", "ended_by": self.ended_by,
                    "ended_early": True,
                    "returns": None, "score": ms.get_score_breakdown_string(),
                    "moves": len(self.history)}
        reason = ms.get_game_end_reason()
        rets = [float(r) for r in self.state.returns()]
        winner = None if "Max game length" in reason else rets.index(max(rets))
        trig = ms.get_game_end_triggering_player() if hasattr(ms, "get_game_end_triggering_player") else -1
        return {"winner": winner, "reason": reason, "returns": rets,
                "triggered_by": trig if 0 <= trig < len(self.seats) else None,
                "score": ms.get_score_breakdown_string(), "moves": len(self.history)}

    def board_config(self):
        return board_config(self.game, self.config_file)

    def view(self, for_seat=None):
        """Everything a front end draws. Legal moves are included when it is a human's
        turn and for_seat is None or that seat (a networked client sees moves only on
        its own turn). Mali-Ba has no hidden information, so the board is the same for
        everyone."""
        sj = self.state_json()
        seat = self.current_seat()
        show_moves = self.is_human_turn() and (for_seat is None or for_seat == seat)
        return {
            "board": sj,
            "phase": self.phase(),
            "current_seat": seat,
            "seats": self.seats,
            "legal_moves": self.legal_moves(sj) if show_moves else [],
            "final_round": bool(self._ms().is_final_round()),
            "history": self.history,            # all of it: the clients scroll back through it
            "result": self.result(),
            "goods": self.goods_list,
            "players": self._goods.summary(sj),   # goods, sets, rare regions (goods.py)
            "choice": self._choice_with_cancel(sj),
            "turn": self.turn_info(),
        }

    def _choice_with_cancel(self, sj):
        c = self.choice_info(sj)
        if c and c["kind"] in PAYMENT_KINDS:
            c["can_cancel"] = self._before_payment is not None
        return c

    def turn_info(self):
        """For a human's turn: {"seat", "moves" (decisions so far this turn),
        "can_restart", "complete" (done: waiting for Complete Turn)}; else None."""
        if self._turn is None:
            return None
        made = len(self.history) - self._turn["history_len"]
        return {"seat": self._turn["seat"], "moves": made, "can_restart": made > 0,
                "complete": self.awaiting_complete is not None}

    # ---- moves ---------------------------------------------------------------------

    def apply(self, move, seat=None):
        """Applies one decision for the human to move. move: an action id or its name.
        seat (optional): the seat sending it -- rejected if it is not that seat's turn.
        Returns the history record."""
        cur = self.current_seat()
        if cur is None:
            raise IllegalMove("the game is over")
        if seat is not None and seat != cur:
            raise IllegalMove(f"it is seat {cur}'s turn, not seat {seat}'s")
        if cur in self._bots:
            raise IllegalMove(f"seat {cur} is a bot")
        if self.awaiting_complete is not None:
            raise IllegalMove("the turn is done: complete it or restart it")
        a = self._to_action(move)
        before = {"state": self.state.clone(), "history_len": len(self.history)}
        rec = self._apply(a)
        if self.state.is_terminal() or self.phase() not in PAYMENT_PHASES:
            self._before_payment = None
        elif rec["kind"] in PAYMENT_STARTS:
            self._before_payment = before     # Cancel goes back to before this move
        # The turn is done when play passes on, and after every token placement: with
        # serpentine placement a player places twice in a row, but each is its own turn.
        if (self.state.is_terminal() or self.state.current_player() != cur
                or rec["kind"] == "place_token"):
            self.awaiting_complete = cur      # wait for Complete Turn
        return rec

    def pay(self, goods, seat=None):
        """Pays for the upgrade or post being paid for (view()["choice"] kind
        upgrade_payment or post_payment) in one go. goods: {good name: number}, common or
        rare. An upgrade takes the common goods still owed (choice "cost" - "paid"), or
        one rare good before any common good is paid; a post takes one common good.
        Checked in full before anything is applied, so a wrong payment changes nothing.
        Returns the history records (one per good)."""
        c = self.choice_info()
        if self.current_seat() is None or self.awaiting_complete is not None or not c \
                or c["kind"] not in PAYMENT_KINDS + ("shortfall_payment",):
            raise IllegalMove("there is no payment to make now")
        if seat is not None and seat != self.current_seat():
            raise IllegalMove(f"it is seat {self.current_seat()}'s turn, not seat {seat}'s")
        if not isinstance(goods, dict) or not all(
                isinstance(g, str) and isinstance(n, int) and not isinstance(n, bool) and n >= 0
                for g, n in goods.items()):
            raise IllegalMove('goods must be {"good name": number, ...}')
        goods = {g: n for g, n in goods.items() if n > 0}
        rare = {g: n for g, n in goods.items() if g in self.rare_list}
        common = {g: n for g, n in goods.items() if g not in self.rare_list}
        unknown = [g for g in common if g not in self.goods_list]
        if unknown:
            raise IllegalMove(f"unknown good {unknown[0]!r}")
        n_common, n_rare = sum(common.values()), sum(rare.values())
        if c["kind"] == "shortfall_payment":
            return self._pay_shortfall(c, common, rare, seat)
        owed = c["cost"] - c["paid"]
        if c["kind"] == "post_payment":
            if n_rare or n_common != 1:
                raise IllegalMove("a trading post here costs exactly one common good")
        elif n_rare:
            if n_common or n_rare != 1:
                raise IllegalMove(f"pay with one rare good or {owed} common goods, not both")
            if c["paid"]:
                raise IllegalMove("common goods are already paid: finish with common goods")
        elif n_common != owed:
            raise IllegalMove(f"choose {owed} common good{'s' if owed != 1 else ''}"
                              f" (or one rare good); {n_common} chosen")
        steps = ([(f"PayRare_{self.rare_list.index(g)}", g) for g, n in rare.items() for _ in range(n)]
                 + [(f"PayGood_{self.goods_list.index(g)}", g) for g, n in sorted(common.items())
                    for _ in range(n)])
        return self._pay_steps(steps, seat)

    def _pay_shortfall(self, c, common, rare, seat):
        """pay() for missing meeples: every one still owed, each with c["common"] common
        goods or c["rare"] rare goods of one kind (a rare good only for a meeple with no
        common good paid toward it)."""
        units, paid, cc, rr = c["units"], c["paid"], c["common"], c["rare"]
        n_common = sum(common.values())
        bad_rare = [g for g, n in rare.items() if rr <= 0 or n % rr]
        if bad_rare:
            raise IllegalMove(f"rare goods pay {rr} of one kind per meeple" if rr > 0
                              else "rare goods can't pay for missing meeples")
        rare_units = sum(rare.values()) // rr if rr > 0 else 0
        if rare_units > units - (1 if paid else 0):
            raise IllegalMove(f"that is more than the {units} meeple{'s' if units != 1 else ''} to pay for")
        need = cc * (units - rare_units) - paid
        if n_common != need:
            raise IllegalMove(f"choose {need} common good{'s' if need != 1 else ''}"
                              + (f" with those rare goods" if rare_units else "")
                              + f" ({n_common} chosen): {units} meeple{'s' if units != 1 else ''}"
                              f" at {cc} common or {rr} rare each")
        commons = [(f"PayGood_{self.goods_list.index(g)}", g) for g, n in sorted(common.items())
                   for _ in range(n)]
        rares = [(f"PayRare_{self.rare_list.index(g)}", g) for g, n in rare.items() for _ in range(n // rr)]
        # A meeple partly paid with common goods is finished first; rare goods go before
        # any other common good is paid.
        first = (cc - paid) if paid else 0
        return self._pay_steps(commons[:first] + rares + commons[first:], seat)

    def _pay_steps(self, steps, seat):
        """Applies payment steps [(move name, good)], tried on a copy first: every good
        must be held and every step legal. When only one payment is left the engine
        makes it itself (a missing meeple's last good), so a step whose good the engine
        has already taken is skipped; in the end exactly the chosen goods must be spent."""
        p = self.state.current_player()
        want = {}
        for _, good in steps:
            want[good] = want.get(good, 0) + 1

        def held(st):
            j = json.loads(self._pyspiel.mali_ba.downcast_state(st).serialize())
            out = {}
            for side in ("commonGoods", "rareGoods"):
                for g, c in ((j.get(side) or [{}] * (p + 1))[p]).items():
                    out[g] = out.get(g, 0) + c
            return out
        trial, start, names, planned = self.state.clone(), held(self.state), [], {}
        for name, good in steps:
            planned[good] = planned.get(good, 0) + 1
            if trial.is_terminal() or trial.current_player() != p:
                break
            if start.get(good, 0) - held(trial).get(good, 0) >= planned[good]:
                continue                  # the engine already paid this one
            by_name = {trial.action_to_string(p, a): a for a in trial.legal_actions()}
            if name not in by_name:
                raise IllegalMove(f"you don't have enough {good} for this payment")
            trial.apply_action(by_name[name])
            names.append(name)
        end = held(trial)
        if any(start.get(g, 0) - end.get(g, 0) != n for g, n in want.items()):
            raise IllegalMove("that payment doesn't match what is owed")
        return [self.apply(name, seat=seat) for name in names]

    def cancel_payment(self, seat=None):
        """Takes back the upgrade or post being paid for (and any goods paid toward it):
        the game goes back to just before that move."""
        if self._before_payment is None or self.phase() not in PAYMENT_PHASES:
            raise IllegalMove("there is no payment to cancel")
        if seat is not None and seat != self.current_seat():
            raise IllegalMove(f"it is seat {self.current_seat()}'s turn, not seat {seat}'s")
        b, self._before_payment = self._before_payment, None
        self.state = b["state"].clone()
        del self.history[b["history_len"]:]
        self.awaiting_complete = None

    def complete_turn(self, seat=None):
        """The human whose turn is done hands play to the next player."""
        cur = self.awaiting_complete
        if cur is None:
            raise IllegalMove("the turn isn't finished yet")
        if seat is not None and seat != cur:
            raise IllegalMove(f"it is seat {cur}'s turn, not seat {seat}'s")
        self.awaiting_complete = None
        self._turn = None
        self._before_payment = None
        self._start_turn()

    def restart_turn(self, seat=None):
        """Puts the game back to the start of the current human's turn."""
        if self._turn is None:
            raise IllegalMove("it is not a human's turn")
        if seat is not None and seat != self._turn["seat"]:
            raise IllegalMove(f"it is seat {self._turn['seat']}'s turn, not seat {seat}'s")
        self.state = self._turn["state"].clone()
        del self.history[self._turn["history_len"]:]
        self.awaiting_complete = None
        self._before_payment = None

    def end_game(self, seat):
        """A human player stops the game for everyone; so may a spectator (seat None) when
        every seat is a bot. No winner; the score so far is reported."""
        if self.is_over():
            raise IllegalMove("the game is already over")
        if seat is None:
            if any(i not in self._bots for i in range(len(self.seats))):
                raise IllegalMove("spectators can end only a game with no human players")
        elif seat in self._bots or not 0 <= seat < len(self.seats):
            raise IllegalMove("only a human player can end the game")
        self.ended_by = seat
        self.ended_early = True
        self.awaiting_complete = None
        self._turn = None

    def _start_turn(self):
        """At the start of a human's turn, keep a copy of the game for Restart Turn."""
        if self._turn is None and self.is_human_turn():
            self._turn = {"seat": self.current_seat(), "state": self.state.clone(),
                          "history_len": len(self.history)}

    def bot_move(self):
        """The bot to move makes one decision. Returns the history record."""
        cur = self.current_seat()
        if cur is None or cur not in self._bots:
            raise IllegalMove("it is not a bot's turn")
        legal = self.state.legal_actions()
        view = self.state
        if self.choice_seats:
            # Bots search a copy with the goods choices off: the engine pays and collects
            # for every seat there, as in training, so a search never explores a human's
            # payment step. The bot's move is legal here too (the setting only changes
            # what happens after an upgrade or an income).
            view = self.state.clone()
            self._pyspiel.mali_ba.downcast_state(view).set_goods_choice_seats([])
        a = self._bots[cur].choose(view)
        if a not in legal:          # never expected; keep the game going if it happens
            a = self._rng.choice(legal)
        rec = self._apply(a)
        self._start_turn()
        return rec

    def run_bots(self, on_move=None, max_moves=None):
        """Bots move until a human's turn or the end. on_move(record) after each."""
        n = 0
        while self.is_bot_turn() and (max_moves is None or n < max_moves):
            rec = self.bot_move()
            n += 1
            if on_move:
                on_move(rec)
        return n

    def _to_action(self, move):
        legal = self.state.legal_actions()
        if isinstance(move, str) and not move.lstrip("-").isdigit():
            p = self.state.current_player()
            by_name = {self.state.action_to_string(p, a): a for a in legal}
            if move not in by_name:
                raise IllegalMove(f"{move!r} is not a legal move now")
            return by_name[move]
        a = int(move)
        if a not in legal:
            raise IllegalMove(f"action {a} is not a legal move now")
        return a

    def _apply(self, a):
        seat = self.current_seat()
        sj = self.state_json()
        desc = describe_action(self._ms(), a, sj, self.goods_list, self.rare_list)
        if desc["kind"] == "declare_route":
            self._add_route_hexes([desc], sj)
        self.state.apply_action(a)
        if self._shortfall:          # what the move's missing meeples cost, as it happened
            was = (sj.get("missingMeeples") or [0] * len(self.seats))[seat]
            now = (self.state_json().get("missingMeeples") or [0] * len(self.seats))[seat]
            if now > was:
                desc["label"] += "  " + missing_text(now - was, self._shortfall["points"])
        rec = {"n": len(self.history), "seat": seat, "action": int(a),
               "name": desc["name"], "kind": desc["kind"], "label": desc["label"],
               "t": time.time()}
        for k in ("hex", "hexes", "good"):
            if desc.get(k) is not None:
                rec[k] = desc[k]
        self.history.append(rec)
        self._resolve_chance()
        return rec

    def _resolve_chance(self):
        # The meeple layout is a chance outcome; sample it from the session's seed.
        while self.state.is_chance_node():
            la = self.state.legal_actions()
            self.state.apply_action(la[self._rng.randrange(len(la))])
