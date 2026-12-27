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
| `max_centers_per_route` | 5 | 6 | decided 26 December |
| `score_longest_routes` | 11,7,4 | 11,7,4 | kept (decided 26 December) |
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
| ... and a route declared | +2 for 3 centers, +3 for 4, +4 for 5, +5 for 6 |

The player chooses each meeple, from the current hex (landing or upgraded) and its
neighbours, any colour, including hexes with other players' tokens. Removed meeples
leave the game. If fewer are there, remove all of them. After a mancala move or a post
that is the end of it (no penalty). After an upgrade or a route, each missing meeple
is paid for in goods (open question F). Posts no longer cost
a common good, and `mancala_post_requires_meeple` stops applying.

Proposed settings: `meeple_removal = classic | traders` (default classic),
`traders_remove_mancala_end = 1`, `traders_remove_post = 2`,
`traders_remove_upgrade = 2`, and `traders_remove_route = 2,3,4,5` (one cost per route
length from `min_hexes_for_trade_route` up; decided 26 December: a route costs one
meeple fewer than its centers).

Code: the engine needs one choice per meeple (up to 7 hexes), probably a new phase or
a sub-step. This changes the action space and possibly the observation, so D networks
can't play it. Clients: click a hex once per meeple, with a counter of how many are
left; both web and pygame. The bots need a simple heuristic choice. Check script for
the counts and the "fewer than asked" case.

Expected effect (D042 log): about 108 of 246 meeples removed per game instead of
about 27; long games run short of meeples, which pushes them to an end.

### 3. At most four routes of up to six centers (decided; engine done)

- `max_active_routes = 4`, `allow_route_extension = true` and
  `max_centers_per_route = 6` in the 0.9E01 ini (decided 26 December, in place of
  growth by extension only).
- Giving up a route ends it; its posts and centers stay. Each declaration (new,
  replacing or extending) costs its meeples under the traders rule, by its length.
- Extending: a player may declare a route that contains every center of one of their
  routes, and more; it replaces that route and keeps its shape marker. The route
  chooser's Extend toggle shows this. No separate rule is needed.
- Longest route: the points stay (`score_longest_routes = 11,7,4`; decided 26
  December). D042's players didn't bunch at the cap (open question A). Re-measure
  with `tools/route_lengths.py` on the first E-series games.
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
- The rules document is `docs/rules/Mali-ba rules (Mancala-style game)-0.9E01.md`
  (draft, 26 December).

## Open questions (discuss before coding)

A. **Longest-route points.** Decided 26 December: a cap of 6 centers and a cost by
   length (section 3; growth by extension only was dropped as confusing for players).
   Decided the same day: keep the longest-route points. D042 route lengths
   (`tools/route_lengths.py`, 22,275 games replayed, 238,065 routes): 59% of routes
   had 3 centers, 37% had 4 and 4% had 5. The 5-center cap was rarely what stopped a
   route: a 5-center route was on offer for only 13% of declarations, and then 28%
   took it. 5-center routes grew late in the game (0% before move 150, 14% after move
   300). Each player's longest route at the end: 3 centers 27%, 4 55%, 5 11%. The
   longest-route points were shared in 48% of games, mostly by players tied at 4.
   So players did not bunch at the cap; they tied below it. Note the route list: at 15 centers the engine
   checks 3,458 sets with a cap of 6 (1,456 with 5), and offers at most 300 routes,
   shortest first; raise that limit for the E series if long routes get cut off.

B. **Main board route drawing (point 6).** Decided 26 December: keep the route lines
   and add the shape markers on each route's centers, as in the route chooser, in both
   clients (the 3D view is web-only).

