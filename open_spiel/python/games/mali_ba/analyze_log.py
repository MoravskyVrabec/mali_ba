#!/usr/bin/env python3
"""Analyze a mali_ba training log and print statistics and trends."""

import os
import re
import sys
import argparse
from collections import defaultdict, Counter
from datetime import datetime


# ── regex patterns ────────────────────────────────────────────────────────────

RE_FINISHED = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] (Heuristic )?(?:Actor|Act) (\d+), (?:Game|Gm) (\d+): '
    r'FINISHED in (\d+) moves\. '
    r'(?:heuristic_weight=[\d.]+\. )?'
    r'Winner: ([^.]+)\. Reason: \'([^\']+)\'\. '
    r'Triggered by: (?:Player|Plyr) ([-\d]+)\. Final Returns: \[([^\]]+)\]'
    r'(?:\.? ?Intermediate Rewards: \[([^\]]+)\], Rewarded Steps: (\d+))?'
)
# Under traders_shortfall_points: the points each player lost for missing meeples.
RE_POINTS_LOST = re.compile(r'Points Lost for Missing Meeples: \[([^\]]+)\]')
RE_RECEIVED = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] LEARNER \((Bootstrap|MCTS)\) RECEIVED GAME '
    r'#(\d+)/(\d+)\. Length: (\d+) moves\. Returns: \[([^\]]+)\]'
)
RE_LOSS = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] Training: Total Loss=([\d.]+) '
    r'\(Policy=([\d.]+), Value=([\d.]+)\)'
)
RE_AUX_LOSS = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] Training: Aux losses: win_type CE=([\d.]+) '
    r'\(acc ([\d.]+), always-majority ([\d.]+)\), moves_left MSE=([\d.]+), rows (\d+)/(\d+)'
)
RE_AUX_ROUTE = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] Training: Aux route: MSE=([\d.]+) '
    r'\(always-mean ([\d.]+)\), mean abs error ([\d.]+) build steps, rows (\d+)/(\d+)'
)
RE_POLICY_FIT = re.compile(
    r'Training: Policy fit: target entropy ([\d.]+), CE over legal moves ([\d.]+) '
    r'\(gap (-?[\d.]+)\), CE over all actions ([\d.]+), probability off the legal moves '
    r'([\d.]+)%, masked loss (on|off), rows (\d+)'
)
RE_PASS_ONLY = re.compile(
    r"MCTS top visits: \['Pass: \d+ visits'\]"
)
RE_LEARNING_RATE = re.compile(r'learning_rate ([0-9.eE+-]+)')
RE_COMPUTE_DEVICE = re.compile(
    r'Trainer: COMPUTE DEVICE = (.+?)\s*$'
)
RE_TRAINER_PROCESSED = re.compile(
    r'Trainer processed (\d+) new experiences'
)
RE_POLICY_ROWS = re.compile(
    r'Training: Policy rows used: (\d+)/(\d+)'
)
RE_BUFFER_STATE = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] Trainer processed \d+ new experiences\. '
    r'Bootstrap: (\d+)\s+MCTS-(?:natural|timeout): (\d+)\s+MCTS-nearwin: (\d+)'
    r'(?:\s+MCTS-raregoods: (\d+))?'
    r'(?:\s+MCTS-timbuktu: (\d+))?'
)
# Logs before 2026-10-01 say "MCTS-natural" for what is now the timeout pool (which
# then also held Timbuktu wins); later logs say "MCTS-timeout" and add "MCTS-timbuktu".
RE_HEURISTIC_GUIDANCE = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] (?:Actor|Act) (\d+), (?:Game|Gm) (\d+): '
    r'heuristic_guidance_weight=([\d.]+)'
)
RE_TRAINER_LOSS = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] Trainer: Training successful, loss = ([\d.]+)'
)
RE_ADAPTIVE_FRACTION = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] Adaptive fraction: .*?mcts_fraction \u2192 ([\d.]+)'
)
RE_TOP_ACTION = re.compile(
    r"MCTS top visits: \['([^:]+): \d+ visits'"
)
RE_EARLY_TERM_REASON = re.compile(
    r'\d{8}-\d{6} \[INFO\] \[Py(?:thon)?:0\] (?:Actor|Act) (\d+), (?:Game|Gm) (\d+), (?:Move|Mv) (\d+): '
    r'Early termination — (.+)\.'
)
RE_EARLY_TERM_DISCARDED = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] (?:Actor|Act) (\d+), (?:Game|Gm) (\d+): '
    r'Discarded after (\d+) moves \(early termination\)\.'
)
RE_NO_KILL_GAME = re.compile(
    r'\d{8}-\d{6} \[INFO\] \[Py(?:thon)?:0\] (?:Actor|Act) (\d+), (?:Game|Gm) (\d+): '
    r'NO-KILL game \(thresh=([\d.]+)\)\.'
)
RE_NO_KILL_WOULD = re.compile(
    r'\d{8}-\d{6} \[INFO\] \[Py(?:thon)?:0\] (?:Actor|Act) (\d+), (?:Game|Gm) (\d+), (?:Move|Mv) (\d+): '
    r'NO-KILL — would have terminated: (.+)\.'
)
RE_OVERSAMPLE_THRESH = re.compile(
    r'Oversampling threshold set to (\d+)|Oversampling disabled'
)
RE_SEARCH_COST = re.compile(
    r'(\d{8}-\d{6}) \[INFO\] \[Py(?:thon)?:0\] (?:Actor|Act) (\d+), (?:Game|Gm) (\d+): SEARCH COST — '
    r'moves=(\d+) \(full=(\d+), fast=(\d+)\) sims=(\d+) '
    r'nn_evals=(\d+) cache_hits=(\d+) hit_rate=([\d.]+)'
)
RE_VALUE_CHECK = re.compile(
    r'\[Py(?:thon)?:\d+\] (?:Actor|Act) (\d+), (?:Game|Gm) (\d+), (?:Move|Mv) (\d+): '
    r'Value check: \[([^\]]+)\] '
    r'\((?:thresh=([-\d.]+)(?:, (?:exempt=(\w+)|(clear winner)))?|monitoring)\)'
)


def parse_time(t):
    return datetime.strptime(t, '%Y%m%d-%H%M%S')


def parse_returns(s):
    results = []
    for x in s.split(','):
        x = x.strip()
        try:
            results.append(float(x))
        except ValueError:
            break  # Stop at first malformed token (log corruption)
    return results if results else [0.0]


# ── main parse ────────────────────────────────────────────────────────────────

def parse_log(path):
    games = []          # list of dicts from FINISHED lines
    received = []       # list of dicts from RECEIVED GAME lines
    losses = []         # (game_num, total, policy, value)
    trainer_losses = [] # (timestamp, loss) from "Training successful" lines
    aux_losses = []     # (ce, acc, majority_acc, moves_mse, rows, batch) per training step
    aux_route = []      # (mse, always_mean_mse, abs_err_steps, rows, batch) per training step
    policy_fit = []     # (target_entropy, ce_legal, gap, ce_all, pct_off_legal, masked, rows) per step
    pass_only_count = 0
    near_win_retained_count = 0
    near_win_bootstrap_count = 0
    top_action_counter = Counter()
    first_time = None
    last_time = None
    last_finished_is_win = None        # carry is_win from FINISHED to next RECEIVED line
    last_finished_actor = None         # carry actor id from FINISHED to next RECEIVED line
    last_finished_inter_rewards = None # carry inter_rewards from FINISHED to next RECEIVED line
    last_finished_rewarded_steps = None
    last_finished_heuristic = False    # last FINISHED came from a heuristic (bootstrap) actor
    last_finished_game_idx = None      # index into games[] of the last FINISHED entry, so the
                                       # subsequent RECEIVED line can correct its is_bootstrap flag
                                       # (MCTS actors using heuristic guidance log "Heuristic Actor"
                                       # just like bootstrap actors, so the RECEIVED phase is the
                                       # authoritative source for bootstrap vs MCTS classification)
    last_buffer_state = None      # most recent trainer buffer pool sizes
    last_adaptive_fraction = None # most recent adaptive mcts_fraction value
    recent_heuristic_guidance = [] # last N heuristic_guidance_weight log lines
    early_terminations = []       # list of dicts for early-terminated games
    _pending_et = {}              # (actor, game_n) -> (move, reason_text)
    value_checks = []             # list of dicts from Value check lines
    no_kill_games = {}            # (actor, game_n) -> list of would-have-terminated events
    oversample_threshold = None   # set from log; None means log predates this feature
    compute_device = None         # trainer GPU/CPU report; None in logs predating it
    learning_rate = None          # from the VALUE TARGET CONFIG line (logged from 2026-10-18)
    experiences_processed = 0     # total unique experiences the trainer ingested
    policy_rows = []              # (recorded_rows, batch_size) per training step;
                                  # absent in logs predating playout cap randomization
    search_costs = []             # per-game search cost from SEARCH COST lines
                                  # (absent in logs predating playout cap randomization)

    max_play_moves = None         # from the game's startup log; sets the time-penalty tiers
    rules_versions = Counter()    # rules=... on SETUP lines (2026-12-26; older logs have none)
    buffer_keep_every = None      # positions kept per game (1 in N); absent before 2026-10-01

    with open(path) as f:
        for line in f:
            if buffer_keep_every is None and 'buffer_keep_every' in line:
                _mk = re.search(r'buffer_keep_every\s*:\s*(\d+)', line)
                if _mk:
                    buffer_keep_every = max(1, int(_mk.group(1)))
            if ' SETUP ' in line and ' rules=' in line:
                _rv = re.search(r' rules=(\S+)', line)
                if _rv:
                    rules_versions[_rv.group(1)] += 1
            if max_play_moves is None and 'max_play_moves:' in line:
                _mm = re.search(r'max_play_moves:\s*(\d+)', line)
                if _mm:
                    max_play_moves = int(_mm.group(1))
            t_match = re.match(r'(\d{8}-\d{6})', line)
            if t_match:
                t = parse_time(t_match.group(1))
                if first_time is None:
                    first_time = t
                last_time = t

            m = RE_FINISHED.search(line)
            if m:
                ts, heuristic_prefix, actor, game_n, moves, winner, reason, trigger, returns_s, \
                    inter_rewards_s, rewarded_steps_s = m.groups()
                returns = parse_returns(returns_s)
                inter_rewards = parse_returns(inter_rewards_s) if inter_rewards_s else None
                rewarded_steps = int(rewarded_steps_s) if rewarded_steps_s else None
                is_win = reason != 'Max game length reached'
                is_bootstrap = heuristic_prefix is not None
                # A heuristic actor's game: "Heuristic Actor" and no heuristic_weight= field
                # (self-play actors always log heuristic_weight=). See RECEIVED below.
                last_finished_heuristic = is_bootstrap and 'heuristic_weight=' not in line
                last_finished_is_win = is_win
                last_finished_actor = int(actor)
                last_finished_inter_rewards = inter_rewards
                last_finished_rewarded_steps = rewarded_steps
                last_finished_game_idx = len(games)
                games.append({
                    'time': parse_time(ts),
                    'actor': int(actor),
                    'game_n': int(game_n),
                    'moves': int(moves),
                    'winner': winner,
                    'reason': reason,
                    'trigger': int(trigger),
                    'returns': returns,
                    'inter_rewards': inter_rewards,
                    'rewarded_steps': rewarded_steps,
                    'is_win': is_win,
                    'is_remote': int(actor) >= 100000,
                    'is_bootstrap': is_bootstrap,
                    'points_lost': (lambda p: parse_returns(p[1]) if p else None)(RE_POINTS_LOST.search(line)),
                })
                continue

            m = RE_SEARCH_COST.search(line)
            if m:
                ts, actor, game_n, moves, full, fast, sims, nn_evals, hits, rate = m.groups()
                search_costs.append({
                    'time':       parse_time(ts),
                    'actor':      int(actor),
                    'game_n':     int(game_n),
                    'moves':      int(moves),
                    'full_moves': int(full),
                    'fast_moves': int(fast),
                    'sims':       int(sims),
                    'nn_evals':   int(nn_evals),
                    'cache_hits': int(hits),
                    'hit_rate':   float(rate),
                    'is_remote':  int(actor) >= 100000,
                })
                continue

            m = RE_RECEIVED.search(line)
            if m:
                ts, phase, game_num, total, length, returns_s = m.groups()
                received.append({
                    'time': parse_time(ts),
                    'phase': phase,
                    'game_num': int(game_num),
                    'total': int(total),
                    'length': int(length),
                    'returns': parse_returns(returns_s),
                    'is_win': last_finished_is_win,
                    'actor': last_finished_actor,
                    'inter_rewards': last_finished_inter_rewards,
                    'rewarded_steps': last_finished_rewarded_steps,
                    # Heuristic games still being played when the bootstrap count was reached
                    # are received in the MCTS phase (and go into the MCTS pools).
                    'late_heuristic': phase != 'Bootstrap' and last_finished_heuristic,
                })
                # Use the RECEIVED phase as the authoritative bootstrap/MCTS classifier.
                # MCTS actors with heuristic guidance log "Heuristic Actor" in their
                # FINISHED lines (same as bootstrap actors), so the prefix alone is
                # unreliable. Correct the preceding FINISHED entry now that we know the phase.
                # Exception (2026-12-26): a game a heuristic actor played (see FINISHED) stays
                # a bootstrap game. In E001-001 the ~425 heuristic games in flight when the
                # bootstrap ended were counted as MCTS games, and their 46% win rate made the
                # network's own games (about 1%) look like a sudden collapse.
                if last_finished_game_idx is not None:
                    games[last_finished_game_idx]['is_bootstrap'] = (
                        phase == 'Bootstrap' or last_finished_heuristic)
                last_finished_game_idx = None
                last_finished_heuristic = False
                last_finished_is_win = None
                last_finished_actor = None
                last_finished_inter_rewards = None
                last_finished_rewarded_steps = None
                continue

            m = RE_LOSS.search(line)
            if m:
                ts, total, policy, value = m.groups()
                game_num = received[-1]['game_num'] if received else 0
                losses.append((game_num, float(total), float(policy), float(value)))
                continue

            m = RE_TRAINER_LOSS.search(line)
            if m:
                ts, loss = m.groups()
                trainer_losses.append((parse_time(ts), float(loss)))
                continue

            if 'Policy fit:' in line:
                m = RE_POLICY_FIT.search(line)
                if m:
                    h, cel, gap, cea, off, masked, rows = m.groups()
                    policy_fit.append((float(h), float(cel), float(gap), float(cea), float(off),
                                       masked == 'on', int(rows)))
                    continue

            if 'Aux route:' in line:
                m = RE_AUX_ROUTE.search(line)
                if m:
                    _, mse, base, mae, rows, bs = m.groups()
                    aux_route.append((float(mse), float(base), float(mae), int(rows), int(bs)))
                    continue

            if 'Aux losses' in line:
                m = RE_AUX_LOSS.search(line)
                if m:
                    _, ce, acc, maj, mse, rows, bs = m.groups()
                    aux_losses.append((float(ce), float(acc), float(maj), float(mse),
                                       int(rows), int(bs)))
                    continue

            if RE_PASS_ONLY.search(line):
                pass_only_count += 1
                continue

            if "Near-win timeout game retained" in line:
                near_win_retained_count += 1
                continue

            if "Near-win bootstrap timeout game retained" in line:
                near_win_bootstrap_count += 1
                continue

            m = RE_TOP_ACTION.search(line)
            if m:
                top_action_counter[m.group(1)] += 1
                continue

            m = RE_COMPUTE_DEVICE.search(line)
            if m:
                compute_device = m.group(1).strip()
                continue

            if learning_rate is None and 'VALUE TARGET CONFIG' in line:
                m = RE_LEARNING_RATE.search(line)
                if m:
                    learning_rate = m.group(1)

            m = RE_POLICY_ROWS.search(line)
            if m:
                policy_rows.append((int(m.group(1)), int(m.group(2))))
                continue

            m = RE_BUFFER_STATE.search(line)
            if m:
                _mp = RE_TRAINER_PROCESSED.search(line)
                if _mp:
                    experiences_processed += int(_mp.group(1))
                last_buffer_state = {
                    'time': parse_time(m.group(1)),
                    'bootstrap': int(m.group(2)),
                    'mcts_timeout': int(m.group(3)),
                    'mcts_nearwin': int(m.group(4)),
                    'mcts_raregoods': int(m.group(5)) if m.group(5) else None,
                    'mcts_timbuktu': int(m.group(6)) if m.group(6) else None,
                    'old_labels': 'MCTS-natural' in line,
                }
                continue

            m = RE_HEURISTIC_GUIDANCE.search(line)
            if m:
                recent_heuristic_guidance.append({
                    'time': parse_time(m.group(1)),
                    'actor': int(m.group(2)),
                    'game': int(m.group(3)),
                    'weight': float(m.group(4)),
                })
                if len(recent_heuristic_guidance) > 10:
                    recent_heuristic_guidance.pop(0)
                continue

            m = RE_ADAPTIVE_FRACTION.search(line)
            if m:
                last_adaptive_fraction = float(m.group(2))
                continue

            m = RE_OVERSAMPLE_THRESH.search(line)
            if m:
                oversample_threshold = int(m.group(1)) if m.group(1) else 0
                continue

            m = RE_NO_KILL_GAME.search(line)
            if m:
                key = (int(m.group(1)), int(m.group(2)))
                no_kill_games.setdefault(key, [])
                continue

            m = RE_NO_KILL_WOULD.search(line)
            if m:
                key = (int(m.group(1)), int(m.group(2)))
                no_kill_games.setdefault(key, []).append({
                    'move':   int(m.group(3)),
                    'reason': m.group(4),
                })
                continue

            m = RE_EARLY_TERM_REASON.search(line)
            if m:
                actor, game_n, move, reason = m.group(1), m.group(2), m.group(3), m.group(4)
                _pending_et[(int(actor), int(game_n))] = (int(move), reason)
                continue

            m = RE_EARLY_TERM_DISCARDED.search(line)
            if m:
                ts, actor, game_n, move = m.group(1), m.group(2), m.group(3), m.group(4)
                key = (int(actor), int(game_n))
                reason_move, reason_text = _pending_et.pop(key, (int(move), 'unknown'))
                early_terminations.append({
                    'time': parse_time(ts),
                    'actor': int(actor),
                    'game_n': int(game_n),
                    'move': reason_move,
                    'reason': reason_text,
                })
                continue

            m = RE_VALUE_CHECK.search(line)
            if m:
                vals = [float(v.strip().strip("'")) for v in m.group(4).split(',')]
                # group(6): new format "exempt=<word>" → captures the word
                # group(7): old format "clear winner" → normalize to "clear_winner"
                exempt = m.group(6) or ('clear_winner' if m.group(7) else None)
                value_checks.append({
                    'actor':  int(m.group(1)),
                    'game_n': int(m.group(2)),
                    'move':   int(m.group(3)),
                    'p0': vals[0] if len(vals) > 0 else None,
                    'p1': vals[1] if len(vals) > 1 else None,
                    'p2': vals[2] if len(vals) > 2 else None,
                    'thresh': float(m.group(5)) if m.group(5) else None,
                    'exempt': exempt,
                })
                continue

    return {
        'games': games,
        'received': received,
        'losses': losses,
        'pass_only_count': pass_only_count,
        'near_win_retained_count': near_win_retained_count,
        'near_win_bootstrap_count': near_win_bootstrap_count,
        'top_action_counter': top_action_counter,
        'first_time': first_time,
        'last_time': last_time,
        'max_play_moves': max_play_moves or 420,
        'rules_versions': rules_versions,
        'buffer_keep_every': buffer_keep_every or 1,
        'last_buffer_state': last_buffer_state,
        'last_adaptive_fraction': last_adaptive_fraction,
        'recent_heuristic_guidance': recent_heuristic_guidance,
        'early_terminations': early_terminations,
        'trainer_losses': trainer_losses,
        'aux_losses': aux_losses,
        'aux_route': aux_route,
        'policy_fit': policy_fit,
        'value_checks': value_checks,
        'no_kill_games': no_kill_games,
        'oversample_threshold': oversample_threshold,
        'search_costs': search_costs,
        'compute_device': compute_device,
        'learning_rate': learning_rate,
        'experiences_processed': experiences_processed,
        'policy_rows': policy_rows,
    }


