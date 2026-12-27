# Mali-Ba game server protocol (version 2)

The game server (`open_spiel/python/games/mali_ba/play/server.py`) runs games of Mali-Ba.
Any seat can be a human or a bot. Humans connect from any front end (the pygame GUI, a
browser, a phone app) on any machine that can reach the server. Bots play on the server.

The C++ engine holds every rule. A front end needs none: it draws the board, shows the
legal moves the server sends, and sends back one of them. The server validates every
move against the engine, so a client with a bug cannot make an illegal move.

## Running the server

From the open_spiel tree, in the `mali_ba` conda env (needs `fastapi` and `uvicorn`):

```
PYTHONPATH=build/python:open_spiel/python/games:. \
    python -m mali_ba.play.server --host 0.0.0.0 --port 8765
```

| Option | Default | Meaning |
|---|---|---|
| `--host` | `127.0.0.1` | `0.0.0.0` accepts other machines (LAN or Tailscale) |
| `--port` | `8765` | |
| `--config_file` | `mali_ba/mali_ba.ini` | game rules (the same ini the training uses) |
| `--models_dir` | the mali_ba directory | where `mali_ba_agent_v*.weights.h5` files are found |
| `--max_sims` | 1600 | the most simulations a seat may ask for |
| `--record_dir` | `play/games_played` | finished games saved as JSON; `''` turns it off |
| `--gpu` | off | let TensorFlow use the GPU (the default leaves it to training) |
| `--rule KEY=VALUE` | `block_consecutive_income=false` | change one ini value for these games (repeatable) |

The server plays by the same ini as training, except for the values in `--rule`. By
default only one differs: `block_consecutive_income` (a training aid that forbids taking
income twice in a row) is off. The server writes the changed copy to
`play/games_played/play_mali_ba.ini`; edit the original, not the copy.

There is no login. Anyone who can reach the port can create and watch games, so expose it
only on networks you trust (the LAN, or Tailscale for remote players).

## Flow

1. `GET /api/models` lists the networks that can fill a seat.
2. `POST /api/games` creates a game. Bot seats start playing right away; play stops at a
   human seat until that human moves.
3. Each human claims a seat with `POST /api/games/{id}/join`, which returns a private
   seat token.
4. The human opens the WebSocket `/ws/{id}?token=TOKEN`. Without a token the connection
   watches the game.
5. On every change the server sends each connection a `state` message. When it is your
   seat's turn, the message's `view.legal_moves` is non-empty; send one with a `move`
   message.
6. A human's turn is several decisions. When the last one passes play on, the turn is
   done (`view.turn.complete`) but the game waits: send `complete_turn` to let the next
   player move. Until then, `restart_turn` puts the game back to the start of the turn,
   as often as you like.
7. When the game ends, `view.result` is set. A human whose move ends the game completes
   that turn first.

A token stays valid for the whole game, so a client that drops can reconnect with it.

## HTTP

All bodies are JSON. Errors return a 4xx status with `{"detail": "..."}`.

`GET /api/info` returns:
```json
{"protocol": 2, "server_name": "DOG", "default_sims": 300, "max_sims": 1600, "num_seats": 3,
 "min_players": 2, "max_players": 3, "config_file": "play_mali_ba.ini", "rules": {"block_consecutive_income": "false"},
 "client_version": "7d65d11413ed", "ai_bots": {"3": {"model": "D042", "sims": 300}}}
```

`server_name` is the server's name in capitals: `--name`, or a three-letter word the
server picks at random from `SERVER_NAMES` in `server.py` when it starts. Game ids are
that name plus a five-digit number the server counts up from 1 (`DOG00001`,
`DOG00002`, ...). A restarted server starts counting again, and may pick another name.