F. **Too few meeples.** Decided 26 December:
   - A route or upgrade is always allowed. The player removes every meeple there is,
     then pays for each meeple short with 2 common goods or 1 rare good, in any mix.
     A player without enough goods pays all the goods they have, and the route or
     upgrade still stands.
   - This applies to upgrades and routes only. After a mancala move or a post (the
     low-level actions) a shortfall is waived.
   - An upgrade and the route declared with it are one removal (2 + the route's cost),
     so one shortfall is paid.
   - An extension pays for its whole length, like any route.
   - The player chooses the goods (the goods popup, as for upgrade payments, in both
     clients); the bots choose with a simple rule.
   - Proposed settings: `traders_shortfall_common = 2`, `traders_shortfall_rare = 1`
     (goods per missing meeple; 0 = waived) and
     `traders_shortfall_actions = upgrade,route`.

   In D042's
   games the route's required hex and its 6 neighbours held a median of 13–16
   meeples, and the proposed cost would have come up short in 0–8% of routes (8% for
   5-center routes after a mancala move). The traders rule removes about four times
   as many meeples, so shortfalls will be more common late in the game.

C. **Point 4: three or four separate trade networks.** Not discussed. The 4-route cap
   covers part of it. Revisit after E01 if routes still dominate.

D. **Point 5: re-measure the October numbers** under 0.9E01 once self-play games
   exist (`replay_games.py`, and the drain and routes-per-player counts in the
   handoff).

E. **Bots' input for the new rules.** Whether the networks need a route-shape or
   route-membership layer, and how the meeple-removal choice is encoded. Check when
   coding.

## Findings: 0.8D bots playing under the 0.9E01 rules (26 December)

40 games, D042 (trained on 0.8D) at 300 simulations in all three seats, seeds
1000–1039, with the 0.9E01 settings. These show how the rules play with bots that
don't know them. E-series bots may play differently, but the set ceiling (G1) comes
from the settings, whoever plays. Rob's notes from watching AI-only games agreed on
G1–G5 before he saw the numbers.

G1. **Sets top out at 120, so they rarely decide the game.** Two full sets of 8 kinds
    (60 + 60) is the most a player can score from sets. 78 of 120 players scored
    exactly 120, all three players tied there in 19 of 40 games, and 105 of 120 held
    more than 8 kinds. Sets are 46% of the score, but winners got only about 6 points
    more from them than the others, and sets were the winner's biggest lead in only
    6 games. Options: a higher `set_max_kinds`, a third scored set, or points for
    goods past the cap.

G2. **Seat 3 wins most games.** Wins by seat: 1: 4 (10%), 2: 13 (32%), 3: 23 (58%).
    Games are short (median 174 decisions), so the starting goods by seat (0/1/2
    common goods) and the finish-the-round end may count for more than they did in
    0.8D.

G3. **The player who ends the game usually wins:** 31 of 40. End reasons: rare goods
    from 5 regions 21, Timbuktu–coast 19.

G4. **Centers go in cities, and players reuse them.** 587 of 622 centers (94%) are
    in one of the 15 cities, and 1,074 of 1,111 route stops (97%) are cities. 62% of
    the centers on a player's routes at the end are on two or more of that player's
    routes (101 on three, 9 on four).

G5. **Most players stop at three routes or fewer.** At the end 85 of 120 players had
    3 or fewer active routes and 35 (29%) had the maximum of 4. 42 players declared
    4 or more routes over the game; 62 of 389 declarations replaced or extended a
    route. Routes are short: 3 centers 68%, 4 30%, 5 or 6 only 8 routes. The first
    route came at a median 76% of the way through the game.

G6. **The traders rule drains the board.** 46% of the meeples were gone at the end
    (246 to 132). Meeples were removed by mancala moves with their posts 57%, upgrades
    26%, routes 17%. Too few meeples: 17% of routes and 4% of upgrades paid a
    shortfall (2.5 goods on average for a short route).

G7. **Where the scores came from:** sets 46%, posts and centers 20%, region control
    16%, regions crossed 14%, longest route 4%. Region control and regions crossed
    were the winner's biggest lead over the runner-up in 24 of 40 games. Median margin
    16 points; 13 games were won by less than 10.

### The same bots under the 0.8D rules (26 December)

The same 40 seeds, D042 at 300 simulations, with the ini's 0.8D values (38 games
finished when this was written). The starting goods by seat (0/1/2) are the same in
both, so the differences come from the other 0.9E01 changes.

