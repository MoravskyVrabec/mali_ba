"""Mali-Ba game server: humans join from any front end, bots play on the server.

Run (from the open_spiel tree, mali_ba env):
    PYTHONPATH=build/python:open_spiel/python/games:. \\
        python -m mali_ba.play.server --host 0.0.0.0 --port 8765

Protocol: docs/design/GAME_SERVER_PROTOCOL.md (version PROTOCOL below). In short:
  GET  /api/info                      protocol version, server name and settings
  GET  /api/board                     the fixed board: hexes, cities, colour names
  GET  /api/models                    network bots that can fill a seat
  GET  /api/card/{good}?size=256      a goods card image (JPEG)
  POST /api/games                     create a game: {"seats": [...], "seed", "bot_delay"}
  GET  /api/games                     games and their open human seats
  GET  /api/games/{id}                one game's view (as a spectator)
  POST /api/games/{id}/join           claim a human seat -> {"token"}
  WS   /ws/{id}?token=...             play that seat (no token: watch)

Mali-Ba has no hidden information, so every connection sees the whole board; the seat
token only decides who may move. Bots search one at a time on a worker thread, so a
long search never blocks the server.
"""
import argparse
import asyncio
import concurrent.futures
import glob
import hashlib
import io
import itertools
import json
import os
import random
import re
import secrets
import time
import urllib.parse

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from mali_ba.play.bots import DEFAULT_SIMS, model_name
from mali_ba.play.session import GameSession, IllegalMove, board_config

PROTOCOL = 2      # 2: human turns end with complete_turn; restart_turn
HERE = os.path.dirname(os.path.abspath(__file__))
MALI_BA_DIR = os.path.dirname(HERE)
WEB_DIR = os.path.join(HERE, "web")

# Set by main(); module-level so the app can be imported by uvicorn for testing.
SETTINGS = {
    "config_file": os.path.join(MALI_BA_DIR, "mali_ba.ini"),
    "models_dir": MALI_BA_DIR,
    "max_sims": 1600,
    "name": None,    # set by main() (--name, or one of SERVER_NAMES)
    "record_dir": None,
    # The mali_ba repo's assets/ (this file is play/ in open_spiel/python/games/mali_ba/
    # there; the open_spiel tree reaches it through a symlink, hence realpath).
    "cards_dir": os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), *[".."] * 5, "assets")),
}
# Server names (2026-12-26): without --name the server picks one of these at random.
# Game ids are the name in capitals plus a 5-digit number counted up from 1 by this
# server instance (DOG00001, DOG00002, ...), so a game id says which server it is on.
SERVER_NAMES = [
    "ace", "act", "add", "age", "ago", "aid", "aim", "air", "ale", "all", "and", "ant",
    "ape", "arc", "arm", "art", "ash", "ask", "ate", "awe", "awl", "bad", "bag", "ban",
    "bed", "dip", "dog", "dot", "dry", "ear", "eat", "egg", "elf", "elk", "end", "era",
    "eye", "fan", "far", "fat", "fax", "fed", "fee", "few", "fig", "fin", "fit", "fix",
    "fly", "fun", "jam", "jar", "jaw", "jet", "job", "jog", "joy", "jug", "key", "kid",
    "kit", "lab", "lap", "law", "lay", "leg", "let", "lid", "lie", "lip", "lit", "log",
    "lot", "low", "map", "red", "rib", "rid", "rig", "rim", "rip", "rob", "rod", "rot",
    "row", "rub", "rug", "run", "rye", "sad", "sag", "sap", "sat", "saw", "say", "sea",
    "see", "set", "sew", "she",
]
_game_numbers = itertools.count(1)


def server_name():
    """This server's name in capitals (picked at random if main() didn't set one, e.g.
    when the app is imported for testing)."""
    if not SETTINGS["name"]:
        SETTINGS["name"] = random.choice(SERVER_NAMES)
    return SETTINGS["name"].upper()


