"""Plays one model against itself under several versions of the rules, and saves every
game so the play can be measured (tools/cost_trial_report.py).

Each variant is the live mali_ba.ini with a few [Rules] values changed; the copies go
in OUT_DIR and the live ini is only read. All variants play the same boards and token
placements (same seeds) and are interleaved, so a stopped run is still balanced. The
network was trained under one set of rules: this shows the immediate effect of a
change, not how play would adapt after training.

A variant is NAME or NAME:key=value;key=value (quote it). Example:
    python -m mali_ba.tools.cost_trial OUT_DIR --agent mali_ba_agent_vE001-011.weights.h5 \\
        --games 240 now "posts:traders_remove_post=1" "builds:traders_remove_upgrade=1;traders_remove_route=1,2,3,4"
Games are written to OUT_DIR/games.jsonl as they finish.
"""
import argparse
import json
import multiprocessing as mp
import os
import queue
import random
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def write_ini(base, changes, path):
    out, section, seen = [], None, set()
    for line in open(base, encoding="utf-8").read().splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1]
        key = s.split("=", 1)[0].strip() if "=" in s and s[0] not in "#;" else None
        if section == "Rules" and key in changes:
            line = f"{key} = {changes[key]}"
            seen.add(key)
        out.append(line)
    if set(changes) - seen:
        sys.exit(f"not in [Rules] of {base}: {sorted(set(changes) - seen)}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


def worker(slot, jobs, inis, cfg, arena, out_q):
    for k in ("OMP_NUM_THREADS", "TF_NUM_INTRAOP_THREADS", "TF_NUM_INTEROP_THREADS"):
        os.environ[k] = "1"
    os.environ["TF_CPP_MIN_LOG_LEVEL"] = "3"
    os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
    import pyspiel
    from mali_ba import ab_eval
    from mali_ba.inference_server import InferenceClient
    pyspiel.mali_ba.set_log_level(pyspiel.mali_ba.LogLevel.WARN)
    games = {v: pyspiel.load_game("mali_ba", {"config_file": p}) for v, p in inis.items()}
    shape = next(iter(games.values())).observation_tensor_shape()
    client = InferenceClient(arena, shape, slot=slot)
    while True:
        try:
            v, seed = jobs.get(timeout=2)
        except queue.Empty:
            break
        try:
            act, _ = ab_eval._build_agent(cfg["agent"], games[v], shape, cfg["sims"], cfg["uct_c"],
                                          8192, 0.0, client, mover_relative=True)
            last = {}

            def play(state):
                a = act(state)
                last["history"] = list(state.history()) + [int(a)]
                return a
            t = time.time()
            winner, moves, reason, _, trigger, leaders = ab_eval.play_game(games[v], [play] * 3, seed)
            out_q.put(dict(variant=v, seed=seed, winner=winner, moves=moves, reason=reason,
                           trigger=trigger, leaders=list(leaders), history=last["history"],
                           secs=round(time.time() - t)))
        except Exception as e:
            out_q.put(dict(error=f"{v} seed {seed}: {e!r}"[:300]))
    out_q.put(None)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out_dir")
    ap.add_argument("variants", nargs="+")
    ap.add_argument("--agent", required=True)
    ap.add_argument("--games", type=int, default=240, help="per variant")
    ap.add_argument("--sims", type=int, default=300)
    ap.add_argument("--uct_c", type=float, default=0.5)
    ap.add_argument("--workers", type=int, default=64)
    ap.add_argument("--servers", type=int, default=2)
    ap.add_argument("--seed", type=int, default=12345)
    args = ap.parse_args()
    os.chdir(HERE)
    os.makedirs(args.out_dir, exist_ok=True)
    out = os.path.join(args.out_dir, "games.jsonl")
    if os.path.exists(out):
        sys.exit(f"{out} exists: choose another folder")
    inis = {}
    for spec in args.variants:
        name, _, rest = spec.partition(":")
        changes = dict(kv.split("=", 1) for kv in rest.split(";") if kv)
        inis[name] = os.path.join(os.path.abspath(args.out_dir), f"{name}.ini")
        write_ini(os.path.join(HERE, "mali_ba.ini"), changes, inis[name])

    import pyspiel
    import tensorflow as tf
    tf.config.set_visible_devices([], "GPU")
    from mali_ba import ab_eval
    game = pyspiel.load_game("mali_ba", {"config_file": next(iter(inis.values()))})
    shape = game.observation_tensor_shape()
    total = args.games * len(inis)
    nw = min(args.workers, total)
    srv = ab_eval._start_server(args.agent, game, shape, nw, next(iter(inis.values())), args.servers)
    if srv is None:
        sys.exit("no usable GPU for the inference server")
    jobs, out_q = mp.Queue(), mp.Queue()
    for i in range(args.games):
        for v in inis:
            jobs.put((v, args.seed + i * 7919))
    cfg = dict(agent=args.agent, sims=args.sims, uct_c=args.uct_c)
    procs = [mp.Process(target=worker, args=(i, jobs, inis, cfg, srv[0], out_q), daemon=True)
             for i in range(nw)]
    for p in procs:
        p.start()
    n = errors = finished = 0
    t0 = time.time()
    with open(out, "w") as f:
        while finished < nw:
            try:
                r = out_q.get(timeout=30)
            except queue.Empty:
                if not any(p.is_alive() for p in procs):
                    print("workers died", flush=True)
                    break
                continue
            if r is None:
                finished += 1
            elif "error" in r:
                errors += 1
                print("ERROR", r["error"], flush=True)
            else:
                n += 1
                f.write(json.dumps(r) + "\n")
                f.flush()
                print(f"{n}/{total} {r['variant']} {r['moves']} moves, {r['reason']}, "
                      f"{(time.time() - t0) / 60:.1f} min", flush=True)
    print(ab_eval._stop_servers([("model", srv)]))
    print(f"DONE {n} games, {errors} errors, {(time.time() - t0) / 60:.1f} min")


if __name__ == "__main__":
    # As in ab_eval: forked children inherit the parent's TensorFlow and lock up.
    mp.set_start_method("spawn", force=True)
    main()