# ── display helpers ───────────────────────────────────────────────────────────

def bar(value, max_value, width=30):
    filled = int(round(value / max_value * width)) if max_value > 0 else 0
    filled = max(0, min(width, filled))
    return '█' * filled + '░' * (width - filled)


def pct(n, d):
    return f'{100*n/d:.1f}%' if d > 0 else 'n/a'


def num_width(*values, minimum=4):
    """Print width for numbers up to max(values): at least `minimum` digits, more for
    runs past 9,999 games or training steps, so ranges stay in columns."""
    vals = [abs(int(v)) for v in values if v is not None]
    return max(minimum, len(str(max(vals)))) if vals else minimum


def _winner_of(g):
    """Player with the highest return (-1 if none)."""
    r = g.get('returns') or []
    return r.index(max(r)) if r else -1


# Win-reason tables (2026-12-26): per player, who ended the game and who won it. They
# were one set of columns, labelled P0..., that counted the player who ended the game;
# with end_game_finish_round the two differ more often.
def _player_cols(n):
    return ('  ended by' + ''.join(f' {f"P{p}":>5}' for p in range(n)) +
            '  won by' + ''.join(f' {f"P{p}":>5}' for p in range(n)))


# Width of the "Win reason" column; the reasons are shown without the engine's
# trailing " end-game condition" (see _short_reason).
REASON_W = 28


def _short_reason(reason):
    return reason.replace(' end-game condition', '')


def _player_rule(n):
    return '  ' + '─' * (8 + 6 * n) + '  ' + '─' * (6 + 6 * n)


def _player_counts(trig, won, n):
    return ('  ' + ' ' * 8 + ''.join(f' {trig.get(p, 0):5d}' for p in range(n)) +
            '  ' + ' ' * 6 + ''.join(f' {won.get(p, 0):5d}' for p in range(n)))


def section(title):
    print(f'\n{"─" * 60}')
    print(f'  {title}')
    print(f'{"─" * 60}')


# ── value head trajectory ─────────────────────────────────────────────────────

def print_value_trajectory(mcts_games, value_checks):
    """Average winner value at each 20-move checkpoint, split by win condition."""
    if not value_checks:
        return

    section('VALUE HEAD TRAJECTORY (by game outcome)')

    game_lookup = {(g['actor'], g['game_n']): g for g in mcts_games}

    # Accumulate per-move winner values for each category
    cat_moves = {'timbuktu': defaultdict(list),
                 'rare':     defaultdict(list),
                 'timeout':  defaultdict(list)}
    cat_counts = {'timbuktu': 0, 'rare': 0, 'timeout': 0}
    cat_returns = {'timbuktu': [], 'rare': [], 'timeout': []}

    # Group checks by game first so we can look up the outcome once per game
    game_checks = defaultdict(list)
    for vc in value_checks:
        game_checks[(vc['actor'], vc['game_n'])].append(vc)

    for key, checks in game_checks.items():
        g = game_lookup.get(key)
        if g is None:
            continue
        returns = g.get('returns', [])
        widx = returns.index(max(returns)) if returns else -1

        if g['is_win'] and 'Timbuktu' in g.get('reason', ''):
            cat = 'timbuktu'
        elif g['is_win']:
            cat = 'rare'
        else:
            cat = 'timeout'
        cat_counts[cat] += 1
        if returns:
            cat_returns[cat].append(max(returns))

        for vc in checks:
            pvals = [vc.get('p0'), vc.get('p1'), vc.get('p2')]
            pvals = [v for v in pvals if v is not None]
            if not pvals:
                continue
            if 0 <= widx < 3:
                wval = [vc.get('p0'), vc.get('p1'), vc.get('p2')][widx]
                if wval is not None:
                    cat_moves[cat][vc['move']].append(wval)

    all_moves = sorted(set(
        m for d in cat_moves.values() for m in d
    ))
    if not all_moves:
        print('  No value check data available yet.')
        return

    n_t = cat_counts['timbuktu']
    n_r = cat_counts['rare']
    n_o = cat_counts['timeout']
    def mean_ret(cat):
        vals = cat_returns[cat]
        return f'{sum(vals)/len(vals):+.2f}' if vals else '  n/a'

    print(f'  Value the net assigned to the player who finished with the BEST return,')
    print(f'  averaged over games, at each 20-move checkpoint. Same rule for all three')
    print(f'  columns, so they are directly comparable.')
    print(f'  Games with checks: Timbuktu={n_t}  Rare goods={n_r}  Timeout={n_o}')
    print(f'  Actual mean best return: Timbuktu={mean_ret("timbuktu")}  '
          f'Rare goods={mean_ret("rare")}  Timeout={mean_ret("timeout")}')
    print(f'  (compare each column against its own actual return above -- the value')
    print(f'   target late in a game approaches it, so a large gap near the last')
    print(f'   checkpoints is miscalibration, not discounting)')
    print()
    print(f'  {"Move":>5}  {"Timbuktu":>14}  {"Rare goods":>14}  {"Timeout":>14}')
    print(f'  {"─"*5}  {"─"*14}  {"─"*14}  {"─"*14}')

    def cell(d, move):
        vals = d.get(move, [])
        if not vals:
            return f'{"---":>14}'
        return f'{sum(vals)/len(vals):+.3f} (n={len(vals):2d})'

    for move in all_moves:
        print(f'  {move:>5}  {cell(cat_moves["timbuktu"], move):>14}'
              f'  {cell(cat_moves["rare"], move):>14}'
              f'  {cell(cat_moves["timeout"], move):>14}')


# ── trigger vs winner ─────────────────────────────────────────────────────────

def print_sample_reuse(data, batch_size_arg=None):
    """How hard each generated experience is worked: gradient steps vs unique data.

    Sample reuse = (gradient steps x batch size) / unique experiences. AlphaZero-style
    runs typically sit around 4-8x; far below that wastes self-play compute, far above
    risks overfitting a stale buffer.

    Also reports whether the training cadence is timer-bound or data-bound. The trainer
    fires on `experiences_processed > batch_size // 2 OR elapsed >= train_interval_seconds`,
    so when experiences per step is well under half the batch size, the timer is setting
    the pace and reuse will fall automatically as self-play gets faster.
    """
    steps = len(data.get('trainer_losses', []))
    total = data.get('experiences_processed', 0)
    if steps == 0 or total == 0:
        return

    section('SAMPLE REUSE / TRAINING CADENCE')

    device = data.get('compute_device')
    if device:
        if device.upper().startswith('CPU'):
            # Split the actionable remedy onto its own line rather than echoing the
            # whole warning, which is long.
            print(f'  Trainer device            : CPU ONLY  <-- gradient steps are far more')
            print(f'                              expensive than they need to be')
            _fix = device.split('pip install', 1)
            if len(_fix) > 1:
                print(f"    → install CUDA wheels: pip install{_fix[1]}")
        else:
            print(f'  Trainer device            : {device}')
    else:
        print(f'  Trainer device            : not reported (log predates device logging)')
    lr = data.get('learning_rate')
    print(f'  Learning rate             : '
          + (f'{lr} (Adam, constant)' if lr else 'not logged (runs before 2026-10-18; see the run command)'))

    # Batch size: newer logs state it directly ("Policy rows used: N/M"); older ones
    # do not, so fall back to --batch-size. Reuse scales linearly with it, so say which.
    policy_rows = data.get('policy_rows', [])
    if policy_rows:
        batch = max(b for _, b in policy_rows)
        batch_src = 'detected from log'
    elif batch_size_arg:
        batch = batch_size_arg
        batch_src = 'from --batch-size'
    else:
        batch = 128
        batch_src = 'assumed default; pass --batch-size to correct'

    drawn = steps * batch
    print(f'  Unique experiences        : {total:,}')
    print(f'  Gradient steps            : {steps:,}')
    print(f'  Batch size                : {batch}  ({batch_src})')
    print(f'  Samples drawn             : {drawn:,}')
    print(f'  Sample reuse              : {drawn/total:.2f}x  '
          f'(each experience trained on this many times)')

    per_step = total / steps
    print(f'  Experiences / grad step   : {per_step:,.1f}')

    # Which branch of the training gate is actually firing.
    if per_step < batch / 2:
        print(f'  Training cadence          : TIMER-bound  '
              f'({per_step:,.1f} new experiences per step is below the '
              f'{batch//2} threshold, so train_interval_seconds sets the pace)')
        print(f'    → as self-play gets faster, reuse drops rather than steps rising.')
        if total < 10000:
            print(f'      Early in a run reuse reads high: steps start at once, games finish later.')
        elif drawn / total < 2.5:
            print(f'      Reuse is low: a lower train_interval_seconds gives more gradient steps.')
        elif drawn / total > 5:
            print(f'      Reuse is high (D008 got weaker at 5.5x): consider a higher '
                  f'train_interval_seconds.')
    else:
        print(f'  Training cadence          : DATA-bound  '
              f'(new experiences exceed the {batch//2} threshold, '
              f'so training keeps up with generation)')

    first, last = data.get('first_time'), data.get('last_time')
    if first and last:
        hours = (last - first).total_seconds() / 3600
        if hours > 0:
            print(f'  Gradient steps / hour     : {steps/hours:,.0f}')
            print(f'  Experiences / hour        : {total/hours:,.0f}')

    # With playout cap on, only recorded-policy rows train the policy head, so the
    # policy head sees materially less reuse than the value head.
    if policy_rows:
        rec = sum(r for r, _ in policy_rows)
        tot_rows = sum(b for _, b in policy_rows)
        if rec < tot_rows:
            print(f'  Policy rows per batch     : {rec/len(policy_rows):.1f} of {batch} avg '
                  f'({pct(rec, tot_rows)})')
            print(f'    → playout cap is active. Reuse above applies to the value head; '
                  f'the policy')
            print(f'      head sees the same {drawn/total:.2f}x ratio (its rows are a uniform '
                  f'subsample)')
            print(f'      but an effective batch of {rec/len(policy_rows):.0f}, so its '
                  f'gradients are noisier per step.')