def _new_game_id():
    """The next unused game id on this server: <NAME><5 digits>, e.g. DOG00001."""
    name = server_name()
    while True:
        gid = f"{name}{next(_game_numbers):05d}"
        if gid not in GAMES:
            return gid


_bot_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="bot")
_game_cache = {}


def ini_value(path, key, default):
    """An int value from the ini (first `key = value` line), or default."""
    with open(path, encoding="utf-8") as f:
        m = re.search(rf"(?m)^\s*{re.escape(key)}\s*=\s*(-?\d+)\s*$", f.read())
    return int(m.group(1)) if m else default


def player_limits():
    """(fewest, most, default) players: 2, the ini's max_players (the engine allows up to
    5) and its NumPlayers (the lobby's default)."""
    cfg = SETTINGS["config_file"]
    most = max(2, min(5, ini_value(cfg, "max_players", 5)))
    return 2, most, max(2, min(most, ini_value(cfg, "NumPlayers", 3)))


def _game(num_players=None):
    """The game for a player count (default: the ini's NumPlayers). The ini's NumPlayers
    overrides any parameter passed in, so another count is loaded from a copy of the
    ini with NumPlayers changed."""
    import pyspiel
    cfg = SETTINGS["config_file"]
    default = player_limits()[2]
    n = default if num_players is None else num_players
    key = (cfg, n)
    if key not in _game_cache:
        # player_types: engines before 0.8D default it to "ai,ai,ai" whatever the count.
        path = cfg if n == default else play_config(
            cfg, {"NumPlayers": n, "player_types": ",".join(["ai"] * n)},
            os.path.dirname(cfg), name=f"{n}p_" + os.path.basename(cfg))
        _game_cache[key] = pyspiel.load_game("mali_ba", {"config_file": path})
    return _game_cache[key]


# ---- models ----------------------------------------------------------------------

def list_models():
    """Network models in models_dir: [{"id", "file", "mover_relative"}], newest D first.
    A model is usable when both its _policy and _value weights exist."""
    out = []
    for pol in glob.glob(os.path.join(SETTINGS["models_dir"], "mali_ba_agent_v*._policy.weights.h5")):
        spec = pol.replace("_policy.weights.h5", "weights.h5")
        if not os.path.exists(spec.replace("weights.h5", "_value.weights.h5")):
            continue
        mid = model_name(spec)
        m = re.match(r"D(\d+)", mid)
        # Networks from D029 on were trained mover-relative.
        out.append({"id": mid, "file": os.path.basename(spec),
                    "mover_relative": bool(m and int(m.group(1)) >= 29),
                    "mtime": os.path.getmtime(pol)})
    out.sort(key=lambda d: d["mtime"], reverse=True)
    return out


def _model_spec(model_id):
    for m in list_models():
        if m["id"] == model_id:
            return os.path.join(SETTINGS["models_dir"], m["file"]), m["mover_relative"]
    raise HTTPException(400, f"unknown model {model_id!r}; see /api/models")


def ai_bots():
    """The "AI Bot" for each player count, from the ini's [AIBots] section (model_Np,
    sims_Np): {N: {"model", "sims"}}. A count with no model, or one naming a model not
    found in models_dir, has no entry, and the lobby offers no AI Bot for it."""
    import configparser
    cp = configparser.ConfigParser(inline_comment_prefixes=("#", ";"), strict=False,
                                   interpolation=None)
    try:
        cp.read(SETTINGS["config_file"], encoding="utf-8")
    except (configparser.Error, OSError):
        return {}
    sec = cp["AIBots"] if cp.has_section("AIBots") else {}
    known = {m["id"] for m in list_models()}
    fewest, most, _ = player_limits()
    out = {}
    for n in range(fewest, most + 1):
        model = (sec.get(f"model_{n}p") or "").strip()
        if not model:
            continue
        if model not in known:
            print(f"[AIBots] model_{n}p = {model}: no such model in {SETTINGS['models_dir']}; "
                  f"no AI Bot for {n}-player games")
            continue
        try:
            sims = int((sec.get(f"sims_{n}p") or "").strip() or DEFAULT_SIMS)
        except ValueError:
            sims = DEFAULT_SIMS
        out[n] = {"model": model, "sims": max(1, min(SETTINGS["max_sims"], sims))}
    return out


