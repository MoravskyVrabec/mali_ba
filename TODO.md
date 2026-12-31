# Mali-Ba to-do

## Next run after E001-010: change what the buffer feeds the network (added 2026-12-30)

In the ini since 30 December, 17:56, after E001-010 was stopped; Rob chose 0.98 instead of 0.95
(2,000 bootstrap positions kept) and starting goods 0,1,1. First used by the run after E001-010:

    mcts_buffer_fraction = 0.98
    near_win_pool_fraction = 0.08
    replace_bootstrap_with_mcts = false

- **Why shrink the bootstrap pool (0.80 -> 0.98):** its 20,000 positions are heuristic wins
  from the start of E001 (26 December), played under the old finish rule and starting goods.
  They fill 20% of every batch and are never replaced; each has been used roughly 20 times or
  more (estimated from run lengths). Self-play now wins about 45% of its games before the cap.
- **Why swap the timeout pools (near wins 2% -> 8%, ordinary 8% -> 2%, which is the
  remainder):** 93% of E001-009's timeouts counted as near wins, but that pool holds 1,600
  positions (about 100 games), so each position was used about 0.1 times. Ordinary timeouts
  are rare: each is used about 6 times, and on 30 December about a third of that pool still
  came from E001-008 (old finish rule).
- **Why `replace_bootstrap_with_mcts` stays false:** it only moves positions out of the
  ordinary timeout pool. Wins would never move across, timeouts would grow from about 9% to
  nearly 30% of training, and replacing the pool would take about 57 hours.
- **Untested.** Play the result against E001-010 with `ab_eval.py`.

## Finish rule: test "one last turn each" (added 2026-12-29)

Under `end_game_finish_round = true` seat 3 wins about 95% of the games it ends (nobody
plays after it), seats 1 and 2 about 63% and 75% (E001-008). New engine setting
`end_game_last_turn_each` (default false, takes the place of `end_game_finish_round` when
on): every other player gets exactly one more turn, whichever seat triggered the end.

- **Done 2026-12-29:** desktop engine built; `check_finish_rule.py` passes for all three
  rules. The laptop still needs an rsync and its own build before training with this rule.
- **Add the setting to `mali_ba.ini`** next to `end_game_finish_round` (left out while a run
  was active, because respawned actors re-read the ini).
- **Compare the three rules** with E001-008 in every seat (started 2026-12-29, about 7-8
  hours), then train on the best one. Three setups start with no goods, to show each rule's
  own turn-order effect; `base` (0,1,0, finish the round) ties them to E001-008's games:
  `python seat_balance.py --agent mali_ba_agent_vE001-008.weights.h5 --mover_relative
  --uct_c 0.5 --heuristic_weight 0.06 --games 1000 base "0,0,0/0,0,0"
  "0,0,0/0,0,0;end_game_finish_round=false" "0,0,0/0,0,0;end_game_last_turn_each=true"`
- The rules document stays as it is until a rule is chosen.

## Starting goods: the rules document may need to change (added 2026-12-28)

`mali_ba.ini` now has `starting_common_goods_by_seat = 0,1,0,3,4` (0,1,1 for E001-007): the
third player starts with no common goods instead of 2, to reduce that seat's lead (seats 1 / 2 / 3 took 24 / 29 /
47% of outright natural wins in E001-006). This is a trial. The 0.9E01 rules document was
deliberately left alone and still says 0, 1, 2, "and so on".

- **If the change stays,** update `docs/rules/Mali-ba rules (Mancala-style game)-0.9E01.md`:
  the setup line ("The first player gets zero, the second gets one, the third gets two")
  and the settings table (`starting_common_goods_by_seat`).
- **Decide seats 4 and 5.** They still get 3 and 4, so the count jumps from 0 to 3 in 4-
  and 5-player games.
- **`tools/ai_games.py` sets its own value** (`0,1,2,3,4` for RULESET=0.9E01), which
  overrides the ini. Change it before running the AI study with the new setup.
- **Check the effect** in the next run: wins by seat against E001-006's.

## NEXT STEPS (written 2026-10-20, when the user left)

**Update 2026-12-22:** see `docs/handoffs/HANDOFF-20261222.html`. The board and rules
changed (coast, regions, the n-1 centers limit, a per-seat income block for bots, and a
copy bug that let the income block leak in search), so the next training run starts a
new series. Items 1-3 below still apply; item 4 is done (built and checked).

State: D042 finished. Its head-to-head with D041 was a tie: D042, playing as A, won
169/498 = 0.339 (95% CI 0.299-0.382; 0.333 = equal strength). The match recorded probe
v4 at `/media/robp/UD/Projects/open_spiel/value_probe_set_v4.npz` (10,832 positions,
501 games). D042 on probe v4: top-pick 55.5%, early 41.7% / mid 48.3% / late 70.7%,
calibration -0.044, balanced 55.5%. These figures can't be compared with probe v3's
~76%: the set is different. pyspiel is rebuilt on both machines (goods choices and
region bindings).