def print_search_cost(search_costs, window=25):
    """Self-play search cost per game: simulations, NN evaluations, cache effectiveness.

    Fed by the SEARCH COST line each actor logs at the end of a game. Absent from
    logs predating playout cap randomization, in which case this section is skipped.
    """
    if not search_costs:
        return

    section('SELF-PLAY SEARCH COST')

    n = len(search_costs)
    tot_moves = sum(c['moves'] for c in search_costs)
    tot_full  = sum(c['full_moves'] for c in search_costs)
    tot_fast  = sum(c['fast_moves'] for c in search_costs)
    tot_sims  = sum(c['sims'] for c in search_costs)
    tot_nn    = sum(c['nn_evals'] for c in search_costs)
    tot_hits  = sum(c['cache_hits'] for c in search_costs)

    print(f'  Games with cost data      : {n}')
    print(f'  Simulations per game      : {tot_sims/n:,.0f} avg')
    if tot_moves > 0:
        print(f'  Simulations per move      : {tot_sims/tot_moves:,.1f} avg')
    print(f'  NN evaluations per game   : {tot_nn/n:,.0f} avg')

    # Cache effectiveness: how many evaluator calls were served without a forward pass.
    lookups = tot_nn + tot_hits
    if lookups > 0:
        print(f'  Evaluator cache hit rate  : {pct(tot_hits, lookups)}  '
              f'({tot_hits:,} hits / {lookups:,} lookups)')
        if tot_nn > 0:
            print(f'  Forward passes saved      : {tot_hits:,}  '
                  f'({lookups/tot_nn:.2f}x fewer than uncached)')

    # Playout cap split. With the cap off every move is "full", which is how you
    # tell from the log alone whether the cap is actually active on the workers.
    if tot_moves > 0:
        if tot_fast == 0:
            print(f'  Playout cap               : OFF (all {tot_full:,} moves full-search)')
        else:
            print(f'  Playout cap               : ON  — full {pct(tot_full, tot_moves)}, '
                  f'fast {pct(tot_fast, tot_moves)}')
            print(f'  Policy targets per game   : {tot_full/n:,.0f} of {tot_moves/n:,.0f} moves')
            print(f'    (value targets come from every move, so the value head still '
                  f'sees all {tot_moves/n:,.0f})')

    # Cost trend: first vs last quarter. Sims/game climbs when games get longer,
    # which is the usual reason throughput sags mid-run.
    if n >= 8:
        q = max(2, n // 4)
        first, last = search_costs[:q], search_costs[-q:]
        f_sims = sum(c['sims'] for c in first) / len(first)
        l_sims = sum(c['sims'] for c in last) / len(last)
        f_mv = sum(c['moves'] for c in first) / len(first)
        l_mv = sum(c['moves'] for c in last) / len(last)
        f_hr = sum(c['hit_rate'] for c in first) / len(first)
        l_hr = sum(c['hit_rate'] for c in last) / len(last)
        arrow = '↑' if l_sims > f_sims else ('↓' if l_sims < f_sims else '=')
        _label = f'Trend (first {q} → last {q})'
        print(f'  {_label:<26}: '
              f'sims/game {f_sims:,.0f} → {l_sims:,.0f} {arrow}  |  '
              f'moves {f_mv:.0f} → {l_mv:.0f}  |  '
              f'hit rate {f_hr:.3f} → {l_hr:.3f}')

    # Remote vs local, so a slow worker fleet is visible here too.
    remote = [c for c in search_costs if c['is_remote']]
    local  = [c for c in search_costs if not c['is_remote']]
    if remote and local:
        cw = num_width(len(local), len(remote))
        print(f'  Local  : {len(local):{cw}d} games, {sum(c["sims"] for c in local)/len(local):,.0f} sims/game, '
              f'hit rate {sum(c["hit_rate"] for c in local)/len(local):.3f}')
        print(f'  Remote : {len(remote):{cw}d} games, {sum(c["sims"] for c in remote)/len(remote):,.0f} sims/game, '
              f'hit rate {sum(c["hit_rate"] for c in remote)/len(remote):.3f}')


def print_points_lost(mcts_games):
    """Points paid for missing meeples (traders_shortfall_points), from the FINISHED lines,
    so for every game, the laptop's included. --game-stats has more detail."""
    games = [g for g in mcts_games if g.get('points_lost')]
    if not games:
        return
    section('POINTS PAID FOR MISSING MEEPLES')

    def mean(x):
        return sum(x) / len(x) if x else 0.0

    def line(label, gs):
        if not gs:
            return
        every = [v for g in gs for v in g['points_lost']]
        won = [g for g in gs if g['is_win'] and max(g.get('returns') or [0]) >= 1.0]   # not ties
        top = [g['returns'].index(max(g['returns'])) for g in won]
        split = (f"{mean([g['points_lost'][w] for g, w in zip(won, top)]):6.1f} / "
                 f"{mean([v for g, w in zip(won, top) for i, v in enumerate(g['points_lost']) if i != w]):.1f}"
                 if won else '-')
        print(f'  {label:<24} {len(gs):6d}  {mean(every):10.1f}  {split:>15}  '
              f"{pct(sum(not any(g['points_lost']) for g in gs), len(gs)):>9}  "
              f"{max(every):5.0f}")

    print(f'  {"":<24} {"games":>6}  {"per player":>10}  {"winner / others":>15}  {"nobody":>9}  {"most":>5}')
    wins = [g for g in games if g['is_win']]
    line('Ended naturally', wins)
    line('  by Timbuktu', [g for g in wins if 'Timbuktu' in g.get('reason', '')])
    line('  by rare goods', [g for g in wins if 'Rare' in g.get('reason', '')])
    line('Stopped at the move limit', [g for g in games if not g['is_win']])
    if len(wins) >= 30:
        print('  Over the run (natural endings, in thirds) -- falling = learning to avoid it:')
        for k, name in enumerate(('first third', 'middle third', 'last third')):
            line('  ' + name, wins[k * len(wins) // 3:(k + 1) * len(wins) // 3])
    print('  nobody = games where no player lost points; most = the most one player lost.')


def print_trigger_vs_winner(mcts_games):
    """Report cases where the player who triggered the end condition differs from the winner."""
    wins = [g for g in mcts_games if g['is_win']]
    if not wins:
        return

    section('TRIGGER vs WINNER (win-condition games)')

    def winner_idx(g):
        returns = g.get('returns', [])
        return returns.index(max(returns)) if returns else -1

    match = [g for g in wins if g.get('trigger', -1) == winner_idx(g)]
    differ = [g for g in wins if g.get('trigger', -1) != winner_idx(g) and g.get('trigger', -1) >= 0]

    print(f'  Trigger = Winner : {len(match):3d} / {len(wins)}  ({pct(len(match), len(wins))})')
    print(f'  Trigger ≠ Winner : {len(differ):3d} / {len(wins)}  ({pct(len(differ), len(wins))})')
    print()

    for cond_key, label in [('Timbuktu', 'Timbuktu to coast'),
                             ('Rare',     'Rare good regions')]:
        cond_wins = [g for g in wins if cond_key in g.get('reason', '')]
        if not cond_wins:
            continue
        cond_differ = [g for g in cond_wins if g.get('trigger', -1) != winner_idx(g)
                       and g.get('trigger', -1) >= 0]
        cond_match = len(cond_wins) - len(cond_differ)
        print(f'  {label}:')
        print(f'    Trigger = Winner : {cond_match:3d} / {len(cond_wins)}  ({pct(cond_match, len(cond_wins))})')
        print(f'    Trigger ≠ Winner : {len(cond_differ):3d} / {len(cond_wins)}  ({pct(len(cond_differ), len(cond_wins))})')

    if differ:
        print()
        print(f'  Cases where trigger ≠ winner:')
        print(f'  {"Game":>5}  {"":1}{"Actor":>6}  {"Moves":>5}  {"Condition":<18}  Trig  Win   Returns')
        print(f'  {"─"*5}  {"─"*7}  {"─"*5}  {"─"*18}  {"─"*4}  {"─"*4}  {"─"*26}')
        for g in sorted(differ, key=lambda x: x['game_n']):
            rtag = 'R' if g['actor'] >= 100000 else ' '
            trig = g['trigger']
            widx = winner_idx(g)
            returns = g.get('returns', [])
            ret_str = '  '.join(
                f'[{v:+.2f}]' if i == trig else f' {v:+.2f} '
                for i, v in enumerate(returns)
            )
            cond = 'Timbuktu' if 'Timbuktu' in g['reason'] else 'Rare goods'
            print(f'  {g["game_n"]:5d}  {rtag}{g["actor"]:6d}  {g["moves"]:5d}'
                  f'  {cond:<18}  P{trig}    P{widx}   {ret_str}')


# ── win/timeout comparison ────────────────────────────────────────────────────

def print_win_timeout_comparison(mcts_games, sample_n=5):
    """Compare a sample of recent wins against recent timeouts using logged data."""
    wins     = sorted([g for g in mcts_games if g['is_win']],      key=lambda g: g['game_n'])
    timeouts = sorted([g for g in mcts_games if not g['is_win']], key=lambda g: g['game_n'])
    if not wins or not timeouts:
        return

    recent_wins     = wins[-sample_n:]
    recent_timeouts = timeouts[-sample_n:]
    has_ir = any(g.get('inter_rewards') is not None for g in recent_wins + recent_timeouts)

    section(f'WIN vs TIMEOUT COMPARISON  '
            f'(last {len(recent_wins)} wins / last {len(recent_timeouts)} timeouts)')

    def _widx(g):
        """Player index of the winner: the highest return. (Until 2026-12-26 a win
        took the player who triggered the end, but the winner is the score leader,
        who with end_game_finish_round is often someone else.)"""
        returns = g.get('returns', [])
        return returns.index(max(returns)) if returns else -1

    def _ir_stats(g):
        """Return (winner_ir_per100, others_avg_ir_per100) normalised by move count."""
        ir = g.get('inter_rewards')
        if not ir:
            return None, None
        widx = _widx(g)
        if widx < 0 or widx >= len(ir):
            return None, None
        moves = g['moves'] or 1
        others = [ir[i] for i in range(len(ir)) if i != widx]
        return (ir[widx] / moves * 100,
                sum(others) / len(others) / moves * 100 if others else 0.0)

    def _fmt_returns(g):
        returns = g.get('returns', [])
        if not returns:
            return 'n/a'
        widx = _widx(g)
        parts = []
        for i, v in enumerate(returns):
            s = f'{v:+.2f}'
            parts.append(f'[{s}]' if i == widx else f' {s} ')
        return '  '.join(parts)

    def _short_reason(reason):
        if 'Timbuktu' in reason:
            return 'Timbuktu→coast'
        if 'Rare good' in reason or 'rare good' in reason:
            return 'Rare good regions'
        return reason[:18]

    def _safe_avg(vals):
        vals = [v for v in vals if v is not None]
        return sum(vals) / len(vals) if vals else None

    def _fn(v, fmt='.3f'):
        return f'{v:{fmt}}' if v is not None else 'n/a'

    def _print_group(group, label):
        print(f'\n  {label}')
        hdr = f'  {"Game":>5}  {"Actor":>7}  {"Moves":>5}  {"Type / outcome":<20}'
        if has_ir:
            hdr += f'  {"WIR/100":>7}  {"OIR/100":>7}'
        hdr += '  Returns'
        print(hdr)
        sep = f'  {"─"*5}  {"─"*7}  {"─"*5}  {"─"*20}'
        if has_ir:
            sep += f'  {"─"*7}  {"─"*7}'
        sep += '  ' + '─' * 24
        print(sep)
        for g in group:
            rtag = 'R' if g['actor'] >= 100000 else ' '
            if g['is_win']:
                label_str = _short_reason(g['reason'])
            else:
                widx = _widx(g)
                label_str = f'Timeout (P{widx} led)' if widx >= 0 else 'Timeout'
            row = f'  {g["game_n"]:5d}  {rtag}{g["actor"]:6d}  {g["moves"]:5d}  {label_str:<20}'
            if has_ir:
                w_ir, o_ir = _ir_stats(g)
                row += f'  {_fn(w_ir):>7}  {_fn(o_ir):>7}'
            row += f'  {_fmt_returns(g)}'
            print(row)

    _print_group(recent_wins,     f'RECENT WINS     ({len(wins)} total)')
    _print_group(recent_timeouts, f'RECENT TIMEOUTS ({len(timeouts)} total)')

    # ── averages block ──
    def _collect(group):
        out = {'moves': [], 'wr': [], 'wi': [], 'oi': []}
        for g in group:
            out['moves'].append(g['moves'])
            returns = g.get('returns', [])
            widx = _widx(g)
            if returns and 0 <= widx < len(returns):
                out['wr'].append(returns[widx])
            w_ir, o_ir = _ir_stats(g)
            if w_ir is not None:
                out['wi'].append(w_ir)
            if o_ir is not None:
                out['oi'].append(o_ir)
        return {k: _safe_avg(v) for k, v in out.items()}

    ws = _collect(recent_wins)
    ts = _collect(recent_timeouts)

    print(f'\n  AVERAGES (over sample)')
    print(f'  {"Metric":<30}  {"Wins":>8}  {"Timeouts":>8}')
    print(f'  {"─"*30}  {"─"*8}  {"─"*8}')
    print(f'  {"Moves":<30}  {_fn(ws["moves"], ".1f"):>8}  {_fn(ts["moves"], ".1f"):>8}')
    print(f'  {"Winner/leader return":<30}  {_fn(ws["wr"]):>8}  {_fn(ts["wr"]):>8}')
    if has_ir:
        print(f'  {"Winner/leader IR per 100 moves":<30}  {_fn(ws["wi"]):>8}  {_fn(ts["wi"]):>8}')
        print(f'  {"Others avg IR per 100 moves":<30}  {_fn(ws["oi"]):>8}  {_fn(ts["oi"]):>8}')

    # ── win type + player summaries ──
    win_types = Counter(_short_reason(g['reason']) for g in wins)
    if win_types:
        print(f'\n  Win type breakdown (all {len(wins)} wins):')
        for wt, cnt in win_types.most_common():
            print(f'    {wt:<22}  {cnt:4d}  ({100*cnt/len(wins):.0f}%)')

    player_wins = Counter(_widx(g) for g in wins if _widx(g) >= 0)
    if player_wins:
        print(f'\n  Winning player distribution (all {len(wins)} wins):')
        for pid, cnt in sorted(player_wins.items()):
            print(f'    P{pid}: {cnt:4d}  ({100*cnt/len(wins):.0f}%)')


# ── report ────────────────────────────────────────────────────────────────────

def report(data, window=50, show_early_terminations=False, batch_size_arg=None):
    games = data['games']
    received = data['received']
    losses = data['losses']
    top_actions = data['top_action_counter']
    last_buffer_state = data.get('last_buffer_state')
    last_adaptive_fraction = data.get('last_adaptive_fraction')

    # ── Overview ──────────────────────────────────────────────────────────────
    section('OVERVIEW')
    n_received = len(received)
    n_bootstrap_rcvd = sum(1 for r in received if r.get('phase') == 'Bootstrap')
    n_mcts_rcvd = n_received - n_bootstrap_rcvd
    n_late_heuristic = sum(1 for r in received if r.get('late_heuristic'))
    n_target = received[-1]['total'] if received else '?'
    n_finished = len(games)
    n_bootstrap_fin = sum(1 for g in games if g['is_bootstrap'])
    n_mcts_fin = n_finished - n_bootstrap_fin
    n_remote = sum(1 for g in games if g['is_remote'] and not g['is_bootstrap'])
    n_local = n_mcts_fin - n_remote

    # Games actually added to weights = received win-condition games only
    n_bootstrap_added = sum(1 for r in received if r.get('phase') == 'Bootstrap' and r.get('is_win'))
    n_mcts_added = sum(1 for r in received if r.get('phase') != 'Bootstrap' and r.get('is_win'))

    elapsed_min = 0
    if data['first_time'] and data['last_time']:
        delta = data['last_time'] - data['first_time']
        elapsed_min = delta.total_seconds() / 60

    _rv = data.get('rules_versions') or {}
    print(f'  Rules version             : '
          + (', '.join(f'{v} ({n} SETUP lines)' for v, n in sorted(_rv.items())) if _rv
             else 'not logged (logs before rules=... on SETUP lines)'))
    print(f'  Games received by learner : {n_received} / {n_target}  '
          f'(bootstrap: {n_bootstrap_rcvd}, MCTS: {n_mcts_rcvd})')
    if n_late_heuristic:
        print(f'    of the MCTS ones, {n_late_heuristic} were heuristic games still being played '
              f'when the bootstrap ended; they are counted as bootstrap games below')
    print(f'  Added to weights          : {n_bootstrap_added + n_mcts_added}  '
          f'(bootstrap: {n_bootstrap_added}, MCTS: {n_mcts_added})')
    nw_mcts = data.get('near_win_retained_count', 0)
    nw_boot = data.get('near_win_bootstrap_count', 0)
    if nw_mcts + nw_boot > 0:
        print(f'  Near-win timeout retained : {nw_mcts + nw_boot}  '
              f'(bootstrap: {nw_boot}, MCTS: {nw_mcts})')
    print(f'  FINISHED lines parsed     : {n_finished}  '
          f'(bootstrap: {n_bootstrap_fin}, MCTS local: {n_local}, MCTS remote: {n_remote})')
    if elapsed_min > 0 and n_mcts_rcvd > 0:
        rate = n_mcts_rcvd / elapsed_min * 60
        remaining = (int(n_target) - n_mcts_rcvd) / rate if rate > 0 else float('inf')
        print(f'  Elapsed (approx)          : {elapsed_min:.0f} min')
        print(f'  Throughput (MCTS games)   : {rate:.1f} games/hr')
        print(f'  Estimated remaining       : {remaining:.0f} hr  '
              f'({remaining/24:.1f} days)')
    elif elapsed_min > 0:
        rate = n_received / elapsed_min * 60
        print(f'  Elapsed (approx)          : {elapsed_min:.0f} min')
        print(f'  Throughput                : {rate:.1f} games/hr  (bootstrap still in progress)')

    if last_buffer_state:
        bs = last_buffer_state
        rg = bs.get('mcts_raregoods')
        tb = bs.get('mcts_timbuktu')
        total = bs['bootstrap'] + bs['mcts_timeout'] + bs['mcts_nearwin'] + (rg or 0) + (tb or 0)
        rg_str = f', MCTS-raregoods: {rg:,}' if rg is not None else ''
        tb_str = f', MCTS-timbuktu: {tb:,}' if tb is not None else ''
        to_label = 'MCTS-natural' if bs.get('old_labels') else 'MCTS-timeout'
        print(f'  Replay buffer (latest)    : {total:,} experiences  '
              f'(bootstrap: {bs["bootstrap"]:,}, {to_label}: {bs["mcts_timeout"]:,}, '
              f'MCTS-nearwin: {bs["mcts_nearwin"]:,}{rg_str}{tb_str})  '
              f'@ {bs["time"].strftime("%Y%m%d-%H%M%S")}')
        if last_adaptive_fraction is not None:
            print(f'  Adaptive mcts_fraction    : {last_adaptive_fraction:.2f}')

    recent_guidance = data.get('recent_heuristic_guidance', [])
    if recent_guidance:
        print(f'  Heuristic guidance (last {len(recent_guidance)}):')
        for h in recent_guidance:
            print(f'    {h["time"].strftime("%Y%m%d-%H%M%S")}  '
                  f'Actor {h["actor"]:>3}, Game {h["game"]:>4}: '
                  f'heuristic_guidance_weight={h["weight"]:.3f}')

    # ── Bootstrap summary ─────────────────────────────────────────────────────
    bootstrap_games = [g for g in games if g['is_bootstrap']]
    if bootstrap_games:
        section('BOOTSTRAP PHASE')
        b_wins = [g for g in bootstrap_games if g['is_win']]
        b_max = [g for g in bootstrap_games if not g['is_win']]
        print(f'  Total bootstrap games     : {len(bootstrap_games)}')
        print(f'  Win-condition games       : {len(b_wins)} = {pct(len(b_wins), len(bootstrap_games))}')
        print(f'  Max-length games          : {len(b_max)} = {pct(len(b_max), len(bootstrap_games))}')

        b_reason_counts = Counter(g['reason'] for g in b_wins)
        if b_reason_counts:
            b_reason_lengths = defaultdict(list)
            b_reason_player_triggers = defaultdict(Counter)
            b_reason_player_wins = defaultdict(Counter)
            for g in b_wins:
                b_reason_lengths[g['reason']].append(g['moves'])
                b_reason_player_triggers[g['reason']][g['trigger']] += 1
                b_reason_player_wins[g['reason']][_winner_of(g)] += 1

            n_players_b = max(len(g['returns']) for g in b_wins) if b_wins else 0
            player_cols_b = _player_cols(n_players_b)
            total_b_wins = len(b_wins)

            print()
            print(f'  {"Win reason":<{REASON_W}}  {"count":>5}  {"pct":>5}  {"avg len":>7}{player_cols_b}')
            print(f'  {"─"*REASON_W}  {"─"*5}  {"─"*5}  {"─"*7}' + _player_rule(n_players_b))
            for reason, count in b_reason_counts.most_common():
                lengths = b_reason_lengths[reason]
                avg_len = sum(lengths) / len(lengths)
                w_pct = pct(count, total_b_wins)
                p_cols = _player_counts(b_reason_player_triggers[reason],
                                        b_reason_player_wins[reason], n_players_b)
                print(f'  {_short_reason(reason):<{REASON_W}}  {count:5d}  {w_pct:>5}  {avg_len:7.0f}{p_cols}')

        b_win_lengths = [g['moves'] for g in b_wins]
        b_max_lengths = [g['moves'] for g in bootstrap_games]
        if b_win_lengths:
            print()
            print(f'  Win game length  : min={min(b_win_lengths)}  '
                  f'avg={sum(b_win_lengths)/len(b_win_lengths):.0f}  max={max(b_win_lengths)}')
        print(f'  All game length  : min={min(b_max_lengths)}  '
              f'avg={sum(b_max_lengths)/len(b_max_lengths):.0f}  max={max(b_max_lengths)}')

        print()
        print('  Player win balance (bootstrap):')
        b_player_wins = Counter()
        b_player_games = Counter()
        for g in bootstrap_games:
            max_r = max(g['returns'])
            sole_winner = g['returns'].count(max_r) == 1
            for i, r in enumerate(g['returns']):
                b_player_games[i] += 1
                if sole_winner and abs(r - max_r) < 1e-6:
                    b_player_wins[i] += 1
        for p in sorted(b_player_games):
            wr = b_player_wins[p] / b_player_games[p] if b_player_games[p] else 0
            bw = num_width(*b_player_games.values())
            print(f'    Player {p}: {b_player_wins[p]:{bw}d} wins / {b_player_games[p]:{bw}d} games = '
                  f'{pct(b_player_wins[p], b_player_games[p]):6s}  {bar(wr, 0.5)}')

    # ── Self-play search cost ────────────────────────────────────────────
    print_sample_reuse(data, batch_size_arg=batch_size_arg)
    print_search_cost(data.get('search_costs', []))

    # ── Win conditions (MCTS only) ────────────────────────────────────────────
    mcts_games = [g for g in games if not g['is_bootstrap']]
    section('WIN CONDITIONS (MCTS games)')
    wins = [g for g in mcts_games if g['is_win']]
    max_len = [g for g in mcts_games if not g['is_win']]
    n_mcts_total = len(mcts_games)
    print(f'  Win-condition games : {len(wins)} / {n_mcts_total} = {pct(len(wins), n_mcts_total)}')
    print(f'  Max-length games    : {len(max_len)} / {n_mcts_total} = {pct(len(max_len), n_mcts_total)}')

    # Local vs remote breakdown
    local_mcts  = [g for g in mcts_games if not g['is_remote']]
    remote_mcts = [g for g in mcts_games if g['is_remote']]
    lw = num_width(len(local_mcts), len(remote_mcts))
    for label, subset in [('Local', local_mcts), ('Remote', remote_mcts)]:
        if subset:
            s_wins = sum(1 for g in subset if g['is_win'])
            s_max  = sum(1 for g in subset if not g['is_win'])
            n = len(subset)
            print(f'    {label:6s} actors:  win-condition {s_wins:{lw}d} / {n:{lw}d} = {pct(s_wins, n)}  '
                  f'max-length {s_max:{lw}d} / {n:{lw}d} = {pct(s_max, n)}')

    reason_counts = Counter(g['reason'] for g in wins)
    if reason_counts:
        # Per-reason stats: count, avg game length, player trigger breakdown
        reason_lengths = defaultdict(list)
        reason_player_triggers = defaultdict(Counter)
        reason_player_wins = defaultdict(Counter)
        for g in wins:
            reason_lengths[g['reason']].append(g['moves'])
            reason_player_triggers[g['reason']][g['trigger']] += 1
            reason_player_wins[g['reason']][_winner_of(g)] += 1

        # Trend: per-reason counts in first vs second half of MCTS games
        half = len(mcts_games) // 2
        early_wins = [g for g in mcts_games[:half] if g['is_win']]
        late_wins  = [g for g in mcts_games[half:] if g['is_win']]
        early_counts = Counter(g['reason'] for g in early_wins)
        late_counts  = Counter(g['reason'] for g in late_wins)

        n_players = max(len(g['returns']) for g in wins) if wins else 0
        player_cols = _player_cols(n_players)

        print()
        print(f'  {"Win reason":<{REASON_W}}  {"count":>5}  {"pct":>5}  {"avg len":>7}  '
              f'{"early→late":>11}{player_cols}')
        print(f'  {"─"*REASON_W}  {"─"*5}  {"─"*5}  {"─"*7}  {"─"*11}' +
              _player_rule(n_players))
        total_wins = len(wins)
        for reason, count in reason_counts.most_common():
            lengths = reason_lengths[reason]
            avg_len = sum(lengths) / len(lengths)
            w_pct = pct(count, total_wins)
            e = early_counts.get(reason, 0)
            l = late_counts.get(reason, 0)
            trend = f'{e:4d} → {l:4d}'
            p_cols = _player_counts(reason_player_triggers[reason],
                                    reason_player_wins[reason], n_players)
            print(f'  {_short_reason(reason):<{REASON_W}}  {count:5d}  {w_pct:>5}  {avg_len:7.0f}  {trend:>11}{p_cols}')

    win_lengths = [g['moves'] for g in wins]
    if win_lengths:
        print()
        sl = sorted(win_lengths)
        n  = len(sl)
        p25 = sl[int(n * 0.25)]
        p50 = sl[int(n * 0.50)]
        p75 = sl[int(n * 0.75)]
        avg = sum(sl) / n
        print(f'  Win game length: min={min(sl)}  p25={p25}  median={p50}  '
              f'p75={p75}  avg={avg:.0f}  max={max(sl)}')
        print()
        print(f'  quick_win_threshold guidance:')
        print(f'    Current threshold is set in [Training] quick_win_threshold in mali_ba.ini.')
        print(f'    Set it to the median ({p50}) so roughly half of wins earn the bonus —')
        print(f'    fast enough to be a meaningful target, common enough to train on.')
        print(f'    If wins are clustering well below the median, lower it toward p25 ({p25}).')
        print(f'    Raise it toward p75 ({p75}) only if the model rarely earns the bonus.')

    # Trend: natural-finish game length over time
    if len(wins) >= 8:
        print()
        print('  Natural-finish length trend (avg moves, bucketed across run):')
        n_buckets = min(10, len(wins))
        bucket_size = len(wins) / n_buckets
        max_len_val = max(g['moves'] for g in wins)
        gw = num_width(max(g['game_n'] for g in wins))
        for b in range(n_buckets):
            lo = int(b * bucket_size)
            hi = int((b + 1) * bucket_size)
            chunk = wins[lo:hi]
            if not chunk:
                continue
            avg = sum(g['moves'] for g in chunk) / len(chunk)
            lo_g = wins[lo]['game_n']
            hi_g = wins[hi - 1]['game_n']
            print(f'    games {lo_g:{gw}d}-{hi_g:{gw}d}: {avg:6.0f} moves  {bar(avg, max_len_val)}')
    elif wins:
        print(f'  (need 8+ natural-finish games for length trend; have {len(wins)})')

    # Build short reason labels for inline display
    def short_reason(reason):
        if 'Timbuktu' in reason or 'coast' in reason.lower() or 'route' in reason.lower():
            return 'Tim'
        if 'region' in reason.lower() or 'rare' in reason.lower():
            return 'Rare'
        # Fallback: first word(s) up to 6 chars
        return reason[:6].rstrip()

    # Trend: win rate over rolling windows
    if n_mcts_total >= window:
        print()
        print(f'  Win-rate trend (rolling {window}-game window, FINISHED lines):')
        step = max(1, n_mcts_total // 8)
        rows = []
        for i in range(0, n_mcts_total - window + 1, step):
            chunk = mcts_games[i:i+window]
            chunk_wins = [g for g in chunk if g['is_win']]
            wr = len(chunk_wins) / window
            if chunk_wins:
                reason_counts_chunk = Counter(short_reason(g['reason']) for g in chunk_wins)
                n_cw = len(chunk_wins)
                reason_str = ' '.join(
                    f'{r}:{round(c/n_cw*100)}%'
                    for r, c in reason_counts_chunk.most_common()
                )
                reason_part = f'({reason_str})'
            else:
                reason_part = ''
            rows.append((i, wr, reason_part))
        max_reason_w = max(len(r[2]) for r in rows) if rows else 0
        gw = num_width(max((r[0] for r in rows), default=0) + window)
        for i, wr, reason_part in rows:
            print(f'    games {i+1:{gw}d}-{i+window:{gw}d}: {pct(wr*window, window):6s}  '
                  f'{reason_part:{max_reason_w}s}  {bar(wr, 0.5)}')

    # ── Player win balance (MCTS) ─────────────────────────────────────────────
    section('PLAYER WIN BALANCE (MCTS games)')
    player_wins = Counter()
    player_games = Counter()
    for g in mcts_games:
        max_r = max(g['returns'])
        sole_winner = g['returns'].count(max_r) == 1
        for i, r in enumerate(g['returns']):
            player_games[i] += 1
            if sole_winner and abs(r - max_r) < 1e-6:
                player_wins[i] += 1
    for p in sorted(player_games):
        wr = player_wins[p] / player_games[p] if player_games[p] else 0
        print(f'  Player {p}: {player_wins[p]:{num_width(*player_games)}d} wins / '
              f'{player_games[p]:{num_width(*player_games)}d} games = '
              f'{pct(player_wins[p], player_games[p]):6s}  {bar(wr, 0.5)}')

    # ── Actor contributions ───────────────────────────────────────────────────
    section('ACTOR CONTRIBUTIONS (MCTS games)')
    actor_counts = Counter(g['actor'] for g in mcts_games)
    local_actors = [k for k in actor_counts if k < 100000]
    remote_actors = [k for k in actor_counts if k >= 100000]
    n_local_games = sum(actor_counts[a] for a in local_actors)
    n_remote_games = sum(actor_counts[a] for a in remote_actors)
    n_local_actors = len(local_actors)
    n_remote_actors = len(remote_actors)
    aw = num_width(n_local_actors, n_remote_actors, minimum=3)
    gw = num_width(n_local_games, n_remote_games)
    print(f'  Local  actors: {n_local_actors:{aw}d} actors   {n_local_games:{gw}d} games')
    print(f'  Remote actors: {n_remote_actors:{aw}d} actors   {n_remote_games:{gw}d} games')

    # ── Loss trend ────────────────────────────────────────────────────────────
    section('LOSS TREND')
    trainer_losses = data.get('trainer_losses', [])
    if trainer_losses:
        n = len(trainer_losses)
        all_vals = [l for _, l in trainer_losses]
        n_buckets = min(10, n)
        bucket_size = n // n_buckets or 1
        print(f'  Training steps : {n}')
        print(f'  Loss range     : {min(all_vals):.4f} – {max(all_vals):.4f}')
        print()
        sw = num_width(n)
        hw = 6 + 2 * sw + 2          # width of "steps LO-HI:"
        print(f'  {"Steps":>{hw}}  {"Avg loss":>8}  {"Min":>7}  {"Max":>7}')
        print(f'  {"─"*hw}  {"─"*8}  {"─"*7}  {"─"*7}  ')
        first_bucket_avg = last_bucket_avg = None
        for b in range(n_buckets):
            lo = b * bucket_size
            hi = lo + bucket_size if b < n_buckets - 1 else n
            bucket_vals = all_vals[lo:hi]
            avg = sum(bucket_vals) / len(bucket_vals)
            if b == 0:
                first_bucket_avg = avg
            last_bucket_avg = avg
            trend = bar(1.0 / avg if avg > 0 else 0, 0.35, 20)
            print(f'  steps {lo:{sw}d}-{hi-1:{sw}d}:  {avg:8.4f}  {min(bucket_vals):7.4f}  '
                  f'{max(bucket_vals):7.4f}  {trend}')

        # linear regression for slope
        xs = list(range(n))
        ys = all_vals
        x_mean = sum(xs) / n
        y_mean = sum(ys) / n
        num = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys))
        den = sum((x - x_mean) ** 2 for x in xs)
        slope = num / den if den > 0 else 0
        first_loss = first_bucket_avg
        last_loss = last_bucket_avg
        pct_drop = (first_loss - last_loss) / first_loss * 100 if first_loss > 0 else 0
        direction = '↓ improving' if slope < -0.0001 else ('↑ worsening' if slope > 0.0001 else '→ flat')
        print(f'\n  First: {first_loss:.4f}  →  Latest: {last_loss:.4f}  ({pct_drop:+.1f}%)')
        print(f'  Trend slope : {slope:+.6f} per step  {direction}')
    elif losses:
        # fallback: old format bucketed by game number
        max_game = max(l[0] for l in losses)
        buckets = defaultdict(list)
        n_buckets = min(10, len(losses))
        for game_n, total, policy, value in losses:
            bucket = min(int(game_n / (max_game + 1) * n_buckets), n_buckets - 1)
            buckets[bucket].append((total, policy, value))
        gw = num_width(max_game)
        print(f'  {"Game range":>{6 + 2 * gw + 2}}  {"Total":>7}  {"Policy":>7}  {"Value":>7}')
        bucket_size = (max_game + 1) // n_buckets or 1
        for b in range(n_buckets):
            if b not in buckets:
                continue
            vals = buckets[b]
            avg_total = sum(v[0] for v in vals) / len(vals)
            avg_policy = sum(v[1] for v in vals) / len(vals)
            avg_value = sum(v[2] for v in vals) / len(vals)
            lo = b * bucket_size
            hi = (b + 1) * bucket_size - 1
            trend = bar(1.0 / avg_total if avg_total > 0 else 0, 0.4, 20)
            print(f'  games {lo:{gw}d}-{hi:{gw}d}:  {avg_total:7.4f}   {avg_policy:7.4f}   '
                  f'{avg_value:7.4f}  {trend}')
        first_loss = losses[0][1]
        last_loss = losses[-1][1]
        pct_drop = (first_loss - last_loss) / first_loss * 100 if first_loss > 0 else 0
        print(f'\n  First loss: {first_loss:.4f}  →  Latest loss: {last_loss:.4f}  '
              f'({pct_drop:+.1f}%)')

    # ── Aux value heads ──────────────────────────────────────────────────────
    aux = data.get('aux_losses', [])
    if aux:
        section('AUX VALUE HEADS (how does the game end?)')
        print('  Extra value-network heads trained on each position\'s ending: its type')
        print('  (timeout / Timbuktu / rare goods) and moves remaining. WANT: accuracy')
        print('  rising clearly above "always-majority" (always guessing the most common')
        print('  ending), and moves-left error falling. Rows = share of each batch that')
        print('  has these targets; it climbs as games from before aux targets age out.')
        print()
        n = len(aux)
        nb = min(10, n)
        size = n // nb or 1
        sw = num_width(n)
        print(f'  {"Steps":>{6 + 2 * sw + 1}}  {"win-type acc":>12}  {"majority":>8}  {"gain":>6}  '
              f'{"type CE":>7}  {"moves MSE":>9}  {"rows":>5}')
        for b in range(nb):
            lo = b * size
            hi = lo + size if b < nb - 1 else n
            ch = aux[lo:hi]
            k = len(ch)
            acc = sum(c[1] for c in ch) / k
            maj = sum(c[2] for c in ch) / k
            ce = sum(c[0] for c in ch) / k
            mse = sum(c[3] for c in ch) / k
            rows = sum(c[4] / c[5] for c in ch) / k
            print(f'  steps {lo:{sw}d}-{hi-1:{sw}d}  {acc:12.2f}  {maj:8.2f}  {acc-maj:+6.2f}  '
                  f'{ce:7.3f}  {mse:9.4f}  {rows:5.0%}')

    pfit = data.get('policy_fit', [])
    if pfit:
        section('POLICY FIT (how far the policy is from its search targets)')
        print('  Target entropy: how undecided the search was (e^entropy ~ the number of')
        print('  moves it spread its visits over evenly); the policy loss cannot go below it.')
        print('  Gap = cross-entropy over the legal moves minus that entropy: the part')
        print('  training can remove. WANT: the gap falling. "Off legal" = probability the')
        print('  network puts on illegal moves (ignored in play; with the masked loss on it')
        print('  is no longer trained down, so it may stay high or drift).')
        print()
        n = len(pfit)
        nb = min(10, n)
        size = n // nb or 1
        sw = num_width(n)
        print(f'  {"Steps":>{6 + 2 * sw + 1}}  {"target H":>8}  {"CE legal":>8}  {"gap":>6}  '
              f'{"CE all":>7}  {"off legal":>9}  {"masked":>6}')
        for b in range(nb):
            lo = b * size
            hi = lo + size if b < nb - 1 else n
            ch = pfit[lo:hi]
            k = len(ch)
            avg = lambda i: sum(c[i] for c in ch) / k
            print(f'  steps {lo:{sw}d}-{hi-1:{sw}d}  {avg(0):8.3f}  {avg(1):8.3f}  {avg(2):6.3f}  '
                  f'{avg(3):7.3f}  {avg(4):8.1f}%  {"on" if ch[-1][5] else "off":>6}')

    route = data.get('aux_route', [])
    if route:
        section('AUX ROUTE HEAD (distance to the Timbuktu end condition)')
        print('  Predicts each player\'s build steps still needed for the Timbuktu ending')
        print('  (0-10: centers at Timbuktu, a desert city, two other cities and the coast;')
        print('  see route_features.py). WANT: MSE falling well below "always-mean" (always')
        print('  predicting the batch average) and the error in build steps falling.')
        print()
        n = len(route)
        nb = min(10, n)
        size = n // nb or 1
        sw = num_width(n)
        print(f'  {"Steps":>{6 + 2 * sw + 1}}  {"MSE":>7}  {"always-mean":>11}  {"ratio":>6}  '
              f'{"abs err (steps)":>15}  {"rows":>5}')
        for b in range(nb):
            lo = b * size
            hi = lo + size if b < nb - 1 else n
            ch = route[lo:hi]
            k = len(ch)
            mse = sum(c[0] for c in ch) / k
            base = sum(c[1] for c in ch) / k
            mae = sum(c[2] for c in ch) / k
            rows = sum(c[3] / c[4] for c in ch) / k
            print(f'  steps {lo:{sw}d}-{hi-1:{sw}d}  {mse:7.4f}  {base:11.4f}  '
                  f'{(mse / base if base else float("nan")):6.2f}  {mae:15.2f}  {rows:5.0%}')

    # ── MCTS action preferences ───────────────────────────────────────────────
    if top_actions:
        section('MCTS TOP-ACTION PREFERENCES (most-chosen actions)')
        total_moves = sum(top_actions.values())

        # Categorise actions
        categories = defaultdict(int)
        for action, count in top_actions.items():
            if action == 'Pass':
                categories['Pass'] += count
            elif action == 'TakeIncome':
                categories['TakeIncome'] += count
            elif action.startswith('StartMancala'):
                categories['StartMancala'] += count
            elif action.startswith('MancalaDir'):
                categories['MancalaDir'] += count
            elif action.startswith('PlacePost'):
                categories['PlacePost'] += count
            elif action.startswith('UpgradePost'):
                categories['UpgradePost'] += count
            elif action.startswith('DeclareRoute'):
                categories['DeclareRoute'] += count
            elif action.startswith('PayGood'):
                categories['PayGood'] += count
            else:
                categories['Other'] += count

        print(f'  (based on {total_moves:,} MCTS top-action samples)')
        print()
        sorted_cats = sorted(categories.items(), key=lambda x: -x[1])
        max_cat = max(categories.values())
        max_count_w = max(len(f'{c:,}') for _, c in sorted_cats)
        for cat, count in sorted_cats:
            print(f'  {cat:>14}: {count:{max_count_w},}  {pct(count, total_moves):6s}  '
                  f'{bar(count, max_cat)}')

        pass_pct = categories['Pass'] / total_moves * 100 if total_moves else 0
        print(f'\n  Pass-only MCTS results (all sims → Pass): {data["pass_only_count"]:,}')
        if pass_pct > 5:
            print(f'  ⚠  Pass is {pass_pct:.1f}% of top actions — still elevated')
        else:
            print(f'  Pass frequency looks healthy ({pass_pct:.1f}%)')

    # ── Intermediate rewards summary ──────────────────────────────────────────
    games_with_rewards = [g for g in mcts_games if g.get('inter_rewards') is not None]
    if games_with_rewards:
        section('INTERMEDIATE REWARDS (MCTS games)')
        n_players = max(len(g['inter_rewards']) for g in games_with_rewards)

        per_player_totals = [[] for _ in range(n_players)]
        rewarded_steps_list = []
        for g in games_with_rewards:
            for i, r in enumerate(g['inter_rewards']):
                per_player_totals[i].append(r)
            if g['rewarded_steps'] is not None:
                rewarded_steps_list.append(g['rewarded_steps'])

        print(f'  Games with reward data: {len(games_with_rewards)}')
        print()
        print(f'  {"":8}  {"avg total":>10}  {"min":>8}  {"max":>8}  {"per move":>9}')
        print(f'  {"─"*8}  {"─"*10}  {"─"*8}  {"─"*8}  {"─"*9}')
        for i in range(n_players):
            vals = per_player_totals[i]
            moves = [g['moves'] for g in games_with_rewards]
            avg_per_move = sum(v / m for v, m in zip(vals, moves)) / len(vals) if vals else 0
            print(f'  Player {i}  {sum(vals)/len(vals):>10.4f}  {min(vals):>8.4f}  '
                  f'{max(vals):>8.4f}  {avg_per_move:>9.5f}')

        if rewarded_steps_list:
            avg_steps = sum(rewarded_steps_list) / len(rewarded_steps_list)
            print(f'\n  Avg rewarded steps/game : {avg_steps:.1f}')

        # Trend: avg intermediate reward across time buckets
        if len(games_with_rewards) >= 6:
            print()
            print('  Avg total intermediate reward trend (all players, bucketed):')
            n_buckets = min(8, len(games_with_rewards))
            bucket_size = len(games_with_rewards) / n_buckets
            for b in range(n_buckets):
                lo = int(b * bucket_size)
                hi = int((b + 1) * bucket_size)
                chunk = games_with_rewards[lo:hi]
                if not chunk:
                    continue
                all_vals = [r for g in chunk for r in g['inter_rewards']]
                avg = sum(all_vals) / len(all_vals)
                lo_g = lo + 1
                hi_g = hi
                # Bar: more negative = longer games; scale so -0.25 = empty, 0 = full
                scaled = max(0.0, min(1.0, (avg + 0.25) / 0.25))
                gw = num_width(len(games_with_rewards))
                print(f'    games {lo_g:{gw}d}-{hi_g:{gw}d}: {avg:7.4f}  {bar(scaled, 1.0)}')

    # ── Early terminations ────────────────────────────────────────────────────
    early_terminations = data.get('early_terminations', [])
    if early_terminations:
        section('EARLY TERMINATIONS')
        n_et = len(early_terminations)
        n_no_near_win = sum(1 for e in early_terminations if 'no near-win' in e['reason'])
        n_hopeless = sum(1 for e in early_terminations if 'hopeless' in e['reason'].lower())
        n_other = n_et - n_no_near_win - n_hopeless
        print(f'  Total early-terminated games : {n_et}')
        print(f'    No near-win after threshold : {n_no_near_win}')
        print(f'    Value head hopeless         : {n_hopeless}')
        if n_other:
            print(f'    Other / unknown             : {n_other}')
        if show_early_terminations:
            print()
            print(f'  {"Game":>5}  {"":1}{"Actor":>6}  {"Move":>5}  Reason')
            print(f'  {"─"*5}  {"─"*7}  {"─"*5}  {"─"*50}')
            for e in early_terminations:
                reason_disp = e['reason'][:70]
                remote_tag = 'R' if e['actor'] >= 100000 else ' '
                print(f'  {e["game_n"]:5d}  {remote_tag}{e["actor"]:6d}  {e["move"]:5d}  {reason_disp}')
        else:
            print(f'  (per-game listing suppressed; pass --show-early-terminations to include it)')

        # Surviving games (those that reached a FINISHED line)
        n_natural = sum(1 for g in mcts_games if g['is_win'])
        n_timeout = len(mcts_games) - n_natural
        print()
        print(f'  Surviving games : {len(mcts_games)}  '
              f'(natural wins: {n_natural}, timeouts: {n_timeout})')
        ot = data.get('oversample_threshold')
        ot_note = '' if ot is not None else ' (threshold unknown, assumed 350)'
        ot = ot if ot is not None else 350
        # Only 1 position in buffer_keep_every is kept per game (2026-10-01).
        ke = data.get('buffer_keep_every', 1)
        win_exp = round(sum(
            g['moves'] / ke * (3 if ot > 0 and g['moves'] < ot else 1)
            for g in mcts_games if g['is_win']
        ))
        to_exp = round(sum(g['moves'] / ke for g in mcts_games if not g['is_win']))
        ke_note = f', 1 in {ke} positions kept' if ke > 1 else ''
        print(f'  Experiences added to buffer: {win_exp:,} for natural wins, '
              f'{to_exp:,} for timeouts{ot_note}{ke_note}')
        if mcts_games and show_early_terminations:
            print()
            print(f'  {"Game":>5}  {"":1}{"Actor":>6}  {"Moves":>5}  Outcome')
            print(f'  {"─"*5}  {"─"*7}  {"─"*5}  {"─"*50}')
            for g in mcts_games:
                if g['is_win']:
                    outcome = f'Win  — {g["reason"][:44]}'
                else:
                    outcome = 'Timeout'
                remote_tag = 'R' if g['actor'] >= 100000 else ' '
                print(f'  {g["game_n"]:5d}  {remote_tag}{g["actor"]:6d}  {g["moves"]:5d}  {outcome}')

        print_win_timeout_comparison(mcts_games, sample_n=5)
        print_trigger_vs_winner(mcts_games)
        print_value_trajectory(mcts_games, data.get('value_checks', []))

    print_points_lost(mcts_games)

    # ── No-kill experiment ────────────────────────────────────────────────────
    no_kill_games = data.get('no_kill_games', {})
    if no_kill_games:
        section('NO-KILL EXPERIMENT')
        # Join with game outcomes
        game_lookup = {(g['actor'], g['game_n']): g for g in mcts_games}
        n_nk = len(no_kill_games)
        n_nk_wins = sum(1 for k, g in no_kill_games.items()
                        if game_lookup.get(k, {}).get('is_win'))
        n_nk_timeouts = sum(1 for k, g in no_kill_games.items()
                            if k in game_lookup and not game_lookup[k].get('is_win'))
        n_nk_killed = n_nk - n_nk_wins - n_nk_timeouts  # still early-terminated despite no-kill
        print(f'  No-kill games tracked : {n_nk}')
        print(f'    Natural wins        : {n_nk_wins}')
        print(f'    Timeouts            : {n_nk_timeouts}')
        print(f'    In progress         : {n_nk_killed}  '
              f'(no FINISHED line yet — still running or ended before first kill check)')
        # Games a cull rule fired on but which played on: how did they really end?
        flagged = [k for k, ev in no_kill_games.items() if ev and k in game_lookup]
        if flagged:
            n_fw = sum(1 for k in flagged if game_lookup[k].get('is_win'))
            print(f'    Would have been culled, finished: {len(flagged)}  '
                  f'-> {n_fw} ended in a win ({100 * n_fw / len(flagged):.1f}%), '
                  f'{len(flagged) - n_fw} timed out')
        print()
        # Only completed games, the most recent 100 (in-progress ones are left out).
        shown = 40
        done_keys = sorted((k for k in no_kill_games if k in game_lookup),
                           key=lambda k: (game_lookup[k].get('time') or datetime.min, k[1]))[-shown:]
        print(f'  Last {len(done_keys)} completed no-kill games:')
        nw = num_width(*(k[1] for k in done_keys), minimum=5)
        print(f'  {"Game":>{nw}}  {"":1}{"Actor":>6}  {"Moves":>5}  {"Outcome":<18}  Would-have-terminated events')
        print(f'  {"─"*nw}  {"─"*7}  {"─"*5}  {"─"*18}  {"─"*44}')
        for key in done_keys:
            actor, game_n = key
            g = game_lookup[key]
            outcome = f'Win — {g["reason"][:12]}' if g['is_win'] else 'Timeout'
            moves = str(g['moves'])
            remote_tag = 'R' if actor >= 100000 else ' '
            events = no_kill_games[key]
            if events:
                event_str = '  |  '.join(
                    f'move {e["move"]}: {e["reason"][:35]}' for e in events
                )
            else:
                event_str = '(no kill rules fired)'
            print(f'  {game_n:{nw}d}  {remote_tag}{actor:6d}  {moves:>5}  {outcome:<18}  {event_str}')

    # ── Recent games summary ──────────────────────────────────────────────────
    recd_games = 45
    section(f'LAST {recd_games} RECEIVED GAMES')
    gnw = num_width(*(g['game_num'] for g in received[-recd_games:]))
    for g in received[-recd_games:]:
        r = g['returns']
        max_r = max(r)
        winners = [i for i, v in enumerate(r) if abs(v - max_r) < 1e-6]
        w_str = f'P{winners[0]}' if len(winners) == 1 else 'tie'
        # is_win is set at parse time from the preceding FINISHED line
        is_natural = g.get('is_win')
        if is_natural is None:
            is_natural = max_r >= 1.0  # fallback: natural win has return ≥ 1.0
        flag = '★' if is_natural else ' '
        phase_tag = 'B' if g.get('phase') == 'Bootstrap' else 'M'
        actor = g.get('actor')
        actor_str = f'A{actor}' if actor is not None else '   ?'
        remote_tag = 'R' if actor is not None and actor >= 100000 else ' '
        ir = g.get('inter_rewards')
        ir_str = f'  inter: [{",".join(f"{v:.3f}" for v in ir)}]' if ir else ''
        print(f'{flag}{phase_tag}{remote_tag} Gm#{g["game_num"]:{gnw}d}  {g["length"]:3d} mvs  '
              f'{actor_str:<8}  winner: {w_str}  returns: {[f"{v:.1f}" for v in r]}{ir_str}')


def plot_win_rate(mcts_games, window=50, trainer_losses=None, run_start=None):
    """Plot a moving average of MCTS win rate, with loss trend on a secondary axis."""
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        print('matplotlib not available. Install with: pip install matplotlib')
        return

    # Only the 60-game average is drawn. A short (--window, default 15) line used to be
    # drawn too, but at ~850 games/hr it is a solid band of noise across the chart.
    _long_window = 60
    if len(mcts_games) < _long_window:
        print(f'  Not enough MCTS games for a {_long_window}-game moving average (have {len(mcts_games)}).')
        return

    # Use wall-clock time as the common x-axis, anchored to run start
    if run_start is None:
        run_start = mcts_games[0]['time']

    def to_hours(t):
        return (t - run_start).total_seconds() / 3600

    is_win = [1 if g['is_win'] else 0 for g in mcts_games]

    try:
        import tkinter as _tk
        _root = _tk.Tk()
        _root.withdraw()
        _screen_h = _root.winfo_screenheight()
        _screen_w = _root.winfo_screenwidth()
        _root.destroy()
    except Exception:
        _screen_h, _screen_w = 900, 1600  # fallback if tkinter unavailable
    _dpi = 100
    _h_in = (_screen_h * 0.8) / _dpi
    _w_in = min(_h_in * (13 / 5), _screen_w * 0.95 / _dpi)
    fig, ax1 = plt.subplots(figsize=(_w_in, _h_in), dpi=_dpi)
    try:
        _mgr = plt.get_current_fig_manager()
        _w_px = int(_w_in * _dpi)
        _h_px = int(_h_in * _dpi)
        try:
            _mgr.window.state('normal')
            _mgr.window.geometry(f'{_w_px}x{_h_px}+50+50')   # TkAgg
        except AttributeError:
            try:
                _mgr.window.showNormal()                       # Qt
                _mgr.resize(_w_px, _h_px)
            except AttributeError:
                pass
    except Exception:
        pass
    long_xs = []
    long_ys = []
    for i in range(_long_window - 1, len(mcts_games)):
        long_xs.append(to_hours(mcts_games[i]['time']))
        long_ys.append(sum(is_win[i - _long_window + 1:i + 1]) / _long_window * 100)
    ax1.plot(long_xs, long_ys, linewidth=1.5, color='purple',
             label=f'Win rate ({_long_window}-game avg)')

    ax1.axhline(y=sum(is_win) / len(is_win) * 100, color='lightskyblue',
                linestyle='-', linewidth=1.5,
                label=f'Overall avg ({sum(is_win)/len(is_win)*100:.1f}%)')

    # Least-squares trend of win rate over the run, fitted to every game (not to the
    # moving average). The label gives the fitted start and end values and the change
    # with its 95% margin, so a slope within noise is not over-read.
    _tx = [to_hours(g['time']) for g in mcts_games]
    _ty = [100.0 * w for w in is_win]
    _n = len(_tx)
    _mx, _my = sum(_tx) / _n, sum(_ty) / _n
    _sxx = sum((x - _mx) ** 2 for x in _tx)
    if _n > 2 and _sxx > 0:
        _slope = sum((x - _mx) * (y - _my) for x, y in zip(_tx, _ty)) / _sxx
        _icpt = _my - _slope * _mx
        _resid = sum((y - (_icpt + _slope * x)) ** 2 for x, y in zip(_tx, _ty))
        _se = (_resid / (_n - 2) / _sxx) ** 0.5
        _x0, _x1 = _tx[0], _tx[-1]
        _y0, _y1 = _icpt + _slope * _x0, _icpt + _slope * _x1
        _chg, _margin = _y1 - _y0, 1.96 * _se * (_x1 - _x0)
        ax1.plot([_x0, _x1], [_y0, _y1], color='purple', linestyle='--', linewidth=1,
                 alpha=0.5,
                 label=f'Trend {_y0:.1f}% -> {_y1:.1f}% '
                       f'(change {_chg:+.1f} ± {_margin:.1f} pts, 95%)')
    ax1.set_ylabel('Win Rate (%)', color='purple')
    ax1.tick_params(axis='y', labelcolor='purple')
    ax1.set_ylim(0, 100)
    ax1.set_xlabel('Hours since run start')
    ax1.grid(True, alpha=0.3)
    _label_fontsize = ax1.xaxis.label.get_size()
    fig.text(0.5, 0.01,
             '~3.5 loss ≈ near-random  |  ~2.5–3.0 loss ≈ coarse preferences  |  ~1.5–2.5 loss ≈ meaningful strategic intent  |  <1.5 loss ≈ strong play\n'
             'likely requires many more MCTS games than you\'ll reach in early training.',
             ha='center', va='bottom', fontsize=_label_fontsize, color='tomato', linespacing=1.6)

    # Loss trend on secondary axis
    if trainer_losses and run_start:
        smooth = 50  # rolling average window for loss (reduces noise)
        loss_xs = []
        loss_ys = []
        loss_vals = [l for _, l in trainer_losses]
        for i in range(smooth - 1, len(trainer_losses)):
            t, _ = trainer_losses[i]
            loss_xs.append(to_hours(t))
            loss_ys.append(sum(loss_vals[i - smooth + 1:i + 1]) / smooth)

        ax2 = ax1.twinx()
        ax2.plot(loss_xs, loss_ys, linewidth=1.2, color='tomato', alpha=0.8,
                 label=f'Loss ({smooth}-step avg)')

        # Linear trend line over the smoothed loss
        n_l = len(loss_xs)
        if n_l >= 2:
            x_mean = sum(loss_xs) / n_l
            y_mean = sum(loss_ys) / n_l
            num = sum((x - x_mean) * (y - y_mean) for x, y in zip(loss_xs, loss_ys))
            den = sum((x - x_mean) ** 2 for x in loss_xs)
            slope = num / den if den > 0 else 0
            intercept = y_mean - slope * x_mean
            trend_ys = [slope * x + intercept for x in loss_xs]
            ax2.plot(loss_xs, trend_ys, linewidth=1.0, color='tomato',
                     linestyle='--', alpha=0.5, label='Loss trend')

        ax2.set_ylabel('Training Loss', color='tomato')
        ax2.tick_params(axis='y', labelcolor='tomato')

        # Combine legends
        lines1, labels1 = ax1.get_legend_handles_labels()
        lines2, labels2 = ax2.get_legend_handles_labels()
        # On ax2 so the loss lines (drawn on the twin axis) don't cover it.
        ax2.legend(lines1 + lines2, labels1 + labels2, loc='lower left')
    else:
        ax1.legend(loc='lower left')

    ax1.set_title(f'Win Rate ({_long_window}-game avg) and Training Loss')
    plt.tight_layout(rect=[0, 0.06, 1, 1])
    plt.show()


_REMOTE_SSH_HOST = '192.168.0.241'
_REMOTE_SSH_USER = 'robp'
_REMOTE_LOG_DIR  = '/media/robp/UD/Projects/open_spiel'


def plot_search_cost(search_costs, window=25, run_start=None):
    """Two stacked panels sharing the win-rate chart's x-axis (hours since run start):
    simulations per move and game length on top, cache hit rate and full-search share
    below. Simulations, NN evaluations and moves per game used to share the top panel,
    but all three just tracked game length; simulations per move stays flat unless the
    search budget really changes (tier mix, playout cap, fast budget). NN evaluations
    per simulation is 1 - the cache hit rate, shown below.
    """
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        print('matplotlib not available. Install with: pip install matplotlib')
        return

    if not search_costs:
        return
    if len(search_costs) < window:
        print(f'  Not enough SEARCH COST games for a {window}-game moving average '
              f'(have {len(search_costs)}).')
        return

    if run_start is None:
        run_start = search_costs[0]['time']

    def to_hours(t):
        return (t - run_start).total_seconds() / 3600

    def moving(key, scale=1.0):
        xs, ys = [], []
        vals = [c[key] * scale for c in search_costs]
        for i in range(window - 1, len(search_costs)):
            xs.append(to_hours(search_costs[i]['time']))
            ys.append(sum(vals[i - window + 1:i + 1]) / window)
        return xs, ys

    fig, (ax_top, ax_bot) = plt.subplots(
        2, 1, sharex=True, figsize=(13, 7), dpi=100,
        gridspec_kw={'height_ratios': [3, 2]})

    xs, moves = moving('moves')
    # Ratio of sums over the window, so long games weigh in by their move count.
    sims_per_move = []
    for i in range(window - 1, len(search_costs)):
        chunk = search_costs[i - window + 1:i + 1]
        tm = sum(c['moves'] for c in chunk)
        sims_per_move.append(sum(c['sims'] for c in chunk) / tm if tm else 0.0)
    ax_top.plot(xs, sims_per_move, linewidth=1.5, color='darkorange',
                label=f'Simulations / move ({window}-game avg)')
    ax_top.set_ylabel('Simulations / move')
    ax_top.set_ylim(bottom=0)
    ax_top.grid(True, alpha=0.3)
    ax_top.legend(loc='upper left')
    ax_top.set_title('Self-play search cost')

    # Game length on a secondary axis: the usual driver of rising cost.
    ax_len = ax_top.twinx()
    ax_len.plot(xs, moves, linewidth=1.0, color='slategray', alpha=0.6,
                linestyle='--', label=f'Moves / game ({window}-game avg)')
    ax_len.set_ylabel('Moves / game', color='slategray')
    ax_len.tick_params(axis='y', labelcolor='slategray')
    ax_len.legend(loc='upper right')

    _, hit = moving('hit_rate', 100.0)
    ax_bot.plot(xs, hit, linewidth=1.5, color='steelblue',
                label=f'Evaluator cache hit rate ({window}-game avg)')

    # Full-search share: flat at 100% with the playout cap off, near
    # playout_cap_full_prob with it on.
    full_share = []
    for i in range(window - 1, len(search_costs)):
        chunk = search_costs[i - window + 1:i + 1]
        tm = sum(c['moves'] for c in chunk)
        full_share.append(100.0 * sum(c['full_moves'] for c in chunk) / tm if tm else 0.0)
    ax_bot.plot(xs, full_share, linewidth=1.5, color='purple',
                label=f'Full-search moves ({window}-game avg)')

    ax_bot.set_ylabel('Percent')
    ax_bot.set_xlabel('Hours since run start')
    ax_bot.set_ylim(0, 100)
    ax_bot.grid(True, alpha=0.3)
    ax_bot.legend(loc='upper left')

    plt.tight_layout()
    plt.show()


def _rolling(values, window):
    """Trailing mean over `window` items (shorter at the start); NaN-safe for empty input."""
    import numpy as np
    v = np.asarray(values, dtype=float)
    if len(v) == 0:
        return v
    w = max(1, min(window, len(v)))
    c = np.cumsum(np.insert(v, 0, 0.0))
    out = np.empty(len(v))
    out[w - 1:] = (c[w:] - c[:-w]) / w
    for i in range(min(w - 1, len(v))):
        out[i] = c[i + 1] / (i + 1)
    return out


def _win(n, parts, minimum):
    """Rolling window for n points: about n/parts, at least `minimum`, at most n."""
    return max(1, min(n, max(minimum, n // parts)))


def _rolling_median(values, window):
    import numpy as np
    v = np.asarray(values, dtype=float)
    w = max(1, min(window, len(v)))
    return np.array([np.median(v[max(0, i - w + 1):i + 1]) for i in range(len(v))])


def _step_hours(data, n, run_start):
    """Hours since run start for n per-training-step rows (policy fit, route head):
    their own lines carry no timestamp, but each training step also logs
    'Training successful' with one, in the same order."""
    import numpy as np
    tl = data.get('trainer_losses', [])
    if not n:
        return np.array([])
    if len(tl) >= n:
        return np.array([(t - run_start).total_seconds() / 3600 for t, _ in tl[:n]])
    if tl:   # fewer timestamps than rows: spread the rows over the timed span
        t0, t1 = tl[0][0], tl[-1][0]
        span = (t1 - t0).total_seconds() / 3600
        off = (t0 - run_start).total_seconds() / 3600
        return off + np.linspace(0, span, n)
    return np.arange(n, dtype=float)


def _dashboard_series(data):
    """Everything the dashboard draws for one run, as time series in hours since start."""
    import numpy as np
    start = data.get('first_time')
    out = {}
    hours = lambda t: (t - start).total_seconds() / 3600

    # 1. Policy learning (per training step).
    pf = data.get('policy_fit', [])
    if pf and start:
        x = _step_hours(data, len(pf), start)
        w = _win(len(pf), 25, 20)
        out['policy'] = dict(x=x[w - 1:], target_h=_rolling([r[0] for r in pf], w)[w - 1:],
                             ce=_rolling([r[1] for r in pf], w)[w - 1:],
                             gap=_rolling([r[2] for r in pf], w)[w - 1:],
                             gap_raw=np.array([r[2] for r in pf]))
    rt = data.get('aux_route', [])
    if rt and start:
        x = _step_hours(data, len(rt), start)
        ratio = [r[0] / r[1] if r[1] else np.nan for r in rt]
        w = _win(len(rt), 25, 20)
        out['route'] = dict(x=x[w - 1:], ratio=_rolling(ratio, w)[w - 1:])

    # 2. Value head (local value checks joined to finished games).
    rows = [r for r in value_calibration_rows(data) if r.get('time') is not None]
    if rows and start:
        rows.sort(key=lambda r: r['time'])
        w = _win(len(rows), 30, 200)
        x = np.array([hours(r['time']) for r in rows])[w - 1:]
        calib = [(r['lead_pred'] + 2 * r['oth_pred']) / 3 - (r['lead_act'] + 2 * r['oth_act']) / 3
                 for r in rows]
        out['value'] = dict(x=x, top=100 * _rolling([r['hit'] for r in rows], w)[w - 1:],
                            calib=_rolling(calib, w)[w - 1:],
                            err=_rolling([r['abs_err'] for r in rows], w)[w - 1:], n=len(rows))

    # 3 and 4. Self-play games (MCTS only).
    games = sorted((g for g in data.get('games', []) if not g.get('is_bootstrap') and g.get('time')),
                   key=lambda g: g['time'])
    if games and start:
        w = _win(len(games), 30, 100)
        x = np.array([hours(g['time']) for g in games])
        win = [1.0 if g['is_win'] else 0.0 for g in games]
        wins = [g for g in games if g['is_win']]
        series = dict(x=x[w - 1:], win=100 * _rolling(win, w)[w - 1:])
        if wins:
            ww = _win(len(wins), 30, 100)
            series['wx'] = np.array([hours(g['time']) for g in wins])[ww - 1:]
            series['win_len'] = _rolling_median([g['moves'] for g in wins], ww)[ww - 1:]
            series['rare'] = 100 * _rolling([0.0 if 'Timbuktu' in g.get('reason', '') else 1.0
                                             for g in wins], ww)[ww - 1:]
            n_seats = len(wins[0]['returns']) if wins[0].get('returns') else 3
            seat = [g['returns'].index(max(g['returns'])) for g in wins]
            series['seat'] = [100 * _rolling([1.0 if s == k else 0.0 for s in seat], ww)[ww - 1:]
                              for k in range(n_seats)]
        out['games'] = series
    return out


def plot_training_dashboard(runs, save_path=None):
    """Four panels on one time axis (hours since each run's start) that track learning
    rather than throughput:

      1. Policy learning: target entropy (how sharp the search targets are), the
         network's cross-entropy to them over legal moves, and the gap between them
         (falling = the network catching up), plus the route head's error ratio.
         The total loss is not shown: it falls whenever the targets get sharper, even
         while the network falls behind (D035: loss down, gap 0.15 -> 0.22).
      2. Value head: rolling top-pick and calibration (average prediction minus
         average training target per player; 0 = calibrated, below = pessimistic).
      3. Self-play decisiveness: natural-win rate, median length of wins, rare-goods
         share of wins.
      4. Seat balance: rolling share of natural wins by seat, against a fair third.

    runs: list of (label, parsed log data). Each metric keeps its own colour; with
    several runs (analyze_log.py --compare) the first log is drawn solid in a dark
    shade of that colour and each compared run dashed in lighter shades, so the same
    metric in two runs reads as dark vs light of one colour.
    """
    try:
        import matplotlib.pyplot as plt
        import numpy as np
    except ImportError:
        print('matplotlib not available. Install with: pip install matplotlib')
        return
    series = [(label, _dashboard_series(d)) for label, d in runs]
    multi = len(series) > 1
    from matplotlib.colors import to_rgb

    def shade(color, run_i):
        """Run 0: the colour darkened; later runs: progressively lighter tints."""
        r, g, b = to_rgb(color)
        if not multi:
            return (r, g, b)
        if run_i == 0:
            return (r * 0.75, g * 0.75, b * 0.75)
        f = min(0.75, 0.35 + 0.2 * (run_i - 1))   # share of white mixed in
        return (r + (1 - r) * f, g + (1 - g) * f, b + (1 - b) * f)

    def style(run_i, single_style='-'):
        return single_style if not multi else ('-' if run_i == 0 else '--')
    fig, axes = plt.subplots(2, 2, figsize=(15, 9), dpi=100, sharex=False)
    (ax1, ax2), (ax3, ax4) = axes
    fig.suptitle('Training progress' + ('' if multi else f' -- {series[0][0]}'), fontsize=13)

    def col(run_i, metric_color):
        return shade(metric_color, run_i)

    def tag(label, metric):
        return f'{label}: {metric}' if multi else metric

    # 1. Policy learning
    ax1b = ax1.twinx()
    for i, (label, sr) in enumerate(series):
        p = sr.get('policy')
        if p is None:
            continue
        ax1.plot(p['x'], p['target_h'], color=col(i, '#7f8c8d'), lw=1.2, ls=style(i),
                 label=tag(label, 'target H'))
        ax1.plot(p['x'], p['ce'], color=col(i, '#2c3c8c'), lw=1.2, ls=style(i),
                 label=tag(label, 'CE over legal moves'))
        g0, g1 = p['gap_raw'][:max(1, len(p['gap_raw']) // 10)].mean(), p['gap_raw'][-max(1, len(p['gap_raw']) // 10):].mean()
        ax1b.plot(p['x'], p['gap'], color=col(i, '#c0392b'), lw=2.0, ls=style(i),
                  label=tag(label, f'gap {g0:.3f} -> {g1:.3f} (first/last tenth)'))
        r = sr.get('route')
        if r is not None:
            ax1b.plot(r['x'], r['ratio'], color=col(i, '#9a5a0e'), lw=1.0, ls=style(i, '-.'),
                      label=tag(label, 'route head error / always-mean'))
    ax1.set_title('1. Policy learning  (WANT: gap falling)')
    ax1.set_ylabel('nats (target H, CE)')
    ax1b.set_ylabel('gap / route ratio', color='#c0392b')
    _merge_legends(ax1, ax1b)

    # 2. Value head
    ax2b = ax2.twinx()
    for i, (label, sr) in enumerate(series):
        v = sr.get('value')
        if v is None:
            continue
        ax2.plot(v['x'], v['top'], color=col(i, '#2a7349'), lw=1.5, ls=style(i),
                 label=tag(label, 'top-pick %'))
        ax2b.plot(v['x'], v['calib'], color=col(i, '#7b3fa0'), lw=1.5, ls=style(i, '--'),
                  label=tag(label, f'calibration (end {v["calib"][-1]:+.3f})'))
    ax2b.axhline(0, color='#999999', lw=0.8)
    ax2.set_title('2. Value head  (WANT: top-pick up, calibration near 0)')
    ax2.set_ylabel('top-pick %')
    ax2b.set_ylabel('avg prediction - avg target', color='#7b3fa0')
    _merge_legends(ax2, ax2b)

    # 3. Decisiveness
    ax3b = ax3.twinx()
    for i, (label, sr) in enumerate(series):
        g = sr.get('games')
        if g is None:
            continue
        ax3.plot(g['x'], g['win'], color=col(i, '#2c3c8c'), lw=1.5, ls=style(i),
                 label=tag(label, 'natural wins %'))
        if 'rare' in g:
            ax3.plot(g['wx'], g['rare'], color=col(i, '#9a5a0e'), lw=1.0, ls=style(i, ':'),
                     label=tag(label, 'rare goods % of wins'))
            ax3b.plot(g['wx'], g['win_len'], color=col(i, '#7f8c8d'), lw=1.2, ls=style(i, '--'),
                      label=tag(label, 'median win length'))
    ax3.set_ylim(0, 100)
    ax3.set_title('3. Self-play decisiveness')
    ax3.set_ylabel('%')
    ax3b.set_ylabel('moves')
    _merge_legends(ax3, ax3b)

    # 4. Seat balance
    seat_colors = ['#2c3c8c', '#c0392b', '#2a7349']
    for i, (label, sr) in enumerate(series):
        g = sr.get('games')
        if g is None or 'seat' not in g:
            continue
        for k, line in enumerate(g['seat']):
            ax4.plot(g['wx'], line, lw=1.4,
                     color=col(i, seat_colors[k % 3]), ls=style(i),
                     label=tag(label, f'seat {k} ({line[-1]:.0f}% at end)'))
    ax4.axhline(100 / 3, color='#999999', lw=0.8, ls='--')
    ax4.set_ylim(0, 100)
    ax4.set_title('4. Seat balance  (share of natural wins; fair = 33%)')
    ax4.set_ylabel('%')
    ax4.legend(loc='upper right', fontsize=8)

    for ax in (ax1, ax2, ax3, ax4):
        ax.set_xlabel('hours since run start')
        ax.grid(True, alpha=0.3)
    plt.tight_layout(rect=[0, 0, 1, 0.96])
    if save_path:
        plt.savefig(save_path, dpi=100)
        print(f'  Dashboard saved to {save_path}')
    else:
        plt.show()


def _merge_legends(ax, ax_twin):
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax_twin.get_legend_handles_labels()
    if h1 or h2:
        ax_twin.legend(h1 + h2, l1 + l2, loc='best', fontsize=8)


def fetch_remote_value_checks(log_path, ssh_password):
    """SSH to the laptop actor host and return raw log lines containing 'Value check'.

    Requires paramiko (pip install paramiko).  The remote log is assumed to have
    the same filename as the local log, located at _REMOTE_LOG_DIR.
    Returns a list of raw log line strings (may be empty on any failure).
    """
    try:
        import paramiko
    except ImportError:
        print('  Remote log fetch skipped — run: pip install paramiko')
        return []

    import os
    log_name   = os.path.basename(log_path)
    remote_log = f'{_REMOTE_LOG_DIR}/{log_name}'

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        print(f'  Connecting to {_REMOTE_SSH_USER}@{_REMOTE_SSH_HOST} ...')
        client.connect(_REMOTE_SSH_HOST, username=_REMOTE_SSH_USER,
                       password=ssh_password, timeout=10)
        _, stdout, _ = client.exec_command(f"grep 'Value check' '{remote_log}'")
        lines = stdout.read().decode('utf-8', errors='replace').splitlines()
        client.close()
        print(f'  Fetched {len(lines)} remote value check lines from {remote_log}')
        return lines
    except Exception as e:
        print(f'  SSH fetch failed ({_REMOTE_SSH_USER}@{_REMOTE_SSH_HOST}): {e}')
        return []


def _penalty_multiplier(move, max_moves):
    """Time-penalty multiplier for a move, as in Mali_BaState (mali_ba_state_core.cc):
    1x up to a third of max_moves, 2x to 1.7/3, 4x to 2.4/3, 7x beyond."""
    import math
    if move <= 0:
        return 0
    if move <= math.trunc(max_moves / 3):
        return 1
    if move <= math.trunc(1.7 / 3 * max_moves):
        return 2
    if move <= math.trunc(2.4 / 3 * max_moves):
        return 4
    return 7


def _remaining_penalty_fraction(move, length, max_moves):
    """Share of a game's total time penalty that falls AFTER `move`."""
    total = sum(_penalty_multiplier(t, max_moves) for t in range(1, length + 1))
    if total <= 0:
        return 0.0
    after = sum(_penalty_multiplier(t, max_moves) for t in range(move + 1, length + 1))
    return after / total


def training_targets_at(info, move, max_moves):
    """Each player's value-head TRAINING TARGET at `move` in a finished game.

    With gamma = 1 the target is the final return plus every per-move reward still
    to come, i.e. the time penalties after this move -- not the final return
    itself. Penalties grow with the move count, so mid-game targets sit well below
    the final return: measured on the C003 buffer, a timeout leader's target is
    -0.05 at 200 moves before the end and +0.10 only at the end; a winner's is
    +0.88 at 200 before. Each player's logged penalty total is spread over the
    game by the penalty tiers; this reproduces the buffer's exact targets (0.001
    vs 0.000 at 100 moves before the end, -0.054 vs -0.054 at 200).
    Falls back to the final return if the log has no intermediate rewards.
    """
    ret = info['returns']
    inter = info.get('inter_rewards')
    if not inter or len(inter) != len(ret):
        return list(ret)
    f = _remaining_penalty_fraction(move, info['game_length'], max_moves)
    return [r + i * f for r, i in zip(ret, inter)]


def _game_outcomes(data):
    """(actor, game_n) -> outcome info. Shared by the value-check CSV and the
    calibration report so both join value checks to games identically.

    Returns come from each game's own FINISHED line. This previously paired
    games[i] with received[i] by log order, but the two lists are not in the same
    order: on B007, 172 of 672 games (26%) were matched to another game's result
    and 80 timeouts were given a win's returns -- so the value-check CSV and plot
    marked the wrong player as winner for about a quarter of games. The FINISHED
    returns were verified complete and consistent (every win max 1.0, every
    timeout max 0.1). 'order' is the game's position in finish order.
    """
    game_info = {}
    for i, g in enumerate(data['games']):
        returns = g['returns']
        # Always use max(returns) for winner — the trigger field records which player
        # caused the end-game condition, not necessarily the player with the highest score.
        winner_idx = returns.index(max(returns)) if returns else -1
        if g['is_win']:
            win_type = 'timbuktu' if 'Timbuktu' in g.get('reason', '') else 'rare'
        else:
            win_type = ''
        game_info[(g['actor'], g['game_n'])] = {
            'order':             i,
            'outcome':           'win' if g['is_win'] else 'timeout',
            'win_type':          win_type,
            'winner_player':     f'P{winner_idx}' if winner_idx >= 0 else '?',
            'winner_idx':        winner_idx,
            'game_length':       g['moves'],
            'returns':           list(returns) if returns else [],
            'inter_rewards':     g.get('inter_rewards'),
        }
    return game_info


def value_calibration_rows(data):
    """One row per local value check matched to its finished game: the leader's and
    the others' predictions and training targets, top-pick hit, mean |error|, the
    game's finish order and time. Shared by the calibration report and the dashboard."""
    import statistics as st
    info = _game_outcomes(data)
    games = data['games']
    rows = []
    for vc in data.get('value_checks', []):
        gi = info.get((vc['actor'], vc['game_n']))
        if gi is None or not gi['returns']:
            continue
        pred = [vc['p0'], vc['p1'], vc['p2']]
        if any(v is None for v in pred):
            continue
        # Compare with what the value head is trained toward at THIS move: the final
        # return plus the time penalties still to come (training_targets_at).
        ret = training_targets_at(gi, vc['move'], data.get('max_play_moves', 420))[:len(pred)]
        w = gi['winner_idx']
        kind = ('timeout' if gi['outcome'] == 'timeout'
                else 'Timbuktu win' if gi['win_type'] == 'timbuktu' else 'rare-goods win')
        others = [i for i in range(len(pred)) if i != w]
        rows.append({
            'kind': kind, 'move': vc['move'], 'order': gi['order'],
            'time': games[gi['order']].get('time'),
            'lead_pred': pred[w], 'lead_act': ret[w],
            'oth_pred': st.mean(pred[i] for i in others),
            'oth_act': st.mean(ret[i] for i in others),
            'top_pred': max(pred),
            'hit': pred.index(max(pred)) == w,
            'abs_err': st.mean(abs(pred[i] - ret[i]) for i in range(len(pred))),
        })
    return rows


def print_value_calibration(data):
    """How well the value head's mid-game predictions match what games actually return.

    Why this exists: until B008 the value head trained on ~88% win positions while
    ~84% of games timed out. Measured on B007 (after fixing the game/result join),
    it picked the eventual leader 51% of the time (chance 33%) but was too
    optimistic about everyone: average prediction per player +0.01 against an
    average actual return of -0.35, mostly from trailing players (predicted about
    -0.08, actual -0.63). B008 rebalanced the training mix toward timeouts; if that
    works, the average prediction should drift down toward the actual.

    Since 2026-10-01 predictions are compared with each player's TRAINING TARGET at
    that move -- final return plus the time penalties still to come, which is what
    the value head is actually trained toward -- instead of the final return. Mid-game
    targets are well below final returns (a timeout leader's is about -0.05 at move
    200, +0.10 only at the cap), so the earlier final-return comparison understated
    how optimistic the value head is early in the game.

    Uses local value checks only (laptop actors log to the laptop's own log).
    """
    import statistics as st
    rows = value_calibration_rows(data)

    print()
    print('─' * 60)
    print('  VALUE HEAD CALIBRATION  (mid-game value checks vs training targets)')
    print('─' * 60)
    if not rows:
        print('  No value checks could be matched to finished games.')
        return
    games = {r['order'] for r in rows}
    print(f'  {len(rows):,} value checks from {len(games):,} games '
          f'(local actors; moves {min(r["move"] for r in rows)}-{max(r["move"] for r in rows)})')
    print('  "target" = what the value head is trained toward at that move: the final')
    print('  return plus the time penalties still to come (below the final return mid-game).')
    print('  "leader" = player with the highest actual return (the winner, or the')
    print('  leader at timeout). Top-pick = value head rates that player highest;')
    print('  chance is 33% with three players.')
    print()
    print('  WHAT WE WANT TO SEE (judge by trend, not by any one number):')
    print('   - "avg per player" pred moving toward its target. This is the fairest')
    print('     calibration check: it does not depend on knowing who won.')
    print('   - top-pick rising further above 33%, and mean |err| falling.')
    print('  Note: mid-game predictions SHOULD be less extreme than final results, because')
    print('  the outcome is still uncertain -- a winner predicted at +0.2 at move 200 is')
    print('  not by itself an error.')
    print()
    hdr = (f'  {"":15} {"checks":>7}  {"leader pred / target":>21}  '
           f'{"others pred / target":>21}  {"top-pick":>8}  {"mean |err|":>10}')
    print(hdr)

    def line(label, rs):
        if not rs:
            return
        print(f'  {label:15} {len(rs):7,}  '
              f'{st.mean(r["lead_pred"] for r in rs):+9.2f} / {st.mean(r["lead_act"] for r in rs):+.2f}  '
              f'{st.mean(r["oth_pred"] for r in rs):+9.2f} / {st.mean(r["oth_act"] for r in rs):+.2f}  '
              f'{100 * sum(r["hit"] for r in rs) / len(rs):7.0f}%  '
              f'{st.mean(r["abs_err"] for r in rs):10.3f}')

    for kind in ('timeout', 'Timbuktu win', 'rare-goods win'):
        line(kind, [r for r in rows if r['kind'] == kind])
    line('ALL', rows)
    ap = st.mean((r['lead_pred'] + 2 * r['oth_pred']) / 3 for r in rows)
    aa = st.mean((r['lead_act'] + 2 * r['oth_act']) / 3 for r in rows)
    print(f'  {"avg per player":15} {len(rows):7,}  {ap:+9.2f} / {aa:+.2f}   '
          f'<- positive gap = too optimistic about everyone')

    # Does the value head use the move-count plane? Near the cap, a timeout
    # leader's true value converges on its target (the final return, +0.1, at the cap).
    to = [r for r in rows if r['kind'] == 'timeout']
    if to:
        print()
        print('  Timeout games by move -- the leader\'s prediction should approach its')
        print('  target as the move cap nears, if the move-count plane is being used:')
        print('  WANT: "leader pred" close to "target" in the later move buckets.')
        for lo, hi in ((0, 260), (260, 320), (320, 380), (380, 10 ** 6)):
            b = [r for r in to if lo <= r['move'] < hi]
            if b:
                rng = f'{lo}-{hi - 1}' if hi < 10 ** 6 else f'{lo}+'
                print(f'    moves {rng:>8}: leader pred {st.mean(r["lead_pred"] for r in b):+.2f} '
                      f'(target {st.mean(r["lead_act"] for r in b):+.2f}), '
                      f'top-pick {100 * sum(r["hit"] for r in b) / len(b):.0f}%  [{len(b)} checks]')

    # Trend over the run: is it improving?
    order = sorted(games)
    if len(order) >= 30:
        print()
        print('  Over the run (games in thirds, by arrival order):')
        print('  WANT: "avg/player pred" moving toward its target, top-pick rising, mean |err|')
        print('  falling. Flat across thirds = no change yet.')
        cut = [order[len(order) * k // 3] for k in (1, 2)]
        for label, lo, hi in (('first third', -1, cut[0]), ('middle third', cut[0], cut[1]),
                              ('last third', cut[1], order[-1] + 1)):
            b = [r for r in rows if (lo <= r['order'] < hi if lo >= 0 else r['order'] < hi)]
            bt = [r for r in b if r['kind'] == 'timeout']
            if b:
                bp = st.mean((r['lead_pred'] + 2 * r['oth_pred']) / 3 for r in b)
                ba = st.mean((r['lead_act'] + 2 * r['oth_act']) / 3 for r in b)
                print(f'    {label:12}: avg/player pred {bp:+.2f} (target {ba:+.2f})   '
                      f'top-pick {100 * sum(r["hit"] for r in b) / len(b):3.0f}%   '
                      f'mean |err| {st.mean(r["abs_err"] for r in b):.3f}')


def write_value_check_csv(data, log_path, ssh_password=None):
    """Write value check entries joined with game outcomes to a CSV, one per log.

    The file is value_checks_<log name>.csv and is overwritten on each run: every
    run covers the whole log, so an older copy never holds anything the new one
    lacks. (Until 2026-10-08 each run wrote a new timestamped file; 400 had piled up.)

    Uses the actor's internal episode number (game_n) as the 'game' column.
    Winner is determined from max(returns) rather than the trigger field.
    If ssh_password is given, also fetches remote-actor value checks from the
    laptop at _REMOTE_SSH_HOST and merges them into the output.
    """
    import csv
    import os

    local_checks = data.get('value_checks', [])

    # Optionally merge remote value checks (actors >= 100000 running on the laptop)
    remote_lines = fetch_remote_value_checks(log_path, ssh_password) if ssh_password else []
    remote_checks = []
    for line in remote_lines:
        m = RE_VALUE_CHECK.search(line)
        if m:
            vals  = [float(v.strip().strip("'")) for v in m.group(4).split(',')]
            exempt = m.group(6) or ('clear_winner' if m.group(7) else None)
            remote_checks.append({
                'actor':  int(m.group(1)),
                'game_n': int(m.group(2)),
                'move':   int(m.group(3)),
                'p0': vals[0] if len(vals) > 0 else None,
                'p1': vals[1] if len(vals) > 1 else None,
                'p2': vals[2] if len(vals) > 2 else None,
                'thresh': float(m.group(5)) if m.group(5) else None,
                'exempt': exempt,
            })

    value_checks = local_checks + remote_checks
    if not value_checks:
        print('  No value check entries found — skipping CSV export.')
        return

    # Build (actor, episode_num) → outcome info.
    # games[i] and received[i] are paired in log order.
    # We use received returns for winner determination since the surviving-games
    # display is also built from received returns.
    game_info = _game_outcomes(data)

    log_stem = os.path.splitext(os.path.basename(log_path))[0]
    if os.path.isdir('/media/robp/UD/Projects'):
        out_dir = '/media/robp/UD/Projects/open_spiel'
    else:
        _rel = os.path.join(os.path.dirname(__file__), '../../../../../../Projects/open_spiel')
        _rel = os.path.normpath(_rel)
        out_dir = _rel if os.path.isdir(_rel) else os.path.dirname(os.path.abspath(log_path))
    csv_path = os.path.join(out_dir, f'value_checks_{log_stem}.csv')

    rows = []
    for vc in value_checks:
        info = game_info.get((vc['actor'], vc['game_n']))
        if info is None or not info['returns']:
            continue  # no matching finished game (e.g. early-terminated)
        p_vals = [vc['p0'], vc['p1'], vc['p2']]
        widx = info['winner_idx']
        winner_val = p_vals[widx] if 0 <= widx < len(p_vals) else ''
        exempt_str = f"exempt={vc['exempt']}" if vc['exempt'] else 'exempt=none'
        tgt = training_targets_at(info, vc['move'], data.get('max_play_moves', 420))
        w_ret = info['returns'][widx] if 0 <= widx < len(info['returns']) else ''
        w_tgt = tgt[widx] if 0 <= widx < len(tgt) else ''
        rows.append([
            info['outcome'], info['win_type'], vc['game_n'], vc['move'],
            f'{winner_val:.4f}' if isinstance(winner_val, float) else winner_val,
            f"{vc['p0']:.4f}", f"{vc['p1']:.4f}", f"{vc['p2']:.4f}",
            info['winner_player'], info['game_length'],
            exempt_str,
            f'{w_ret:.4f}' if isinstance(w_ret, float) else w_ret,
            f'{w_tgt:.4f}' if isinstance(w_tgt, float) else w_tgt,
        ])

    if not rows:
        print('  No matched value check rows — skipping CSV export.')
        return None

    with open(csv_path, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['outcome', 'win_type', 'game', 'move', 'winner_value',
                         'p0', 'p1', 'p2', 'winner_player', 'game_length', 'exempt',
                         'winner_return', 'winner_target'])
        for row in rows:
            writer.writerow(row)

    print(f'  Value check CSV: {csv_path}  ({len(rows)} rows)')
    return csv_path


def plot_value_checks(csv_path):
    """Winner's predicted value vs move, one line per game, in three panels by outcome."""
    import csv
    import matplotlib.pyplot as plt

    # Load and sort
    rows = []
    with open(csv_path, newline='') as f:
        for row in csv.DictReader(f):
            rows.append({
                'outcome':      row['outcome'],
                'win_type':     row.get('win_type', ''),
                'game':         int(row['game']),
                'move':         int(row['move']),
                'winner_value': float(row['winner_value']) if row['winner_value'] else None,
                # absent in CSVs written before 2026-10-01
                'winner_target': float(row['winner_target']) if row.get('winner_target') else None,
            })
    rows.sort(key=lambda r: (r['outcome'], r['game'], r['move']))

    # Group by game
    games = {}
    for r in rows:
        g = r['game']
        if g not in games:
            games[g] = {'outcome': r['outcome'], 'win_type': r['win_type'], 'moves': [], 'values': [],
                        'targets': []}
        if r['winner_value'] is not None:
            games[g]['moves'].append(r['move'])
            games[g]['values'].append(r['winner_value'])
            games[g]['targets'].append(r['winner_target'])

    # One window, three panels -- timeouts, Timbuktu wins, rare-goods wins -- on
    # shared axes, so the same height means the same value in every panel.
    #
    # A panel with many games turns into a solid block of colour, so above
    # LINES_LIMIT games it shows the spread instead: shaded bands for the middle
    # 50% and 80% of games at each move, ~25 randomly chosen games for texture,
    # and the median. Whenever there are enough games it also shows the median of
    # the earliest and latest thirds (by game number), which is the trend that
    # matters: is the value head's view of these games changing with training?
    import random as _rnd
    import numpy as _np
    LINES_LIMIT, SAMPLE_LINES, TREND_MIN = 60, 25, 30
    panels = (
        ('Timeouts',        'red',       lambda d: d['outcome'] == 'timeout'),
        ('Timbuktu wins',   'steelblue', lambda d: d['outcome'] == 'win' and d['win_type'] == 'timbuktu'),
        ('Rare-goods wins', 'green',     lambda d: d['outcome'] == 'win' and d['win_type'] != 'timbuktu'),
    )

    def _median_by_move(sel):
        by = {}
        for d in sel:
            for m, v in zip(d['moves'], d['values']):
                by.setdefault(m, []).append(v)
        ms = sorted(by)
        return ms, by

    fig, axes = plt.subplots(3, 1, figsize=(10, 11), sharex=True, sharey=True)
    for ax, (title, colour, keep) in zip(axes, panels):
        sel = [d for _, d in sorted(games.items()) if keep(d) and d['moves']]
        ms, by = _median_by_move(sel)
        if not sel:
            ax.set_title(f'{title} (no games)')
            ax.axhline(0, color='black', linewidth=0.8, linestyle='--')
            continue
        if len(sel) <= LINES_LIMIT:
            for d in sel:
                ax.plot(d['moves'], d['values'], color=colour, alpha=0.5, linewidth=1.0)
            subtitle = ''
        else:
            pct = {q: [_np.percentile(by[m], q) for m in ms] for q in (10, 25, 75, 90)}
            ax.fill_between(ms, pct[10], pct[90], color=colour, alpha=0.15, label='middle 80%')
            ax.fill_between(ms, pct[25], pct[75], color=colour, alpha=0.30, label='middle 50%')
            for d in _rnd.Random(0).sample(sel, SAMPLE_LINES):
                ax.plot(d['moves'], d['values'], color=colour, alpha=0.35, linewidth=0.8)
            subtitle = f'; bands + {SAMPLE_LINES} sample games'
        ax.plot(ms, [_np.median(by[m]) for m in ms], color='black', linewidth=2.5, label='median')
        # Where the predictions SHOULD be: the training target for the eventual
        # winner/leader at each move (final return + time penalties still to come).
        tby = {}
        for d in sel:
            for m, t in zip(d['moves'], d['targets']):
                if t is not None:
                    tby.setdefault(m, []).append(t)
        if tby:
            tm = sorted(tby)
            ax.plot(tm, [_np.median(tby[m]) for m in tm], color='darkorange', linewidth=2.5,
                    linestyle='-.', label='training target')
        if len(sel) >= TREND_MIN:
            third = len(sel) // 3
            for part, style, lab in ((sel[:third], ':', 'earliest third'),
                                     (sel[-third:], '--', 'latest third')):
                pm, pb = _median_by_move(part)
                ax.plot(pm, [_np.median(pb[m]) for m in pm], color='black', linewidth=1.6,
                        linestyle=style, label=f'median, {lab}')
        ax.legend(loc='lower right', fontsize=8)
        ax.axhline(0, color='black', linewidth=0.8, linestyle='--')
        ax.set_title(f'{title} ({len(sel)} games{subtitle})')
        ax.set_ylabel('Value head (winner)')
        ax.grid(alpha=0.3)
    axes[-1].set_xlabel('Move')
    fig.suptitle('Value checks — eventual winner\'s predicted value by move\n'
                 '(orange: what the value head is trained toward at that move)', fontsize=12)
    plt.tight_layout()
    plt.show()


def _largest_l3_cpus():
    """CPU list sharing the largest L3 (the V-cache CCD on a 7950X3D), e.g. '0-7,16-23'.

    Returns None when every core shares one L3, so there is nothing to pin to.
    """
    import glob
    groups = {}
    for path in glob.glob('/sys/devices/system/cpu/cpu[0-9]*/cache/index3'):
        try:
            size = open(os.path.join(path, 'size')).read().strip()
            cpus = open(os.path.join(path, 'shared_cpu_list')).read().strip()
        except OSError:
            continue
        kb = int(size.rstrip('K')) if size.endswith('K') else 0
        groups[cpus] = kb
    if len(groups) < 2:
        return None
    return max(groups, key=groups.get)


def _inference_server_pid(log_path):
    """(pid, how_found) of this machine's live inference server, or (None, reason).

    Exact when the server logged its pid (runs started after 2026-10-06). For older
    runs, falls back to nvidia-smi: of the GPU processes, the trainer holds the replay
    buffer (tens of GB resident) and the server only a few GB, so take the smaller.
    """
    import socket
    import subprocess
    host = socket.gethostname()
    pid = None
    pat = re.compile(r'InferenceServer: pid (\d+) on host (\S+)')
    try:
        with open(log_path, errors='ignore') as f:
            for line in f:
                if 'InferenceServer: pid' in line:
                    m = pat.search(line)
                    if m and m.group(2) == host:
                        pid = int(m.group(1))
    except OSError:
        pass
    if pid is not None:
        if os.path.exists(f'/proc/{pid}'):
            return pid, 'from the log'
        return None, 'the inference server logged by this run is no longer running'
    try:
        out = subprocess.run(['nvidia-smi', '--query-compute-apps=pid', '--format=csv,noheader'],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None, 'nvidia-smi is not available'
    cands = []
    for tok in out.split():
        try:
            p = int(tok.strip(','))
            with open(f'/proc/{p}/cmdline', 'rb') as f:
                cmd = f.read()
            if b'multiprocessing' not in cmd:
                continue
            with open(f'/proc/{p}/status') as f:
                rss = next((int(l.split()[1]) for l in f if l.startswith('VmRSS:')), 0)
            cands.append((rss, p))
        except (ValueError, OSError):
            continue
    if len(cands) < 2:
        return None, 'no running training run found on this machine'
    return min(cands)[1], 'guessed from nvidia-smi as the GPU process using the least memory, so check it'


def print_pin_command(log_path):
    """Print the taskset command that pins the inference server to the large-L3 cores."""
    import subprocess
    cpus = _largest_l3_cpus()
    if cpus is None:
        return
    pid, how = _inference_server_pid(log_path)
    if pid is None:
        print(f'Inference server pinning: skipped ({how}).')
        return
    try:
        cur = subprocess.run(['taskset', '-cp', str(pid)], capture_output=True,
                             text=True, timeout=5).stdout.split(':')[-1].strip()
    except (OSError, subprocess.SubprocessError):
        cur = ''
    if cur == cpus:
        print(f'Inference server (pid {pid}) is already pinned to CPUs {cpus}.')
        return
    print(f'Run this command to pin inference server process ({how}):')
    print(f'  taskset -cp {cpus} {pid}')


def main():
    parser = argparse.ArgumentParser(description='Analyze a mali_ba training log.')
    parser.add_argument('log_file', help='Path to the training log file')
    parser.add_argument('--window', type=int, default=15,
                        help='Rolling window size for win-rate trend (default: 30)')
    parser.add_argument('--plot', action='store_true', default=None,
                        help='Show charts without prompting')
    parser.add_argument('--no-plot', action='store_true',
                        help='Skip charts without prompting')
    parser.add_argument('--ssh-password', default=None, metavar='PASSWORD',
                        help=f'SSH password for {_REMOTE_SSH_USER}@{_REMOTE_SSH_HOST} '
                             f'to fetch remote-actor value checks and merge into CSV')
    parser.add_argument('--batch-size', type=int, default=None, metavar='N',
                        help='Training batch size, used to compute sample reuse. Only needed '
                             'for logs predating the "Policy rows used" line, which states it.')
    parser.add_argument('--compare', action='append', default=[], metavar='LOG',
                        help='Another training log to overlay on the progress dashboard '
                             '(repeatable), e.g. --compare train_runD034.log')
    parser.add_argument('--save-dashboard', default=None, metavar='FILE.png',
                        help='Write the progress dashboard to a PNG instead of showing it '
                             '(works without a display)')
    parser.add_argument('--cost-chart', action='store_true', default=False,
                        help='Also show the self-play search-cost chart (throughput, not learning)')
    parser.add_argument('--show-early-terminations', action='store_true', default=False,
                        help='Include the EARLY TERMINATIONS section (long; off by default)')
    parser.add_argument('--game-stats', type=int, nargs='?', const=300, default=0, metavar='N',
                        help='Also replay the last N desktop games (300 if no number is given) '
                             'and report how they played out: length, endings, dry boards, '
                             'paying with goods, scoring. --compare logs get a column each. '
                             'Put it after the log file name.')
    args = parser.parse_args()

    print(f'Parsing {args.log_file} ...')
    data = parse_log(args.log_file)
    report(data, window=args.window, show_early_terminations=args.show_early_terminations,
           batch_size_arg=args.batch_size)
    print_value_calibration(data)
    print()
    csv_path = write_value_check_csv(data, args.log_file, ssh_password=args.ssh_password)

    if args.game_stats > 0:
        # Its own process: it needs pyspiel, which the rest of this script does not.
        import subprocess
        section('HOW THE GAMES PLAY OUT')
        sys.stdout.flush()
        tool = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tools', 'game_report.py')
        done = subprocess.run([sys.executable, tool, args.log_file, *args.compare,
                               '--games', str(args.game_stats)])
        if done.returncode:
            print('  The game report failed (see above); the rest of this analysis is unaffected.')

    print()
    print_pin_command(args.log_file)
    print()

    if args.no_plot:
        show_charts = False
    elif args.plot:
        show_charts = True
    else:
        try:
            ans = input('Show charts? [Y/n]: ').strip().lower()
            show_charts = ans in ('', 'y', 'yes')
        except (EOFError, KeyboardInterrupt):
            show_charts = False

    def _run_label(path):
        stem = os.path.splitext(os.path.basename(path))[0]
        return stem.replace('train_run', '') or stem

    if args.save_dashboard or args.compare:
        # Progress dashboard first: it is the chart that says whether the run learned.
        runs = [(_run_label(args.log_file), data)]
        for other in args.compare:
            print(f'Parsing {other} for comparison ...')
            runs.append((_run_label(other), parse_log(other)))
        plot_training_dashboard(runs, save_path=args.save_dashboard)
    if show_charts:
        if not (args.save_dashboard or args.compare):
            plot_training_dashboard([(_run_label(args.log_file), data)])
        if csv_path:
            plot_value_checks(csv_path)
        if args.cost_chart:
            plot_search_cost(data.get('search_costs', []), window=args.window,
                             run_start=data.get('first_time'))
        mcts_games = [g for g in data['games'] if not g['is_bootstrap']]
        plot_win_rate(mcts_games, window=args.window,
                     trainer_losses=data.get('trainer_losses', []),
                     run_start=data.get('first_time'))


if __name__ == '__main__':
    main()