| | 0.8D | 0.9E01 |
|---|---|---|
| Wins by seat 1 / 2 / 3 | 26% / 39% / 34% | 10% / 32% / 58% |
| Ended by rare goods / Timbuktu–coast | 19 / 19 | 21 / 19 |
| The player who ended the game won | 87% | 78% |
| Decisions per game (median) | 170 | 174 |
| Winning margin (median) | 39 points | 16 points |
| Games won by less than 10 points | 5 of 38 | 13 of 40 |
| Share of the score from sets | 68% | 46% |
| Set points per player (median; spread in a game) | 234 (spread 63) | 120, the cap (spread 14) |
| Sets were the winner's biggest lead | 22 of 38 | 6 of 40 |
| Meeples gone at the end | 10% | 46% |
| Active routes per player at the end (mean; most) | 3.6; 12 | 2.7; 4 |
| Route lengths 3 / 4 / 5+ centers | 56% / 40% / 4% | 68% / 30% / 2% |
| Centers in cities | 93% | 94% |
| Centers on 2 or more of the owner's routes | 76% | 62% |
| Rare goods held at the end per player | 21.7 | 10.2 |

H1. **The seat-3 lead is new in 0.9E01.** Under 0.8D the seats are close to even.
    The likeliest cause is `end_game_finish_round = true`: when the end is triggered,
    play goes on to the end of the round, so seat 3 always moves last. D042 never
    trained with that rule, so E-series bots may handle it better. Check it again
    with E bots; if it stays, try the 0.8D end, or a different finish.

H2. **Sets swung from too much to too little.** Under 0.8D sets are two thirds of
    the score and decide most games (22 of 38, with set points up to 1,256). Under
    0.9E01 the cap of 120 flattens them. Something in between may be right: a cap
    above 8 kinds, or a third set.

H3. **0.9E01 games are closer** (median margin 16 against 39 points) but no longer
    than 0.8D games (about 170 decisions in both).

H4. **Centers in cities is not a 0.9E01 effect.** It is 93–94% under both rules, so
    it comes from the board (cities pay more) and not the new rules. Reusing centers
    across routes is less common under 0.9E01 because of the 4-route cap.

H5. **The 4-route cap bites.** Under 0.8D, 30 of 114 players ended with more than 4
    routes (one with 12). Under 0.9E01 routes are also shorter, despite the cap of 6
    centers, since a longer route costs more meeples.

H6. **The traders rule drains the board about 4.5 times as fast** (46% against 10%),
    and players end with half the rare goods (10.2 against 21.7), partly from paying
    shortfalls.

## Order of work

1. Write the 0.9E01 rules document. Draft done 26 December:
   `docs/rules/Mali-ba rules (Mancala-style game)-0.9E01.md`.
2. Code the engine switches (Claude edits, Rob builds), with a check script per rule.
   Done 26 December: `meeple_removal = traders` with the shortfall payments, the
   set switches and `end_game_trigger_bonus`; `check_traders` OK, and the 0.8D
   checks and the game server's goods tests still pass. Seats that choose their own
   goods (humans) pick the meeples and payment goods (phases MeepleRemoval and
   ShortfallPayment); bots use a fixed rule, so training never enters those phases.
3. Client support in web and pygame, each tested headlessly: the meeple and goods
   choices, the route markers on the main board, and the new set rules in
   `play/goods.py` and the goods popups. Done 26 December:
   - Meeple removal: the hexes to pick from are highlighted, one click per meeple,
     and the prompt says how many are left and what they are for.
   - Shortfall: the goods popup opens to pay for the missing meeples (session
     `pay()`), and checks the mix before sending it.
   - Route markers: every player's shapes on a tab above each center (2D and 3D in
     the web client, and in pygame).
   - Sets: `play/goods.py` and both clients' previews follow `set_max_kinds`,
     `sets_scored` and `sets_include_rare`. Show sets lists the goods that don't score.
   - Engine fix found on the way: with `set_max_kinds` the engine stopped after
     max(count) sets, so the goods a full set left out never made a second set (ten
     single goods with a cap of 8 scored 60, not 63). `check_traders` part E checks it;
     it passes on the rebuilt engine.
4. Play test games with the 0.9E01 ini in both clients.
5. Commit, tag `rules-0.9E01`, start E-series training: from scratch or from
   heuristic pretraining (to decide then), since D checkpoints won't play the E rules.
   Decided 26 December: E001 starts from fresh weights with the trainer's
   `--bootstrap_episodes` (heuristic games), a new buffer file, and the 0.9E01 values
   now in `mali_ba.ini` (`rules_version = 0.9E01`). `mcts_buffer_fraction` went from
   1.00 to 0.80: at 1.00 the bootstrap pool holds one position, so bootstrap games were
   thrown away. The input planes are unchanged for E001 (no route-count or
   end-triggered plane yet; open question E).