`num_seats` is the ini's `NumPlayers`: the default player count, and the count the
network bots were trained for. A game may have `min_players` (2) to `max_players` (the
ini's `max_players`) seats.

`ai_bots` is the AI Bot for each player count (a string key), from the ini's `[AIBots]`
`model_Np` and `sims_Np`. A count is missing when the ini sets no model for it, or names
one not in `--models_dir` (the server prints a warning); the lobby then offers no AI Bot
for games of that size.

`client_version` fingerprints the web client's files (play/web/, not vendor/). The page
served at `/` carries the version it was served with; the web client reloads itself when
`/api/info` reports another (checked on every connection and in the lobby), so an open
tab never keeps running an old client after an update.

`GET /api/board` returns the board's fixed parts, which a front end needs once:
```json
{"grid_radius": 7, "valid_hexes": [[-5, 0, 5], ...],
 "cities": [{"id": 1, "name": "Agadez", "culture": "Tuareg", "location": [4, -4, 0],
             "common_good": "Iron work", "rare_good": "Silver cross"}, ...],
 "player_colors": ["Red", "Green", "Blue"],
 "meeple_colors": ["solid black", "clear black", ...],
 "post_types": {"1": "post", "2": "center"},
 "map_rect": [-11.214, -7.147, 21.824, 16.034],
 "map_url": "/api/map",
 "regions": [{"id": 1, "name": "Desert West", "color": "#E69F00", "hexes": [[-5, 0, 5], ...]}, ...],
 "regions_source": "engine",
 "route_rules": {"min_centers": 3, "max_centers": 5, "max_shared": 2, "max_routes": -1,
                 "extension": false,
                 "shapes": ["circle", "square", "triangle", "diamond", "star", "hexagon"]},
 "card_urls": {"Camels": "/api/card/Camels", "Cassava/peanuts": "/api/card/Cassava%2Fpeanuts", ...}}
```
`card_urls` maps each good that has a card picture to its image (`GET /api/card/{good}`,
a square JPEG; `?size=` 128, 256 or 512 pixels, default 256). The pictures come from the
mali_ba repo's `assets/Common (card images)/` and `assets/Rare (card images)/` (not in git;
`--cards_dir` points elsewhere), named `Culture - Good.jpg` with `_` for a `/` in the
good's name. A good with no picture is missing from `card_urls`; the clients then draw a
plain card with its name.
Each region's `color` comes from the ini's `[RegionColors]` (`colorN = #RRGGBB` for region
N), else a default colour-blind-safe palette in order.
`route_rules` is what the route chooser checks a route against as it is built, from the
ini's `[Rules]` (each default is the engine's): `min_centers` and `max_centers` (-1 = no
limit) centers in a route, `max_shared` (most centers shared with each of the player's
routes), `max_routes` (`max_active_routes`; -1 = no limit) and `extension`
(`allow_route_extension`); and `shapes`, the markers for a player's routes in the order
they were declared (the ini's `[Display]` `route_shapes`). The engine's offered routes
stay the final word: the clients enable Declare only for one of them.
`regions` comes from the engine (the hexes each region holds, as used in scoring). With
an engine built before the region bindings (19 October 2026) the server reads the same
regions from the ini instead, and `regions_source` is `"ini"`.
`map_rect` places the background map (`GET /api/map`, a JPEG) relative to the hexes:
x, y, width and height, in hex radii from the centre of hex (0,0,0). Screen y points
down, and hexes are flat-topped, so hex (q,r,s) is centred at (1.5 q, √3 (r − s) / 2).
The rectangle reproduces the original visualizer's alignment.
In the board JSON, seats are numbers (0 = the first of `player_colors`), meeples are
indexes into `meeple_colors`, and a trade post's `type` is a key of `post_types`.

`GET /api/models` returns models with the newest first:
```json
[{"id": "D040", "mover_relative": true}, {"id": "D039", "mover_relative": true}, ...]
```

`POST /api/games` takes one seat spec per seat, in seat order:
```json
{"seats": [{"type": "human", "name": "Rob"},
           {"type": "network", "model": "D039", "sims": 300},
           {"type": "heuristic"}],
 "seed": 7,
 "bot_delay": 0.0}
```
- `type` is `human`, `network` or `heuristic` (the lobby's Human, AI Bot and Program
  Bot). A `network` seat without `model` is the AI Bot: the model and sims the ini's
  `[AIBots]` sets for this player count (`model_Np`, `sims_Np`; `ai_bots` in
  `/api/info`), or 400 if it sets none. Naming a `model` (`sims` defaults to 300) is for
  development, such as the pygame client's `D039@100`.
- `seed` (optional) fixes the board layout and token draws.
- `bot_delay` sets the minimum seconds between bot moves (0 to 10), so people can follow
  an all-bot game.
- The number of seats is the game's player count: `min_players` to `max_players` from
  `/api/info`, or 400. A network's input has planes per player, so it reads only games
  with the player count it was trained for: the AI Bot is set per player count, and a
  named model is allowed only when the count equals `num_seats` (400 otherwise). Heuristic and human seats work at any count. The
  server loads other counts from a copy of the ini with `NumPlayers` (and `player_types`)
  changed, written next to `play_mali_ba.ini`.

It returns the game summary (see `GET /api/games`). Creating a game with a model that
isn't loaded yet takes a few seconds.

`GET /api/games` lists the games, newest first:
```json
[{"game_id": "DOG00001", "created": 1792371000.1, "seed": 7,
  "seats": [{"seat": 0, "type": "human", "name": "Rob", "claimed": false}, ...],
  "current_seat": 0, "moves": 12, "over": false, "watchers": 1}]
```

`GET /api/games/{id}` returns `{"summary": ..., "view": ...}`. The view is the spectator
view, so it has no legal moves.

`POST /api/games/{id}/join` takes `{"seat": 0, "name": "Rob"}`. Both fields are
optional: without `seat`, it claims the first open human seat. It returns
`{"game_id": ..., "seat": 0, "token": "..."}`. A seat that is already taken returns 409,
and a bot seat returns 400.

## WebSocket `/ws/{id}?token=TOKEN`

Every message is a JSON object with a `type`.

Messages the client sends:

| Message | Meaning |
|---|---|
| `{"type": "move", "action": 812}` | play a move: its `action` id or its `name` (e.g. `"MancalaDir_2"`) from `legal_moves` |
| `{"type": "complete_turn"}` | your turn is done (`view.turn.complete`): pass play to the next player |
| `{"type": "restart_turn"}` | put the game back to the start of your turn (any time during it, also once it is done) |
| `{"type": "pay", "goods": {"Salt": 2, "Millet": 1}}` | pay for the upgrade or post in `view.choice` (kind `upgrade_payment` or `post_payment`) in one go; checked in full first, so a wrong payment is rejected and changes nothing |
| `{"type": "cancel_payment"}` | take back the upgrade or post being paid for (and any goods paid toward it): the game goes back to just before that move (`view.choice.can_cancel`) |
| `{"type": "end_game"}` | stop the game for everyone, from any human seat, or from a spectator when every seat is a bot (clients should ask "are you sure?" first); no winner, the game is saved and leaves the games list |
| `{"type": "view"}` | ask for the current state again |
| `{"type": "ping"}` | the server answers `{"type": "pong"}` |

Messages the server sends:

| Message | When |
|---|---|
| `{"type": "welcome", "protocol": 2, "game_id", "seat", "seq", "board_config", "view"}` | on connecting; `seat` is `null` for spectators; `board_config` is what `/api/board` returns |
| `{"type": "state", "seq", "last_move", "view"}` | after every move by anyone (after `pay`, `last_move` is the last good paid); after a seat is claimed, and after `complete_turn`, `restart_turn` or `cancel_payment`, `last_move` is `null` and `event` names the command |
| `{"type": "error", "message"}` | a rejected move or a bad message; the game is unchanged |

A move is rejected when it isn't your turn, the game is over, the connection is a
spectator, the move isn't legal now, or your turn is done and waiting for
`complete_turn`. `complete_turn` is rejected while the turn isn't finished.

`seq` numbers the state messages of a game; the highest is the newest. A client with
several connections (one per seat at a hot-seat screen) should show the view with the
highest `seq`, not the longest history: a restarted turn makes the history shorter.

### The view

```json
{"board": {...},
 "phase": "MANCALA_STEP",
 "current_seat": 0,
 "seats": [{"seat": 0, "type": "human", "name": "Rob"}, ...],
 "legal_moves": [{"action": 812, "name": "MancalaDir_2", "kind": "mancala_step",
                  "direction": "southwest", "hex": [0, 1, -1],
                  "label": "Continue the mancala to (0,1,-1)"}, ...],
 "final_round": false,
 "history": [{"n": 41, "seat": 1, "action": 77, "name": "PlaceToken_(3,2,-5)",
              "kind": "place_token", "label": "Place a token on (3,2,-5)", "hex": [3, 2, -5],
              "t": 1792371002.3}, ...],
 "result": null,
 "goods": ["Cassava/peanuts", ...],
 "players": [{"seat": 0, "total": 9, "kinds": 6, "set_points": 44,
              "sets": [{"size": 6, "points": 30}, {"size": 2, "points": 3}, ...],
              "goods": [{"name": "Kora", "kind": "rare", "count": 1, "city": "Sikasso",
                         "culture": "Senoufo", "region": 3, "spend_cost": 19}, ...],
              "regions": {"have": 3, "needed": 5,
                          "list": [{"id": 1, "name": "Desert West", "have": true,
                                    "goods": ["Silver cross"]}, ...]},
              "routes": {"active": 1, "needed": 2}}, ...],
 "turn": {"seat": 0, "moves": 3, "can_restart": true, "complete": false}}
```

- `board` is the engine's own state JSON (`Mali_BaState::Serialize`). Its keys are
  `currentPhase`, `currentPlayerId`, `hexMeeples`, `playerTokens`, `tradePosts`,
  `tradeRoutes`, `commonGoods`, `rareGoods`, `playerPostsSupply`, `midTurnState` (the
  mancala in progress: `mancalaHex`, `mancalaPath`, `meeplesInHand`, `lastActionHex`),
  `history` and `version`. Hexes are cube coordinates `x,y,z` with x+y+z = 0.
- `legal_moves` is non-empty only for the seat to move, on its own connection.
- `players` summarises each seat's goods (`play/goods.py`): the goods held, with the city
  each comes from and, for rare goods, its region id; the sets they make, largest first,
  and their points (the engine's set scoring, common and rare goods together);
  `spend_cost`, the set points that spending one of that good would lose now; rare-good
  regions against the end condition (`needed` is `null` when that condition is off); and
  active routes against `end_game_req_num_routes`.
- `history` holds every decision so far (the clients' recent-moves boxes scroll back
  through it). A restarted turn's decisions are removed from it.
- `turn` is set during a human's turn (otherwise `null`): `moves` made so far this turn,
  `can_restart` (at least one move to undo) and `complete` (the turn is done and waits
  for `complete_turn`; `legal_moves` is then empty and `current_seat` is still this
  seat). Bots' turns pass on without waiting. Each token placement is a turn of its own,
  including the two placements in a row at a serpentine bend.
- `result` is set when the game ends:
  `{"winner": 0 | null, "reason", "returns", "score", "moves"}`. `winner` is `null` when
  the game reached the move cap. `score` is the engine's score breakdown text. A game
  stopped with `end_game` has `ended_early: true`, `ended_by` (the seat; `null` when a
  spectator ended a bots-only game), no winner, `returns` `null`, and the score so far.

### Moves

The engine splits a turn into single decisions. Each legal move carries a `kind`:

| kind | Engine action | Extra fields |
|---|---|---|
| `place_token` | `PlaceToken_(x,y,z)` (set-up) | `hex` |
| `start_mancala` | `StartMancala_(x,y,z)` | `hex` (the token that moves) |
| `mancala_step` | `MancalaDir_k` | `hex` (where the step goes), `direction` |
| `place_post` | `PlacePost` (at the mancala's end hex) | |
| `pay_good` | `PayGood_k` (for a post, or one of an upgrade's common goods) | `good`, `spend_cost` |
| `pay_rare` | `PayRare_k` (an upgrade paid with one rare good) | `good`, `spend_cost` |
| `upgrade` | `UpgradePost_(x,y,z)` | `hex` |
| `declare_route` | `DeclareRoute_k` | `route_index`, `hexes` (the route, in order), `cities` (the cities on it), `replaces` (the index, among the player's active routes in order, of the route it gives up at the route limit or extends; else `null`; the new route takes that route's place) |
| `take_income` | `TakeIncome` | |
| `income_choice` | `IncomeChoice_<center\|post>_(x,y,z)_<rare=…\|common=…>` | `source`, `source_hex`, `gain`, `set_gain` |
| `pass` | `Pass` (decline a post or route, or end a mancala) | |

A front end can highlight `hex` on the board and show `label` as text.

Some moves carry a keyboard shortcut in `key` (one capital letter): `S` for
`start_mancala` (offered in the hex's menu), `P` for `place_post` and `D` for the `pass`
that declines a post. Clients show it after the label, e.g. "Place a trading post here
(P)", and play the move when that key is pressed while the move is on screen. `label`
itself never includes it, so the move history reads as before. The clients' own buttons
add Complete Turn (C), Restart Turn (R) and a hex menu's Cancel (Esc).

A route choice can offer well over 100 options late in a game, so a list alone is hard to
use. Each option's `hexes` come from the engine: the server applies the option to a copy
of the state and reads the new route. A front end can draw an option on the board, or
narrow the list to the routes through hexes the player clicks, as the pygame client does.
History records keep `hex`, `hexes` and `good` when the move had them.

**Goods choices** (needs an engine built with `SetGoodsChoiceSeats`, 20 October 2026).
Human seats choose their own goods; bots never do (they move on a copy of the state where
the engine pays and collects, as in training). Two extra steps can come up in a human's
turn, and `view.choice` says which:
- after `upgrade`, when there is more than one way to pay, phase `UPGRADE_PAYMENT`: one
  `pay_rare`, or `pay_good` three times (cost from the ini).
  `choice = {"kind": "upgrade_payment", "hex", "paid", "cost"}`;
- after `place_post` on a hex with no meeple, phase `OPTIONAL_POST_PAYMENT` (every seat;
  bots pay as before): one `pay_good`.
  `choice = {"kind": "post_payment", "hex", "paid": 0, "cost": 1}`;
- after `take_income`, for each source with more than one outcome (a center on a route:
  one rare good of a connected city or two of their common goods; a center on no route
  or a post with several equally near cities), phase `INCOME_CHOICE`:
  `choice = {"kind": "income", "hex", "left"}`. The goods arrive together after the
  last choice.

A payment's `choice` also has `can_cancel` (true when `cancel_payment` can take back the
move that asked for it). The clients pay through their goods popup and `pay`, which sends
the whole payment at once: an upgrade takes one rare good (only before any common good is
paid) or the common goods still owed (`cost` - `paid`); a post takes one common good.
The `pay_good` / `pay_rare` moves stay legal one at a time too.

`spend_cost` is the set points a payment would lose; `set_gain` what an income option
would add (counting the options already chosen this income); both are also appended to
the `label`. Restart Turn undoes these steps like any other.

## Bots

- **`heuristic`** is the engine's heuristic player. It moves instantly.
- **`network`** uses MCTS guided by a trained network, searched the way `ab_eval`
  evaluates models: PUCT, uct_c 0.5, no Dirichlet noise, heuristic guidance 0, and it
  plays the most-visited move. Models from D029 on search mover-relative. Token
  placement uses the heuristic, because self-play places tokens at random and the
  networks never learned it.

At 300 simulations on the CPU, a decision takes about 0.8 s on average and 2 s at most
(measured while training was running). Bots search one at a time across all games.

## Front ends

**Web** (`play/web/index.html`) is served by the game server itself: open
`http://HOST:8765/` in any browser, including on a phone. The lobby creates games (any
mix of humans, networks and the heuristic) and lists the server's games with Join, Watch
and Resume buttons. Seat tokens are kept in the browser, so reloading the page rejoins
the game. `http://HOST:8765/#g=GAME_ID` is an invite link: it opens the game and offers
the open seats. To play, click a highlighted hex or a move button. The wheel zooms;
right-drag, shift-drag or a touch drag pans. Hovering a move shows it on the board.
Restart Turn and Complete Turn sit under the prompt; Enter also completes a turn.
"End game…" at the bottom of the sidebar stops the game after a confirmation.
Show Regions shades and outlines each hex in its region's colour (a light fill and a
full border inside the hex) and adds a colour key; Highlight City Names brings names in front of the pieces.
Both are remembered per browser. Each player's row in the sidebar shows their set points,
goods and kinds, posts left, one pip per region (filled when they hold a rare good from
it) and routes against the end condition; clicking a row opens a goods drawer over the
board (every good with its city, region and "if spent" cost, the sets, and the regions),
with a tab per player. Esc or × closes it. It sits over the board so the sidebar stays
narrow on tablets. The goods popup (V, or the drawer's Cards button) shows a player's
goods as cards: one stack per good with its count, or with Show sets (S) one row per set
as scoring counts them; Return or Esc closes it. When you must pay (an upgrade, or a post
on a hex with no meeple) it opens by itself, says what is owed and shows a counter
(− n + / held) under each good, with the set points before and after; Accept (Enter)
checks the choice and sends it, Cancel (Esc) takes back the upgrade or post. The pygame
client has the same popup.

**Pygame** (`play/pygame_client.py`) needs only pygame, websockets and the mali_ba package
(`PYTHONPATH=open_spiel/python/games`); it does not need the engine build.
```
python -m mali_ba.play.pygame_client --new human,D039,heuristic           # you vs two bots
python -m mali_ba.play.pygame_client --new human,human,D039@100 --hotseat  # two humans at one screen
python -m mali_ba.play.pygame_client --join GAME_ID --name Alice           # take an open seat
python -m mali_ba.play.pygame_client --watch GAME_ID
python -m mali_ba.play.pygame_client --new D040,D039,heuristic --bot_delay 1
```
Add `--server http://HOST:8765` for a server on another machine. To play, click a
highlighted hex or a move button. The wheel zooms the board and scrolls the move list;
right-drag pans. Restart Turn and Complete Turn (or Enter) sit in the sidebar; "End
game..." in its bottom-right corner stops the game after a confirmation. F fits
the board, R toggles trade routes, H hides the final score.

## Versioning

`protocol` (in `/api/info` and `welcome`) changes when a message changes incompatibly.
New optional fields can be added without a version change, so clients should ignore
fields they don't know.