# ---- games -----------------------------------------------------------------------

class Game:
    def __init__(self, gid, session, bot_delay):
        self.id = gid
        self.session = session
        self.bot_delay = bot_delay
        self.lock = asyncio.Lock()
        self.tokens = {}            # token -> seat
        self.claimed = {}           # seat -> player name
        self.conns = {}             # websocket -> seat (None = spectator)
        self.bot_task = None
        self.created = time.time()
        self.recorded = False
        self.seq = 0                # numbers the state messages: newest = highest

    def summary(self):
        s = self.session
        return {"game_id": self.id, "created": self.created, "seed": s.seed,
                "seats": [dict(seat, claimed=(seat["type"] != "human" or seat["seat"] in self.claimed))
                          for seat in s.seats],
                "current_seat": s.current_seat(), "moves": len(s.history),
                "over": s.is_over(), "watchers": len(self.conns)}


GAMES = {}


class SeatSpec(BaseModel):
    type: str                       # "human" | "heuristic" | "network"
    name: str | None = None         # humans: a display name (optional)
    model: str | None = None        # network: a model id from /api/models, e.g. "D039";
                                    # none: the ini's AI Bot for this player count
    sims: int | None = None         # network: simulations per decision (default: the
                                    # AI Bot's, or 300 with a named model)


class CreateGame(BaseModel):
    seats: list[SeatSpec]
    seed: int | None = None
    bot_delay: float = 0.0          # seconds between bot moves (to watch bots play)


class Join(BaseModel):
    seat: int | None = None         # None: the first open human seat
    name: str | None = None


app = FastAPI(title="Mali-Ba game server")


@app.get("/api/info")
def info():
    return {"protocol": PROTOCOL, "server_name": server_name(),
            "default_sims": DEFAULT_SIMS, "max_sims": SETTINGS["max_sims"],
            "num_seats": _game().num_players(), "min_players": player_limits()[0],
            "max_players": player_limits()[1], "config_file": os.path.basename(SETTINGS["config_file"]),
            "rules": SETTINGS.get("rules", {}), "client_version": client_version(),
            "ai_bots": {str(n): b for n, b in ai_bots().items()}}


def client_version():
    """A fingerprint of the web client's files (play/web/, not the pinned vendor/
    libraries). The page carries the one it was served with and reloads itself when the
    server reports another, so an open tab never keeps running an old client."""
    h = hashlib.sha1()
    for root, dirs, files in os.walk(WEB_DIR):
        dirs[:] = sorted(d for d in dirs if d != "vendor")
        for f in sorted(files):
            with open(os.path.join(root, f), "rb") as fh:
                h.update(f.encode() + b"\0" + fh.read())
    return h.hexdigest()[:12]


MAP_FILE = os.path.join(MALI_BA_DIR, "ui", "mali_ba_map.jpg")


def _board_config():
    # The largest game, so player_colors covers every seat of any game.
    cfg = board_config(_game(player_limits()[1]), SETTINGS["config_file"])
    cfg["map_url"] = "/api/map" if os.path.exists(MAP_FILE) else None
    cards = card_files()
    goods = {c[k] for c in cfg["cities"] for k in ("common_good", "rare_good")}
    cfg["card_urls"] = {g: "/api/card/" + urllib.parse.quote(g, safe="") for g in sorted(goods) if g in cards}
    return cfg