1. **Finish the probe comparison.** Run D041 and D036 through probe v4 in the same command:
   `python value_probe.py --agents mali_ba_agent_vD041.weights.h5 mali_ba_agent_vD042.weights.h5 mali_ba_agent_vD036.weights.h5 --positions /media/robp/UD/Projects/open_spiel/value_probe_set_v4.npz`
   D041 and D042 played these games, so they have a home advantage on this set;
   D036's numbers are not directly comparable with theirs.
2. **Optional: D042 vs D036 head-to-head** (`ab_eval.py`), to check for slow drift
   across several runs.
3. **D043.** D042 tied D041, so take the plan in "Value head: search value in the
   target" below: mix the search's root value into the value target (lam = 0.5, ini
   `value_target_search_weight`). Before writing it, check what D042 changed. Halving
   the learning rate at a plateau is the fallback.
4. **Check the new build (game server):**
   - `PYTHONPATH=build/python:open_spiel/python/games:. python -m mali_ba.play.test_goods_choices`
     should end with `ok`;
   - `python -m mali_ba.play.test_goods` should still say the set points match the engine;
   - restart the server: `/api/board` should report `regions_source: "engine"` with 6
     regions of 9, 9, 18, 12, 15 and 19 hexes;
   - a manual game in the web client and in pygame: the upgrade payment and income
     prompts appear, each with its set-point effect, and the bots never stop to choose.
