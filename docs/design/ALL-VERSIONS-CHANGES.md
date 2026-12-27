# Changes for all versions

Changes that are not part of any one rules version. They apply to every rules
version from now on, whichever ini is loaded: 0.8D, 0.9E01 and later. Most are in the
game server and its clients. Rules changes belong in the rules documents and the
version roadmaps (such as `ROADMAP-0.9E01.md`), not here.

Each entry says what changed, where, and when. Newest last.

## Display

### Route markers on the main board (2026-12-26)
Every active route has a shape marker at each of its centers. A player's routes take
the shapes in the order they were declared, from the ini's `[Display] route_shapes`
(default square, star, hexagon, triangle, circle, diamond). Routes past the list are
numbered. Each marker is in the owner's colour.

- **Placement:** a small vertical stack on the left side of the center's hex, on a
  white tab. Up to 3 markers per column; more routes start a second column further
  into the hex. Markers are by seat, then route.
  - Web (2D and 3D): lower left, because tokens are upper left and posts on the right.
  - Pygame: upper left, because it draws tokens lower left and posts lower right.
- **Size and spacing**, in hex radii (`MARK` in `play/web/index.html` and
  `play/pygame_client.py`): x -0.64 (web) or -0.62 (pygame), half-size 0.13, step
  0.29. The symbols sit about 1 px apart.
- **With the routes:** the markers show with Show Routes (U), together with the
  route lines. The lines stay for now; they may be dropped later.
- **Route chooser:** keeps its own markers on a tab above each center.
- **Pygame:** the old "Route #N" text labels are gone (`draw_trade_route(...,
  show_label=False)`). The old visualizer still draws them.
- **Known overlap:** a hex's lower-left neighbour draws its post or center square
  at its upper right, next to this hex's stack.

### Who triggered the end of the game (2026-12-26)
The end-of-game summary has a line under the winner: "The end of the game was
triggered by *player*." It is left out when the game had no trigger: the move cap,
the no-legal-moves end, or a game ended early. It's in both clients.

- The session's `result()` has `triggered_by`, from the engine's
  `get_game_end_triggering_player()`.

### Bot seat names (2026-12-26)
In a game, bot seats are named as in the lobby: "AI Bot" (the ini's `[AIBots]` model
for the player count) and "Program Bot".

- The AI Bot's model and sims ("D042 (300 sims)") show in small grey text after its
  name in the player list, while development goes on.
- A model chosen by name (pygame `--new D039@100`) keeps the model's name.
- The session's seats have `detail` for this.

### Meeples left to drop during a mancala move (2026-12-26)
While a mancala move is in progress, a box beside the mancala's hex shows "*n* to
drop" with the meeples still in hand. They are drawn in the order they will be
dropped, and the next one is ringed (the engine drops the last meeple picked up
first). Everyone watching sees it.

- Pygame (`draw_hand`): in the sidebar instead, under "Click a highlighted hex" for
  the player moving and under "Waiting for ..." for everyone else. One line: the
  meeples, then "3 to drop, plus", a circle in the player's colour, and "player
  token" (the token goes down at the end of the move). Meeples that don't fit go on
  rows above the text. With no meeples left it reads "Still to place:" and the token.
- Web 2D view (`drawHand`): beside the mancala's hex. The 3D view already carries the
  meeples on the pointer.

### Pygame city names (2026-12-26)
City names on the pygame board are smaller and no longer bold: 0.55 of the small
font at the current zoom, down from 0.7 (`draw_city_names`). The web views are
unchanged.

### Server names and game ids (2026-12-26)
Each game server has a name, and game ids are built from it.

- `--name NAME` (letters and digits) names the server. Without it the server picks a
  three-letter word at random from a list of 100 (`SERVER_NAMES` in `play/server.py`).
- Game ids are the name in capitals plus a five-digit number that this server
  instance counts up from 1: `DOG00001`, `DOG00002`, ... (they were random strings
  like `URkJ6yb5`). A restarted server starts again from 00001.
- `/api/info` has `server_name`. The web lobby shows "server DOG" by its heading and
  the browser tab reads "Mali-Ba DOG". The pygame window title starts "Mali-Ba DOG".
  The server prints its name when it starts.