# ---- goods card images -------------------------------------------------------------
# The card art lives in the mali_ba repo's assets/ (kept out of git): one square JPEG per
# good, named "Culture - Good.jpg", with "_" for a "/" in the good's name
# ("Wolof - Cassava_peanuts.jpg"). A good without a card has no entry in card_urls, and
# the clients draw a plain card with its name instead.
CARD_SIZES = (128, 256, 512)       # served sizes (pixels square); ?size= picks the nearest
_card_cache = {}


def card_files():
    """{good name (lower case, "/" restored): path} for the card images found."""
    out = {}
    for sub in ("Common (card images)", "Rare (card images)"):
        for path in glob.glob(os.path.join(SETTINGS["cards_dir"], sub, "*.jpg")):
            base = os.path.splitext(os.path.basename(path))[0]
            good = base.split(" - ", 1)[-1].replace("_", "/").strip().lower()
            out[good] = path
    return _Caseless(out)


class _Caseless(dict):
    def __contains__(self, k):
        return dict.__contains__(self, k.lower())

    def __getitem__(self, k):
        return dict.__getitem__(self, k.lower())


@app.get("/api/card/{good:path}")      # :path: "Cassava/peanuts" has a slash
def card(good: str, size: int = 256):
    cards = card_files()
    if good not in cards:
        raise HTTPException(404, f"no card image for {good!r}")
    path = cards[good]
    size = min(CARD_SIZES, key=lambda s: abs(s - size))
    key = (path, os.path.getmtime(path), size)
    if key not in _card_cache:
        try:
            from PIL import Image
            im = Image.open(path).convert("RGB")
            im.thumbnail((size, size), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=88)
            _card_cache[key] = buf.getvalue()
        except ImportError:                       # no Pillow: send the full image
            with open(path, "rb") as f:
                _card_cache[key] = f.read()
    return Response(_card_cache[key], media_type="image/jpeg",
                    headers={"Cache-Control": "max-age=3600"})


@app.get("/api/board")
def board():
    return _board_config()


@app.get("/api/map")
def board_map():
    return FileResponse(MAP_FILE)


@app.get("/api/models")
def models():
    return [{k: m[k] for k in ("id", "mover_relative")} for m in list_models()]


@app.post("/api/games")
async def create_game(req: CreateGame):
    fewest, most, trained = player_limits()
    if not fewest <= len(req.seats) <= most:
        raise HTTPException(400, f"a game has {fewest} to {most} players; got {len(req.seats)} seats")
    n = len(req.seats)
    bot = ai_bots().get(n)
    # A network's input has planes per player, so it only reads games with the player
    # count it was trained for. A network seat without a model is the ini's AI Bot for
    # this player count ([AIBots]); naming a model (the pygame client's D039@100) is for
    # development and is held to the ini's NumPlayers.
    if any(sp.type == "network" and not sp.model for sp in req.seats) and not bot:
        raise HTTPException(400, f"no AI Bot is set for {n}-player games ([AIBots] model_{n}p "
                                 "in the ini); use program bots")
    if n != trained and any(sp.type == "network" and sp.model for sp in req.seats):
        raise HTTPException(400, f"named models play only {trained}-player games; "
                                 "use AI Bot or program bots for other player counts")
    seats = []
    for sp in req.seats:
        if sp.type == "human":
            seats.append({"type": "human", "name": sp.name})
        elif sp.type == "heuristic":
            seats.append({"type": "heuristic", "name": "Program Bot"})
        elif sp.type == "network":
            model = sp.model or bot["model"]
            path, rel = _model_spec(model)
            sims = sp.sims if sp.sims is not None else (DEFAULT_SIMS if sp.model else bot["sims"])
            if not 1 <= sims <= SETTINGS["max_sims"]:
                raise HTTPException(400, f"sims must be 1..{SETTINGS['max_sims']}")
            seats.append({"type": "network", "weights": path, "sims": sims, "mover_relative": rel,
                          # the ini's AI Bot is shown as such (its model as the detail);
                          # a named model (development) keeps the model's name
                          "name": None if sp.model else "AI Bot"})
        else:
            raise HTTPException(400, f"unknown seat type {sp.type!r}")
    loop = asyncio.get_running_loop()
    try:
        # Loading a network takes a few seconds the first time; keep the loop free.
        session = await loop.run_in_executor(
            _bot_pool, lambda: GameSession(SETTINGS["config_file"], seats, seed=req.seed,
                                           game=_game(len(seats))))
    except ValueError as e:
        raise HTTPException(400, str(e))
    gid = _new_game_id()
    g = Game(gid, session, max(0.0, min(req.bot_delay, 10.0)))
    GAMES[gid] = g
    _kick_bots(g)
    return g.summary()


