"""Head-to-head strength evaluation for Mali-Ba agents.

Why this exists
---------------
Self-play win rate cannot measure whether an agent is improving. Both sides improve
together, so the figure mostly reflects how often games reach a win condition before
the move cap -- it sat near 34% across runs 113, A002, A003 and A004 while the agent
was, as far as anything showed, learning normally.

Strength has to be measured against a FIXED reference. This plays one agent against
another and reports a record.

Three-player note
-----------------
Mali-Ba has three seats, so "A vs B" means A takes some seats and B the rest. With A in
one seat and B in two, two equally strong agents each win a seat's share, so A's
expected win rate is 1/3. Above that means A is stronger. Seats are rotated so each
agent plays every position an equal number of times -- the game has a known turn-order
advantage, and without rotation that alone would decide the result.

Games that reach the move cap have no winner and are left out of the win share, so its
confidence interval depends on the games DECIDED, not the games played. The report also
gives a secondary share over every game, where a timed-out game counts for the agent
leading on score at the cap (tied leaders split it). A score lead at the cap is weaker
evidence than a win: read it beside the win share, not instead of it.

Agents are identified by the --save_model_path style stem, e.g.
mali_ba_agent_vA004.weights.h5, from which the _policy and _value files are derived.
Pass "heuristic" instead of a path to use the built-in heuristic player as a baseline
that needs no weights.

Examples
--------
    # current weights against the six-month-old v113, 60 games, A in one seat
    python ab_eval.py --agent_a mali_ba_agent_vA004.weights.h5 \
                      --agent_b mali_ba_agent_v113.weights.h5 --games 60

    # against the heuristic player, deeper search
    python ab_eval.py --agent_a mali_ba_agent_vA004.weights.h5 \
                      --agent_b heuristic --games 30 --sims 300

    # give A two seats instead of one (expected win rate 2/3 if equal)
    python ab_eval.py --agent_a A.weights.h5 --agent_b B.weights.h5 --a_seats 2

    # same network, different search: does a lower uct_c pick stronger moves?
    python ab_eval.py --agent_a D.weights.h5 --agent_b D.weights.h5 \
                      --uct_c_a 0.5 --uct_c_b 2.0 --heuristic_weight 0.30
"""

import argparse
from collections import Counter
import itertools
import math
import multiprocessing as mp
import os
import queue
import random
import sys
import time

HEURISTIC = "heuristic"


class _Recorder:
    """Collects recorded positions from finished games and writes the value-probe set."""

    def __init__(self, args):
        self.args = args
        self.games = []

    def add(self, rec):
        if rec is not None:
            self.games.append(rec)

    def save(self):
        import json
        import numpy as np
        if not self.games:
            print("  (no positions recorded)")
            return
        X, move, player, game, to_end, rets, ending = [], [], [], [], [], [], []
        for gi, g in enumerate(self.games):
            n = len(g["move"])
            X.append(g["obs"])
            move.append(g["move"]); player.append(g["player"])
            game.append(np.full(n, gi, np.int32))
            to_end.append((g["length"] - g["move"]).astype(np.int16))
            rets.append(np.repeat(g["returns"][None, :], n, axis=0))
            kind = ("timbuktu" if "Timbuktu" in g["reason"] else
                    "rare_goods" if "Rare good" in g["reason"] else "timeout")
            ending.extend([kind] * n)
        meta = dict(created=time.strftime("%Y-%m-%d %H:%M"), config_file=self.args.config_file,
                    agents=[a for a in (self.args.agent_a, self.args.agent_b, self.args.agent_c) if a],
                    sims=self.args.sims, heuristic_weight=self.args.heuristic_weight,
                    record_every=self.args.record_every, games=len(self.games),
                    obs_shape=list(self.games[0]["obs"].shape[1:]))
        np.savez_compressed(self.args.record_positions, X=np.concatenate(X),
                            move=np.concatenate(move), player=np.concatenate(player),
                            game=np.concatenate(game), moves_to_end=np.concatenate(to_end),
                            returns=np.concatenate(rets), ending=np.array(ending),
                            meta=json.dumps(meta))
        print(f"  recorded {sum(len(g['move']) for g in self.games):,} positions from "
              f"{len(self.games)} games -> {self.args.record_positions}")


class _Progress:
    """One self-updating status line on the terminal, e.g.
        game 123/504 (24%) | 12m elapsed, ~38m left | A 41 B 50 of 91 decided

    Written to /dev/tty, so it shows even when stdout and stderr are redirected to a
    log (the usual way ab_eval is run) and never ends up in that log. Without a
    terminal (background or nohup runs) it does nothing.
    """

    def __init__(self, total):
        self.total = total
        self.t0 = time.time()
        self.n = 0
        self.score = "starting up..."
        try:
            self.tty = open('/dev/tty', 'w')
        except OSError:
            self.tty = None
        self.update(0, self.score)

    def tick(self):
        """Redraw with the latest counts, so the clock moves between results."""
        self.update(self.n, self.score)

    @staticmethod
    def _fmt(sec):
        sec = int(sec)
        return f"{sec // 3600}h{(sec % 3600) // 60:02d}m" if sec >= 3600 else f"{sec // 60}m{sec % 60:02d}s"

    def update(self, n, score):
        self.n, self.score = n, score
        if self.tty is None:
            return
        el = time.time() - self.t0
        # The first results arrive only after start-up, so early estimates are wild.
        left = (f"~{self._fmt(el / n * (self.total - n))} left" if n >= 10
                else "estimating time left...")
        line = (f"game {n}/{self.total} ({100 * n // max(1, self.total)}%) | "
                f"{self._fmt(el)} elapsed, {left} | {score}")
        # Never wider than the terminal: a wrapped line can't be redrawn with \r, so
        # every update would leave a copy behind and the output would scroll.
        try:
            width = os.get_terminal_size(self.tty.fileno()).columns
        except OSError:
            width = 80
        if len(line) > width - 1:
            line = line[:max(10, width - 2)] + "…"
        try:
            self.tty.write("\r" + line + "\033[K")
            self.tty.flush()
        except OSError:
            self.tty = None

    def done(self):
        if self.tty is not None:
            try:
                self.tty.write("\n")
                self.tty.close()
            except OSError:
                pass


