# Roadmap: rules 0.9E01

Status on 25 December 2026: the design of points 1–3 is decided, and none of it is
coded except the route switches that 0.8D already has. This page lists what 0.9E01
changes, what each change needs in the engine, the clients and training, and what is
still open. The reasoning and measurements behind the decisions are in
[HANDOFF-20261225.html](../handoffs/HANDOFF-20261225.html).

## Starting point

- Tag `rules-0.8D` is the last commit of the D series (`git checkout rules-0.8D`). Its rules
  document, `docs/rules/Mali-ba rules (Mancala-style game)-0.8D.md`, matches what the
  engine plays with the ini's 0.8D values. After this the 0.8D document doesn't change.
- Version names: 0.9E01 is the first E version (there is no plain 0.9E and no 0.9D).
  Later changes are 0.9E02, 0.9E03 and so on, each with its own document and tag
  `rules-0.9E0N`.
- Rule: every new rule is an ini switch whose built-in default keeps 0.8D's rules, so
  D-series logs still replay and D checkpoints still run on the same build. The 0.9E01
  ini turns the new rules on. -1 means "no limit" in every setting. Comments go on
  their own lines in the ini, never after a value.

## Already in 0.8D (switched off there)

| Setting | 0.8D value | Planned 0.9E01 value | Notes |
|---|---|---|---|
| `max_active_routes` | -1 | 4 | at the limit, a new route replaces one the player gives up |
| `allow_route_extension` | false | true | a route containing every center of one of your routes replaces it |
| `max_players` | 3 | 5 | the lobby offers 2 to `max_players` |
| `centers_per_player` | -1 | to decide | |
| `max_centers_per_route` | 5 | to decide (see open question A) | |
| `rank_tie_scoring` | full | full (or share) | longest route and region control |
| `end_game_finish_round` | false | true | a met end condition starts the final round |
| `[AIBots]` `model_Np` | 3p: D042 | per E-series network | no model = no AI Bot for that count |

The clients already have the route chooser's give-up/extend toggle and route radio
buttons, shown only when `max_active_routes` or `allow_route_extension` is on. They
were checked by `check_route_options` and headlessly in both clients against the
engine's offered routes, but not yet in a played game with the switches on.

## Changes for 0.9E01

### 1. End of the game and set scoring (decided 23 December)

- `set_max_kinds = 8`: a set holds at most 8 kinds; the rest start the next set.
- `sets_scored = 2`: only the best 2 sets score.
- `end_game_trigger_bonus = 0`: kept as a setting, set to 0.
- `end_game_finish_round = true` (exists).
- `sets_include_rare` (default true): all 30 types of goods (common and rare) count
  equally when it comes to building sets of goods. False counts common goods only.
- No meeple clock. The winner is always the score leader; end conditions only end the
  game.

Code: engine scoring; the same rules in `play/goods.py` and the web goods popup's
`setPoints` (and pygame's copy), so the set-point previews match. Check script: set
points recomputed in Python against the engine, as `test_goods` does now.

### 2. Traders: meeple removal (decided)

One rule replaces today's post payment (the landing hex's meeple, or a common good),
`remove_meeple_on_upgrade` and `remove_meeple_on_trade_route`:

| Turn | Meeples removed |
|---|---|
| Mancala move | 1 |
| ... and a post placed | +2 |
| Upgrade | 2 |
| ... and a route declared | +2 |

The player chooses each meeple, from the current hex (landing or upgraded) and its
neighbours, any colour, including hexes with other players' tokens. Removed meeples
leave the game. If fewer are there, remove all, with no penalty. Posts no longer cost
a common good, and `mancala_post_requires_meeple` stops applying.

Proposed settings: `meeple_removal = classic | traders` (default classic),
`traders_remove_mancala_end = 1`, `traders_remove_post = 2`,
`traders_remove_upgrade = 2`, `traders_remove_route = 2`.

Code: the engine needs one choice per meeple (up to 7 hexes), probably a new phase or
a sub-step. This changes the action space and possibly the observation, so D networks
can't play it. Clients: click a hex once per meeple, with a counter of how many are
left; both web and pygame. The bots need a simple heuristic choice. Check script for
the counts and the "fewer than asked" case.

Expected effect (D042 log): about 108 of 246 meeples removed per game instead of
about 27; long games run short of meeples, which pushes them to an end.

### 3. At most four routes, and extension (decided; engine done)

- `max_active_routes = 4` and `allow_route_extension = true` in the 0.9E01 ini.
- Giving up a route ends it; its posts and centers stay. An extended route keeps its
  shape marker. Each declaration (new, replacing or extending) costs its +2 meeples
  under the traders rule.
- Route markers, in order: square, star, hexagon, triangle (then circle, diamond),
  from `[Display] route_shapes`. Circle comes late so it isn't mistaken for a player
  token. A physical game has 4 markers per player in these shapes.

### 4. Up to 5 players

- `max_players = 5`. `PlayerColors` needs 5 colours, and the starting goods per seat
  and serpentine token placement need checking at 4 and 5 players.
- The bots are not expected to play well at other player counts. A network reads only
  the player count it was trained for, so `[AIBots]` names a model per count; with
  none, the lobby offers only Human and Program Bot. No warnings about how a bot was
  trained.

### 5. Version bookkeeping

- Set `rules_version = 0.9E01` in both ini files (0.8D's is `0.8D`). The trainer
  writes it on every game's SETUP log line (`rules=0.9E01`).
- Copy the 0.8D document to `Mali-ba rules (Mancala-style game)-0.9E01.md` and write
  in points 1–4.

## Open questions (discuss before coding)

A. **Route length and growth by extension.** Allowing any number of centers in a
   declared route makes the route list grow exponentially (about 524,000 sets for 20
   centers), and only 300 routes can be offered, shortest first. The idea: new routes
   are declared at 3 centers; beyond that, routes grow only by extension, one center
   at a time. The engine then offers only new 3-center routes and the extension of
   each existing route (at most 4), so the cap can go. Rob wants to explore this
   further before deciding (two scoring rules, longest route and region control, are
   affected by unlimited routes).

B. **Main board route drawing (point 6).** The route chooser shows each route as its
   shape on its centers. The main board still draws routes as lines. Decide whether it
   should show the shape markers too (both clients; the 3D view is web-only).

C. **Point 4: three or four separate trade networks.** Not discussed. The 4-route cap
   covers part of it. Revisit after E01 if routes still dominate.

D. **Point 5: re-measure the October numbers** under 0.9E01 once self-play games
   exist (`replay_games.py`, and the drain and routes-per-player counts in the
   handoff).

E. **Bots' input for the new rules.** Whether the networks need a route-shape or
   route-membership layer, and how the meeple-removal choice is encoded. Check when
   coding.

## Order of work

1. Settle open question A (and B if it's quick).
2. Write the 0.9E01 rules document.
3. Code the engine switches (Claude edits, Rob builds), with a check script per rule.
4. Client support in web and pygame, each tested headlessly.
5. Play test games with the 0.9E01 ini in both clients.
6. Commit, tag `rules-0.9E01`, start E-series training: from scratch or from
   heuristic pretraining (to decide then), since D checkpoints won't play the E rules.