5. **Rules decisions (the user's).** Points vs racing, a cap on routes, a meeple clock,
   and single or 3-4 trade networks. The analysis is in the Claude Doc "Mali-ba: trade
   routes and board pressure"
   (https://claude.ai/code/artifact/c0315932-ab64-4ac6-af6d-b9fb8803f91a).

## FIRST: desktop memory errors (added 2026-10-11)

**Status 2026-10-19: no recurrence.** No machine-check errors in the kernel logs since
2026-10-12, `HardwareCorrupted: 0 kB` (since the reboot of 2026-10-19 18:04), and runs
D021-D041 finished cleanly. The user thinks it was a one-off; kept here to watch. Quick
check: `grep HardwareCorrupted /proc/meminfo` and
`journalctl -k --since YYYY-MM-DD | grep -i "memory corruption"`.

The desktop is reporting uncorrectable RAM errors. On 2026-10-11 the kernel killed
68 Python processes with machine-check exceptions ("MCE: Killing python ... due to
hardware memory corruption fault"), from 16:14 on; most were D020 actors (silently
respawned), then at 19:41 the trainer itself, mid-save. There was an earlier one on
2026-10-09 19:05 (during D016). `/proc/meminfo` showed `HardwareCorrupted: 8 kB`:
the kernel had retired two physical pages. The error records say `UE ... Poison`
(uncorrectable). Until this is fixed any run can lose its trainer, and corruption
the hardware does not catch is possible too.

Steps:

1. **Record the memory configuration:**
   `sudo dmidecode -t memory | grep -E "Locator|Size|Speed|Part Number"`
   (number of modules, rated vs configured speed, part numbers).
2. **Check the BIOS memory settings.** With 4 DDR5 modules on AM5 (7950X3D),
   EXPO/XMP overclocks are a common cause of exactly this. Try EXPO off, or a lower
   speed (e.g. 4800 MT/s), before suspecting a module.
3. **Run MemTest86+** (Ubuntu's boot menu, or a USB stick from memtest.org): at
   least one full pass at the current settings, to confirm the fault, then again
   after any change.
4. **If one module shows errors:** reseat it, retest; test modules one at a time
   to find the bad one; replace it (the kit may be under warranty).
5. **After a fix, watch for recurrence** during the next runs:
   `journalctl -k | grep -iE "MCE|Hardware Error|Memory failure"` and
   `grep HardwareCorrupted /proc/meminfo` (should stay 0 kB after a reboot).
6. Since 2026-10-11 a run stops itself with an error when its trainer dies, rather
   than playing on for hours; resume from the last 2-hour checkpoint (the main
   weights file may be cut off: D020's `_policy` file was 1.5 MB instead of 9.2 MB, and its 19:41
   checkpoint was renamed to replace the main `vD020` files).

## Starting token placement (added 2026-10-07)

Training actors place tokens uniformly at random, and from the run after D010 each
game logs a `SETUP` line. `open_spiel/python/games/mali_ba/analyze_placements.py`
reports seat-adjusted win rates by placement feature.

1. **Find out whether placement matters.** After a few thousand games with SETUP
   lines, run `analyze_placements.py`. If every effect is within about ±2 points,
   random placement is fine and the rest of this item can be dropped.
   - **First result (D011, 6,156 games, 2026-10-07): it matters, modestly.**
     Effects up to ~3-5 points, so a little beyond the ±2 threshold:
     - spreading tokens apart is the main effect: widest spread +2.3, clustered
       -3.2 (outright wins 9.5% vs 6.6%);
     - nearest cities of 3 distinct cultures +0.9, of 2 cultures -2.6 (largely
       the same effect as spread);
     - all three tokens close to cities helps a little (+1.7 vs -3.6);
     - a token right next to Timbuktu is slightly worse (-2.0).
   - **Pooled D011-D013 (18,973 games, 2026-10-08): confirmed**, and every run
     agrees on its own (spread: D011 -3.2/+2.3, D012 -2.8/+2.1, D013 -3.5/+2.0).
2. **Regression done (2026-10-08, in `analyze_placements.py`).** Each feature with
   the others held fixed, seat-adjusted, standard errors clustered by game.
   Effect on winning over the feature's typical range (10th-90th percentile):
   - spread (avg distance between own tokens): **+4.3 pts** (+1.2 per hex, z 7.9);
     the only feature that also raises *outright* wins (+1.7 pts on ~7.7%)
   - average distance to nearest city: **-3.2 pts** (-4.8 per hex, z -5.6)
   - closest token to Timbuktu: **+1.8 pts** (+0.6 per hex, z 3.5), points wins only
   - distinct cultures: +1.4 pts (z 3.0); mostly spread in disguise, no effect on
     outright wins
   - seat P2 still -3.2 vs P0 in the pooled data (D013 alone was nearly even)

   Candidate heuristic score (win-probability points):
   `+1.2*spread - 4.8*avg_city_distance + 0.6*timbuktu_distance + 1.4*cultures`.
   **Built (2026-10-08), off by default:** `placement_mode = heuristic` in the
   ini makes bots sample placements by this score (spread and Timbuktu distance
   capped at 6 and 4, where the data levelled off), with
   `placement_random_fraction = 0.20` of games random as a control group and
   `placement_temperature = 1.0`. Offline, it moves spread 4.9 -> 6.2, city
   distance 1.23 -> 1.03, Timbuktu distance 2.5 -> 3.5, cultures 2.75 -> 2.96, with
   293/300 distinct openings. **Planned as D015's one change**; judge by the
   PLACEMENT MODES table in `analyze_placements.py` (heuristic vs random games, same
   run), seat balance (serpentine order now matters) and a head-to-head vs D014.
   *(Original plan for step 2, kept for context:)*
   **If it matters, fit a placement heuristic from the data.** Add a logistic
   regression to `analyze_placements.py`: win probability from a few placement
   features (distance to Timbuktu, spread, culture diversity, ...), adjusted for
   seat. Its handful of weights become a readable scoring formula. A separate
   neural network is not worth it: a few thousand games can fit a few weights, but
   a network on raw positions would memorise (65,536 layouts).
   - The C++ heuristic already has a placement rule ("near cities in new
     regions", used by heuristic actors); the fitted weights could set it.
3. **Keep randomness if bots start placing deliberately in training.** Sample in
   proportion to the heuristic score, or place fully at random in ~20% of games,
   so the randomised comparison can be re-checked as play improves and the
   network keeps seeing varied openings. Serpentine order only starts to matter
   once placement is deliberate.
4. **Later:** let the search choose placements (reacting to and blocking
   opponents), once the value head is reliable early in the game; today it is
   weakest there (~60% top-pick before move 260).

## Rules document: rare-goods end condition (added 2026-10-07)

**Done 2026-12-25:** rules 0.8D (`docs/rules/`) matches the engine; earlier versions are in `docs/rules/archive/`.

The rules document's Game End section (2a) says the end triggers when a player has
"five different rare goods". The code and training runs use "a rare good from five
different regions" (`end_game_cond_rare_good_each_region = true`,
`end_game_cond_rare_good_num_regions = 5`, `end_game_cond_num_rare_goods = -1`),
which the user prefers. Update the rules document to match.

## Rules document: bring it up to date with the engine (added 2026-12-23)

**Done 2026-12-25:** rules 0.8D (`docs/rules/`) matches the engine; earlier versions are in `docs/rules/archive/`.

`docs/rules/Mali-ba rules (Mancala-style game)-0.8.md` lags behind the game. Update it
(a new version number, 0.9?) so a human player can learn the game from it:
- **Goods list** ("Culture - City: rare good, common good"): Akan's common good says
  "Gold" (the engine: Kente cloth); Kru's rare good says "Canoe" (the engine: Kru boat);
  the Songhai - Timbuktu line (Gold crown, Salt) is missing. The 2026-12-23 name fixes
  (Tuareg, Zarma, Hausa, Camels, Cassava/peanuts, Bronze bracelet) are already in it.
- **Game end:** the rare-goods condition (section above: a rare good from 5 regions,
  not five different rare goods), and call them end-game conditions, as the engine now
  does.
- **Board:** the regions were rebalanced and the coast trimmed to 9 hexes on 2026-12-22
  (HANDOFF-20261222 section 3); describe or draw the new regions and coast.
- **Check** the trading-centers text against the engine (now right: posts unlimited,
  at most n-1 centers on a non-city hex, cities exempt) and anything else that changed
  since 0.8, such as the starting goods by seat and serpentine token placement.
- Keep out what is not a game rule: the bots' income block is a training aid.

## Get the policy learning (added 2026-10-08)

**Status 2026-10-19: largely achieved.** Since uct_c 1.0 -> 0.5, policy-target pruning,
more full searches (0.55) and guidance 0, the targets are sharp (target H ~0.59) and
the policy follows them (gap ~0.22, lowest 0.218 in D041); the models now beat a human
easily. Remaining work is the value head (see "Value head" below). The history below is
kept for reference.

The policy head still learns essentially nothing: probe on 2026-10-08 (D007, D010,
D011, D012) gave top-1 31-34% (no significant differences, inside the untrained
range) and entropy 92.0% -> 93.2% of uniform, i.e. slightly *flatter* over time.
All strength gains so far (D007, D010) came through the value head. The policy
trains on MCTS visit counts, and at uct_c 2.0 those are nearly flat (~90% of
uniform), so there is nothing sharp to learn.

- **2026-10-11 finding:** most of the policy loss was not about move choice.
  Policy loss ~2.78 = target entropy ~1.75 (the search's own indecision, ~91% of
  flat) + a ~1.0 gap, and ~0.67 of that gap was the network putting ~52% of its
  probability on illegal actions (624-way softmax, never masked). The same flaw
  inflated guidance: the heuristic's real share was ~0.38 at setting 0.20, ~0.50
  at 0.30, ~0.55 at ab_eval's 0.35. Fixed in 1411db0: `policy_legal_mask = true`
  (loss over legal moves only), `guidance_blend_normalized = true` with the weight
  at 0.38 (same real share as before). Judge D021 on by the "gap" in analyze_log's
  POLICY FIT section, not the loss.
- **First masked step (smoke test, D020 checkpoint):** gap over legal moves only
  0.11 (target entropy 1.59, CE over legal 1.70). The network already matches its
  targets over the legal moves; **the flatness is in the search targets.** Next
  levers, roughly in order: a better value head (bigger Q differences between
  moves), more simulations on recorded full-search moves, Gumbel-style policy
  targets (prior + searched values instead of visit counts), per-node Q
  normalization (test head to head; lower uct_c was null).
- Guidance results so far (real shares): 0.27 vs 0.50 at play time lost (D017);
  training at ~0.38 vs ~0.50 (D018) did not help by itself.
- **2026-10-12 (D021 done):** the POLICY FIT gap stayed at ~0.09 for the whole
  run and target entropy rose slightly (1.74 -> 1.79). D021 / D020 / D019 were
  even three-way (0.350 / 0.327 / 0.323), and the value probe puts D017-D021 level.
  Legal moves per position: median 5, p90 7; only ~5% have 20+ (mostly route
  decisions). Self-play looked nothing like strong play: D021 games ~465 moves, 70%
  timeouts; greedy 300-sim head-to-heads median 246 moves, 2% timeouts. Every
  self-play move, including 40-sim fast moves, was sampled at temperature 1.0 for
  150 moves, then 0.5, over near-flat visits.
- **D022 (stopped after ~20 min, 2026-10-12):** self-play move selection only. `selfplay_temp_moves = 30`,
  `selfplay_temp_late = 0.25`, `playout_cap_fast_greedy = true` (fast moves play
  the most-visited move). Check: win-condition share and natural game length in
  analyze_log, POLICY FIT target entropy over the run, head-to-head vs D021. Watch
  for lost game variety (value checks worse, near-identical games).
- **D023 (from D021):** D022's move selection **plus rebalanced buffer pools**:
  near-win 0.20, rare goods 0.35, Timbuktu 0.30, timeout 0.15 (was 0.35 / 0.20 /
  0.10 / 0.35). D022's first 326 games: 77% natural wins (49% of games rare goods,
  28% Timbuktu, 23% timeouts), median win 322 moves, 1,222 games/hr. At the old
  shares the timeout pools (70% of every batch) would have stayed mostly D021 data
  for ~16 h, with new timeout positions trained ~5.8x and win positions ~1x.
  train_interval_seconds stays 12 (reuse 2.6x average). Two changes in one run:
  a D023-vs-D021 result can't separate them.
- **Candidates for later runs, one per run:**
  1. **Policy-target pruning (KataGo).** Before recording a target, cut each
     non-best child's visits down to what its PUCT score justifies against the
     best child, removing visits caused by Dirichlet noise and forced exploration.
     Changes recorded targets only, not play. Python only, ~30 lines in the actor.
  2. **First-play urgency (FPU).** OpenSpiel's `puct_value` values unvisited
     children at 0, while the average value is ~-0.47, so the search visits every
     legal move once first. Negligible for the typical 5-7 legal moves; it matters
     for large route decisions (up to 300 candidates). Fix: value an unvisited
     child at its visited siblings' mean Q minus `fpu_reduction` (default off), in
     a small `MCTSBot` subclass in mali_ba (the selection function can't see
     siblings). Add to ab_eval per agent; test with search_sharpness.py and a
     same-network head-to-head before training with it.
  3. **Larger fast budget** (`playout_cap_fast_sims` 40 -> 80): ~7 visits per legal
     move is thin. Costs compute.
  4. **Gumbel-style completed-Q targets.** A bigger change, and with Q spreads of
     0.04-0.08 they would come out nearly flat until the value head improves.
  5. **More simulations on recorded moves.** Costly; at uct_c 2.0 the gain is
     modest (search_sharpness: 89% vs 93% of uniform entropy).
  - Revisit uct_c once the value head is stronger (0.5 and 1.0 vs 2.0 were null
    on D005 and D007, measured with FPU at 0).
  - **2026-10-13 search_sharpness on D023** (120 old-rules probe positions, 300
    sims, normalized blend). Guidance barely changes target sharpness: visit
    entropy 91 / 90 / 90 / 87% of uniform at guidance 0 / 0.10 / 0.38 / 1.0
    (prior 95% for the network, 89% for the heuristic alone). uct_c does, at
    guidance 0.10: 2.0 / 1.0 / 0.5 / 0.25 -> 90 / 86 / 79 / 70%, same best move as
    at 2.0 in 100 / 88 / 74 / 68% of positions; median child Q spread only 0.022.
    Next: same-network head-to-head D023 uct_c 1.0 vs 2.0 at guidance 0.55; if 1.0
    wins or ties, train a run at 1.0.
  - Not recommended: sharpening targets with a temperature (visits^(1/T)). It adds
    no information and amplifies search noise.
- Judge any change by probe entropy/top-1 AND head-to-head (sharper targets can
  just make flat preferences look confident).
- Consider recording a new probe set under the current rules (the v2 set needs
  probe_data/mali_ba_oldrules.ini).

## Seat 2 is getting weaker (added 2026-10-12)

Seat 2's share of self-play wins: D017 30.4%, D019 29.4%, D021 26.0%; of
rare-goods wins 19.5% -> 12.8% -> 8.5% (Timbuktu 29.1% -> 23.6% -> 19.5%). In the
D021/D020/D019 three-way it won 30 of 492 decided games (6%), and every agent was
weak from that seat. Candidate causes: the last seat's starting goods or serpentine
placement backfiring in stronger play; rare goods running out before seat 2 gets
to them; games ending (median 246 moves at 300 sims) before seat 2's advantages
pay off. First checks: analyze_placements.py by seat, per-seat goods over the game
in the eval logs. Re-check after D022, whose self-play is closer to strong play.

**Resolved 2026-10-15 (cause found; see docs/handoffs/HANDOFF-20261016.html):** the
collapse was learned, not structural. Rule changes barely helped (seat 2 at 1-17%
under extra starting goods, 2.3% with finish-the-round + seat 2 moving first); the
heuristic alone gives seat 2 its share; and D028 shown seat-2 positions as player 0
(once per search) won 24% from seat 2 instead of 1.6%. The absolute per-seat
observation and value outputs let the network learn separate play per seat.
Mover-relative training (mover_relative_obs) gives even seats (D030 self-play
33.5 / 32.6 / 33.8%) but D029/D030 lost strength (D030 vs D028: 0.105) because they
started from D028 searched per position. Next: **D031 with the self-play teacher**
(selfplay_teacher_weights = D028, per-search relabel), training from D028's weights
on a fresh buffer. **Update 2026-10-16 evening:** the lost strength was mostly the
per-position search (each node from its own mover's view). Searched one view per
search, D031 is level with D028 (0.362) and D030 scores 0.256 (was 0.105); fixed in
116938a. D032 continues with normal self-play from D031 (teacher off). Then:
- Evaluate D031 mover-relative vs D028 and D030; record value_probe_set_v3.npz from
  one of those games (v2 is biased against mover-relative models).
- If D031 is near D028: teacher off, continue normal self-play from D031.
- Once a seat-neutral network is strong, re-measure seat balance with
  seat_balance.py --mover_relative; only then consider the rule options built for
  this (starting_*_goods_by_seat, end_game_finish_round, main_play_start_seat).

## Smaller items (carried over from the 2026-09-30 list, 2026-10-08)

- **Make the normalized guidance blend the default (added 2026-10-13; not while a
  run is active, actors import training_utils.py live).** `AlphaZeroEvaluator`
  defaults to `blend_normalized=False`, the old blend. Since the masked loss,
  D021+ policies put ~90% of their probability on illegal moves, so any tool that
  builds an evaluator without the option gives the heuristic a much larger real
  share than its weight (0.10 acts like ~0.5). Training and ab_eval pass it;
  search_sharpness.py got `--guidance_blend_normalized` in f9f8444;
  **policy_probe.py still uses the old blend**. Fix: default to normalized, keep the
  old blend as an opt-in for reproducing pre-D021 results; optionally mask the
  network output to legal moves inside the evaluator. policy_probe's entropy also
  needs to be over legal moves only.

- **Trainer busy-waits.** The idle sleep at the end of `trainer_process`'s loop
  only fires when the buffer holds fewer than `batch_size` positions, which never
  happens once training is under way, so the loop polls `get_nowait()` constantly
  and keeps a core busy. One-line fix: sleep briefly whenever nothing was drained.
- **Actor processes can be orphaned.** They are not started with `daemon=True`, so
  if the trainer is killed abruptly they keep running at ~1.2 GB each (44 strays,
  22 GB, were found once). The inference server was fixed; actors were left alone
  because they are respawned deliberately during a run.
- **Value network is 16x smaller than the policy network** (323,592 parameters vs
  5,056,836: a 3-block, 64-filter trunk and a `Dense(64)` head). Noted on
  2026-09-30 as not believed to be a bottleneck. Worth revisiting, since every
  strength gain so far (D007, D010) came through the value head.
  - **Tested 2026-10-08 (offline, by-game split of the saved buffer): not the
    limit.** Bigger value nets overfit faster and generalised worse (held-out
    top-pick: current 54.1%, wider head 53.9%, 6x128 52.0%); all peaked after 1-2
    epochs. The value head is data-limited: the buffer spans only ~4,000 games.
    Revisit size only once the buffer spans far more games. Next experiment:
    `buffer_keep_every = 32` (~8,000 games in the same memory).

## Human play: game server and front ends (DONE 2026-10-18; follow-ups below)

Built (commits d57dd11, 8e38db9, 7be38fb, 23d7063): `play/` package -- GameSession
(any mix of human and bot seats; legal moves described for display; route options carry
their hexes, read from the engine by applying each to a cloned state), heuristic and
network bots (ab_eval's search, 300 sims default), a FastAPI/WebSocket game server
(protocol v1, `docs/design/GAME_SERVER_PROTOCOL.md`), a pygame client and a web client
served by the server. No C++ changes were needed.

Since then (2026-10-18/19): protocol 2 (Restart Turn / Complete Turn; each token
placement is a turn), End Game with confirmation, the ini rule
`block_consecutive_income` (off for human play via the server's PLAY_RULES; built),
a hex menu before upgrades and mancala starts, centers drawn larger, city names behind
the pieces (Highlight City Names), Show Regions. Both clients get every change.

- **Clients, both (2026-12-22, later).** The summary hides only with its Hide button.
  Left-drag moves the board in 3D and 2D web (a click without a drag still clicks);
  arrow keys move it in 2D web and pygame. "Fit & Center (F)" (now also a pygame
  button) returns to the starting view: 3D resets tilt and rotation too. Phase reads
  "game over" at the end. The summary names players as the client does ("Gold D042
  ...") instead of the engine's "Player 2 (Green)". A spectator may end a game whose
  seats are all bots (server checks; result has ended_early, ended_by null).
- **Clients, both (2026-12-22).** Player names start with their colour ("Red D042 (300
  sims)"), named for the colours each client draws: web Red/Blue/Gold/Green/Purple,
  pygame the engine's Red/Green/Blue/Violet/Pink, so they differ for the same seat
  (the engine's score text says "Player 2 (Green)" while the web shows blue - maybe
  unify the palettes some day). Hiding the end-of-game summary leaves an "Open summary
  >>" button. Recent moves scroll back through the whole game (server now sends the
  full history, not the last 200); any new move scrolls back to the newest. 3D city
  names no longer draw over the summary.
- **Board rules change: coast and regions (2026-12-22, mali_ba.ini).** Coast lost
  Dinguiraye's hex and the three hexes north of it (13 -> 9 hexes). Regions rebalanced to 13-14 hexes
  each (were 9-19); cities unchanged on purpose (geographically correct), so Coastal
  Center has 4 cities and four regions 2 - revisit if it unbalances play. Affects
  Timbuktu-to-coast and rare-good-per-region: start a new training series; older
  checkpoints, buffers and probe sets are from the old board.
  Show Regions (all three views) now fills each hex lightly and draws a full border
  inside it in the region's colour (no grey shared edges); 3D borders sit above
  highlights so they never change colour. "Show City Names" renamed "Highlight City Names".
- **Shortcut keys, both clients (2026-12-22).** Complete Turn (C), Restart Turn (R),
  Start a mancala (S, in the hex menu), Place a trading post (P), Don't place a post (D),
  Cancel (Esc). Move keys come from the server (`key` in describe.py, documented in
  GAME_SERVER_PROTOCOL.md); a game key wins over the 3D camera's WASD; pygame's routes
  toggle moved from R to O. Tested headlessly in both clients.
  "Place a trading post?" also opens the hex menu by itself beside the post's hex (same
  choices as the sidebar, plus Cancel; no focus, so Enter can't decline by accident);
  clicking that hex reopens it. Both clients.
  View keys (both clients, anyone): Show Routes (U, on by default), Show Regions (G), Highlight City Names (Y),
  Fit & Center (F), + / - zoom; web 3D also Top (T). pygame's routes key is now U (not R or O).
  3D starting/Fit tilt now 10 degrees from overhead (was 49); server sends no-cache for
  the page and scripts, and the page reloads itself when the client files change
  (client_version in /api/info); board slab lowered and camera
  near plane raised to stop z-fighting stripes.
- **3D table, web only (2026-12-21, phase 1 done).** `play/web/board3d.js` (camera,
  layout, clicks) and `play/web/theme3d.js` (every colour, material and piece shape),
  three.js r160 vendored in `play/web/vendor/`. Camera modelled on Tabletop Simulator:
  right-drag orbit/tilt, wheel zoom to cursor, middle-drag / shift+right-drag / WASD
  pan, Q/E turn, T or the Top button for top-down and back; touch: one finger pans, two
  zoom and turn. A 2D/3D button switches views (kept per browser; 3D by default, 2D if
  WebGL fails). New earthy player colours (terracotta, indigo, ochre, malachite, kola)
  in both web views. Pygame keeps its flat view and old colours by decision; game
  features still go into both clients. Tested headlessly: loads, orbits, toggles,
  clicks place tokens; the hex menu (upgrades, mancala starts) not yet clicked in 3D.
  Since then: meeples lie flat (theme `meeplePose`); the map moved against the grid
  (session.py MAP_RECT, all clients); the pointer carries the meeples in hand during a
  mancala move (next to drop first), then the token, and a hut with a 3D question mark
  at "place a trading post?" (3D only, mouse only; theme `carry`).
  Next: try it on a real GPU and a tablet; phase 2 (look: the user may share a photo of
  the physical prototype), phase 3 (a default view per seat, saved views, a magnifier).

- **Built 2026-10-20:** region bindings (5d65fc7, `games_mali_ba.cc`). Not yet
  checked (Next steps, item 4). Before the build the server read the regions from the ini (`regions_source: "ini"` in
  `/api/board`). Restart the server and check that `/api/board` says
  `regions_source: "engine"` with 6 regions of 9, 9, 18, 12, 15 and 19 hexes.
- **Goods display (done 2026-10-19):** each player's row shows set points, goods,
  region pips and routes; a click opens a goods drawer over the board (sets, each
  good's city/region and "if spent" cost, rare-good regions). `play/goods.py`, checked
  against the engine's set scoring by `play/test_goods.py`.
- **Choosing payments and income (written 2026-10-20; built 2026-10-20, not yet tested:
  `python -m mali_ba.play.test_goods_choices`).** Human seats choose which goods pay
  for an upgrade (1 rare, or 3 common one at a time) and which goods to take as income
  where the rules give a choice, each option labelled with its set-point effect. Engine:
  `SetGoodsChoiceSeats` (a per-state seat list, not an ini switch, so training can't
  turn it on; bots move on a copy with it off), phases UPGRADE_PAYMENT and
  INCOME_CHOICE. Note: the engine's automatic income (bots, training) never takes the
  two common goods the rules allow for a center on a route, and breaks ties between
  equally near cities by taking the first; humans now get the rules' choices.
- The old GUI (`main.py`, `ui/visualizer.py`, `utils/cpp_interface.py`) is untouched:
  its live modes send whole-turn move strings the engine no longer accepts, and its
  rule copies (`ui/visualizer_other.py`) are stale. Replay mode may still work. Decide:
  retire the live modes, or port replay to the new clients (games the server saves to
  `play/games_played/` are JSON with the full move history).
- Placement for network bots uses the heuristic (self-play places tokens at random).
- No login on the server: expose it only on the LAN or Tailscale.
- Ideas: undo for hot-seat games; a replay viewer for saved games; a model's value
  estimate as an optional "who's winning" bar.
- Touch screens (tablets): there is no hover, so route previews and hex hover info
  need a tap equivalent.

## Value head: search value in the target (added 2026-10-19)

The value head has been flat since D039 (probe v3 top-pick ~76%, balanced ~69.6%;
training value error ~0.43 for three runs) and is not overfitting: its targets (one
game's final outcome) are the noisy limit. If D042 ties D041, D043 should mix the
search's root value into the target: (1 - lam) * outcome + lam * search value, for the
player to move only, lam = 0.5, full-search moves only. Work: actors store the root
value; buffer entry + `buffer_format.py` conversion of older saves; ini
`value_target_search_weight` (0 = current behaviour). Measure training value error,
probe v4 (record it in the D042 vs D041 head-to-head, new file name), head-to-head.
Analysis: `docs/notes/VALUE_HEAD_2026-10-19.md`.

## Rules: make points matter (added 2026-10-19; the user is considering)

Both win conditions end the game at once, so points decide only the ~3% of games that
reach the move cap (D040 self-play: rare goods 71%, Timbuktu 26%, move cap 3%). A human
playing for points loses to a race: in the first human game D040 won by Timbuktu to
coast after ~9 mancala turns each. Options, gentlest first:
- `end_game_finish_round = true` (exists): everyone else gets one more turn.
- A win condition becomes a large point bonus that ends the game after the round, so
  points decide every game.
- Raise the bar: minimum route length or regions crossed, centers at both ends, or a
  prerequisite (`end_game_req_num_routes` exists).
- More interaction around Timbuktu (limit posts there; blocking).
Make each an ini switch. A network trained under the old rules underplays new ones:
judge candidate rules from a short fine-tuning run from the current model (win-type
mix, game length, whether points decide), not from games against today's model.

Two related findings (2026-10-19), for the same decision:
- **Routes are declared freely.** The most routes one player declared in a game
  (D040-D042 desktop logs): 34 in a natural end, 26 in a timeout; in 89% of D040's
  natural-end games no player declared more than 8. A per-player route cap (e.g. 4-5)
  would also make routes easy to show on a physical board (route markers by shape on
  the centers).
- **The board never runs low.** `replay_games.py` on D041: natural-end games finish
  with a median 219 of 246 meeples, and options at the start of a turn rise over the
  game (3.7 -> ~6.5). The original idea, time pressure from a shrinking board, does not
  happen. Options: a capture rule (only a commented-out stub in the engine today), a
  visible track of removed meeples that ends the game (~25-35 spaces would end games
  at today's length), fewer starting meeples (not enough by itself), income that costs
  meeples. A meeple clock plus the win conditions turned into point bonuses would let
  points decide every game. `replay_games.py` can test end-condition and scoring
  variants on recorded games (not rules that change which moves are legal); see
  docs/guides/DIAGNOSTIC_TOOLS.md.

## Quick-play option for experienced players (added 2026-10-19)

Both clients now ask before upgrades and mancala starts: a click on such a hex opens a
menu beside it, even when it is the only move there (web 4780bb7, pygame since the
parity commit of 2026-10-19). Add a per-player setting
("quick play"), remembered per browser, under which a hex with exactly one move plays
it on one click, as before. Mancala steps and token placements stay one click either
way. Possible extras: double-click to play a menu's first choice; keyboard shortcuts
(Enter = Complete Turn already exists; R = Restart Turn).

## AI skill levels (added 2026-10-18)

Offer "Level 1-5" opponents instead of model names (raw model/sims stay available).
Each level is a preset of three knobs, fixed for the whole game so a bot doesn't swing
between strong and weak:
- **Model:** the heuristic for the lowest level, then older D checkpoints, then the best
  model. Old models make natural-looking mistakes.
- **Simulations:** fewer = weaker (already per seat, e.g. `D039@50`); strength flattens
  at very low counts, where the bot just follows its network's first instinct.
- **Temperature:** sample moves in proportion to search visits instead of always
  playing the most-visited (0 = greedy, as now). Limit sampling to moves within a margin
  of the best so a weak level never makes absurd blunders (Stockfish "Skill Level" uses
  a similar capped-mistake idea).

Work: temperature sampling in `play/bots.py` NetworkBot; a levels table in the server
(and a level picker in both clients); calibrate the presets with `ab_eval` round-robins
so the steps are evenly spaced (an Elo-style ladder), then check by playing them.
Later options: adjust the level automatically after a few wins or losses; human-like
models trained on saved human games, per rating band (as Lichess's Maia), once there
are enough of them.

## Parked: extra training compute (added 2026-10-08)

Decide only once training is clearly improving (after the policy-learning work).
First trial a rented GPU box (marketplace, a few hours) as a remote worker to
measure games per hour per dollar; then compare with owning a small-form-factor
PC (e.g. business SFF with i7-12700/13700, 32-64 GB, low-profile RTX A2000;
~$650-900 used). Workers need a GPU now (inference server); count physical
cores, not vCPUs. Rule of thumb: owning wins if a worker would run most days for
more than ~4-6 months.
Earlier distributed setups (Google Cloud spot workers and Hetzner Cloud, networked
with Tailscale) are documented in `docs/guides/GCP_SETUP.md` (section 9 = Hetzner)
and `docs/guides/DISTRIBUTED_TRAINING.md`, with scripts in
`open_spiel/python/games/mali_ba/gcp/`. They predate the GPU inference server (July
workers were CPU-only), so refresh them for GPU workers before reuse.
