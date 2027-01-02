"""Pygame front end for the Mali-Ba game server: play or watch from any machine.

It holds no rules. It draws the board the server sends, highlights the hexes of the legal
moves, and sends the one you pick. The board drawing is the existing ui/visualizer_drawing.

  # a new game: you against the AI Bot and a program bot
  python -m mali_ba.play.pygame_client --new human,ai,program
  # several humans at this one screen (hot seat), against a named model at 100 sims
  python -m mali_ba.play.pygame_client --new human,human,D039@100 --hotseat
  # join a game someone else created / watch one
  python -m mali_ba.play.pygame_client --join GAME_ID [--seat 1] --name Alice
  python -m mali_ba.play.pygame_client --watch GAME_ID
  # three bots, one move a second
  python -m mali_ba.play.pygame_client --new D040,D039,heuristic --bot_delay 1

Seat specs: human[:name]; ai, the AI Bot (the model and sims the ini's [AIBots] sets
for the game's player count); program (or heuristic), the program bot; or, for
development, a model id from /api/models with an optional @sims (D039@100). --server defaults to http://127.0.0.1:8765; for another machine give
its address, e.g. http://192.168.0.10:8765 or its Tailscale name.

Needs only pygame and websockets plus the mali_ba package (PYTHONPATH=open_spiel/python/games);
no engine build. Mouse: click a highlighted hex or a move button. Mancala steps and token
placements play on one click; an upgrade or a mancala start opens a menu by the hex
first. The wheel zooms the board and scrolls the move list; right-drag pans. Restart
Turn (R) puts the game back to the start of your turn; when your turn is done, Complete
Turn (C or Enter) passes play on. Moves with a shortcut show it after their label: S
starts the mancala in a hex's menu, P places a trading post, D declines it; Esc cancels
a hex menu. The Routes and Highlight City Names buttons (top left of the
board) toggle trade routes and bring city names in front of the pieces; Show Regions
shades and outlines each hex in its region's colour (both remembered in
~/.config/mali_ba/pygame_client.json). Click a player's row in the sidebar for their goods
drawer (goods, sets, rare-good regions; Esc closes it). V (or the drawer's Cards button)
opens the goods popup: the goods as cards, stacked, or with Show sets (S) arranged in the
sets scoring counts (and the goods that don't score); Return or Esc closes it. When you
must pay (an upgrade, a post on a hex with no meeple, or, with meeple_removal = traders,
the meeples there were too few to remove) it opens by itself with a counter under each
good: Accept (Enter) pays, Cancel (Esc) takes back the upgrade or post (Restart, when
there is nothing to take back, restarts the turn). With meeple_removal = traders you
also pick the meeples to remove: click a highlighted hex once per meeple. With Show
Routes on, a tab above each center shows the shapes of the routes through it. When you may declare a trade route the
route chooser opens: a copy of the board with a checkbox on each of your centers, checked
against the route rules as you click; Declare route (Enter) is enabled once the centers
checked are a route the engine offers. View board (Esc) hides it (clicking centers on
the board still checks them; the sidebar's Open route chooser brings it back). Keys: F fits the board, + and - zoom, arrow keys move it (as does right-drag), U toggles trade routes, G regions, Y city names,
H (or the box's Hide button) shrinks the final score to an "Open summary >>" button;
in a game started with --new, its New game (W) button starts another with the same seats.
Esc closes a menu or quits. Recent moves scroll back through the whole game (mouse
wheel over them, or drag their scrollbar); a new move jumps back to the newest. "End game..." (bottom right of the
sidebar) stops the game for everyone after asking.
"""
import argparse
import contextlib
import io
import json
import math
import os
import queue
import re
import sys
import threading
import urllib.error
import urllib.request

import pygame
from websockets.sync.client import connect

from mali_ba.config import (HEX_SIZE, MEEPLE_COLOR_DICT, MeepleColor, PLAYER_COLOR_DICT, PlayerColor,
                            WHITE, BLACK, LIGHT_GRAY, DARK_GRAY, GRAY, YELLOW)
from mali_ba.classes.classes_other import City, HexCoord, TradePostType
from mali_ba.classes.game_state import GameStateCache
from mali_ba.ui import visualizer_drawing
from mali_ba.ui.visualizer_other import parse_and_update_state_from_json
from mali_ba.play.goods import SET_RULES0, set_points, set_score, split_sets

SIDEBAR_W = 340
# Moves a single click may play at once: frequent and unambiguous. Any other hex move
# (an upgrade, a mancala start) opens a menu by the hex first, even when it is the only
# choice there, so a costly decision is never made by one stray click.
ONE_CLICK = {"mancala_step", "place_token", "remove_meeple"}
LISTED_HEX_KINDS = {"upgrade"}   # hex moves also listed as sidebar buttons (as on the web)
PAY_KINDS = ("upgrade_payment", "post_payment", "shortfall_payment")   # view["choice"] kinds the goods popup pays
# What a meeple removal (meeple_removal = traders) is for (view["choice"] "reason").
REMOVAL_FOR = {"route": "your trade route", "upgrade": "your upgrade", "post": "your trading post",
               "mancala": "your mancala"}


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"
# Colour-blind-safe region colours (Okabe-Ito), as in web/index.html. Yellow comes late: too close to the playable-hex highlight.
REGION_RGB = [(0xE6, 0x9F, 0x00), (0x56, 0xB4, 0xE9), (0x00, 0x9E, 0x73), (0xCC, 0x79, 0xA7),
              (0x00, 0x72, 0xB2), (0xD5, 0x5E, 0x00), (0xF0, 0xE4, 0x42), (0x99, 0x99, 0x33)]
# Show Regions look (as in the web views): fill alpha (0-255) and the border inset.
REGION_FILL_ALPHA = 56
REGION_INSET = 0.88
HIST_ROWS = 4                # rows in the Recent moves box
ARROW_PAN = {pygame.K_LEFT: (-1, 0), pygame.K_RIGHT: (1, 0), pygame.K_UP: (0, -1), pygame.K_DOWN: (0, 1)}
ROUTE_LANE = 0.14            # lane spacing between seats' routes, in hex radii (as on the web)
# The route chooser's rules when the board config has none (the engine's defaults).
ROUTE_RULES0 = {"min_centers": 3, "max_centers": 5, "max_shared": 2, "max_routes": -1,
                "extension": False,
                "shapes": ["square", "star", "hexagon", "triangle", "circle", "diamond"]}
PREFS_FILE = os.path.expanduser("~/.config/mali_ba/pygame_client.json")


def keyed(m):
    """A move's label with its keyboard shortcut, if the server gave it one ("key")."""
    return m["label"] + (f" ({m['key']})" if m.get("key") else "")


def progress(n, need):
    """'3/5' while short of a requirement, '6 (met)' once it is met (the web shows a
    tick; pygame's default font has none)."""
    return f"{n}" if not need else (f"{n} (met)" if n >= need else f"{n}/{need}")


def sets_line(p):
    """'8 kinds (60) · 3 kinds x4 (24) · 1 kind x29 (29) = 113 pts': equal sets grouped,
    each group's subtotal in parentheses; one set alone is just '5 kinds 19 pts'."""
    if not p["sets"]:
        return "no goods yet"
    parts = []
    for x in p["sets"]:
        if parts and parts[-1][0] == x["size"]:
            parts[-1][2] += 1
        else:
            parts.append([x["size"], x["points"], 1])
    if len(parts) == 1 and parts[0][2] == 1:      # one set: its points are the total
        n = parts[0][0]
        return f"{n} kind{'s' if n > 1 else ''} {p['set_points']} pts"
    # several: each group's subtotal in parentheses, then the total
    return " \u00b7 ".join(f"{n} kind{'s' if n > 1 else ''}" + (f" x{k}" if k > 1 else "") + f" ({pts * k})"
                            for n, pts, k in parts) + f" = {p['set_points']} pts"


def load_prefs():
    try:
        with open(PREFS_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_prefs(prefs):
    try:
        os.makedirs(os.path.dirname(PREFS_FILE), exist_ok=True)
        with open(PREFS_FILE, "w") as f:
            json.dump(prefs, f)
    except OSError:
        pass
MAP_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "ui", "mali_ba_map.jpg")


# ---- server access -----------------------------------------------------------------

class Server:
    def __init__(self, base):
        self.base = base.rstrip("/")
        self.ws_base = "ws" + self.base[4:] if self.base.startswith("http") else self.base

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read()).get("detail")
            except Exception:
                detail = str(e)
            sys.exit(f"server: {detail}")
        except urllib.error.URLError as e:
            sys.exit(f"cannot reach {self.base}: {e.reason}")


class Connection(threading.Thread):
    """One WebSocket (one seat, or a spectator). Received messages go to inbox as
    (seat, message); send() may be called from the main thread."""

    def __init__(self, url, seat, inbox):
        super().__init__(daemon=True)
        self.url, self.seat, self.inbox = url, seat, inbox
        self.ws = None

    def run(self):
        try:
            with connect(self.url, max_size=None, open_timeout=30) as ws:
                self.ws = ws
                for raw in ws:
                    self.inbox.put((self.seat, json.loads(raw)))
        except Exception as e:
            self.inbox.put((self.seat, {"type": "closed", "message": str(e)}))
        self.inbox.put((self.seat, {"type": "closed", "message": "connection closed"}))

    def send(self, msg):
        if self.ws is not None:
            self.ws.send(json.dumps(msg))

    def close(self):
        try:
            if self.ws is not None:
                self.ws.close()
        except Exception:
            pass


def parse_seat(tok):
    tok = tok.strip()
    if tok.startswith("human"):
        name = tok.split(":", 1)[1] if ":" in tok else None
        return {"type": "human", "name": name}
    if tok in ("heuristic", "program"):
        return {"type": "heuristic"}
    if tok == "ai":
        return {"type": "network"}
    model, _, sims = tok.partition("@")
    spec = {"type": "network", "model": model}
    if sims:
        spec["sims"] = int(sims)
    return spec


# ---- the window ----------------------------------------------------------------------

