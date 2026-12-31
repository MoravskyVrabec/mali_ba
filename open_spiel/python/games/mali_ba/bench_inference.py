"""Measure evaluations per second for different numbers of inference servers.

Real self-play searches (ab_eval's workers, one network in every seat) keep the servers
busy; each setup warms up, is timed, and is then stopped. The machine must be otherwise
idle: a training run on the same GPU makes the numbers meaningless.

    python bench_inference.py --agent mali_ba_agent_vE001-008.weights.h5 1x68 2x68 2x80

A setup is SERVERSxWORKERS. The default is 30 s warm-up and 60 s timed, so allow about
two minutes per setup. Speeds vary by a few percent from run to run: repeat a setup on
the command line (1x68 2x68 1x68 2x68) before trusting a small difference.
"""
import argparse
import multiprocessing as mp
import os
import subprocess
import threading
import time


def _gpu_util(stop, out):
    while not stop.wait(2.0):
        try:
            out.append(int(subprocess.run(
                ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5).stdout.split()[0]))
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("setups", nargs="+", help="SERVERSxWORKERS, e.g. 1x68 2x68")
    ap.add_argument("--agent", required=True)
    ap.add_argument("--sims", type=int, default=300)
    ap.add_argument("--uct_c", type=float, default=0.5)
    ap.add_argument("--warmup", type=float, default=30)
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--config_file", default="mali_ba.ini")
    a = ap.parse_args()
    setups = [tuple(int(x) for x in s.lower().split("x")) for s in a.setups]
    import tensorflow as tf
    import pyspiel
    import ab_eval
    tf.config.set_visible_devices([], "GPU")
    a.config_file = os.path.abspath(a.config_file)
    a.agent = os.path.abspath(a.agent)
    game = pyspiel.load_game("mali_ba", {"config_file": a.config_file})
    shape = game.observation_tensor_shape()
    cfg = dict(agent_a=a.agent, agent_b=a.agent, agent_c=a.agent, sims=a.sims,
               uct_c_a=a.uct_c, uct_c_b=a.uct_c, uct_c_c=a.uct_c, cache_size=8192,
               blend_normalized=True, heur_w=0.05, config_file=a.config_file, gpu=False,
               mover_relative_a=True, mover_relative_b=True, mover_relative_c=True)
    rows = []
    for n_srv, n_work in setups:
        arena, proc, wq, stop = ab_eval._start_server(a.agent, game, shape, n_work,
                                                      a.config_file, n_srv)
        out_q = mp.Queue()
        arenas = {s: arena for s in "abc"}
        ws = [mp.Process(target=ab_eval._worker, daemon=True, args=(
            [(("a", "b", "c"), ("a", "b", "c"), 7919 * (i * 1000 + j)) for j in range(1000)],
            cfg, out_q, i, arenas)) for i in range(n_work)]
        for w in ws:
            w.start()
        while any(arena.req_seq[i] == 0 for i in range(n_work)):   # everyone is playing
            if not all(w.is_alive() for w in ws):
                raise SystemExit("a worker died during start-up")
            time.sleep(0.5)
        time.sleep(a.warmup)
        util, halt = [], threading.Event()
        th = threading.Thread(target=_gpu_util, args=(halt, util), daemon=True)
        th.start()
        s0, t0 = arena.stats(), time.monotonic()
        time.sleep(a.seconds)
        s1, dt = arena.stats(), time.monotonic() - t0
        halt.set()
        th.join(10)
        alive = sum(w.is_alive() for w in ws)
        for w in ws:
            w.terminate()
        for w in ws:
            w.join(10)
        ab_eval._stop_servers([("", (arena, proc, wq, stop))])
        ev, ba = s1["requests"] - s0["requests"], s1["batches"] - s0["batches"]
        rows.append((n_srv, n_work, ev / dt, ev / max(ba, 1),
                     sum(util) / len(util) if util else float("nan"), alive))
        print(f"done: {n_srv} server(s), {n_work} workers: {ev / dt:,.0f} evals/s", flush=True)
    print(f"\n{'servers':>7} {'workers':>7} {'evals/s':>9} {'avg batch':>9} {'GPU %':>6}")
    for n_srv, n_work, rate, batch, util, alive in rows:
        print(f"{n_srv:7d} {n_work:7d} {rate:9,.0f} {batch:9.1f} {util:6.0f}"
              + ("" if alive == n_work else f"   WARNING: {n_work - alive} worker(s) died"))


if __name__ == "__main__":
    mp.set_start_method("spawn")
    main()