@app.get("/api/games")
def games():
    return [g.summary() for g in sorted(GAMES.values(), key=lambda g: -g.created)]


@app.get("/api/games/{gid}")
def game_view(gid: str):
    g = _get(gid)
    return {"summary": g.summary(), "view": g.session.view(for_seat=-1)}


@app.post("/api/games/{gid}/join")
async def join(gid: str, req: Join):
    g = _get(gid)
    humans = [s["seat"] for s in g.session.seats if s["type"] == "human"]
    seat = req.seat
    if seat is None:
        open_seats = [s for s in humans if s not in g.claimed]
        if not open_seats:
            raise HTTPException(409, "no open human seat")
        seat = open_seats[0]
    if seat not in humans:
        raise HTTPException(400, f"seat {seat} is not a human seat")
    if seat in g.claimed:
        raise HTTPException(409, f"seat {seat} is already taken")
    token = secrets.token_urlsafe(16)
    g.tokens[token] = seat
    g.claimed[seat] = req.name or g.session.seats[seat]["name"]
    g.session.seats[seat]["name"] = g.claimed[seat]
    await _broadcast(g, None)
    return {"game_id": gid, "seat": seat, "token": token}


def _get(gid):
    g = GAMES.get(gid)
    if g is None:
        raise HTTPException(404, "no such game")
    return g


# ---- live play -------------------------------------------------------------------

async def _send(ws, msg):
    try:
        await ws.send_text(json.dumps(msg))
    except Exception:
        pass


async def _broadcast(g, last_move, event=None):
    g.seq += 1
    for ws, seat in list(g.conns.items()):
        msg = {"type": "state", "seq": g.seq, "last_move": last_move,
               "view": g.session.view(for_seat=-1 if seat is None else seat)}
        if event:
            msg["event"] = event        # "complete_turn", "restart_turn", "cancel_payment", ...
        await _send(ws, msg)
    if g.session.is_over() and not g.recorded:
        g.recorded = True
        _record(g)


def _record(g):
    if not SETTINGS["record_dir"]:
        return
    os.makedirs(SETTINGS["record_dir"], exist_ok=True)
    s = g.session
    path = os.path.join(SETTINGS["record_dir"], f"game_{time.strftime('%Y%m%d_%H%M%S')}_{g.id}.json")
    with open(path, "w") as f:
        json.dump({"game_id": g.id, "seed": s.seed, "seats": s.seats, "config_file": s.config_file,
                   "history": s.history, "result": s.result()}, f, indent=1)


def _kick_bots(g):
    if g.bot_task is None or g.bot_task.done():
        g.bot_task = asyncio.create_task(_drive_bots(g))


async def _drive_bots(g):
    loop = asyncio.get_running_loop()
    while True:
        async with g.lock:
            if not g.session.is_bot_turn():
                return
            t0 = time.time()
            rec = await loop.run_in_executor(_bot_pool, g.session.bot_move)
            await _broadcast(g, rec)
        wait = g.bot_delay - (time.time() - t0)
        await asyncio.sleep(max(0.0, wait))