class Client:

    def __init__(self, server, game_id, tokens, board_cfg, title, can_new=False):
        self.server, self.game_id = server, game_id
        # can_new: the summary offers New game (W): run() then returns "new" and main()
        # starts a game with the same seats (only for games this client created).
        self.can_new, self.want_new = can_new, False
        pygame.init()
        pygame.display.set_caption(title)
        old = pygame.display.get_surface()             # a new game keeps the window's size
        self.screen = pygame.display.set_mode(old.get_size() if old else (1280, 820), pygame.RESIZABLE)
        self.clock = pygame.time.Clock()
        self.font = pygame.font.Font(None, 22)
        self.small = pygame.font.Font(None, 18)
        self.big = pygame.font.Font(None, 30)
        self.fonts = {"font": self.font, "small_font": self.small, "large_font": self.big}
        self.font_sizes = {"font": 22, "small_font": 18, "large_font": 30}

        self.cfg = board_cfg
        n = len(board_cfg["player_colors"])
        self.cache = GameStateCache(n)
        self.cache.update_num_players(n)
        self.cache.game_player_colors = [PlayerColor.from_int(i) for i in range(n)]
        self.cache.valid_hexes = {HexCoord(*h) for h in board_cfg["valid_hexes"]}
        self.cache.grid_radius = board_cfg["grid_radius"]
        self.cache.cities = [City(id_=c["id"], name=c["name"], culture=c["culture"],
                                  location=HexCoord(*c["location"]),
                                  common_good=c["common_good"], rare_good=c["rare_good"])
                             for c in board_cfg["cities"]]
        self.city_at = {c.location: c for c in self.cache.cities}
        self.map_img = pygame.image.load(MAP_FILE).convert() if os.path.exists(MAP_FILE) else None
        self.map_scaled = {}            # size -> surface: rescaled only when the zoom changes
        if self.map_img is not None:
            # The shared drawing code makes hexes see-through when its map is set, and draws
            # that map centred in the window; this client pins the map to the hexes instead.
            visualizer_drawing.BACKGROUND_MAP = self.map_img
            visualizer_drawing.draw_background_map = lambda *a, **k: None

        self.inbox = queue.Queue()
        self.conns = {}
        if tokens:
            for seat, tok in tokens.items():
                self.conns[seat] = Connection(f"{server.ws_base}/ws/{game_id}?token={tok}",
                                              seat, self.inbox)
        else:
            self.conns[None] = Connection(f"{server.ws_base}/ws/{game_id}", None, self.inbox)
        for c in self.conns.values():
            c.start()

        self.views = {}              # seat (or None) -> latest view from that connection
        self.seqs = {}               # seat (or None) -> the server's number for that view
        self.view = None
        self.selected_hex = None
        self.status = "connecting..."
        self.show_routes = True
        self.zoom, self.offset = 1.0, [0.0, 0.0]
        self.buttons = []            # [(rect, move)]
        self.scroll, self.list_key = 0, None
        self.route_filter = set()    # hexes a route must pass through (route choice)
        self.show_result = True
        self.menu = None             # {"hex", "moves", "pos", "buttons"}: choices for one hex
        self.post_menu_seq = None    # the state whose post question already opened its menu
        self.prefs = load_prefs()
        self.names_front = bool(self.prefs.get("names_front", False))
        self.show_regions = bool(self.prefs.get("regions", False))
        self.region_of = {HexCoord(*h): i for i, r in enumerate(board_cfg.get("regions") or [])
                          for h in r["hexes"]}
        self.tool_buttons = []       # [(rect, "routes" | "names")]
        self.city_fonts = {}
        self.confirm_end = False     # the "end the game?" box is open
        self.ask_pay = None          # the move whose missing meeples cost points, while asking
        self.pay_buttons = []        # [(rect, "pay" | "cancel")]
        self.end_rect = None
        self.result_btn = None       # the score box's Hide / Open summary >> button
        self.new_btn = None          # the score box's New game (W) button
        # Recent moves scroll back through the whole game: hist_off = rows back from the
        # newest (0 = newest showing; any new move resets it); the scrollbar can be dragged.
        self.hist_off, self.hist_sig = 0, None
        self.hist_rect = self.hist_track = None
        self.hist_drag = False
        self.confirm_buttons = []    # [(rect, "end" | "keep")]
        self.hover = None
        self.drawer = None           # the seat whose goods drawer is open
        self.seat_rects = []         # [(rect, seat)]: sidebar rows, a click opens the drawer
        self.drawer_rect = None
        self.drawer_buttons = []     # [(rect, seat | "close")]
        self.region_index = {r["id"]: i for i, r in enumerate(board_cfg.get("regions") or [])}
        # Region colours from the board config (the ini's [RegionColors]); else REGION_RGB.
        cols = [r.get("color") for r in board_cfg.get("regions") or []]
        self.region_palette = ([tuple(int(c[k:k + 2], 16) for k in (1, 3, 5)) for c in cols]
                               if cols and all(cols) else list(REGION_RGB))
        # The goods popup (draw_goods): {"mode": "view" | "pay", "seat", "sets", "chosen",
        # "err"}, or None. Show sets is remembered while the window is open.
        self.gm, self.gm_sets = None, False
        self.gm_buttons, self.gm_rect, self.gm_body = [], None, None
        self.gm_scroll = self.gm_scroll_max = 0
        self.card_raw, self.card_scaled = {}, {}   # card pictures from the server
        # The route chooser (draw_routes): {"sig", "hidden", "mode", "target", "hover"},
        # or None; the centers checked are route_filter. rp_geom: (rect, zoom, offset)
        # while its map is drawn or clicked (see rp_space).
        self.rp, self.rp_geom = None, None
        self.rp_buttons, self.rp_rect, self.rp_map = [], None, None
        self.fit()

    # -- geometry (flat-top cube coordinates, as in ui/visualizer.py) --
    def board_rect(self):
        if self.rp_geom:
            return self.rp_geom[0]
        w, h = self.screen.get_size()
        return pygame.Rect(0, 0, w - SIDEBAR_W, h)

    def hex_to_pixel(self, h):
        r = self.board_rect()
        size = HEX_SIZE / 2.0 * self.zoom
        return (round(r.centerx + self.offset[0] + size * 1.5 * h.x),
                round(r.centery + self.offset[1] + size * math.sqrt(3) * (h.y - h.z) / 2))

    def pixel_to_hex(self, x, y):
        r = self.board_rect()
        size = HEX_SIZE / 2.0 * self.zoom
        ax, ay = x - r.centerx - self.offset[0], y - r.centery - self.offset[1]
        xf = (2.0 / 3.0 * ax) / size
        zf = (-1.0 / 3.0 * ax + math.sqrt(3) / 3.0 * ay) / size
        yf = -xf - zf
        rx, ry, rz = round(xf), round(yf), round(zf)
        dx, dy, dz = abs(rx - xf), abs(ry - yf), abs(rz - zf)
        if dx > dy and dx > dz:
            rx = -ry - rz
        elif dy > dz:
            ry = -rx - rz
        else:
            rz = -rx - ry
        h = HexCoord(int(rx), int(rz), int(ry))     # the visualizer's axis convention
        return h if h in self.cache.valid_hexes else None

    def fit(self):
        if self.cache.valid_hexes:
            self.zoom, self.offset = self.fit_to(self.board_rect())

    def fit_to(self, r):
        """(zoom, offset) that show the whole board in rect r."""
        hexes = self.cache.valid_hexes
        s = HEX_SIZE / 2.0
        xs = [s * 1.5 * h.x for h in hexes]
        ys = [s * math.sqrt(3) * (h.y - h.z) / 2 for h in hexes]
        w, hgt = max(xs) - min(xs) + 2 * s, max(ys) - min(ys) + math.sqrt(3) * s
        zoom = max(0.2, min((r.width - 20) / w, (r.height - 20) / hgt))
        cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
        return zoom, [-cx * zoom, -cy * zoom]

    # -- state --
    def pump(self):
        while True:
            try:
                seat, msg = self.inbox.get_nowait()
            except queue.Empty:
                return
            t = msg.get("type")
            if t in ("welcome", "state"):
                self.views[seat] = msg["view"]
                self.seqs[seat] = msg.get("seq", 0)
                if t == "welcome":
                    self.status = "connected" + ("" if seat is None else f" as seat {seat}")
                lm = msg.get("last_move")
                if lm:
                    cols = self.cfg.get("player_colors") or []
                    who = self.views[seat]["seats"][lm["seat"]]["name"]
                    if lm["seat"] < len(cols):
                        who = f"{cols[lm['seat']]} {who}"
                    self.status = f"{who}: {lm['label']}"
            elif t == "error":
                self.status = "Rejected: " + msg["message"]
                if self.gm:
                    self.gm["err"] = msg["message"]
            elif t == "closed":
                self.status = "Disconnected: " + msg["message"]

    def refresh_view(self):
        if not self.views:
            return
        newest = max(self.seqs.values())
        any_view = next(self.views[s] for s in self.views if self.seqs[s] == newest)
        cur = any_view["current_seat"]
        # The seat to move's own view has its legal moves; use it if it is up to date.
        v = self.views[cur] if cur in self.views and self.seqs[cur] == newest else any_view
        if v is not self.view:
            self.view = v
            parse_and_update_state_from_json(json.dumps(v["board"]), self.cache)
            if self.menu:
                self.close_menu()          # the position changed: its choices may not hold
            if self.selected_hex and not self.moves_at(self.selected_hex):
                self.selected_hex = None
            if not self.route_moves():
                self.route_filter = set()
            pq = self.post_question()          # "place a trading post?": a menu by the hex,
            if pq and self.post_menu_seq != newest:   # once per question (as in the web client)
                self.post_menu_seq = newest
                self.open_menu(pq[0], pq[1], self.hex_to_pixel(pq[0]))

    def post_question(self):
        """(hex, moves) while this screen's player decides whether to place a post: the
        same choices as the sidebar, at the hex where the post would go."""
        moves = self.my_moves()
        if not any(m["kind"] == "place_post" for m in moves):
            return None
        at = ((self.view.get("board") or {}).get("midTurnState") or {}).get("lastActionHex")
        try:
            h = HexCoord(*(int(p) for p in at.split(",")))
        except (AttributeError, TypeError, ValueError):
            return None
        return h, [m for m in moves if m["kind"] in ("place_post", "pass")]

    def my_moves(self):
        return (self.view or {}).get("legal_moves") or []

    def route_moves(self):
        return [m for m in self.my_moves() if m.get("hexes")]

    def listed_moves(self):
        """The moves shown as buttons: those with no hex (but not routes: those are
        chosen in the route chooser), upgrades (also on the board, but a hex with a token
        offers the mancala start too, so an upgrade there is easy to miss), plus every move
        on the selected hex when it has several."""
        out = []
        for m in self.my_moves():
            if (m.get("hex") and m["kind"] not in LISTED_HEX_KINDS) or m.get("hexes"):
                continue
            out.append(m)
        return out + ([m for m in self.moves_at(self.selected_hex) if m not in out]
                      if self.selected_hex else [])

    def toggle_tool(self, what):
        """A toolbar toggle (button or key U / G / Y). Regions and names are remembered.
        "fit" is the Fit & Center button (also key F): not a toggle."""
        if what == "fit":
            self.fit()
        elif what == "routes":
            self.show_routes = not self.show_routes
        elif what == "regions":
            if not self.region_of:
                return
            self.show_regions = not self.show_regions
            self.prefs["regions"] = self.show_regions
            save_prefs(self.prefs)
        else:
            self.names_front = not self.names_front
            self.prefs["names_front"] = self.names_front
            save_prefs(self.prefs)

    def zoom_by(self, f):
        """Zoom about the board's centre (the + and - keys; the wheel does the same)."""
        self.zoom *= f
        self.offset = [self.offset[0] * f, self.offset[1] * f]

    def view_key(self, e):
        """Board view keys, for anyone at any time: U routes, G regions, Y city names,
        + / - zoom (with or without Shift, or the keypad). F (fit) is handled in run()."""
        ch = (e.unicode or "").upper()
        tool = {"U": "routes", "G": "regions", "Y": "names"}.get(ch)
        if tool:
            self.toggle_tool(tool)
            return True
        if ch in ("+", "=") or e.key == pygame.K_KP_PLUS:
            self.zoom_by(1.25)
            return True
        if ch in ("-", "_") or e.key == pygame.K_KP_MINUS:
            self.zoom_by(1 / 1.25)
            return True
        return False

    def shortcut(self, e):
        """Shortcut letters, as in the web client: a move's own key (S, P, D; from the
        server's "key") when that move is on screen (in the open hex menu, or else in the
        move list), then C = Complete Turn and R = Restart Turn when they are enabled.
        Returns True if the key was used."""
        if self.confirm_end or len(e.unicode or "") != 1 or e.mod & (pygame.KMOD_CTRL | pygame.KMOD_ALT | pygame.KMOD_META):
            return False
        k = e.unicode.upper()
        for m in (self.menu["moves"] if self.menu else self.listed_moves()):
            if m.get("key") == k:
                if self.menu:
                    self.close_menu()
                self.send_move(m)
                return True
        t = (self.view or {}).get("turn")
        if self.menu or not (t and t["seat"] == self.view["current_seat"] and t["seat"] in self.conns):
            return False
        if k == "C" and t["complete"]:
            self.send_move({"_cmd": "complete_turn", "label": "Complete Turn"})
            return True
        if k == "R" and t["can_restart"]:
            self.send_move({"_cmd": "restart_turn", "label": "Restart Turn"})
            return True
        return False

    def moves_at(self, h):
        return [m for m in self.my_moves() if m.get("hex") and HexCoord(*m["hex"]) == h]

    def send_move(self, m, agreed=False):
        """Sends a move. An upgrade or route with too few meeples around costs points (rule
        traders_shortfall_points): ask first. Cancel sends nothing, so the player can
        choose again; from the route chooser it goes back there."""
        if m.get("missing") and not agreed:
            self.ask_pay = m
            return
        cur = self.view["current_seat"]
        conn = self.conns.get(cur)
        if conn is None:
            return
        if "_cmd" in m:                       # Complete Turn / Restart Turn
            conn.send({"type": m["_cmd"]})
        else:
            conn.send({"type": "move", "action": m["action"]})
        self.selected_hex = None
        self.route_filter = set()
        self.status = "sent: " + m["label"]

    def answer_pay(self, pay):
        m, self.ask_pay = self.ask_pay, None
        if pay and m:
            self.send_move(m, agreed=True)

    # -- input --
    def click(self, pos):
        if self.ask_pay:                     # modal, above everything else
            for r, what in self.pay_buttons:
                if r.collidepoint(pos):
                    self.answer_pay(what == "pay")
                    break
            return
        if self.gm:                          # the goods popup is modal too
            self.goods_click(pos)
            return
        if self.rp_open():                   # so is the route chooser
            self.route_click(pos)
            return
        if self.confirm_end:                 # the box is modal: only its buttons count
            for r, what in self.confirm_buttons:
                if r.collidepoint(pos):
                    self.confirm_end = False
                    if what == "end":
                        self.send_end_game()
            return
        if self.menu:                        # a hex menu is open: its buttons, or close it
            for r, m in self.menu["buttons"]:
                if r.collidepoint(pos):
                    self.close_menu()
                    if m is not None:
                        self.send_move(m)
                    return
            self.close_menu()
            return
        if self.drawer is not None and self.drawer_rect and self.drawer_rect.collidepoint(pos):
            for r, what in self.drawer_buttons:
                if r.collidepoint(pos):
                    if what == "cards":
                        self.open_goods(self.drawer)
                    else:
                        self.drawer = None if what == "close" else what
            return                           # a click inside the drawer never reaches the board
        for r, seat in self.seat_rects:
            if r.collidepoint(pos):
                self.drawer = None if self.drawer == seat else seat
                return
        for r, what in self.tool_buttons:
            if r.collidepoint(pos):
                self.toggle_tool(what)
                return
        if self.end_rect and self.end_rect.collidepoint(pos):
            self.confirm_end = True
            return
        if self.new_btn and self.new_btn.collidepoint(pos):
            self.want_new = True                         # New game: run() returns "new"
            return
        if self.result_btn and self.result_btn.collidepoint(pos):
            self.show_result = not self.show_result      # Hide, or Open summary >>
            return
        if self.view and self.view.get("result") and self.board_rect().collidepoint(pos):
            return                                       # game over: only Hide / Open summary toggle it
        for rect, m in self.buttons:
            if rect.collidepoint(pos):
                if m.get("_ui") == "route_chooser":
                    self.show_route_chooser()
                else:
                    self.send_move(m)
                return
        if not self.board_rect().collidepoint(pos):
            return
        h = self.pixel_to_hex(*pos)
        if h is None:
            return
        if self.route_choosing() and self.toggle_route_center(h):
            return                         # a center checked or unchecked for the route
        here = self.moves_at(h)
        if len(here) == 1 and here[0]["kind"] in ONE_CLICK:
            self.send_move(here[0])
        elif here:
            self.open_menu(h, here, pos)   # ask first (see ONE_CLICK)
        elif self.post_question() and self.post_question()[0] == h:
            self.open_menu(h, self.post_question()[1], pos)   # reopen the post question
        else:
            self.selected_hex = None

    # -- drawing --
    def draw(self):
        self.screen.fill(WHITE)
        moves = self.my_moves()
        highlight = [HexCoord(*m["hex"]) for m in moves if m.get("hex")]
        highlight += list({HexCoord(*h) for m in moves if m.get("hexes") for h in m["hexes"]})
        mid = (self.view or {}).get("board", {}).get("midTurnState") or {}
        mancala_hex = (HexCoord(*map(int, mid["mancalaHex"].split(",")))
                       if self.view and "MANCALA" in self.view["phase"] and mid.get("mancalaHex")
                       else None)
        choice = (self.view or {}).get("choice")
        choice_hex = HexCoord(*choice["hex"]) if choice else None   # the upgrade / income source being decided
        self.draw_map()
        self.draw_board(highlight, self.selected_hex or mancala_hex or choice_hex)
        if self.show_routes:
            self.draw_board_route_markers()
        self.draw_toolbar()
        if self.show_regions and self.region_of:
            self.draw_region_legend()
        self.draw_sidebar(moves)
        self.draw_route_marks()
        self.draw_drawer()
        if self.menu:
            self.draw_menu()
        if self.view and self.view.get("result"):
            if self.show_result:
                self.draw_result(self.view["result"])
            else:
                self.draw_result_mini()
        self.sync_goods()
        if self.gm:
            self.draw_goods()
        self.sync_routes()
        if self.rp_open() and not self.gm:
            self.draw_routes()
        if self.confirm_end:
            self.draw_confirm_end()
        # The question goes away if that move is no longer on offer (a restart, the end).
        if self.ask_pay and not any(m.get("action") == self.ask_pay["action"]
                                    and m.get("missing") == self.ask_pay["missing"] for m in self.my_moves()):
            self.ask_pay = None
        if self.ask_pay:
            self.draw_ask_pay()
        pygame.display.flip()

    def draw_board(self, highlight, selected):
        """The board, drawn here rather than by the old GUI's draw_board_state so the
        order can differ: city names behind the pieces (unless Highlight City Names is on)
        and centers drawn larger than posts."""
        vd, c, z = visualizer_drawing, self.cache, self.zoom
        for h in c.valid_hexes:
            vd.draw_hex_with_transparency(self.screen, h, self.hex_to_pixel, z, self.fonts,
                                          highlight, selected)
        if self.show_regions and self.region_of:
            self.draw_regions()
        if not self.names_front:
            self.draw_city_names(faded=True)
        for h, ms in c.hex_meeples.items():
            if ms and h in c.valid_hexes:
                vd.draw_meeple_stack(self.screen, h, ms, self.hex_to_pixel, z)
        for h, posts in c.trade_posts_locations.items():
            if posts and h in c.valid_hexes:
                self.draw_posts(h, posts)
        for h, owners in c.player_token_locations.items():
            if owners and h in c.valid_hexes:
                vd.draw_player_tokens(self.screen, h, owners, self.hex_to_pixel, z)
        if self.show_routes:
            for route in c.trade_routes or []:
                if route and route.hexes:
                    vd.draw_trade_route(self.screen, route, self.hex_to_pixel, z,
                                        self.route_lane(getattr(route.owner, "value", route.owner)),
                                        show_label=False)   # the shape markers name the routes
        if self.names_front:
            self.draw_city_names(faded=False)

    def draw_regions(self):
        """Each hex gets its region's colour as a light fill and a full border just inside
        its edge (as in the web views), so where two regions meet the colours run side by side."""
        r = HEX_SIZE / 2.0 * self.zoom
        width = max(2, round(r * REGION_INSET * 0.12))
        fill = pygame.Surface(self.screen.get_size(), pygame.SRCALPHA)
        borders = []
        for h, ri in self.region_of.items():
            cx, cy = self.hex_to_pixel(h)
            col = self.region_palette[ri % len(self.region_palette)]
            corners = lambda k: [(cx + k * r * math.cos(math.radians(60 * i)),
                                  cy + k * r * math.sin(math.radians(60 * i))) for i in range(6)]
            pygame.draw.polygon(fill, (*col, REGION_FILL_ALPHA), corners(1.0))
            borders.append((col, corners(REGION_INSET)))
        self.screen.blit(fill, (0, 0))
        for col, pts in borders:
            pygame.draw.lines(self.screen, col, True, pts, width)
            for p in pts:                                   # round the corners: no notches
                pygame.draw.circle(self.screen, col, (round(p[0]), round(p[1])), max(1, width // 2))

    def draw_region_legend(self):
        regions = self.cfg.get("regions") or []
        br = self.board_rect()
        h = 10 + 18 * len(regions)
        w = 12 + max(self.small.size(r["name"])[0] for r in regions) + 26
        box = pygame.Rect(10, br.bottom - h - 10, w, h)
        bg = pygame.Surface(box.size, pygame.SRCALPHA)
        bg.fill((255, 255, 255, 215))
        self.screen.blit(bg, box.topleft)
        pygame.draw.rect(self.screen, DARK_GRAY, box, 1, border_radius=6)
        for i, r in enumerate(regions):
            y = box.y + 6 + 18 * i
            pygame.draw.rect(self.screen, self.region_palette[i % len(self.region_palette)], (box.x + 8, y + 1, 14, 12), 3)
            self.text(r["name"], box.x + 28, y, self.small)

    def draw_posts(self, h, posts):
        """Posts as triangles, centers as larger squares with a white core (positions as
        in the old drawing code: fanned out from 30 degrees)."""
        cx, cy = self.hex_to_pixel(h)
        size = HEX_SIZE / 2.0 * self.zoom
        if size < 1:
            return
        base = max(1.0, size * 0.15)
        spread = min(20, 60 / len(posts))
        for i, post in enumerate(posts):
            a = math.radians(30 + i * spread)
            x, y = cx + size * 0.65 * math.cos(a), cy + size * 0.65 * math.sin(a)
            col = PLAYER_COLOR_DICT.get(post.owner, GRAY)
            if post.type == TradePostType.CENTER:
                side = base * 2.2
                r = pygame.Rect(0, 0, round(side), round(side))
                r.center = (round(x), round(y))
                pygame.draw.rect(self.screen, col, r)
                pygame.draw.rect(self.screen, BLACK, r, max(1, round(side / 9)))
                core = r.inflate(-round(side * 0.6), -round(side * 0.6))
                pygame.draw.rect(self.screen, WHITE, core)
                pygame.draw.rect(self.screen, BLACK, core, 1)
            else:
                th, tb = base * 1.5, base * 1.2
                pts = [(round(x), round(y - th / 2)), (round(x - tb / 2), round(y + th / 2)),
                       (round(x + tb / 2), round(y + th / 2))]
                pygame.draw.polygon(self.screen, col, pts)
                pygame.draw.polygon(self.screen, BLACK, pts, 1)

    def draw_city_names(self, faded):
        # Plain (not bold), and smaller than before 2026-12-26 (0.7 of the small font).
        size = max(8, int(self.font_sizes["small_font"] * self.zoom * 0.55))
        font = self.city_fonts.get(size)
        if font is None:
            font = self.city_fonts[size] = pygame.font.Font(None, size)
        ink = (60, 55, 50) if faded else (20, 18, 15)
        for city in self.cache.cities:
            if city.location not in self.cache.valid_hexes:
                continue
            cx, cy = self.hex_to_pixel(city.location)
            text = font.render(city.name, True, ink)
            halo = font.render(city.name, True, WHITE)
            r = text.get_rect(center=(cx, cy))
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):   # a white outline for contrast
                self.screen.blit(halo, r.move(dx, dy))
            self.screen.blit(text, r)

    def draw_toolbar(self):
        """Show Routes, Show Regions, Highlight City Names and Fit & Center, over the board's
        top-left corner (as on the web)."""
        self.tool_buttons = []
        x, y = 10, 10
        tools = [("routes", "Show Routes (U)", self.show_routes)]
        if self.region_of:
            tools.append(("regions", "Show Regions (G)", self.show_regions))
        tools.append(("names", "Highlight City Names (Y)", self.names_front))
        tools.append(("fit", "Fit & Center (F)", False))
        for what, label, on in tools:
            w = self.small.size(label)[0] + 16
            r = pygame.Rect(x, y, w, 24)
            hov = r.collidepoint(pygame.mouse.get_pos())
            fill = (233, 211, 74) if on else ((250, 250, 245) if not hov else (240, 236, 225))
            pygame.draw.rect(self.screen, fill, r, border_radius=6)
            pygame.draw.rect(self.screen, DARK_GRAY, r, 1, border_radius=6)
            self.text(label, r.x + 8, r.y + 6, self.small)
            self.tool_buttons.append((r, what))
            x += w + 6

    def open_menu(self, h, moves, pos):
        self.menu = {"hex": h, "moves": moves, "pos": pos, "buttons": []}
        self.selected_hex = h

    def close_menu(self):
        self.menu = None
        self.selected_hex = None

    def draw_menu(self):
        """The choices for one hex, beside it, plus Cancel."""
        items = [(keyed(m), m) for m in self.menu["moves"]] + [("Cancel (Esc)", None)]
        w = min(320, max(self.font.size(t)[0] for t, _ in items) + 28)
        h = 8 + 32 * len(items)
        br = self.board_rect()
        x = min(self.menu["pos"][0] + 14, br.right - w - 8)
        y = min(self.menu["pos"][1] + 14, br.bottom - h - 8)
        box = pygame.Rect(max(8, x), max(8, y), w, h)
        pygame.draw.rect(self.screen, (251, 248, 241), box, border_radius=9)
        pygame.draw.rect(self.screen, BLACK, box, 1, border_radius=9)
        self.menu["buttons"] = []
        mouse = pygame.mouse.get_pos()
        for i, (label, m) in enumerate(items):
            r = pygame.Rect(box.x + 6, box.y + 6 + 32 * i, w - 12, 28)
            hov = r.collidepoint(mouse)
            pygame.draw.rect(self.screen, YELLOW if hov else LIGHT_GRAY, r, border_radius=5)
            pygame.draw.rect(self.screen, DARK_GRAY, r, 1, border_radius=5)
            self.text(label, r.x + 8, r.y + 7, self.font, DARK_GRAY if m is None else BLACK,
                      max_w=r.width - 16)
            self.menu["buttons"].append((r, m))

    def draw_confirm_end(self):
        w, h = self.screen.get_size()
        shade = pygame.Surface((w, h), pygame.SRCALPHA)
        shade.fill((30, 25, 20, 120))
        self.screen.blit(shade, (0, 0))
        box = pygame.Rect(0, 0, 400, 150)
        box.center = (w // 2, h // 2)
        pygame.draw.rect(self.screen, (251, 248, 241), box, border_radius=10)
        pygame.draw.rect(self.screen, DARK_GRAY, box, 1, border_radius=10)
        self.text("End this game for everyone?", box.x + 18, box.y + 16, self.big)
        self.text("It stops now with no winner and can't be resumed.", box.x + 18, box.y + 50, self.small, DARK_GRAY)
        self.text("The score so far is shown and the game is saved.", box.x + 18, box.y + 66, self.small, DARK_GRAY)
        keep = pygame.Rect(box.right - 290, box.bottom - 48, 150, 32)
        end = pygame.Rect(box.right - 130, box.bottom - 48, 112, 32)
        self.confirm_buttons = [(keep, "keep"), (end, "end")]
        pos = pygame.mouse.get_pos()
        for r, what in self.confirm_buttons:
            hov = r.collidepoint(pos)
            fill = ((200, 40, 40) if hov else (155, 44, 44)) if what == "end" else (YELLOW if hov else LIGHT_GRAY)
            pygame.draw.rect(self.screen, fill, r, border_radius=6)
            pygame.draw.rect(self.screen, DARK_GRAY, r, 1, border_radius=6)
            label = "End game" if what == "end" else "Keep playing"
            tw = self.font.size(label)[0]
            self.text(label, r.centerx - tw // 2, r.y + 9, self.font, WHITE if what == "end" else BLACK)

    def draw_ask_pay(self):
        m = self.ask_pay
        w, h = self.screen.get_size()
        shade = pygame.Surface((w, h), pygame.SRCALPHA)
        shade.fill((30, 25, 20, 120))
        self.screen.blit(shade, (0, 0))
        pts = plural(m["missing_points"], "point")
        box = pygame.Rect(0, 0, 440, 150)
        box.center = (w // 2, h // 2)
        pygame.draw.rect(self.screen, (251, 248, 241), box, border_radius=10)
        pygame.draw.rect(self.screen, DARK_GRAY, box, 1, border_radius=10)
        self.text(f"Pay {pts} for {plural(m['missing'], 'missing meeple')}?", box.x + 18, box.y + 16, self.big)
        what = "upgrade" if m["kind"] == "upgrade" else "trade route"
        self.text(f"Your {what} must remove more meeples than there are nearby.", box.x + 18, box.y + 50,
                  self.small, DARK_GRAY)
        self.text(f"The {pts} will come off your final score.", box.x + 18, box.y + 66, self.small, DARK_GRAY)
        cancel = pygame.Rect(box.right - 322, box.bottom - 48, 130, 32)
        pay = pygame.Rect(box.right - 180, box.bottom - 48, 162, 32)
        self.pay_buttons = [(cancel, "cancel"), (pay, "pay")]
        pos = pygame.mouse.get_pos()
        for r, k in self.pay_buttons:
            hov = r.collidepoint(pos)
            fill = ((200, 40, 40) if hov else (155, 44, 44)) if k == "pay" else (YELLOW if hov else LIGHT_GRAY)
            pygame.draw.rect(self.screen, fill, r, border_radius=6)
            pygame.draw.rect(self.screen, DARK_GRAY, r, 1, border_radius=6)
            label = f"Pay {pts} (P)" if k == "pay" else "Cancel (Esc)"
            self.text(label, r.centerx - self.font.size(label)[0] // 2, r.y + 9, self.font,
                      WHITE if k == "pay" else BLACK)

    def send_end_game(self):
        # a seat's connection; a spectator's only for a game with no humans (the server checks)
        conn = next((c for s, c in self.conns.items() if s is not None), None) or self.conns.get(None)
        if conn is not None:
            conn.send({"type": "end_game"})
            self.status = "ending the game..."

    def draw_map(self):
        """The background map, pinned to the hexes by board_config["map_rect"]."""
        if self.map_img is None or "map_rect" not in self.cfg:
            return
        x, y, w, h = self.cfg["map_rect"]
        size = HEX_SIZE / 2.0 * self.zoom
        dims = (max(1, round(w * size)), max(1, round(h * size)))
        if dims not in self.map_scaled:
            if len(self.map_scaled) > 3:
                self.map_scaled.clear()
            self.map_scaled[dims] = pygame.transform.smoothscale(self.map_img, dims)
        ox, oy = self.hex_to_pixel(HexCoord(0, 0, 0))
        self.screen.set_clip(self.board_rect())
        self.screen.blit(self.map_scaled[dims], (round(ox + x * size), round(oy + y * size)))
        self.screen.set_clip(None)

    def route_lane(self, seat):
        """Pixels to shift a seat's routes sideways (its lane; as in the web views)."""
        n = len(self.cfg.get("player_colors") or []) or 3
        return (seat - (n - 1) / 2) * HEX_SIZE / 2.0 * self.zoom * ROUTE_LANE

    # Route markers on the board, in hex radii from the hex centre: the first column's x
    # and middle y (upper left: this client draws tokens lower left and posts lower
    # right), a marker's half-size, the distance between markers, markers per column.
    MARK = {"x": -0.62, "y": -0.15, "size": 0.13, "step": 0.29, "per_col": 3}

    def draw_hand(self, x, y, maxw):
        """During a mancala move: what the player still carries, in a box in the sidebar
        at x, y (at most maxw wide; returns the y below it): the meeples still to drop
        (next to drop first and ringed; the engine drops the last one in hand first),
        then the player token, which goes down at the end of the move: "(meeples) 3 to
        drop, plus (token) player token". Meeples that don't fit on that line go on rows
        above it. (The web views show it beside the mancala's hex.)"""
        v = self.view
        if not v or "MANCALA" not in v["phase"] or v.get("result"):
            return y
        mid = v["board"].get("midTurnState") or {}
        if not mid.get("mancalaHex"):
            return y
        order = list(reversed(mid.get("meeplesInHand") or []))
        seat = v["current_seat"]
        token = PLAYER_COLOR_DICT.get(PlayerColor.from_int(seat), GRAY) if seat is not None else GRAY
        r, tr, gap, pad = 7, 9, 3, 8
        f = self.font
        before = f" {len(order)} to drop, plus " if order else "Still to place: "
        after = " player token"
        text_w = f.size(before)[0] + 2 * tr + f.size(after)[0]
        dots_w = len(order) * (2 * r + gap)
        inline = pad + dots_w + text_w + pad <= maxw
        per_row = max(1, (maxw - 2 * pad) // (2 * r + gap))
        dot_rows = 0 if inline else (len(order) + per_row - 1) // per_row
        line_h = 2 * tr + 4
        w = maxw if not inline else pad + dots_w + text_w + pad
        box = pygame.Rect(x, y + 4, w, 2 * pad - 4 + dot_rows * (2 * r + gap + 2) + line_h)
        pygame.draw.rect(self.screen, WHITE, box, border_radius=6)
        pygame.draw.rect(self.screen, BLACK, box, 1, border_radius=6)

        def dot(i, mc, px, py):
            col = MEEPLE_COLOR_DICT.get(MeepleColor(mc), GRAY) if -1 < mc < 10 else GRAY
            pygame.draw.circle(self.screen, col, (px + r, py), r)
            pygame.draw.circle(self.screen, BLACK, (px + r, py), r, 1)
            if i == 0:                                  # the next one to drop
                pygame.draw.circle(self.screen, BLACK, (px + r, py), r + 3, 1)
        cx, cy = box.x + pad, box.y + pad - 2
        if not inline:
            for i, mc in enumerate(order):
                dot(i, mc, cx + (i % per_row) * (2 * r + gap), cy + r + 1 + (i // per_row) * (2 * r + gap + 2))
            cy += dot_rows * (2 * r + gap + 2)
        cy += line_h // 2
        if inline:
            for i, mc in enumerate(order):
                dot(i, mc, cx, cy)
                cx += 2 * r + gap
        elif order:
            before = before.lstrip()
        ty = cy - f.get_linesize() // 2 + 1
        self.text(before, cx, ty, f)
        cx += f.size(before)[0]
        pygame.draw.circle(self.screen, token, (cx + tr, cy), tr)
        pygame.draw.circle(self.screen, BLACK, (cx + tr, cy), tr, 1)
        self.text(after, cx + 2 * tr, ty, f)
        return box.bottom + 4

    def draw_board_route_markers(self):
        """At each center, a small stack with every active route through it: each
        player's own shapes (their routes in order), in their colour; by seat, then route
        (as in the web views); columns of MARK per_col, further columns inward."""
        if not self.view:
            return
        by_hex, seen = {}, {}
        for r in self.view["board"].get("tradeRoutes") or []:
            if r.get("active") is False:
                continue
            i = seen[r["owner"]] = seen.get(r["owner"], -1) + 1
            for k in r["hexes"]:
                by_hex.setdefault(k, []).append((r["owner"], i))
        size = HEX_SIZE / 2.0 * self.zoom
        valid = self.cache.valid_hexes
        M = self.MARK
        ms, step = max(4, round(size * M["size"])), max(8, round(size * M["step"]))
        for k, marks in by_hex.items():
            h = HexCoord(*(int(v) for v in k.split(",")))
            if valid and h not in valid:
                continue
            cx, cy = self.hex_to_pixel(h)
            marks = sorted(marks)
            for c in range(0, len(marks), M["per_col"]):
                col = marks[c:c + M["per_col"]]
                x = round(cx + size * M["x"]) + (c // M["per_col"]) * step
                y0 = round(cy + size * M["y"] - len(col) * step / 2)
                tab = pygame.Rect(x - round(ms * 1.25), y0, round(ms * 2.5), len(col) * step)
                pygame.draw.rect(self.screen, WHITE, tab, border_radius=max(2, round(size * 0.08)))
                pygame.draw.rect(self.screen, BLACK, tab, 1, border_radius=max(2, round(size * 0.08)))
                for j, (owner, i) in enumerate(col):
                    self.draw_route_shape(i, x, round(y0 + step * (j + 0.5)), ms,
                                          PLAYER_COLOR_DICT.get(PlayerColor.from_int(owner), GRAY))

    def draw_route_marks(self):
        size = HEX_SIZE / 2.0 * self.zoom
        for h in self.route_filter:
            pygame.draw.circle(self.screen, BLACK, self.hex_to_pixel(h), int(size * 0.8), 3)
        pos = pygame.mouse.get_pos()
        for rect, m in self.buttons:
            if m.get("hex") and rect.collidepoint(pos):        # a listed hex move: ring its hex
                pygame.draw.circle(self.screen, BLACK, self.hex_to_pixel(HexCoord(*m["hex"])), int(size * 0.85), 3)
            if m.get("hexes") and rect.collidepoint(pos):
                seat = self.view["current_seat"]
                pts, dots = visualizer_drawing.route_lanes(
                    [self.hex_to_pixel(HexCoord(*h)) for h in m["hexes"]], self.route_lane(seat))
                col = PLAYER_COLOR_DICT.get(PlayerColor.from_int(seat), GRAY)
                for p in dots:
                    pygame.draw.circle(self.screen, BLACK, p, int(size * 0.45))
                    pygame.draw.circle(self.screen, col, p, int(size * 0.38))
                if len(pts) > 1:
                    pygame.draw.lines(self.screen, BLACK, False, pts, 7)
                    pygame.draw.lines(self.screen, col, False, pts, 4)

    def text(self, s, x, y, font=None, color=BLACK, max_w=None):
        font = font or self.font
        if max_w:
            while s and font.size(s)[0] > max_w:
                s = s[:-4] + "..."
        self.screen.blit(font.render(s, True, color), (x, y))
        return y + font.get_linesize()

    def draw_sidebar(self, moves):
        w, h = self.screen.get_size()
        x0 = w - SIDEBAR_W
        pygame.draw.rect(self.screen, (245, 242, 235), (x0, 0, SIDEBAR_W, h))
        pygame.draw.line(self.screen, DARK_GRAY, (x0, 0), (x0, h))
        x, y, mw = x0 + 12, 10, SIDEBAR_W - 24
        y = self.text(f"Mali-Ba  game {self.game_id}", x, y, self.big)
        v = self.view
        self.buttons = []
        if v is None:
            self.text(self.status, x, y + 10, max_w=mw)
            return
        mine = [s for s in self.conns if s is not None]
        y += 6
        sj = v["board"]
        # One compact row per player (click it for the goods drawer): set points, kinds of
        # goods, posts left, and progress toward the rare-goods end condition and routes.
        self.seat_rects = []
        players = v.get("players") or []
        for seat in v["seats"]:
            i = seat["seat"]
            top = y
            p = players[i] if i < len(players) else None
            rows = 3 if p and p["regions"]["list"] else 2
            row = pygame.Rect(x - 4, top - 2, mw + 8, 4 + self.font.get_linesize()
                              + (rows - 1) * self.small.get_linesize())
            if self.drawer == i:
                pygame.draw.rect(self.screen, BLACK, row, 2, border_radius=6)
            elif row.collidepoint(pygame.mouse.get_pos()):
                pygame.draw.rect(self.screen, GRAY, row, 1, border_radius=6)
            self.seat_rects.append((row, i))
            col = PLAYER_COLOR_DICT.get(PlayerColor.from_int(i), GRAY)
            pygame.draw.circle(self.screen, col, (x + 8, y + 9), 7)
            pygame.draw.circle(self.screen, BLACK, (x + 8, y + 9), 7, 1)
            if v["current_seat"] == i:      # whose turn: a pointer left of the colour
                pygame.draw.polygon(self.screen, BLACK, [(x - 9, y + 3), (x - 9, y + 15), (x - 2, y + 9)])
            you = " (you)" if i in mine else ""
            label = f"{self.seat_name(i)}{you}"
            ny = self.text(label, x + 20, y, max_w=mw - 20)
            if seat.get("detail"):        # an AI Bot's model and sims, in grey after its name
                lw = min(self.font.size(label)[0], mw - 20)
                if lw + 30 < mw - 20:
                    self.text(seat["detail"], x + 20 + lw + 6, y + 2, self.small, DARK_GRAY,
                              max_w=mw - 20 - lw - 6)
            y = ny
            posts = sj["playerPostsSupply"][i] if i < len(sj["playerPostsSupply"]) else "?"
            line2 = f"posts left {posts}"
            if p:
                line2 = f"sets {p['set_points']} pts \u00b7 {p['total']} goods, {p['kinds']} kinds \u00b7 " + line2
                if p.get("missing"):
                    line2 += f" \u00b7 missing meeples \u2212{p['missing_points']} pts"
            y = self.text(line2, x + 20, y, self.small, DARK_GRAY, mw - 20)
            if rows == 3:
                px_ = self.draw_pips(p["regions"]["list"], x + 20, y + 2, 9)
                rg, rt = p["regions"], p["routes"]
                line3 = f"rare regions {progress(rg['have'], rg['needed'])}"
                if rt["needed"]:
                    line3 += f" \u00b7 routes {progress(rt['active'], rt['needed'])}"
                y = self.text(line3, px_ + 4, y, self.small, DARK_GRAY, mw - (px_ - x) - 4)
            y += 3
        y += 4
        phase = ("game over" if v.get("result") else v["phase"].replace("_", " ").lower()
                 + ("   — final round" if v.get("final_round") else ""))
        y = self.text(f"Phase: {phase}",
                      x, y, self.small, DARK_GRAY)
        y = self.text(self.status, x, y, self.small, (120, 40, 40), mw)
        y += 8

        # Turn controls for a human at this screen: Restart Turn whenever it's their turn,
        # Complete Turn once their moves have passed play on.
        turn = v.get("turn")
        if turn and turn["seat"] == v["current_seat"] and turn["seat"] in self.conns:
            if turn["complete"]:
                y = self.text("Your turn is done.", x, y, self.font)
            half = (mw - 8) // 2
            controls = [(pygame.Rect(x, y + 2, half, 30), {"_cmd": "restart_turn", "label": "Restart Turn (R)"},
                         turn["can_restart"], (235, 225, 205)),
                        (pygame.Rect(x + half + 8, y + 2, half, 30), {"_cmd": "complete_turn", "label": "Complete Turn (C)"},
                         turn["complete"], (120, 200, 120))]
            for r, cmd, enabled, col in controls:
                hov = enabled and r.collidepoint(pygame.mouse.get_pos())
                fill = (YELLOW if hov else col) if enabled else (238, 236, 232)
                pygame.draw.rect(self.screen, fill, r, border_radius=6)
                pygame.draw.rect(self.screen, DARK_GRAY if enabled else GRAY, r, 1, border_radius=6)
                tw = self.font.size(cmd["label"])[0]
                self.text(cmd["label"], r.centerx - tw // 2, r.y + 8, self.font,
                          BLACK if enabled else GRAY)
                if enabled:
                    self.buttons.append((r, cmd))
            y += 40

        # Moves: buttons for moves with no hex, and for a hex that has several moves.
        if moves:
            hex_moves = [m for m in moves if m.get("hex")]
            listed = self.listed_moves()
            if v.get("choice"):
                for line in self.choice_prompt(v["choice"], moves):
                    for part in self.wrap(line, self.font, mw):
                        y = self.text(part, x, y, self.font)
            elif self.route_moves():
                y = self.text("Choose a trade route: click your centers", x, y, self.small)
                y = self.text(f"on the board ({len(self.route_filter)} checked), or open the chooser.",
                              x, y, self.small)
                if self.route_choosing():
                    listed = [{"_ui": "route_chooser", "action": -1,
                               "label": "Open route chooser"}] + listed
            elif hex_moves:
                y = self.text("Click a highlighted hex" + (" or:" if listed else ""), x, y, self.font)
                y = self.draw_hand(x, y, mw)
            else:
                y = self.text("Your move:", x, y, self.font)
            # The list scrolls (mouse wheel over the sidebar): a route choice can offer dozens.
            key = tuple(m["action"] for m in listed)
            if key != self.list_key:
                self.list_key, self.scroll = key, 0
            room = max(1, (h - 170 - y) // 30)
            if len(listed) > room:
                room = max(1, room - 2)          # space for the two "more" lines
            self.scroll = max(0, min(self.scroll, len(listed) - room))
            if len(listed) > room:
                y = self.text(f"   ^ {self.scroll} more (scroll)" if self.scroll else "",
                              x, y, self.small, DARK_GRAY)
            shown = listed[self.scroll:self.scroll + room]
            for m in shown:
                r = pygame.Rect(x, y + 2, mw, 26)
                hov = r.collidepoint(pygame.mouse.get_pos())
                pygame.draw.rect(self.screen, YELLOW if hov else LIGHT_GRAY, r, border_radius=5)
                pygame.draw.rect(self.screen, DARK_GRAY, r, 1, border_radius=5)
                self.text(keyed(m), r.x + 8, r.y + 5, self.font, max_w=mw - 16)
                self.buttons.append((r, m))
                y += 30
            hidden = len(listed) - self.scroll - len(shown)
            if hidden > 0:
                y = self.text(f"   v {hidden} more (scroll)", x, y, self.small, DARK_GRAY)
        elif not v.get("result"):
            cur = v["current_seat"]
            if cur is not None and cur not in self.conns:
                done = turn and turn["complete"]
                y = self.text(f"Waiting for {self.seat_name(cur)}" +
                              (" to complete the turn..." if done else "..."), x, y, self.font, DARK_GRAY)
                y = self.draw_hand(x, y, mw)

        # Hovered hex: its city, if any.
        if self.hover:
            c = self.city_at.get(self.hover)
            yy = h - 174
            self.text(f"hex {self.hover.x},{self.hover.y},{self.hover.z}", x, yy, self.small, DARK_GRAY)
            if c:
                self.text(f"{c.name} ({c.culture})", x, yy + 16, self.small)
                self.text(f"common: {c.common_good}   rare: {c.rare_good}", x, yy + 32, self.small,
                          max_w=mw)
        # Recent moves: HIST_ROWS rows, newest at the bottom; wheel or scrollbar for older.
        hist = v["history"]
        last = hist[-1]["n"] if hist else None
        if (len(hist), last) != self.hist_sig:
            self.hist_sig, self.hist_off = (len(hist), last), 0
        self.hist_off = max(0, min(self.hist_off, len(hist) - HIST_ROWS))
        yy = h - 120
        self.text("Recent moves", x, yy, self.small, DARK_GRAY)
        end = len(hist) - self.hist_off
        self.hist_rect = pygame.Rect(x, yy + 18, mw, 18 * HIST_ROWS)
        for rec in hist[max(0, end - HIST_ROWS):end]:
            yy += 18
            col = PLAYER_COLOR_DICT.get(PlayerColor.from_int(rec["seat"]), GRAY)
            pygame.draw.circle(self.screen, col, (x + 5, yy + 6), 4)
            self.text(rec["label"], x + 14, yy, self.small, max_w=mw - 28)
        self.hist_track = None
        if len(hist) > HIST_ROWS:                 # the scrollbar: thumb size = share shown
            tr = pygame.Rect(self.hist_rect.right - 8, self.hist_rect.y, 8, self.hist_rect.height)
            pygame.draw.rect(self.screen, (225, 220, 210), tr, border_radius=4)
            th = max(14, round(tr.height * HIST_ROWS / len(hist)))
            span = len(hist) - HIST_ROWS
            ty = tr.bottom - th - round((tr.height - th) * self.hist_off / span)
            pygame.draw.rect(self.screen, (150, 140, 125), (tr.x, ty, tr.width, th), border_radius=4)
            self.hist_track = (tr, th, span)
        # End game: a small link in the bottom corner, away from the move buttons; it
        # asks "are you sure?" before anything happens.
        self.end_rect = None
        all_bots = all(s.get("type") != "human" for s in v.get("seats") or [])
        if (any(s is not None for s in self.conns) or all_bots) and not v.get("result"):
            label = "End game..."
            tw, th = self.small.size(label)
            self.end_rect = pygame.Rect(w - 12 - tw, h - th - 6, tw, th)
            hov = self.end_rect.collidepoint(pygame.mouse.get_pos())
            self.text(label, self.end_rect.x, self.end_rect.y, self.small,
                      (200, 30, 30) if hov else (150, 50, 50))
            pygame.draw.line(self.screen, (150, 50, 50), self.end_rect.bottomleft, self.end_rect.bottomright)

    def region_rgb(self, region_id):
        return self.region_palette[self.region_index.get(region_id, 0) % len(self.region_palette)]

    def draw_pips(self, regions, x, y, size):
        """One small square per region: filled when the player has a rare good from it.
        Returns the x after the last pip."""
        for r in regions:
            rect = pygame.Rect(x, y, size, size)
            col = self.region_rgb(r["id"])
            if r["have"]:
                pygame.draw.rect(self.screen, col, rect, border_radius=2)
            pygame.draw.rect(self.screen, col, rect, 2, border_radius=2)
            x += size + 3
        return x

    def wrap(self, text, font, width):
        lines, cur = [], ""
        for word in text.split(" "):
            t = (cur + " " + word).strip()
            if cur and font.size(t)[0] > width:
                lines.append(cur)
                cur = word
            else:
                cur = t
        return lines + ([cur] if cur else [])

    def draw_drawer(self):
        """The goods drawer: over the board's right side, so the sidebar never grows."""
        self.drawer_rect, self.drawer_buttons = None, []
        v = self.view
        players = (v or {}).get("players") or []
        if self.drawer is None or self.drawer >= len(players):
            return
        p = players[self.drawer]
        br = self.board_rect()
        w = min(380, br.width - 20)
        box = pygame.Rect(br.right - w - 10, 44, w, br.height - 54)
        self.drawer_rect = box
        bg = pygame.Surface(box.size, pygame.SRCALPHA)
        bg.fill((251, 248, 241, 248))
        self.screen.blit(bg, box.topleft)
        pygame.draw.rect(self.screen, BLACK, box, 1, border_radius=10)
        self.screen.set_clip(box)
        x, y, iw = box.x + 10, box.y + 8, box.width - 20
        mouse = pygame.mouse.get_pos()
        # player tabs, and a close button
        tx = x
        for seat in v["seats"]:
            i = seat["seat"]
            label = self.seat_name(i)
            tw = min(110, self.small.size(label)[0] + 26)
            r = pygame.Rect(tx, y, tw, 22)
            pygame.draw.rect(self.screen, YELLOW if r.collidepoint(mouse) else (250, 250, 245), r, border_radius=5)
            pygame.draw.rect(self.screen, BLACK if i == self.drawer else GRAY, r, 2 if i == self.drawer else 1,
                             border_radius=5)
            pygame.draw.circle(self.screen, PLAYER_COLOR_DICT.get(PlayerColor.from_int(i), GRAY), (r.x + 10, r.centery), 5)
            self.text(label, r.x + 18, r.y + 5, self.small, max_w=tw - 22)
            self.drawer_buttons.append((r, i))
            tx += tw + 4
        cards = pygame.Rect(box.right - 32 - 82, y, 76, 22)
        pygame.draw.rect(self.screen, YELLOW if cards.collidepoint(mouse) else (250, 250, 245), cards, border_radius=5)
        pygame.draw.rect(self.screen, GRAY, cards, 1, border_radius=5)
        self.text("Cards (V)", cards.x + 8, cards.y + 5, self.small)
        self.drawer_buttons.append((cards, "cards"))
        close = pygame.Rect(box.right - 32, y, 22, 22)
        pygame.draw.rect(self.screen, YELLOW if close.collidepoint(mouse) else (250, 250, 245), close, border_radius=5)
        pygame.draw.rect(self.screen, GRAY, close, 1, border_radius=5)
        self.text("x", close.x + 7, close.y + 4, self.font)
        self.drawer_buttons.append((close, "close"))
        y += 30
        for line in self.wrap("Sets: " + sets_line(p), self.font, iw):
            y = self.text(line, x, y, self.font)
        y += 6
        y = self.text(f"GOODS \u00b7 {p['total']} ({p['kinds']} kinds)", x, y, self.small, DARK_GRAY)
        cols = (x, x + iw - 150, x + iw - 120, x + iw)    # good | # | from | if spent (right edge)
        if p["goods"]:
            self.text("Good", cols[0], y + 2, self.small, DARK_GRAY)
            self.text("#", cols[1], y + 2, self.small, DARK_GRAY)
            self.text("From", cols[2], y + 2, self.small, DARK_GRAY)
            t = "If spent"
            self.text(t, cols[3] - self.small.size(t)[0], y + 2, self.small, DARK_GRAY)
            y += 18
            for kind, title in (("rare", "Rare"), ("common", "Common")):
                gs = [g for g in p["goods"] if g["kind"] == kind]
                if not gs:
                    continue
                y = self.text(title, x, y + 2, self.small, GRAY)
                for g in gs:
                    pygame.draw.line(self.screen, LIGHT_GRAY, (x, y), (x + iw, y))
                    nx = x
                    if kind == "rare" and g["region"] is not None:
                        pygame.draw.rect(self.screen, self.region_rgb(g["region"]), (x, y + 5, 9, 9), border_radius=2)
                        nx += 13
                    self.text(g["name"], nx, y + 3, self.small, max_w=cols[1] - nx - 6)
                    self.text(str(g["count"]), cols[1], y + 3, self.small)
                    self.text(g["city"] or "", cols[2], y + 3, self.small, DARK_GRAY, max_w=cols[3] - cols[2] - 34)
                    cost = f"-{g['spend_cost']}" if g["spend_cost"] else "0"
                    self.text(cost, cols[3] - self.small.size(cost)[0], y + 3, self.small)
                    y += 19
        else:
            y = self.text("None yet.", x, y + 2, self.small, DARK_GRAY)
        rg, rt = p["regions"], p["routes"]
        if rg["list"]:
            y += 10
            head = f"RARE GOODS BY REGION \u00b7 {progress(rg['have'], rg['needed'])}"
            if rt["needed"]:
                head += f" \u00b7 ROUTES {progress(rt['active'], rt['needed'])}"
            y = self.text(head, x, y, self.small, DARK_GRAY, iw)
            if rg["needed"]:
                need = rt["needed"]
                who = f" with at least {need} route{'s' if need > 1 else ''}" if need else ""
                for line in self.wrap(f"The end of the game would be triggered if a player{who} "
                                      f"holds rare goods from {rg['needed']} regions.", self.small, iw):
                    y = self.text(line, x, y, self.small, GRAY)
            y += 4
            half = iw // 2
            for k, r in enumerate(rg["list"]):
                cx, cy = x + (k % 2) * half, y + (k // 2) * 34
                self.draw_pips([r], cx, cy + 3, 10)
                self.text(r["name"], cx + 15, cy, self.small, BLACK if r["have"] else GRAY, half - 18)
                if r["have"]:
                    self.text(", ".join(r["goods"]), cx + 15, cy + 15, self.small, DARK_GRAY, half - 18)
        self.screen.set_clip(None)

    # -- the goods popup (as in the web client) --
    # A player's goods as cards: one stack per good (the top card shows its picture, the
    # count beside it), or with Show sets (S) one row per set, as scoring counts them.
    # "view": anyone's goods, tabs for each player; Return or Esc closes it. "pay": opens
    # by itself when a player at this screen must pay (an upgrade: one rare good or the
    # common goods still owed; a post on a hex with no meeple: one common good); a
    # counter under each good picks how many; Accept (Enter) checks the choice and sends
    # it; Cancel (Esc) takes back the upgrade or post.

    # -- route chooser --
    # Choosing a trade route, as on the web: a copy of the board (regions shown) with a
    # checkbox on each of the player's centers, checked against the ini's route rules (the
    # board config's route_rules) on every click. Declare is enabled only when the checked
    # centers are exactly one of the routes the engine offers. The checked centers are
    # route_filter, so clicking a center on the main board also checks it. Markers above a
    # center show the player's routes through it, one shape per route. At the route limit
    # (max_routes; -1 = none), or with extension allowed, a route to give up or extend is
    # picked too.
    def route_rules(self):
        return {**ROUTE_RULES0, **(self.cfg.get("route_rules") or {})}

    def route_choosing(self):
        v = self.view
        return bool(v and not v.get("choice") and self.route_moves()
                    and v["current_seat"] in self.conns)

    def rp_open(self):
        return bool(self.rp and not self.rp["hidden"] and self.route_choosing())

    def my_routes(self, seat):
        """The seat's active routes (sets of hexes), in the order they were declared."""
        return [{HexCoord(*map(int, k.split(","))) for k in r["hexes"]}
                for r in (self.view["board"].get("tradeRoutes") or [])
                if r["owner"] == seat and r.get("active", True)]

    def my_centers(self, seat):
        return {HexCoord(*map(int, k.split(","))) for k, posts in
                (self.view["board"].get("tradePosts") or {}).items()
                if any(p["owner"] == seat and p["type"] == 2 for p in posts)}

    def route_required(self):
        """The center every offered route goes through (the hex just upgraded or landed on)."""
        k = (self.view["board"].get("midTurnState") or {}).get("lastActionHex")
        try:
            h = HexCoord(*map(int, k.split(",")))
        except (AttributeError, TypeError, ValueError):
            return None
        ms = self.route_moves()
        return h if ms and all(any(HexCoord(*x) == h for x in m["hexes"]) for m in ms) else None

    def route_name(self, i):
        sh = self.route_rules()["shapes"]
        return f"{sh[i]} route" if i < len(sh) else f"route {i + 1}"

    def route_check(self):
        """(ok, message, bad, move): the checked centers against the rules; move is the
        offered route that matches when ok. bad: the message is a broken rule."""
        rr, rp, chosen = self.route_rules(), self.rp, self.route_filter
        routes = self.my_routes(self.view["current_seat"])
        n, t = len(chosen), rp["target"]
        tgt = routes[t] if t is not None and t < len(routes) else None
        at_limit = rr["max_routes"] >= 0 and len(routes) >= rr["max_routes"]
        if at_limit and tgt is None:
            what = "give up or extend" if rr["extension"] else "give up"
            return False, f"You have {len(routes)} routes, the most allowed: choose one to {what}.", True, None
        if rp["mode"] == "extend" and tgt is not None:
            missing = len(tgt - chosen)
            if missing:
                return False, f"An extension keeps every center of the {self.route_name(t)} ({missing} not checked).", True, None
            if n <= len(tgt):
                return False, f"Add at least one center to extend the {self.route_name(t)}.", False, None
        if n < rr["min_centers"]:
            return False, f"Choose at least {rr['min_centers']} centers ({n} chosen).", False, None
        if rr["max_centers"] >= 0 and n > rr["max_centers"]:
            return False, f"At most {rr['max_centers']} centers in a route ({n} chosen).", True, None
        for i, r in enumerate(routes):
            if i == t:
                continue                       # given up or extended: not checked against
            shared = len(r & chosen)
            if shared == n == len(r):
                return False, f"The {self.route_name(i)} has these centers already.", True, None
            if rr["max_shared"] >= 0 and shared > rr["max_shared"]:
                return False, (f"Shares {shared} centers with the {self.route_name(i)}; "
                               f"at most {rr['max_shared']} may be shared."), True, None
        if not at_limit and rp["mode"] == "giveup" and tgt is not None:
            return False, f"Routes are given up only at the limit of {rr['max_routes']} routes.", True, None
        want = t if tgt is not None else None
        move = next((m for m in self.route_moves()
                     if {HexCoord(*h) for h in m["hexes"]} == chosen and m.get("replaces") == want), None)
        if move is None:
            return False, "These centers pass the checks here, but the engine doesn't offer this route.", True, None
        cities = move.get("cities") or []
        return True, (f"Valid route: {n} centers" + (f" ({', '.join(cities)})" if cities else "") + "."
                      + (f" Costs {move['missing_points']} points: {plural(move['missing'], 'missing meeple')}."
                         if move.get("missing") else "")), False, move

    def sync_routes(self):
        """Open the chooser when a route may be declared (once per offer); close it after."""
        if not self.route_choosing():
            if self.rp:
                self.rp, self.route_filter = None, set()
            return
        v = self.view
        sig = (v["current_seat"], (v["board"].get("midTurnState") or {}).get("lastActionHex"),
               len(v["history"]))
        if not self.rp or self.rp["sig"] != sig:
            self.rp = {"sig": sig, "hidden": False, "mode": "giveup", "target": None, "hover": None}
            req = self.route_required()
            self.route_filter = {req} if req else set()
            if self.menu:
                self.close_menu()

    def toggle_route_center(self, h):
        if not self.rp or h == self.route_required() or h not in self.my_centers(self.view["current_seat"]):
            return False
        self.route_filter ^= {h}
        return True

    def show_route_chooser(self):
        if self.rp:
            self.rp["hidden"] = False

    def accept_route(self):
        ok, _, _, move = self.route_check()
        if ok:
            self.send_move(move)

    def decline_route(self):
        m = next((m for m in self.my_moves() if m["kind"] == "pass"), None)
        if m:
            self.send_move(m)

    def route_key(self, e):
        if e.key == pygame.K_ESCAPE:
            self.rp["hidden"] = True
        elif e.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.accept_route()

    @contextlib.contextmanager
    def rp_space(self):
        """Draw or click in the chooser's map: the board geometry fitted to its rect."""
        saved = (self.zoom, self.offset, self.rp_geom)
        self.rp_geom = (self.rp_map, *self.fit_to(self.rp_map))
        self.zoom, self.offset = self.rp_geom[1], self.rp_geom[2]
        try:
            yield
        finally:
            self.zoom, self.offset, self.rp_geom = saved

    def route_click(self, pos):
        for r, what in self.rp_buttons:
            if r.collidepoint(pos):
                kind = what[0]
                if kind == "hide":
                    self.rp["hidden"] = True
                elif kind == "pass":
                    self.decline_route()
                elif kind == "accept":
                    self.accept_route()
                elif kind == "mode":
                    self.rp["mode"] = what[1]
                elif kind == "target":
                    self.rp["target"] = what[1]
                    routes = self.my_routes(self.view["current_seat"])
                    if self.rp["mode"] == "extend" and what[1] is not None:
                        self.route_filter |= routes[what[1]] & self.my_centers(self.view["current_seat"])
                return
        if self.rp_map and self.rp_map.collidepoint(pos):
            with self.rp_space():
                h = self.pixel_to_hex(*pos)
            if h is not None:
                self.toggle_route_center(h)
            return
        if self.rp_rect and not self.rp_rect.collidepoint(pos):
            self.rp["hidden"] = True          # a click outside hides it (to look at the board)

    def draw_route_shape(self, i, x, y, s, col):
        """Route marker i (its shape, or its number past the shape list) centred at x, y."""
        shapes = self.route_rules()["shapes"]
        sh = shapes[i] if i < len(shapes) else None
        bw = max(1, round(s * 0.15))
        def poly(pts):
            pts = [(x + px * s, y + py * s) for px, py in pts]
            pygame.draw.polygon(self.screen, col, pts)
            pygame.draw.polygon(self.screen, BLACK, pts, bw)
        if sh == "circle":
            pygame.draw.circle(self.screen, col, (x, y), round(s * 0.9))
            pygame.draw.circle(self.screen, BLACK, (x, y), round(s * 0.9), bw)
        elif sh == "square":
            poly([(-0.8, -0.8), (0.8, -0.8), (0.8, 0.8), (-0.8, 0.8)])
        elif sh == "triangle":
            poly([(0, -1), (-0.95, 0.75), (0.95, 0.75)])
        elif sh == "diamond":
            poly([(0, -1.05), (0.85, 0), (0, 1.05), (-0.85, 0)])
        elif sh == "star":
            poly([((0.45 if j % 2 else 1.05) * math.cos(-math.pi / 2 + j * math.pi / 5),
                   (0.45 if j % 2 else 1.05) * math.sin(-math.pi / 2 + j * math.pi / 5)) for j in range(10)])
        elif sh == "hexagon":
            poly([(0.95 * math.cos(j * math.pi / 3), 0.95 * math.sin(j * math.pi / 3)) for j in range(6)])
        else:
            pygame.draw.circle(self.screen, WHITE, (x, y), round(s))
            pygame.draw.circle(self.screen, BLACK, (x, y), round(s), bw)
            t = self.small.render(str(i + 1), True, BLACK)
            self.screen.blit(t, t.get_rect(center=(x, y + 1)))

    def rp_button(self, label, r, what, primary=False, enabled=True, on=False):
        before = len(self.gm_buttons)
        self.gm_button(label, r, what, primary, enabled, on)
        self.rp_buttons += self.gm_buttons[before:]
        del self.gm_buttons[before:]

    def draw_routes(self):
        self.rp_buttons = []
        v, rr, rp = self.view, self.route_rules(), self.rp
        seat = v["current_seat"]
        col = PLAYER_COLOR_DICT.get(PlayerColor.from_int(seat), GRAY)
        routes, req, centers = self.my_routes(seat), self.route_required(), self.my_centers(seat)
        w, h = self.screen.get_size()
        shade = pygame.Surface((w, h), pygame.SRCALPHA)
        shade.fill((30, 25, 20, 115))
        self.screen.blit(shade, (0, 0))
        box = pygame.Rect(16, 16, min(1180, w - 32), h - 32)
        box.centerx = w // 2
        self.rp_rect = box
        pygame.draw.rect(self.screen, (251, 248, 241), box, border_radius=12)
        pygame.draw.rect(self.screen, DARK_GRAY, box, 1, border_radius=12)
        x, y, iw = box.x + 18, box.y + 12, box.width - 36
        y = self.text("Choose a trade route", x, y, self.big)
        hint = (f"Check your centers on the map ({rr['min_centers']}" +
                (f"-{rr['max_centers']}" if rr["max_centers"] >= 0 else " or more") + " centers")
        if req:
            c = self.city_at.get(req)
            hint += f"; through {c.name}" if c else f"; through hex ({req.x},{req.y},{req.z})"
        if rr["max_shared"] >= 0:
            hint += f"; at most {rr['max_shared']} shared with each of your routes"
        y = self.text(hint + ").", x, y + 2, self.small, DARK_GRAY, max_w=iw)
        mouse = pygame.mouse.get_pos()
        rp["hover"] = None
        if routes:
            tx = x + self.small.size("Your routes:")[0] + 8
            self.text("Your routes:", x, y + 6, self.small, DARK_GRAY)
            for i in range(len(routes)):
                label = self.route_name(i)
                r = pygame.Rect(tx, y + 2, 22 + self.small.size(label)[0], 20)
                self.draw_route_shape(i, r.x + 8, r.centery, 6, col)
                self.text(label, r.x + 18, r.y + 4, self.small)
                if r.collidepoint(mouse):
                    rp["hover"] = i
                tx = r.right + 12
            y += 24
        at_limit = rr["max_routes"] >= 0 and len(routes) >= rr["max_routes"]
        if not rr["extension"]:
            rp["mode"] = "giveup"
        if not at_limit and rp["mode"] == "giveup":
            rp["target"] = None
        radios = at_limit or rp["mode"] == "extend"
        if routes and (at_limit or rr["extension"]):
            tx = x
            if rr["extension"]:
                for mode, label in (("giveup", "Give up a route"), ("extend", "Extend a route")):
                    r = pygame.Rect(tx, y + 2, self.font.size(label)[0] + 18, 26)
                    self.rp_button(label, r, ("mode", mode), on=rp["mode"] == mode)
                    tx = r.right + 6
            else:
                label = "Give up a route:"
                self.text(label, x, y + 7, self.small)
                tx = x + self.small.size(label)[0] + 8
            if not radios:
                self.text(f"Routes are given up only when you have {rr['max_routes'] if rr['max_routes'] >= 0 else 'the most allowed'}.",
                          tx, y + 7, self.small, DARK_GRAY)
            opts = [] if not radios else ([] if at_limit else [(None, "none (a new route)")]) + \
                [(i, self.route_name(i)) for i in range(len(routes))]
            for i, label in opts:
                label = ("(o) " if rp["target"] == i else "( ) ") + label
                r = pygame.Rect(tx, y + 2, self.font.size(label)[0] + 18, 26)
                self.rp_button(label, r, ("target", i), on=rp["target"] == i)
                tx = r.right + 4
            y += 30
        y += 6
        pygame.draw.line(self.screen, LIGHT_GRAY, (box.x, y), (box.right, y))
        foot_y = box.bottom - 54
        pygame.draw.line(self.screen, LIGHT_GRAY, (box.x, foot_y), (box.right, foot_y))
        self.rp_map = pygame.Rect(box.x + 1, y + 1, box.width - 2, foot_y - y - 2)
        ok, msg, bad, move = self.route_check()
        # the map: a copy of the board, regions on, no move highlights
        saved = (self.show_regions, self.show_routes)
        self.show_regions, self.show_routes = bool(self.region_of), True
        with self.rp_space():
            self.draw_map()
            self.screen.set_clip(self.rp_map)
            self.draw_board([], None)
            size = HEX_SIZE / 2.0 * self.zoom
            for i in ([rp["hover"]] if rp["hover"] is not None else []):
                pts, dots = visualizer_drawing.route_lanes(
                    [self.hex_to_pixel(hh) for hh in routes[i]], self.route_lane(seat))
                for p in dots:
                    pygame.draw.circle(self.screen, BLACK, p, int(size * 0.34))
                    pygame.draw.circle(self.screen, col, p, int(size * 0.28))
            if ok:
                pts, _ = visualizer_drawing.route_lanes(
                    [self.hex_to_pixel(HexCoord(*hh)) for hh in move["hexes"]], self.route_lane(seat))
                if len(pts) > 1:
                    pygame.draw.lines(self.screen, BLACK, False, pts, 6)
                    pygame.draw.lines(self.screen, col, False, pts, 3)
            for c in centers:
                cx, cy = self.hex_to_pixel(c)
                s = max(5, round(size * 0.22))
                bx, by = cx, cy - round(size * 0.2)
                r = pygame.Rect(bx - s, by - s, 2 * s, 2 * s)
                on = c in self.route_filter
                pygame.draw.rect(self.screen, col if on else WHITE, r, border_radius=max(1, s // 4))
                pygame.draw.rect(self.screen, DARK_GRAY if c == req else BLACK, r, 3 if c == req else 2,
                                 border_radius=max(1, s // 4))
                if on:
                    pygame.draw.lines(self.screen, WHITE, False,
                                      [(bx - s * 0.55, by), (bx - s * 0.1, by + s * 0.5), (bx + s * 0.6, by - s * 0.5)],
                                      max(2, round(s * 0.38)))
                thru = [i for i, rt in enumerate(routes) if c in rt]
                if thru:
                    ms, step = max(4, round(size * 0.17)), max(9, round(size * 0.4))
                    tw, my = len(thru) * step, cy - round(size * 0.66)
                    tab = pygame.Rect(cx - tw // 2, my - round(size * 0.21), tw, round(size * 0.42))
                    pygame.draw.rect(self.screen, WHITE, tab, border_radius=max(2, round(size * 0.12)))
                    pygame.draw.rect(self.screen, BLACK, tab, 1, border_radius=max(2, round(size * 0.12)))
                    for j, i in enumerate(thru):
                        self.draw_route_shape(i, round(tab.x + step * (j + 0.5)), my, ms, col)
            self.screen.set_clip(None)
        self.show_regions, self.show_routes = saved
        # footer: the check's message, then View board / No route / Declare
        pas = next((m for m in self.my_moves() if m["kind"] == "pass"), None)
        bx = box.right - 18
        specs = [("Declare route (Enter)", ("accept",), True, ok)]
        if pas:
            specs.append((pas.get("label") or "No route", ("pass",), False, True))
        specs.append(("View board (Esc)", ("hide",), False, True))
        for label, what, primary, enabled in specs:
            bw = self.font.size(label)[0] + 24
            bx -= bw
            self.rp_button(label, pygame.Rect(bx, foot_y + 12, bw, 30), what, primary, enabled)
            bx -= 8
        colr = (47, 125, 50) if ok else (180, 40, 30) if bad else BLACK
        self.text(msg, x, foot_y + 20, self.font, colr, max_w=bx - x - 8)

    def payment_due(self):
        c = (self.view or {}).get("choice")
        return c if c and c["kind"] in PAY_KINDS and self.my_moves() else None

    def open_goods(self, seat):
        if self.view and not self.payment_due():
            self.gm = {"mode": "view", "seat": seat, "sets": self.gm_sets, "chosen": {}, "err": ""}
            self.gm_scroll = 0
            if self.menu:
                self.close_menu()

    def sync_goods(self):
        """Open the popup for a payment; close it once the payment is made or cancelled."""
        c = self.payment_due()
        if c:
            sig = (self.view["current_seat"], c["kind"], tuple(c["hex"]), c["paid"], c.get("units"))
            if not self.gm or self.gm["mode"] != "pay" or self.gm.get("sig") != sig:
                self.gm = {"mode": "pay", "seat": self.view["current_seat"], "sets": self.gm_sets,
                           "chosen": {}, "err": "", "sig": sig}
                self.gm_scroll = 0
        elif self.gm and self.gm["mode"] == "pay":
            self.gm = None

    def card_image(self, good, size):
        """The good's card picture at size x size pixels (from the server, cached), or None."""
        key = (good, size)
        if key in self.card_scaled:
            return self.card_scaled[key]
        if good not in self.card_raw:
            url = (self.cfg.get("card_urls") or {}).get(good)
            img = None
            if url:
                try:
                    with urllib.request.urlopen(f"{self.server.base}{url}?size=256", timeout=10) as r:
                        img = pygame.image.load(io.BytesIO(r.read()), "card.jpg").convert()
                except Exception:
                    img = None
            self.card_raw[good] = img
        raw = self.card_raw[good]
        self.card_scaled[key] = pygame.transform.smoothscale(raw, (size, size)) if raw else None
        return self.card_scaled[key]

    def draw_card(self, good, kind, x, y, size, outline=None):
        r = pygame.Rect(x, y, size, size)
        img = self.card_image(good, size)
        if img:
            self.screen.blit(img, r)
        else:
            pygame.draw.rect(self.screen, (246, 240, 226), r, border_radius=6)
            lines = self.wrap(good, self.small, size - 10)
            ty = r.centery - len(lines) * self.small.get_linesize() // 2
            for line in lines:
                tw = self.small.size(line)[0]
                ty = self.text(line, r.centerx - tw // 2, ty, self.small, (107, 90, 67))
        pygame.draw.rect(self.screen, (160, 122, 28) if kind == "rare" else (185, 171, 146), r, 1, border_radius=6)
        if outline:
            pygame.draw.rect(self.screen, outline, r.inflate(6, 6), 3, border_radius=8)

    def draw_stack(self, g, n, x, y, size, outline=None):
        """n cards of good g (up to 5 drawn), the top one with its picture; a count badge."""
        layers = min(max(n, 1), 5)
        for i in range(layers - 1, 0, -1):
            r = pygame.Rect(x + 4 * i, y + 4 * i, size, size)
            pygame.draw.rect(self.screen, (246, 240, 226), r, border_radius=6)
            pygame.draw.rect(self.screen, (185, 171, 146), r, 1, border_radius=6)
        self.draw_card(g["name"], g["kind"], x, y, size, outline)
        if n > 1:
            label = f"x{n}"
            bw = max(26, self.small.size(label)[0] + 12)
            badge = pygame.Rect(x + size - bw + 10, y + size - 16, bw, 26)
            pygame.draw.rect(self.screen, (43, 38, 32), badge, border_radius=13)
            self.text(label, badge.centerx - self.small.size(label)[0] // 2, badge.y + 7, self.small, WHITE)

    def set_rules(self):
        return {**SET_RULES0, **((self.cfg or {}).get("set_rules") or {})}

    def set_counts(self, goods):
        """{good: count} of the goods that make sets (rare goods drop out if the rules say so)."""
        inc = self.set_rules()["include_rare"]
        return {g["name"]: g["count"] for g in goods if inc or g["kind"] != "rare"}

    def pay_rule(self, c):
        if c["kind"] == "shortfall_payment":
            owed = c["units"] * c["common"] - c["paid"]
            text = (f"{plural(c['units'], 'missing meeple')}: each costs {c['common']} common goods or "
                    f"{plural(c['rare'], 'rare good')} of one kind"
                    + (f" ({c['paid']} common already paid toward the first: finish it with common goods)."
                       if c["paid"] else "."))
            return owed, c["rare"] > 0 and not c["paid"], text
        owed = c["cost"] - c["paid"]
        rare_ok = c["kind"] == "upgrade_payment" and not c["paid"]
        if c["kind"] == "post_payment":
            text = "Pay one common good for the trading post (this hex has no meeple)."
        else:
            text = f"Pay one rare good, or {owed} common good{'s' if owed > 1 else ''}" + (
                f" ({c['paid']} of {c['cost']} already paid; rare goods no longer allowed)." if c["paid"] else ".")
        return owed, rare_ok, text

    def pay_problem(self, c, chosen, goods):
        """What is wrong with the chosen payment ("" when it is right)."""
        owed, rare_ok, _ = self.pay_rule(c)
        kind = {g["name"]: g["kind"] for g in goods}
        nc = sum(n for g, n in chosen.items() if n > 0 and kind.get(g) != "rare")
        nr = sum(n for g, n in chosen.items() if n > 0 and kind.get(g) == "rare")
        if not nc and not nr:
            return "Choose the goods to pay with first."
        if c["kind"] == "shortfall_payment":
            if any(n > 0 and kind.get(g) == "rare" and n % c["rare"] for g, n in chosen.items()):
                return f"Rare goods pay {c['rare']} of one kind per meeple."
            ru = nr // c["rare"] if c["rare"] > 0 else 0
            if ru > c["units"] - (1 if c["paid"] else 0):
                return f"That is more than the {plural(c['units'], 'meeple')} to pay for."
            need = c["common"] * (c["units"] - ru) - c["paid"]
            if nc != need:
                return (f"Choose {plural(need, 'common good')}" + (" with those rare goods" if ru else "")
                        + f": you have chosen {nc}.")
            return ""
        if nr and not rare_ok:
            return ("A trading post is paid with a common good, not a rare one." if c["kind"] == "post_payment"
                    else "Common goods are already paid: finish with common goods.")
        if nr and nc:
            return f"Pay with one rare good or {owed} common goods, not both."
        if nr > 1:
            return "One rare good is enough."
        if not nr and nc != owed:
            return f"Choose {owed} common good{'s' if owed > 1 else ''}: you have chosen {nc}."
        return ""

    def accept_payment(self):
        c = self.payment_due()
        if not c or not self.gm:
            return
        p = self.view["players"][self.gm["seat"]]
        self.gm["err"] = self.pay_problem(c, self.gm["chosen"], p["goods"])
        if self.gm["err"]:
            return
        conn = self.conns.get(self.view["current_seat"])
        if conn is not None:
            conn.send({"type": "pay", "goods": {g: n for g, n in self.gm["chosen"].items() if n > 0}})
            self.status = "sent: payment"

    def cancel_payment(self):
        c = self.payment_due()
        if c:
            self.send_move({"_cmd": "cancel_payment" if c.get("can_cancel") else "restart_turn",
                            "label": "Cancel payment"})

    def goods_key(self, e):
        """Keys while the popup is open: it takes them all."""
        if e.key == pygame.K_ESCAPE:
            self.cancel_payment() if self.gm["mode"] == "pay" else setattr(self, "gm", None)
        elif e.key in (pygame.K_RETURN, pygame.K_KP_ENTER) and self.gm["mode"] == "pay":
            self.accept_payment()
        elif e.key == pygame.K_s:
            self.toggle_goods_sets()

    def toggle_goods_sets(self):
        self.gm["sets"] = self.gm_sets = not self.gm["sets"]
        self.gm_scroll = 0

    def goods_click(self, pos):
        for r, what in self.gm_buttons:
            if r.collidepoint(pos):
                kind = what[0]
                if kind == "seat":
                    self.gm["seat"], self.gm_scroll = what[1], 0
                elif kind == "sets":
                    self.toggle_goods_sets()
                elif kind == "inc":
                    _, good, d, most = what
                    self.gm["chosen"][good] = max(0, min(most, self.gm["chosen"].get(good, 0) + d))
                    self.gm["err"] = ""
                elif kind == "accept":
                    self.accept_payment()
                elif kind == "cancel":
                    self.cancel_payment()
                elif kind == "return":
                    self.gm = None
                return
        if self.gm["mode"] == "view" and self.gm_rect and not self.gm_rect.collidepoint(pos):
            self.gm = None                 # a click outside closes it (not during a payment)

    def gm_button(self, label, r, what, primary=False, enabled=True, on=False):
        hov = enabled and r.collidepoint(pygame.mouse.get_pos())
        fill = ((181, 101, 29) if primary else YELLOW if on else (250, 250, 245)) if enabled else (238, 236, 232)
        if hov and not primary:
            fill = YELLOW
        pygame.draw.rect(self.screen, fill, r, border_radius=6)
        pygame.draw.rect(self.screen, DARK_GRAY if enabled else GRAY, r, 1, border_radius=6)
        tw = self.font.size(label)[0]
        self.text(label, r.centerx - tw // 2, r.centery - 7, self.font,
                  (WHITE if primary else BLACK) if enabled else GRAY)
        if enabled:
            self.gm_buttons.append((r, what))

    def draw_goods(self):
        self.gm_buttons, self.gm_rect = [], None
        gm, v = self.gm, self.view
        players = (v or {}).get("players") or []
        if not gm or gm["seat"] >= len(players):
            self.gm = None
            return
        p = players[gm["seat"]]
        goods = p["goods"]                       # rare first, then common, each alphabetical
        pay = v["choice"] if gm["mode"] == "pay" else None
        counts = self.set_counts(goods)
        after = dict(counts)
        for g, n in gm["chosen"].items():
            if g in after:
                after[g] -= n
        srules = self.set_rules()
        w, h = self.screen.get_size()
        shade = pygame.Surface((w, h), pygame.SRCALPHA)
        shade.fill((30, 25, 20, 115))
        self.screen.blit(shade, (0, 0))
        bw, bh = min(980, w - 32), min(h - 32, 640)
        box = pygame.Rect((w - bw) // 2, (h - bh) // 2, bw, bh)
        self.gm_rect = box
        pygame.draw.rect(self.screen, (251, 248, 241), box, border_radius=12)
        pygame.draw.rect(self.screen, DARK_GRAY, box, 1, border_radius=12)
        x, y, iw = box.x + 18, box.y + 14, box.width - 36
        # header
        if pay:
            owed, rare_ok, rule = self.pay_rule(pay)
            what = {"post_payment": "trading post", "upgrade_payment": "upgrade",
                    "shortfall_payment": "missing meeples"}[pay["kind"]]
            y = self.text(f"Pay for the {what} at ({','.join(map(str, pay['hex']))})", x, y, self.big)
            y = self.text(rule, x, y + 2, self.font)
        else:
            y = self.text(f"{self.seat_name(gm['seat'])}'s goods", x, y, self.big)
            y = self.text(f"{p['total']} goods, {p['kinds']} kinds · sets {p['set_points']} pts",
                          x, y + 2, self.small, DARK_GRAY)
        y += 6
        row_y = y
        if pay:
            before, now = set_points(counts, srules), set_points(after, srules)
            nr = sum(gm["chosen"].get(g["name"], 0) for g in goods if g["kind"] == "rare")
            nc = sum(gm["chosen"].get(g["name"], 0) for g in goods if g["kind"] == "common")
            chosen = (f"{nr} rare, {nc} common" if pay["kind"] == "shortfall_payment"
                      else f"{nr} rare" if nr else f"{nc} of {owed} common")
            d = now - before
            self.text(f"Chosen: {chosen} · set points {before} -> {now}" + (f" ({d})" if d else ""),
                      x, y + 6, self.font)
        else:
            tx = x
            for seat in v["seats"]:
                i = seat["seat"]
                label = self.seat_name(i)
                tw = min(150, self.small.size(label)[0] + 26)
                r = pygame.Rect(tx, y, tw, 26)
                on = i == gm["seat"]
                pygame.draw.rect(self.screen, YELLOW if r.collidepoint(pygame.mouse.get_pos()) else (250, 250, 245),
                                 r, border_radius=5)
                pygame.draw.rect(self.screen, BLACK if on else GRAY, r, 2 if on else 1, border_radius=5)
                pygame.draw.circle(self.screen, PLAYER_COLOR_DICT.get(PlayerColor.from_int(i), GRAY),
                                   (r.x + 10, r.centery), 5)
                self.text(label, r.x + 18, r.y + 7, self.small, max_w=tw - 22)
                self.gm_buttons.append((r, ("seat", i)))
                tx += tw + 4
        sets_label = "Show sets (S)"
        sr = pygame.Rect(box.right - 18 - self.font.size(sets_label)[0] - 20, row_y, self.font.size(sets_label)[0] + 20, 28)
        self.gm_button(sets_label, sr, ("sets",), on=gm["sets"])
        y = row_y + 36
        pygame.draw.line(self.screen, LIGHT_GRAY, (box.x, y), (box.right, y))
        foot_y = box.bottom - 54
        pygame.draw.line(self.screen, LIGHT_GRAY, (box.x, foot_y), (box.right, foot_y))
        # body (scrolls with the wheel)
        body = pygame.Rect(box.x + 1, y + 1, box.width - 2, foot_y - y - 2)
        self.gm_body = body
        self.screen.set_clip(body)
        by = body.y + 12 - self.gm_scroll
        if not goods:
            self.text("No goods yet.", x, by, self.font, DARK_GRAY)
            content_h = 40
        elif gm["sets"]:
            show = after if pay else counts
            sets, extra = split_sets(show, srules)   # the goods of each set, and those left over
            by_name = {g["name"]: g for g in goods}
            if pay:
                by = self.text("Your sets after paying the goods chosen.", x, by, self.small, DARK_GRAY) + 4
            size, slot = 76, 90
            rows = [(f"Set {i + 1}", f"{len(m)} kind{'s' if len(m) > 1 else ''} · {set_score(len(m), srules)} pts",
                     sorted(m, key=lambda g: (by_name[g]["kind"] != "rare", g))) for i, m in enumerate(sets)]
            if extra:
                rows.append(("Not scored", f"only {plural(srules['sets_scored'], 'set')} score" if srules["sets_scored"]
                             else "left over", sorted(extra, key=lambda g: (by_name[g]["kind"] != "rare", g))))
            for title, sub, members in rows:
                self.text(title, x, by + 4, self.font)
                self.text(sub, x, by + 22, self.small, DARK_GRAY)
                cx, cy = x + 110, by
                per_row = max(1, (iw - 110) // slot)
                for k, g in enumerate(members):
                    if k and k % per_row == 0:
                        cx, cy = x + 110, cy + size + 30
                    if title == "Not scored" and extra[g] > 1:
                        self.draw_stack(by_name[g], extra[g], cx, cy, size, None)
                    else:
                        self.draw_card(g, by_name[g]["kind"], cx, cy, size)
                    name = g if self.small.size(g)[0] <= slot - 4 else g[:10] + "..."
                    self.text(name, cx + size // 2 - self.small.size(name)[0] // 2, cy + size + 4, self.small)
                    cx += slot
                by = cy + size + 30
                pygame.draw.line(self.screen, LIGHT_GRAY, (x, by - 8), (x + iw, by - 8))
            rules = [t for t in (f"at most {srules['max_kinds']} kinds a set" if srules["max_kinds"] else "",
                                 f"best {srules['sets_scored']} sets score" if srules["sets_scored"] else "") if t]
            no_set = [g["name"] for g in goods if g["name"] not in counts]
            if no_set:
                by = self.text("Rare goods don't make sets: " + ", ".join(no_set) + ".", x, by,
                               self.small, DARK_GRAY, max_w=iw) + 4
            self.text(f"Total: {set_points(show, srules)} pts" + (f"  ({', '.join(rules)})" if rules else ""),
                      x, by, self.font)
            content_h = by + 30 - (body.y + 12 - self.gm_scroll)
        else:
            size, slot_w, slot_h = 116, 150, 116 + 74 + (30 if pay else 0)
            per_row = max(1, iw // slot_w)
            for kind, title in (("rare", "RARE GOODS"), ("common", "COMMON GOODS")):
                gs = [g for g in goods if g["kind"] == kind]
                if not gs:
                    continue
                by = self.text(title, x, by, self.small, DARK_GRAY) + 6
                for k, g in enumerate(gs):
                    cx = x + (k % per_row) * slot_w
                    cy = by + (k // per_row) * slot_h
                    n = gm["chosen"].get(g["name"], 0)
                    shown = (g["count"] - n or 1) if pay else g["count"]
                    self.draw_stack(g, shown, cx, cy, size, (245, 158, 11) if n else None)
                    ny = cy + size + 18
                    nx = cx + size // 2
                    if kind == "rare" and g["region"] is not None:
                        pygame.draw.rect(self.screen, self.region_rgb(g["region"]),
                                         (nx - self.small.size(g["name"])[0] // 2 - 13, ny + 1, 9, 9), border_radius=2)
                    self.text(g["name"], nx - self.small.size(g["name"])[0] // 2, ny, self.small, max_w=slot_w - 8)
                    sub = (g["city"] or "") + (f" · -{g['spend_cost']} pts" if pay and g["spend_cost"] else "")
                    self.text(sub, nx - min(slot_w - 8, self.small.size(sub)[0]) // 2, ny + 15, self.small, DARK_GRAY,
                              max_w=slot_w - 8)
                    if pay:
                        allowed = kind == "common" or rare_ok
                        ky = ny + 34
                        minus = pygame.Rect(nx - 52, ky, 28, 24)
                        plus = pygame.Rect(nx + 4, ky, 28, 24)
                        self.gm_button("-", minus, ("inc", g["name"], -1, g["count"]), enabled=n > 0)
                        self.text(str(n), nx - 20 + (24 - self.font.size(str(n))[0]) // 2, ky + 5, self.font)
                        self.gm_button("+", plus, ("inc", g["name"], 1, g["count"]), enabled=allowed and n < g["count"])
                        self.text(f"/ {g['count']}", nx + 38, ky + 5, self.font, DARK_GRAY)
                by += ((len(gs) + per_row - 1) // per_row) * slot_h + 8
            content_h = by - (body.y + 12 - self.gm_scroll)
        self.screen.set_clip(None)
        self.gm_scroll_max = max(0, content_h - body.height + 12)
        self.gm_scroll = max(0, min(self.gm_scroll, self.gm_scroll_max))
        # clicks on buttons scrolled out of the body don't count
        self.gm_buttons = [(r, w_) for r, w_ in self.gm_buttons
                           if w_[0] != "inc" or body.contains(r)]
        if self.gm_scroll_max:
            self.text("(scroll for more)", box.right - 140, foot_y - 18, self.small, GRAY)
        # footer
        fy = foot_y + 12
        if pay:
            if gm["err"]:
                self.text(gm["err"], x, fy + 7, self.font, (155, 44, 44), max_w=iw - 330)
            acc = pygame.Rect(box.right - 18 - 150, fy, 150, 32)
            can = pygame.Rect(acc.x - 10 - 130, fy, 130, 32)
            self.gm_button("Cancel (Esc)" if pay.get("can_cancel") else "Restart (Esc)", can, ("cancel",))
            self.gm_button("Accept (Enter)", acc, ("accept",), primary=True)
        else:
            self.text("Click a player's row in the sidebar, or press V, to see goods.", x, fy + 8, self.small, DARK_GRAY)
            ret = pygame.Rect(box.right - 18 - 140, fy, 140, 32)
            self.gm_button("Return (Esc)", ret, ("return",), primary=True)

    def choice_prompt(self, c, moves):
        """What a goods choice decides (seats that choose their own goods), as lines."""
        at = "(" + ",".join(str(v) for v in c["hex"]) + ")"
        if c["kind"] == "meeple_removal":
            lines = [f"Remove {plural(c['left'], 'meeple')} for {REMOVAL_FOR.get(c.get('reason'), 'this move')}:",
                     f"click a highlighted hex, {at} or a hex next to it, once per meeple."]
            if c.get("more"):
                what = f" for {REMOVAL_FOR[c['more_reason']]}" if c.get("more_reason") else ""
                lines.append(f"({c['more']} more{what} after {'this' if c['left'] == 1 else 'these'})")
            lines.append(f"If they run out, each missing meeple costs {plural(c['points'], 'point') if c.get('points') else 'goods'}."
                         if c.get("pays")
                         else "If they run out, the rest are waived.")
            return lines
        if c["kind"] == "shortfall_payment":
            paid = f" ({c['paid']} of {c['common']} paid toward the first)" if c["paid"] else ""
            return [f"Too few meeples near {at}: pay for {plural(c['units'], 'missing meeple')},",
                    f"each with {c['common']} common goods or {plural(c['rare'], 'rare good')}{paid}.",
                    "Choose them in the goods window."]
        if c["kind"] == "post_payment":
            return [f"Pay one common good for the trading post at {at}.",
                    "Choose it in the goods window."]
        if c["kind"] == "upgrade_payment":
            paid = f" ({c['paid']} of {c['cost']} paid)" if c["paid"] else ""
            return [f"Pay for the upgrade at {at}: one rare good, or {c['cost']} common goods{paid}.",
                    "Choose them in the goods window."]
        src = next((m["source"] for m in moves if m.get("source")), "center")
        lines = [f"Income from your {src} at {at}: choose the goods."]
        if c.get("left", 1) > 1:
            n = c["left"] - 1
            lines.append(f"({n} more income choice{'s' if n > 1 else ''} after this)")
        return lines

    def seat_name(self, seat):
        """A player's name with their colour first ("Red D042 (300 sims)"): the engine's
        colour names, which are the colours this client draws."""
        cols = self.cfg.get("player_colors") or []
        col = cols[seat] if seat < len(cols) else f"Seat {seat + 1}"
        return f"{col} {self.view_seats()[seat]['name']}"

    def view_seats(self):
        return (self.view or {}).get("seats") or []

    def draw_result(self, res):
        lines = [l for l in (res.get("score") or "").splitlines() if l.strip() and "====" not in l]
        # "Player 2 (Green)" -> the player's name as shown everywhere else ("Green D042 ...").
        seats = self.view_seats()
        lines = [re.sub(r"^Player (\d+) \([^)]*\)",
                        lambda m: self.seat_name(int(m[1]) - 1) if int(m[1]) <= len(seats) else m[0], l)
                 for l in lines]
        win = res.get("winner")
        if res.get("ended_early") or res.get("ended_by") is not None:
            who = "a spectator" if res.get("ended_by") is None else self.seat_name(res["ended_by"])
            head = f"Game ended early by {who}; score so far:"
        elif win is None:
            head = "Game over: no winner (move cap)"
        else:
            head = f"{self.seat_name(win)} wins — {res['reason']}"
        t = res.get("triggered_by")
        if t is not None and t < len(seats) and not res.get("ended_early"):
            lines = [f"The end of the game was triggered by {self.seat_name(t)}.", ""] + lines
        bw = self.board_rect().width
        box = pygame.Rect(30, 42, min(620, bw - 60), 40 + 18 * len(lines))   # below the toolbar
        s = pygame.Surface(box.size, pygame.SRCALPHA)
        s.fill((255, 255, 255, 235))
        self.screen.blit(s, box.topleft)
        pygame.draw.rect(self.screen, BLACK, box, 2)
        self.result_btn = self.small_button("Hide", box.right - 10, box.y + 8, align_right=True)
        right = self.result_btn.x
        self.new_btn = None
        if self.can_new:
            self.new_btn = self.small_button("New game (W)", right - 6, box.y + 8, align_right=True)
            right = self.new_btn.x
        y = self.text(head, box.x + 12, box.y + 10, self.big, max_w=right - box.x - 18)
        for l in lines:
            y = self.text(l, box.x + 12, y, self.small, max_w=box.width - 24)

    def hist_drag_to(self, py):
        """Scrollbar drag: the thumb's centre follows the pointer."""
        tr, th, span = self.hist_track
        f = (tr.bottom - th / 2 - py) / max(1, tr.height - th)
        self.hist_off = round(max(0.0, min(1.0, f)) * span)

    def draw_result_mini(self):
        """The hidden score box: just big enough for the button that brings it back."""
        label = "Open summary >>"
        w, h = self.small.size(label)[0] + 16 + 12, 24 + 12
        box = pygame.Rect(30, 42, w, h)
        s = pygame.Surface(box.size, pygame.SRCALPHA)
        s.fill((255, 255, 255, 235))
        self.screen.blit(s, box.topleft)
        pygame.draw.rect(self.screen, BLACK, box, 2)
        self.result_btn = self.small_button(label, box.x + 6, box.y + 6)
        self.new_btn = None

    def small_button(self, label, x, y, align_right=False):
        """A button like the toolbar's; returns its rect (x is its right edge if align_right)."""
        w = self.small.size(label)[0] + 16
        r = pygame.Rect(x - w if align_right else x, y, w, 24)
        hov = r.collidepoint(pygame.mouse.get_pos())
        pygame.draw.rect(self.screen, (240, 236, 225) if hov else (250, 250, 245), r, border_radius=6)
        pygame.draw.rect(self.screen, DARK_GRAY, r, 1, border_radius=6)
        self.text(label, r.x + 8, r.y + 6, self.small)
        return r

    # -- loop --
    def run(self):
        dragging, last = False, None
        while True:
            for e in pygame.event.get():
                if self.ask_pay and e.type in (pygame.KEYDOWN, pygame.MOUSEWHEEL):
                    if e.type == pygame.KEYDOWN and e.key in (pygame.K_ESCAPE, pygame.K_p):
                        self.answer_pay(e.key == pygame.K_p)
                    continue                         # the question takes every key
                if e.type == pygame.KEYDOWN and self.gm and not self.confirm_end:
                    self.goods_key(e)                # the goods popup takes every key
                    continue
                if e.type == pygame.KEYDOWN and self.rp_open() and not self.gm and not self.confirm_end:
                    self.route_key(e)                # the route chooser takes every key
                    continue
                if e.type == pygame.MOUSEWHEEL and self.rp_open():
                    continue
                if e.type == pygame.MOUSEWHEEL and self.gm:
                    self.gm_scroll = max(0, min(self.gm_scroll_max, self.gm_scroll - e.y * 40))
                    continue
                if (e.type == pygame.KEYDOWN and e.key == pygame.K_v and not self.confirm_end
                        and self.view):
                    cur = self.view["current_seat"]  # the goods popup: the drawer's player, else yours
                    mine = [s for s in self.conns if s is not None]
                    self.open_goods(self.drawer if self.drawer is not None else cur if cur in mine
                                    else mine[0] if mine else cur if cur is not None else 0)
                    continue
                if e.type == pygame.KEYDOWN and e.key == pygame.K_ESCAPE and self.confirm_end:
                    self.confirm_end = False         # Esc closes the box, not the window
                    continue
                if e.type == pygame.KEYDOWN and e.key == pygame.K_ESCAPE and self.menu:
                    self.close_menu()                # Esc closes a hex menu, not the window
                    continue
                if e.type == pygame.KEYDOWN and e.key == pygame.K_ESCAPE and self.drawer is not None:
                    self.drawer = None               # ... or the goods drawer
                    continue
                if e.type == pygame.QUIT or (e.type == pygame.KEYDOWN and e.key == pygame.K_ESCAPE):
                    pygame.quit()
                    return None
                if (e.type == pygame.KEYDOWN and e.key == pygame.K_w and self.can_new
                        and self.view and self.view.get("result") and self.show_result):
                    self.want_new = True                 # New game (W), summary open
                    continue
                if e.type == pygame.VIDEORESIZE:
                    self.screen = pygame.display.set_mode(e.size, pygame.RESIZABLE)
                    self.fit()
                elif e.type == pygame.KEYDOWN and self.shortcut(e):
                    pass
                elif e.type == pygame.KEYDOWN and not self.confirm_end and self.view_key(e):
                    pass
                elif e.type == pygame.KEYDOWN and e.key in ARROW_PAN:
                    dx, dy = ARROW_PAN[e.key]              # arrow keys move the board
                    br = self.board_rect()
                    self.offset[0] -= dx * br.width * 0.08
                    self.offset[1] -= dy * br.height * 0.08
                elif e.type == pygame.KEYDOWN and e.key == pygame.K_f:
                    self.fit()
                elif e.type == pygame.KEYDOWN and e.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                    t = (self.view or {}).get("turn")
                    if t and t["complete"] and t["seat"] in self.conns and not self.confirm_end:
                        self.send_move({"_cmd": "complete_turn", "label": "Complete Turn"})
                elif e.type == pygame.KEYDOWN and e.key == pygame.K_h:
                    self.show_result = not self.show_result
                elif (e.type == pygame.MOUSEBUTTONDOWN and e.button == 1 and self.hist_track
                      and self.hist_track[0].inflate(8, 0).collidepoint(e.pos)):
                    self.hist_drag = True
                    self.hist_drag_to(e.pos[1])
                elif e.type == pygame.MOUSEBUTTONUP and e.button == 1 and self.hist_drag:
                    self.hist_drag = False
                elif e.type == pygame.MOUSEMOTION and self.hist_drag:
                    self.hist_drag_to(e.pos[1])
                elif (e.type == pygame.MOUSEWHEEL and self.hist_rect
                      and self.hist_rect.collidepoint(pygame.mouse.get_pos())):
                    self.hist_off += e.y                   # wheel up = older moves
                elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 1:
                    self.click(e.pos)
                elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 3:
                    dragging, last = True, e.pos
                elif e.type == pygame.MOUSEBUTTONUP and e.button == 3:
                    dragging = False
                elif e.type == pygame.MOUSEMOTION:
                    if dragging:
                        self.offset[0] += e.pos[0] - last[0]
                        self.offset[1] += e.pos[1] - last[1]
                        last = e.pos
                    self.hover = (self.pixel_to_hex(*e.pos)
                                  if self.board_rect().collidepoint(e.pos) else None)
                elif e.type == pygame.MOUSEWHEEL and not self.board_rect().collidepoint(pygame.mouse.get_pos()):
                    self.scroll = max(0, self.scroll - e.y * 3)
                elif e.type == pygame.MOUSEWHEEL:
                    f = 1.1 if e.y > 0 else 1 / 1.1
                    self.zoom *= f
                    self.offset = [self.offset[0] * f, self.offset[1] * f]
            if self.want_new:
                for conn in self.conns.values():
                    conn.close()
                return "new"
            self.pump()
            self.refresh_view()
            self.draw()
            self.clock.tick(30)


def main():
    ap = argparse.ArgumentParser(description="Mali-Ba pygame client",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n\n", 1)[1])
    ap.add_argument("--server", default="http://127.0.0.1:8765")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--new", help="comma-separated seat specs, e.g. human,ai,program")
    g.add_argument("--join", metavar="GAME_ID")
    g.add_argument("--watch", metavar="GAME_ID")
    ap.add_argument("--seat", type=int, help="the human seat to take (default: the first open)")
    ap.add_argument("--name", default=None)
    ap.add_argument("--hotseat", action="store_true", help="take every human seat of a --new game")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--bot_delay", type=float, default=0.3,
                    help="seconds between bot moves, so you can follow them")
    args = ap.parse_args()

    srv = Server(args.server)
    info = srv.call("GET", "/api/info")
    if info["protocol"] != 2:
        sys.exit(f"server speaks protocol {info['protocol']}; this client speaks 2")
    board_cfg = srv.call("GET", "/api/board")
    def new_game(seed):
        """Create a game from --new's seats and take its human seat(s)."""
        seats = [parse_seat(t) for t in args.new.split(",")]
        if args.name:
            for s in seats:
                if s["type"] == "human" and not s.get("name"):
                    s["name"] = args.name
                    break
        print("creating the game (loading networks can take a few seconds)...")
        game = srv.call("POST", "/api/games", {"seats": seats, "seed": seed,
                                               "bot_delay": args.bot_delay})
        gid, toks = game["game_id"], {}
        humans = [i for i, s in enumerate(seats) if s["type"] == "human"]
        take = humans if args.hotseat else ([args.seat] if args.seat is not None else humans[:1])
        for seat in take:
            toks[seat] = srv.call("POST", f"/api/games/{gid}/join",
                                  {"seat": seat, "name": seats[seat].get("name")})["token"]
        others = [s for s in humans if s not in take]
        print(f"game {gid}" + (f"; open seats {others}: others join with "
                               f"--join {gid} --server {args.server}" if others else ""))
        return gid, toks

    tokens = {}
    if args.new:
        gid, tokens = new_game(args.seed)
    elif args.join:
        gid = args.join
        j = srv.call("POST", f"/api/games/{gid}/join", {"seat": args.seat, "name": args.name})
        tokens[j["seat"]] = j["token"]
        print(f"joined game {gid} as seat {j['seat']}")
    else:
        gid = args.watch
    while True:
        title = f"Mali-Ba {info.get('server_name', '')} — {'watching' if not tokens else 'seat ' + ','.join(map(str, tokens))} — {gid}"
        if Client(srv, gid, tokens, board_cfg, title, can_new=bool(args.new)).run() != "new":
            break
        gid, tokens = new_game(None)        # New game: same seats, a fresh random seed


if __name__ == "__main__":
    main()