def _wilson(k, n, z=1.96):
    """Wilson score interval: behaves sensibly at small n and near 0 or 1,
    unlike the normal approximation."""
    if n == 0:
        return (0.0, 0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (p, max(0.0, centre - half), min(1.0, centre + half))


def _points_note(weight):
    return f', points {weight:g}' if weight else ''


def _build_agent(spec, game, shape, sims, uct_c, cache_size, heur_w, client=None,
                 blend_normalized=False, seat_relabel=False, mover_relative=False,
                 end_search=False, points_weight=0.0):
    """Returns a callable state -> action, or None for the heuristic player.

    With an InferenceClient, forward passes go to the batched GPU server and the
    evaluator never touches local models, so none are built here.
    """
    import numpy as np
    import pyspiel
    from open_spiel.python.algorithms import mcts
    from mali_ba.training_utils import (AlphaZeroEvaluator,
                                        create_mali_ba_policy_network,
                                        create_mali_ba_value_network)

    if spec == HEURISTIC:
        def act(state):
            return pyspiel.mali_ba.downcast_state(state).select_heuristic_random_action()
        return act, "heuristic"

    if client is not None:
        pm = vm = None
    else:
        pm, vm = _load_models(spec, game, shape)
    # heur_w=0 measures the NETWORKS alone; the training value (~0.35) measures the
    # agent as actually deployed. Both are defensible, but they must match across the
    # two agents, and at 0 the agents are weak enough that most games hit the move cap
    # and the comparison yields no decided games.
    ev = AlphaZeroEvaluator(game, pm, vm, heuristic_guidance_weight=heur_w,
                            cache_size=cache_size, client=client,
                            blend_normalized=blend_normalized, seat_relabel=seat_relabel,
                            mover_relative=mover_relative, end_search=end_search,
                            points_weight=points_weight)
    bot = mcts.MCTSBot(game=game, uct_c=uct_c, max_simulations=sims, evaluator=ev,
                       solve=False, dirichlet_noise=None,
                       child_selection_fn=mcts.SearchNode.puct_value, verbose=False)

    def act(state):
        if seat_relabel or mover_relative:
            ev.set_relabel_seat(state.current_player())   # this agent's seat, for the whole search
        ev.set_search_root(state)
        root = bot.mcts_search(state)
        # Greedy: evaluation should play each agent's best move, not sample.
        best = max(root.children, key=lambda c: c.explore_count)
        return best.action

    return act, os.path.basename(spec).replace(".weights.h5", "")


def _load_models(spec, game, shape):
    from mali_ba.training_utils import (create_mali_ba_policy_network,
                                        create_mali_ba_value_network)
    pol = spec.replace("weights.h5", "_policy.weights.h5")
    val = spec.replace("weights.h5", "_value.weights.h5")
    for p in (pol, val):
        if not os.path.exists(p):
            raise FileNotFoundError(f"missing weights file: {p}")
    pm = create_mali_ba_policy_network(shape, game.num_distinct_actions())
    vm = create_mali_ba_value_network(shape, game.num_players())
    pm.load_weights(pol)
    vm.load_weights(val)
    return pm, vm


def _start_server(spec, game, shape, n_slots, config_file, n_servers=1):
    """Start a batched GPU inference server holding one agent's weights.

    Returns (arena, proc, weights_queue, stop_event), or None if the server finds no
    GPU -- it refuses to serve on CPU, which would be far slower than the workers
    each inferring locally.
    """
    from mali_ba.inference_server import InferenceArena, start_servers
    obs_size = 1
    for d in shape:
        obs_size *= d
    arena = InferenceArena(n_slots, obs_size, game.num_distinct_actions(),
                           game.num_players())
    stop = mp.Event()
    # max_batch = n_slots: every worker waiting on this agent fits in one batch.
    proc, wq = start_servers(arena, shape, {"config_file": config_file}, stop,
                             n_servers=n_servers, max_batch=n_slots, cpus='auto')
    if not arena.gpu_ok.wait(180):
        stop.set()
        proc.join(timeout=15)
        return None
    pm, vm = _load_models(spec, game, shape)
    wq.put((pm.get_weights(), vm.get_weights()))
    if not arena.ready.wait(600):
        raise RuntimeError("inference server did not become ready within 600s")
    return arena, proc, wq, stop


def _start_servers(args, side_specs, game, shape, nw, name_fn):
    """One inference server per distinct network. Returns (arenas by side, servers)."""
    arenas, servers = {}, []
    if not args.inference_server:
        return arenas, servers
    by_spec = {}
    for side, spec in side_specs:
        if spec == HEURISTIC:
            continue
        if spec not in by_spec:
            print(f"starting inference server for {name_fn(spec)} ...", flush=True)
            srv = _start_server(spec, game, shape, nw, args.config_file,
                                args.inference_servers)
            if srv is None:
                print("  no usable GPU: the server refused to serve, so workers "
                      "will infer on the CPU")
                for _, (_, proc, _, stop) in servers:
                    stop.set()
                    proc.join(timeout=15)
                return {}, []
            by_spec[spec] = srv
            servers.append((name_fn(spec), srv))
        arenas[side] = by_spec[spec][0]
    return arenas, servers


def _stop_servers(servers):
    stats = []
    for name, (arena, proc, wq, stop) in servers:
        stats.append((name, arena.stats()))
        stop.set()
        from mali_ba.inference_server import STOP
        wq.put(STOP)
        proc.join(timeout=30)
        if proc.is_alive():
            proc.terminate()
    return stats


def _main_three_way(args, game, shape, nseats, name_fn, uct_a, uct_b, uct_c):
    """A, B and C each take one seat; all 6 seat orders are played equally often."""
    specs = {"a": args.agent_a, "b": args.agent_b, "c": args.agent_c}
    names = {s: name_fn(sp) for s, sp in specs.items()}
    ucts = {"a": uct_a, "b": uct_b, "c": uct_c}
    orders = list(itertools.permutations("abc"))          # seating per seat 0..2
    per_order = max(1, math.ceil(args.games / len(orders)))
    total = per_order * len(orders)
    for s in "abc":
        print(f"{s.upper()} = {names[s]}" + ("" if specs[s] == HEURISTIC
                                             else f"  (uct_c={ucts[s]}, guidance={args._hw[s]}"
                                                  f"{', seat-relabel' if getattr(args, 'seat_relabel_' + s) else ''}"
                                                  f"{', mover-relative' if getattr(args, 'mover_relative_' + s) else ''}"
                                                  f"{', end-search' if getattr(args, 'end_search_' + s) else ''}{_points_note(getattr(args, 'points_weight_' + s))})"))
    print(f"{args.sims} sims/move, heuristic_weight={args.heuristic_weight}, "
          f"three-way: one seat each")
    print(f"{total} games ({per_order} per seat order), expected win share if equal: 0.333")
    print()
    # Orders interleaved, so a partial run is balanced across seat orders.
    jobs = []
    for i in range(per_order):
        for j, order in enumerate(orders):
            jobs.append((order, order, args.seed + (j * per_order + i) * 7919))
    nw = max(1, min(args.workers, len(jobs)))
    buckets = [jobs[i::nw] for i in range(nw)]
    recorder = _Recorder(args) if args.record_positions else None
    cfg = dict(record_every=args.record_every if recorder else 0,
               agent_a=specs["a"], agent_b=specs["b"], agent_c=specs["c"], sims=args.sims,
               uct_c_a=uct_a, uct_c_b=uct_b, uct_c_c=uct_c, cache_size=args.cache_size,
               blend_normalized=args.guidance_blend_normalized,
               heur_w=args.heuristic_weight, heur_w_a=args._hw["a"], heur_w_b=args._hw["b"],
               heur_w_c=args._hw["c"], config_file=args.config_file, gpu=args.gpu,
               seat_relabel_a=args.seat_relabel_a, seat_relabel_b=args.seat_relabel_b,
               seat_relabel_c=args.seat_relabel_c,
               mover_relative_a=args.mover_relative_a, mover_relative_b=args.mover_relative_b,
               mover_relative_c=args.mover_relative_c,
               end_search_a=args.end_search_a, end_search_b=args.end_search_b,
               end_search_c=args.end_search_c,
               points_weight_a=args.points_weight_a, points_weight_b=args.points_weight_b,
               points_weight_c=args.points_weight_c)
    progress = _Progress(total)   # shown from the start, before servers load
    arenas, servers = _start_servers(args, tuple(specs.items()), game, shape, nw, name_fn)
    print(f"running {nw} worker process(es), inference: "
          f"{'GPU server' if servers else 'CPU in each worker'}")
    print()

    wins = {s: 0 for s in "abc"}
    lead = {s: 0.0 for s in "abc"}   # timed-out games led on score (ties split)
    seat_wins = {s: [0] * nseats for s in "abc"}     # wins by the seat the agent sat in
    seat_games = {s: [0] * nseats for s in "abc"}
    by_seat = [0] * nseats
    draws = errors = n = 0
    lengths = []
    ended = {s: [0, 0] for s in "abc"}   # decided games each agent ended: [won it, handed it on]
    ended_by_seat = [[0, 0] for _ in range(nseats)]   # the same, by the seat that ended it
    t0 = time.time()
    out_q = mp.Queue()
    procs = [mp.Process(target=_worker, args=(b, cfg, out_q, i, arenas), daemon=True)
             for i, b in enumerate(buckets) if b]
    for pr in procs:
        pr.start()
    finished = 0
    while finished < len(procs):
        try:
            msg = out_q.get(timeout=5)
        except queue.Empty:
            progress.tick()
            continue
        if msg[0] == "done":
            finished += 1
            continue
        if msg[0] == "error":
            errors += 1
            print(f"  worker error on order {''.join(msg[1]).upper()}: {msg[2]}", flush=True)
            continue
        _, _, seating, winner, moves, reason = msg[:6]
        if recorder is not None:
            recorder.add(msg[6])
        trigger = msg[7] if len(msg) > 7 else None
        if winner is not None and trigger is not None and 0 <= trigger < nseats:
            ended[seating[trigger]][0 if trigger == winner else 1] += 1
            ended_by_seat[trigger][0 if trigger == winner else 1] += 1
        n += 1
        lengths.append(moves)
        for seat, side in enumerate(seating):
            seat_games[side][seat] += 1
        if winner is None:
            draws += 1
            for s in "abc":
                lead[s] += _lead_credit(msg[8], seating, s)
        else:
            side = seating[winner]
            wins[side] += 1
            seat_wins[side][winner] += 1
            by_seat[winner] += 1
        dec = sum(wins.values())
        print(f"  {n:>4}/{total}  order {''.join(seating).upper()}  {moves:>3} moves  "
              f"winner={'draw' if winner is None else seating[winner].upper()}  "
              f"[A {wins['a']} B {wins['b']} C {wins['c']} of {dec} decided, "
              f"{(time.time() - t0) / max(1, n):.0f}s/game wall]", flush=True)
        progress.update(n, f"A {wins['a']} B {wins['b']} C {wins['c']} of {dec} decided")
    progress.done()
    for pr in procs:
        pr.join(timeout=30)
        if pr.is_alive():
            pr.terminate()
    server_stats = _stop_servers(servers)

    decided = sum(wins.values())
    print()
    print("=" * 66)
    print(f"  games played      : {n}   (decided {decided}, timed out {draws})")
    if decided:
        for s in sorted("abc", key=lambda s: -wins[s]):
            p, lo, hi = _wilson(wins[s], decided)
            verdict = ("above equal share" if lo > 1 / 3 else
                       "below equal share" if hi < 1 / 3 else "within equal share")
            print(f"  {s.upper()} {names[s]:<34} {wins[s]:>4}/{decided} = {p:.3f}  "
                  f"95% CI [{lo:.3f}, {hi:.3f}]  {verdict}")
        print("  (equal strength = 0.333 each; the three shares sum to 1, so their CIs are")
        print("   not independent. For a firm A-vs-B verdict, follow up with a two-way run.)")
    else:
        print("  every game timed out; raise --sims or --games")
    if draws:
        for s in "abc":
            _print_all_games(s.upper(), wins[s], lead[s], n, 1 / 3)
    print()
    print(f"  wins by seat (turn-order effect): "
          + "  ".join(f"seat {s}: {by_seat[s]}" for s in range(nseats)))
    _print_ended_by_seat(ended_by_seat)
    for s in "abc":
        print(f"  {s.upper()} wins from seat 0/1/2: "
              + "  ".join(f"{seat_wins[s][k]}/{seat_games[s][k]}" for k in range(nseats)))
    for s in "abc":
        if sum(ended[s]):
            print(f"  decided games ended by {s.upper()} ({sum(ended[s])}): won it {ended[s][0]}, "
                  f"handed it to another agent {ended[s][1]}")
    if lengths:
        lengths.sort()
        print(f"  game length: median {lengths[len(lengths)//2]}  "
              f"min {lengths[0]}  max {lengths[-1]}")
    for name, st in server_stats:
        print(f"  inference server ({name}): {st['requests']:,} evals, "
              f"avg batch {st['avg_batch']:.1f}, {st['ms_per_request']:.3f} ms/eval")
    if errors:
        print(f"  worker errors: {errors}")
    print(f"  wall time: {(time.time()-t0)/60:.1f} min "
          f"({nw} workers, {(time.time()-t0)/max(1,n):.0f}s/game wall)")
    if recorder is not None:
        recorder.save()
    print("=" * 66)


def _print_ended_by_seat(ended_by_seat):
    """Per seat: how often it ended a decided game, and how often it then won. A fair
    finish rule gives every seat about the same win rate here."""
    if any(won + lost for won, lost in ended_by_seat):
        print("  ended the game, then won it: "
              + "  ".join(f"seat {s}: {won}/{won + lost}"
                          + (f" ({100 * won / (won + lost):.0f}%)" if won + lost else "")
                          for s, (won, lost) in enumerate(ended_by_seat)))


def _lead_credit(leaders, seating, side):
    """Share of a timed-out game credited to one agent: its part of the leading seats."""
    return sum(seating[s] == side for s in leaders) / len(leaders)


def _print_all_games(label, wins, lead, n, expected):
    """Secondary measure: wins plus score leads at the move cap, over every game."""
    p, lo, hi = _wilson(wins + lead, n)
    verdict = ("above equal share" if lo > expected else
               "below equal share" if hi < expected else "within equal share")
    print(f"  {label} wins + leads at cap : {wins} + {lead:.1f} of {n} = {p:.3f}   "
          f"95% CI [{lo:.3f}, {hi:.3f}]  {verdict}")


def play_game(game, actors, seed, record_every=0):
    """actors: list of callables indexed by seat.
    Returns (winner_seat|None, moves, reason, rec, trigger_seat|None, leaders).

    leaders: the seats with the highest final return. At the move cap those are the
    score leaders (timeout_leader_reward), more than one when they tie.

    rec is None unless record_every > 0: then a dict of recorded positions (every Nth
    move: the mover's observation as float16, the move number and the player to move)
    plus the game's final returns, for value_probe.py.
    """
    import numpy as np
    import pyspiel
    rng = random.Random(seed)
    state = game.new_initial_state()
    while state.is_chance_node():
        # Meeple layout: sampled from this game's seed, so evaluations vary the
        # board but stay reproducible.
        la = state.legal_actions()
        state.apply_action(la[rng.randrange(len(la))])
    ms = pyspiel.mali_ba.downcast_state(state)
    # Token placement: uniform random, as in training. Same distribution for everyone.
    while ms.current_phase() == pyspiel.mali_ba.Phase.PLACE_TOKEN:
        la = state.legal_actions()
        if not la:
            break
        state.apply_action(la[rng.randrange(len(la))])
        ms = pyspiel.mali_ba.downcast_state(state)
    moves = 0
    rec_obs, rec_move, rec_player = [], [], []
    while not state.is_terminal():
        la = state.legal_actions()
        if not la:
            break
        p = state.current_player()
        if p < 0:
            state.apply_action(la[rng.randrange(len(la))])
            continue
        if record_every and moves % record_every == 0:
            rec_obs.append(np.asarray(state.observation_tensor(p), dtype=np.float16)
                           .reshape(game.observation_tensor_shape()))
            rec_move.append(moves)
            rec_player.append(p)
        try:
            a = actors[p](state)
        except Exception:
            a = la[rng.randrange(len(la))]
        if a not in la:
            a = la[rng.randrange(len(la))]
        state.apply_action(a)
        moves += 1
    ms = pyspiel.mali_ba.downcast_state(state)
    reason = ms.get_game_end_reason()
    rets = list(state.returns())
    won = "Max game length" not in reason
    winner = rets.index(max(rets)) if won else None
    leaders = tuple(i for i, r in enumerate(rets) if r >= max(rets) - 1e-9)
    # The seat whose move met the win condition; it is not always the winner.
    trigger = ms.get_game_end_triggering_player() if won else None
    rec = None
    if record_every and rec_obs:
        rec = dict(obs=np.stack(rec_obs), move=np.array(rec_move, np.int16),
                   player=np.array(rec_player, np.int8),
                   returns=np.array(rets, np.float32), length=moves, reason=reason)
    return winner, moves, reason, rec, trigger, leaders


def _worker(jobs, cfg, out_q, slot=None, arenas=None):
    """Play a list of (rotation, seed) jobs in one process.

    Agents are built once per worker, not once per game: loading two models costs
    seconds, and a worker plays many games. TF is pinned to one thread because we run
    many workers -- the same reason the training actors do it.
    """
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("TF_NUM_INTRAOP_THREADS", "1")
    os.environ.setdefault("TF_NUM_INTEROP_THREADS", "1")
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
    if not cfg["gpu"]:
        os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    import tensorflow as tf
    import pyspiel
    if not cfg["gpu"]:
        tf.config.set_visible_devices([], "GPU")
    game = pyspiel.load_game("mali_ba", {"config_file": cfg["config_file"]})
    shape = game.observation_tensor_shape()
    # One client per arena: when both agents share a network they share a server,
    # and two clients on one slot would keep separate request sequence numbers.
    clients = {}
    arenas = arenas or {}
    sides = ("a", "b", "c") if cfg.get("agent_c") else ("a", "b")
    for side in sides:
        ar = arenas.get(side)
        if ar is not None and id(ar) not in clients:
            from mali_ba.inference_server import InferenceClient
            clients[id(ar)] = InferenceClient(ar, shape, slot=slot)
    def _client(side):
        ar = arenas.get(side)
        return clients[id(ar)] if ar is not None else None
    acts = {}
    for side in sides:
        acts[side], _ = _build_agent(cfg["agent_" + side], game, shape, cfg["sims"],
                                     cfg["uct_c_" + side], cfg["cache_size"],
                                     cfg.get("heur_w_" + side, cfg["heur_w"]),
                                     _client(side),
                                     blend_normalized=cfg.get("blend_normalized", False),
                                     seat_relabel=cfg.get("seat_relabel_" + side, False),
                                     mover_relative=cfg.get("mover_relative_" + side, False),
                                     end_search=cfg.get("end_search_" + side, False),
                                     points_weight=cfg.get("points_weight_" + side, 0.0))
    # A job's seating names the agent in each seat, e.g. ('a', 'b', 'b') or ('c', 'a', 'b').
    for key, seating, seed in jobs:
        actors = [acts[side] for side in seating]
        try:
            res = play_game(game, actors, seed, record_every=cfg.get("record_every", 0))
            winner, moves, reason, rec, trigger, leaders = res
        except Exception as e:
            out_q.put(("error", key, str(e)[:120]))
            continue
        out_q.put(("ok", key, seating, winner, moves, reason, rec, trigger, leaders))
    out_q.put(("done",))


def main():
    ap = argparse.ArgumentParser(description="Head-to-head evaluation of two Mali-Ba agents")
    ap.add_argument("--agent_a", required=True,
                    help='weights stem (…weights.h5) or "heuristic"')
    ap.add_argument("--agent_b", required=True,
                    help='weights stem (…weights.h5) or "heuristic"')
    ap.add_argument("--games", type=int, default=60,
                    help="total games; rounded up to a multiple of the seat rotation")
    ap.add_argument("--sims", type=int, default=100,
                    help="MCTS simulations per move, same for both agents (default 100). "
                         "Lower than training on purpose: more games matters more than "
                         "deeper search for a strength estimate.")
    ap.add_argument("--uct_c", type=float, default=2.0,
                    help="PUCT exploration constant for both agents (default 2.0, the "
                         "training default; results before 2026-10-05 used 1.4)")
    ap.add_argument("--uct_c_a", type=float, default=None,
                    help="uct_c for agent A only (overrides --uct_c)")
    ap.add_argument("--uct_c_b", type=float, default=None,
                    help="uct_c for agent B only (overrides --uct_c)")
    ap.add_argument("--record_positions", default=None, metavar="FILE.npz",
                    help="save positions from these games (every --record_every moves, "
                         "with each game's final result) as a value-probe set for "
                         "value_probe.py. Head-to-head games are never trained on, so the "
                         "set is held out for every checkpoint.")
    ap.add_argument("--record_every", type=int, default=8,
                    help="with --record_positions, keep every Nth move (default 8)")
    ap.add_argument("--agent_c", default=None,
                    help='three-way mode: a third agent (weights stem or "heuristic"). Each '
                         'game seats A, B and C once each, cycling through all 6 seat orders '
                         'so the first-mover advantage cancels; each agent wins 1/3 of '
                         'decided games if all are equal. --a_seats is ignored.')
    ap.add_argument("--uct_c_c", type=float, default=None,
                    help="uct_c for agent C only (overrides --uct_c)")
    ap.add_argument("--a_seats", type=int, default=1, choices=(1, 2),
                    help="how many of the three seats agent A takes (default 1, so an "
                         "equal-strength A wins 1/3)")
    ap.add_argument("--config_file", default="mali_ba.ini")
    ap.add_argument("--seed", type=int, default=12345)
    ap.add_argument("--cache_size", type=int, default=8192)
    ap.add_argument("--heuristic_weight", type=float, default=0.35,
                    help="heuristic prior blended into the network policy, applied "
                         "identically to both agents (default 0.35; kept for comparability "
                         "with earlier evals, it does not track training's "
                         "heuristic_guidance_weight). "
                         "Use 0.0 to measure the networks in isolation, but expect far "
                         "more games to hit the move cap and decide nothing.")
    ap.add_argument("--heuristic_weight_a", type=float, default=None,
                    help="heuristic guidance for agent A only (overrides --heuristic_weight); "
                         "e.g. the same network at 0.15 vs 0.30 tests whether it still "
                         "needs the heuristic's help")
    ap.add_argument("--heuristic_weight_b", type=float, default=None,
                    help="heuristic guidance for agent B only")
    for _side in "abc":
        ap.add_argument(f"--seat_relabel_{_side}", action="store_true",
                        help=f"agent {_side.upper()}: show the network every position in its search with "
                             f"its own seat as player 0 (turn order kept) and map the values back "
                             f"-- a diagnostic for seat-specific play (2026-10-15)")
        ap.add_argument(f"--mover_relative_{_side}", action="store_true",
                        help=f"agent {_side.upper()} was trained with mover_relative_obs: search it "
                             f"with its own seat shown as player 0 for the whole search and map "
                             f"the values back. Required for such networks; wrong for others.")
        ap.add_argument(f"--end_search_{_side}", action="store_true",
                        help=f"agent {_side.upper()}: end-of-game search (ini search_end_of_game): "
                             f"always try the best game-ending move, and value a triggered end "
                             f"from the scores")
        ap.add_argument(f"--points_weight_{_side}", type=float, default=0.0,
                        help=f"agent {_side.upper()}: share of each position's value taken from "
                             f"the current points, 0-1; the rest is the value head's "
                             f"(ini search_points_weight)")
    ap.add_argument("--heuristic_weight_c", type=float, default=None,
                    help="heuristic guidance for agent C only (three-way mode)")
    ap.add_argument("--guidance_blend_normalized", action="store_true",
                    help="rescale each network's policy over the legal moves before mixing "
                         "in the heuristic, so the guidance weight is the heuristic's true "
                         "share (training's guidance_blend_normalized). Off by default, as "
                         "in every eval before 2026-10-11, where the heuristic's real share "
                         "was well above the weight given.")
    ap.add_argument("--inference_server", action=argparse.BooleanOptionalAction,
                    default=True,
                    help="serve every worker's forward passes from a batched GPU "
                         "inference server, one per distinct network (default on). "
                         "Single-threaded CPU inference costs ~37ms a call and is "
                         "nearly all of the search cost; training saw ~7x from the "
                         "server. Falls back to CPU inference if no GPU is found.")
    ap.add_argument("--inference_servers", type=int, default=1,
                    help="server processes per distinct network (default 1). Each takes 4 GB "
                         "of VRAM, so more than one only suits matches between few networks")
    ap.add_argument("--gpu", action="store_true",
                    help="allow the GPU (default CPU-only, to leave a training run alone)")
    ap.add_argument("--gpu_memory_mb", type=int, default=2048)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 4) - 4),
                    help="parallel game-playing processes. Each pins TF to ONE thread, so "
                         "you want roughly one worker per core: a single-threaded forward "
                         "pass costs ~37ms against ~10ms multi-threaded, which means few "
                         "workers is SLOWER than running serially with all threads "
                         "(measured: 6 workers gave only 1.16x over serial). Defaults to "
                         "cores-4. Each worker holds its own copy of both models, roughly "
                         "0.7 GB. Lower it if a training run is using the machine.")
    args = ap.parse_args()

    # Hiding the GPU through the environment would also hide it from the inference
    # servers, which inherit it. With a server, the parent hides it from its own TF
    # below instead, and workers hide it from themselves.
    if not args.gpu and not args.inference_server:
        os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")

    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)

    import tensorflow as tf
    import pyspiel
    if args.gpu:
        for g in tf.config.experimental.list_physical_devices("GPU"):
            try:
                tf.config.set_logical_device_configuration(
                    g, [tf.config.LogicalDeviceConfiguration(memory_limit=args.gpu_memory_mb)])
            except RuntimeError:
                pass
    else:
        tf.config.set_visible_devices([], "GPU")

    game = pyspiel.load_game("mali_ba", {"config_file": args.config_file})
    shape = game.observation_tensor_shape()
    nseats = game.num_players()
    if nseats != 3:
        print(f"note: this game has {nseats} seats; seat rotation adapts automatically")

    # The parent only resolves display names; the workers load the models.
    def _name(spec):
        return (HEURISTIC if spec == HEURISTIC
                else os.path.basename(spec).replace(".weights.h5", ""))
    three_way = args.agent_c is not None
    for spec in (args.agent_a, args.agent_b) + ((args.agent_c,) if three_way else ()):
        if spec != HEURISTIC:
            for suf in ("_policy", "_value"):
                f = spec.replace("weights.h5", suf + ".weights.h5")
                if not os.path.exists(f):
                    print(f"ERROR: missing weights file: {f}")
                    sys.exit(1)
    name_a, name_b = _name(args.agent_a), _name(args.agent_b)
    uct_a = args.uct_c if args.uct_c_a is None else args.uct_c_a
    uct_b = args.uct_c if args.uct_c_b is None else args.uct_c_b
    uct_c3 = args.uct_c if args.uct_c_c is None else args.uct_c_c
    hw = {s: (args.heuristic_weight if getattr(args, f"heuristic_weight_{s}") is None
              else getattr(args, f"heuristic_weight_{s}")) for s in "abc"}
    args._hw = hw
    if three_way:
        if nseats != 3:
            print("ERROR: three-way mode needs a 3-player game")
            sys.exit(1)
        return _main_three_way(args, game, shape, nseats, _name, uct_a, uct_b, uct_c3)

    # Every distinct assignment of A to `a_seats` of the seats, so each agent plays
    # every position equally often.
    rotations = list(itertools.combinations(range(nseats), args.a_seats))
    per_rot = max(1, math.ceil(args.games / len(rotations)))
    total = per_rot * len(rotations)
    expected = args.a_seats / nseats

    # uct_c means nothing to the heuristic player, so don't print one for it.
    print(f"A = {name_a}" + ("" if args.agent_a == HEURISTIC
                             else f"  (uct_c={uct_a}, guidance={hw['a']}"
                                  f"{', seat-relabel' if args.seat_relabel_a else ''}"
                                  f"{', mover-relative' if args.mover_relative_a else ''}"
                                  f"{', end-search' if args.end_search_a else ''}{_points_note(args.points_weight_a)})"))
    print(f"B = {name_b}" + ("" if args.agent_b == HEURISTIC
                             else f"  (uct_c={uct_b}, guidance={hw['b']}"
                                  f"{', seat-relabel' if args.seat_relabel_b else ''}"
                                  f"{', mover-relative' if args.mover_relative_b else ''}"
                                  f"{', end-search' if args.end_search_b else ''}{_points_note(args.points_weight_b)})"))
    print(f"{args.sims} sims/move, "
          f"heuristic_weight={args.heuristic_weight}, "
          f"A in {args.a_seats} of {nseats} seats")
    print(f"{total} games ({per_rot} per seat rotation), expected A win rate if equal: "
          f"{expected:.3f}")
    print()

    a_wins = 0
    b_wins = 0
    a_lead = 0.0   # timed-out games A led on score (ties split)
    draws = 0
    errors = 0
    by_seat = {s: [0, 0] for s in range(nseats)}
    a_by_rot = {r: [0, 0] for r in rotations}
    lengths = []
    # Who ended each decided game: (trigger's agent, outcome) -> count, outcome being
    # "won", "own" (another seat of the same agent won) or "other" (the other agent won).
    # Under the old rewards a losing bot gained by ending the game, which in this
    # 1-vs-2-seat format can hand wins to its own agent's other seat (2026-10-09).
    endings = Counter()
    ended_by_seat = [[0, 0] for _ in range(nseats)]   # by seat: [won it, someone else won]

    # Build the job list with rotations INTERLEAVED (A@0, A@1, A@2, A@0, ...), then deal
    # it round-robin to workers, so the games finished at any point are balanced across
    # seats. Queuing rotation by rotation made every worker play its A@0 games first:
    # on 2026-10-06 a uct_c test read 0.51 at the halfway point (seat 0 is the strong
    # seat) and finished at 0.346. Each game keeps the seed it had before (indexed by
    # rotation, then game), so boards are unchanged from earlier runs.
    jobs = []
    for i in range(per_rot):
        for j, rot in enumerate(rotations):
            seating = tuple('a' if s in rot else 'b' for s in range(nseats))
            jobs.append((rot, seating, args.seed + (j * per_rot + i) * 7919))
    nw = max(1, min(args.workers, len(jobs)))
    buckets = [jobs[i::nw] for i in range(nw)]
    recorder = _Recorder(args) if args.record_positions else None
    cfg = dict(record_every=args.record_every if recorder else 0,
               agent_a=args.agent_a, agent_b=args.agent_b, agent_c=None, sims=args.sims,
               uct_c_a=uct_a, uct_c_b=uct_b, cache_size=args.cache_size,
               blend_normalized=args.guidance_blend_normalized,
               heur_w=args.heuristic_weight, heur_w_a=hw["a"], heur_w_b=hw["b"],
               config_file=args.config_file,
               gpu=args.gpu,
               seat_relabel_a=args.seat_relabel_a, seat_relabel_b=args.seat_relabel_b,
               mover_relative_a=args.mover_relative_a, mover_relative_b=args.mover_relative_b,
               end_search_a=args.end_search_a, end_search_b=args.end_search_b,
               points_weight_a=args.points_weight_a, points_weight_b=args.points_weight_b)
    progress = _Progress(total)   # shown from the start, before servers load
    arenas, servers = _start_servers(args, (("a", args.agent_a), ("b", args.agent_b)),
                                     game, shape, nw, _name)
    print(f"running {nw} worker process(es), inference: "
          f"{'GPU server' if servers else 'CPU in each worker'}")
    print()

    t0 = time.time()
    out_q = mp.Queue()
    procs = [mp.Process(target=_worker, args=(b, cfg, out_q, i, arenas), daemon=True)
             for i, b in enumerate(buckets) if b]
    for pr in procs:
        pr.start()
    n = 0
    finished = 0
    while finished < len(procs):
        try:
            msg = out_q.get(timeout=5)
        except queue.Empty:
            progress.tick()
            continue
        if msg[0] == "done":
            finished += 1
            continue
        if msg[0] == "error":
            errors += 1
            print(f"  worker error on A@{','.join(map(str,msg[1]))}: {msg[2]}", flush=True)
            continue
        _, rot, seating, winner, moves, reason = msg[:6]
        if recorder is not None:
            recorder.add(msg[6])
        trigger = msg[7] if len(msg) > 7 else None
        if winner is not None and trigger is not None and 0 <= trigger < nseats:
            t_side = seating[trigger]
            ended_by_seat[trigger][0 if trigger == winner else 1] += 1
            endings[(t_side, "won" if trigger == winner else
                     "own" if seating[winner] == t_side else "other")] += 1
        n += 1
        lengths.append(moves)
        a_by_rot[rot][1] += 1
        if winner is None:
            draws += 1
            a_lead += _lead_credit(msg[8], seating, 'a')
        else:
            by_seat[winner][0] += 1
            if winner in rot:
                a_wins += 1
                a_by_rot[rot][0] += 1
            else:
                b_wins += 1
        for s in range(nseats):
            by_seat[s][1] += 1
        el = time.time() - t0
        dec = a_wins + b_wins
        print(f"  {n:>4}/{total}  A@{','.join(map(str, rot))}  {moves:>3} moves  "
              f"winner={'draw' if winner is None else f'seat {winner}'}  "
              f"[A {a_wins}-{b_wins} of {dec} decided, {el/max(1,n):.0f}s/game wall]",
              flush=True)
        progress.update(n, f"A {a_wins} B {b_wins} of {dec} decided")
    progress.done()
    for pr in procs:
        pr.join(timeout=30)
        if pr.is_alive():
            pr.terminate()
    server_stats = _stop_servers(servers)

    decided = a_wins + b_wins
    print()
    print("=" * 66)
    print(f"  games played      : {n}   (decided {decided}, timed out {draws})")
    if decided:
        p, lo, hi = _wilson(a_wins, decided)
        print(f"  A wins            : {a_wins}/{decided} = {p:.3f}   95% CI [{lo:.3f}, {hi:.3f}]")
        print(f"  B wins            : {b_wins}/{decided} = {b_wins/decided:.3f}")
        exp_dec = args.a_seats / nseats
        verdict = ("A stronger" if lo > exp_dec else
                   "B stronger" if hi < exp_dec else
                   "no significant difference")
        print(f"  expected if equal : {exp_dec:.3f}   ->  {verdict}")
    else:
        print("  every game timed out; raise --sims or --games")
    if draws:
        _print_all_games("A", a_wins, a_lead, n, args.a_seats / nseats)
    print()
    print(f"  wins by seat (turn-order effect): "
          + "  ".join(f"seat {s}: {v[0]}" for s, v in sorted(by_seat.items())))
    _print_ended_by_seat(ended_by_seat)
    print(f"  A win rate by rotation: "
          + "  ".join(f"A@{','.join(map(str,r))}: {v[0]}/{v[1]}" for r, v in a_by_rot.items()))
    if lengths:
        lengths.sort()
        print(f"  game length: median {lengths[len(lengths)//2]}  "
              f"min {lengths[0]}  max {lengths[-1]}")
    for side in ("a", "b"):
        tot = sum(v for (t, _), v in endings.items() if t == side)
        if tot:
            print(f"  decided games ended by {side.upper()} ({tot}): won it {endings[(side, 'won')]}, "
                  f"handed it to its own other seat {endings[(side, 'own')]}, "
                  f"handed it to the other agent {endings[(side, 'other')]}")
    for name, st in server_stats:
        print(f"  inference server ({name}): {st['requests']:,} evals, "
              f"avg batch {st['avg_batch']:.1f}, {st['ms_per_request']:.3f} ms/eval")
    if errors:
        print(f"  worker errors: {errors}")
    print(f"  wall time: {(time.time()-t0)/60:.1f} min "
          f"({nw} workers, {(time.time()-t0)/max(1,n):.0f}s/game wall)")
    if recorder is not None:
        recorder.save()
    print("=" * 66)


if __name__ == "__main__":
    # spawn: workers import TF fresh, so the parent never initialises it
    mp.set_start_method("spawn", force=True)
    main()