@app.websocket("/ws/{gid}")
async def play(ws: WebSocket, gid: str, token: str | None = None):
    await ws.accept()
    g = GAMES.get(gid)
    if g is None:
        await _send(ws, {"type": "error", "message": "no such game"})
        await ws.close()
        return
    seat = None
    if token is not None:
        if token not in g.tokens:
            await _send(ws, {"type": "error", "message": "unknown seat token"})
            await ws.close()
            return
        seat = g.tokens[token]
    g.conns[ws] = seat
    await _send(ws, {"type": "welcome", "protocol": PROTOCOL, "game_id": gid, "seat": seat, "seq": g.seq,
                     "board_config": _board_config(),
                     "view": g.session.view(for_seat=-1 if seat is None else seat)})
    try:
        while True:
            try:
                msg = json.loads(await ws.receive_text())
            except (ValueError, TypeError):
                await _send(ws, {"type": "error", "message": "messages must be JSON"})
                continue
            kind = msg.get("type")
            if kind == "ping":
                await _send(ws, {"type": "pong"})
            elif kind == "move":
                if seat is None:
                    await _send(ws, {"type": "error", "message": "spectators cannot move"})
                    continue
                async with g.lock:
                    try:
                        rec = g.session.apply(msg.get("action"), seat=seat)
                    except IllegalMove as e:
                        await _send(ws, {"type": "error", "message": str(e)})
                        continue
                    await _broadcast(g, rec)
                _kick_bots(g)
            elif kind == "pay":
                # The goods popup pays for an upgrade or a post in one message.
                if seat is None:
                    await _send(ws, {"type": "error", "message": "spectators cannot move"})
                    continue
                async with g.lock:
                    try:
                        recs = g.session.pay(msg.get("goods"), seat=seat)
                    except IllegalMove as e:
                        await _send(ws, {"type": "error", "message": str(e)})
                        continue
                    await _broadcast(g, recs[-1])
                _kick_bots(g)
            elif kind in ("complete_turn", "restart_turn", "cancel_payment"):
                if seat is None:
                    await _send(ws, {"type": "error", "message": "spectators cannot play"})
                    continue
                async with g.lock:
                    try:
                        getattr(g.session, kind)(seat=seat)
                    except IllegalMove as e:
                        await _send(ws, {"type": "error", "message": str(e)})
                        continue
                    await _broadcast(g, None, event=kind)
                _kick_bots(g)
            elif kind == "end_game":
                # Any seated human may stop the game for everyone (clients ask "are you
                # sure?" first); a spectator may too when every seat is a bot (the
                # session checks). It is saved like a finished game and leaves the list.
                async with g.lock:
                    try:
                        g.session.end_game(seat)
                    except IllegalMove as e:
                        await _send(ws, {"type": "error", "message": str(e)})
                        continue
                    await _broadcast(g, None, event="end_game")
                GAMES.pop(g.id, None)
            elif kind == "view":
                await _send(ws, {"type": "state", "seq": g.seq, "last_move": None,
                                 "view": g.session.view(for_seat=-1 if seat is None else seat)})
            else:
                await _send(ws, {"type": "error", "message": f"unknown message type {kind!r}"})
    except WebSocketDisconnect:
        pass
    finally:
        g.conns.pop(ws, None)


# The web client (step 4) is served from play/web/ when it exists.
if os.path.isdir(WEB_DIR):
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    # The browser must re-check the page and its scripts on every load (a cheap 304 when
    # unchanged), or a plain reload keeps showing an old client after an update.
    # vendor/ holds pinned library versions, which may be cached.
    @app.middleware("http")
    async def no_stale_client(request, call_next):
        response = await call_next(request)
        p = request.url.path
        if p == "/" or (p.startswith("/static/") and not p.startswith("/static/vendor/")):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/")
    def index():
        with open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8") as f:
            page = f.read().replace("%%CLIENT_VERSION%%", client_version())
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


# Human play differs from training only in these ini values (each can be changed with
# --rule KEY=VALUE). block_consecutive_income is a training aid, not a game rule; bots
# stay bound by it anyway, per seat (session.py, set_income_block_seats).
# end_at_max_play_moves: the move limit is for training only, so human games play on
# (max_play_moves still scales the networks' game-progress input).
PLAY_RULES = {"block_consecutive_income": "false", "end_at_max_play_moves": "false"}


def play_config(path, overrides, out_dir, name=None):
    """A copy of the ini with some values replaced, so human play and training share one
    ini. A key that isn't in the file is added to [Rules]. Returns the copy's path
    (out_dir/name; default name: play_ + the ini's name)."""
    lines = open(path).read().splitlines()
    done = set()
    for i, line in enumerate(lines):
        m = re.match(r"\s*([A-Za-z_]\w*)\s*=", line)
        if m and m.group(1) in overrides:
            lines[i] = f"{m.group(1)} = {overrides[m.group(1)]}"
            done.add(m.group(1))
    missing = [f"{k} = {v}" for k, v in overrides.items() if k not in done]
    if missing:
        at = next((i + 1 for i, l in enumerate(lines) if l.strip() == "[Rules]"), None)
        if at is None:
            lines += ["[Rules]"] + missing
        else:
            lines[at:at] = missing
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, name or "play_" + os.path.basename(path))
    with open(out, "w") as f:
        f.write("# Written by play/server.py from " + path + "; edit that file instead.\n")
        f.write("\n".join(lines) + "\n")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="127.0.0.1",
                    help="0.0.0.0 to accept other machines (LAN / Tailscale)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--config_file", default=SETTINGS["config_file"])
    ap.add_argument("--models_dir", default=SETTINGS["models_dir"])
    ap.add_argument("--max_sims", type=int, default=SETTINGS["max_sims"])
    ap.add_argument("--record_dir", default=os.path.join(HERE, "games_played"),
                    help="finished games are saved here as JSON ('' to turn off)")
    ap.add_argument("--cards_dir", default=SETTINGS["cards_dir"],
                    help="the goods card images (Common (card images)/, Rare (card images)/)")
    ap.add_argument("--gpu", action="store_true", help="let TensorFlow use the GPU")
    ap.add_argument("--name", default=None,
                    help="this server's name (letters and digits), shown in the clients and used "
                         "for game ids (<NAME>00001, ...); default: a random three-letter word")
    ap.add_argument("--rule", action="append", default=[], metavar="KEY=VALUE",
                    help="override an ini value for these games (repeatable); by default "
                         + ", ".join(f"{k}={v}" for k, v in PLAY_RULES.items()))
    args = ap.parse_args()
    if args.name is not None and not re.fullmatch(r"[A-Za-z0-9]+", args.name):
        ap.error(f"--name takes letters and digits only, got {args.name!r}")
    SETTINGS["name"] = args.name or random.choice(SERVER_NAMES)
    rules = dict(PLAY_RULES)
    for r in args.rule:
        k, sep, v = r.partition("=")
        if not sep:
            ap.error(f"--rule needs KEY=VALUE, got {r!r}")
        rules[k.strip()] = v.strip()
    config = play_config(os.path.abspath(args.config_file), rules,
                         os.path.join(HERE, "games_played"))
    from mali_ba.engine_check import require_engine_rules
    require_engine_rules(config)
    SETTINGS["rules"] = rules
    SETTINGS.update(config_file=config,
                    models_dir=os.path.abspath(args.models_dir),
                    max_sims=args.max_sims, record_dir=args.record_dir or None,
                    cards_dir=os.path.abspath(args.cards_dir))
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
    import tensorflow as tf
    if not args.gpu:
        tf.config.set_visible_devices([], "GPU")
    import pyspiel
    pyspiel.mali_ba.set_log_level(pyspiel.mali_ba.LogLevel.WARN)
    import uvicorn
    print(f"Mali-Ba server {server_name()} on http://{args.host}:{args.port}  (protocol {PROTOCOL}, "
          f"{len(list_models())} models in {SETTINGS['models_dir']})")
    print(f"rules from {args.config_file}, with " + ", ".join(f"{k} = {v}" for k, v in rules.items()))
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
