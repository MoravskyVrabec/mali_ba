"""Check that several inference servers behave exactly like one.

Starts 1 server, then --servers N, on the same network and the same positions, and checks:
  - every slot gets the same policy and value either way (small float differences allowed),
  - every request is counted once,
  - a weight update reaches every server,
  - all servers stop when asked.

Run from this directory in the trainer's environment (about a minute):
    python check_inference_servers.py --agent mali_ba_agent_vE001-008.weights.h5
"""
import argparse
import multiprocessing as mp
import os
import sys
import time

import numpy as np


def _client(arena, shape, slot, seed, rounds, out_q):
    from mali_ba.inference_server import InferenceClient
    rng = np.random.default_rng(seed)
    obs = [rng.random(int(np.prod(shape)), dtype=np.float32) for _ in range(rounds)]
    c = InferenceClient(arena, shape, slot=slot)
    out_q.put((slot, [c.infer(o) for o in obs]))


def _round(arena, shape, slots, rounds):
    q = mp.Queue()
    ps = [mp.Process(target=_client, args=(arena, shape, s, 1000 + s, rounds, q)) for s in slots]
    for p in ps:
        p.start()
    res = dict(q.get(timeout=120) for _ in ps)
    for p in ps:
        p.join(30)
    return res


def _run(n, shape, na, npl, w1, w2, a):
    from mali_ba.inference_server import InferenceArena, STOP, start_servers
    arena = InferenceArena(a.slots, int(np.prod(shape)), na, npl)
    stop = mp.Event()
    proc, wq = start_servers(arena, shape, {"config_file": a.config_file}, stop, n_servers=n,
                             max_batch=a.slots, gpu_memory_limit_mb=a.vram_mb)
    assert arena.gpu_ok.wait(120), "no GPU"
    wq.put(w1)
    assert arena.ready.wait(300), "servers not ready"
    first = _round(arena, shape, range(a.slots), a.rounds)
    served = arena.stats()["requests"]
    wq.put(w2)
    time.sleep(2)
    second = _round(arena, shape, range(a.slots), a.rounds)
    stop.set()
    wq.put(STOP)
    proc.join(timeout=60)
    return first, second, served, proc.is_alive()


def _diff(x, y):
    return max(float(np.abs(p - q).max()) for s in x
               for u, v in zip(x[s], y[s]) for p, q in zip(u, v))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", required=True)
    ap.add_argument("--servers", type=int, default=2)
    ap.add_argument("--slots", type=int, default=9)
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--vram_mb", type=int, default=1500)
    ap.add_argument("--config_file", default="mali_ba.ini")
    a = ap.parse_args()
    a.config_file = os.path.abspath(a.config_file)
    import tensorflow as tf
    import pyspiel
    tf.config.set_visible_devices([], "GPU")
    from ab_eval import _load_models
    game = pyspiel.load_game("mali_ba", {"config_file": a.config_file})
    shape = tuple(game.observation_tensor_shape())
    pm, vm = _load_models(a.agent, game, shape)
    w1 = (pm.get_weights(), vm.get_weights())
    w2 = ([w * 0.9 for w in w1[0]], [w * 0.9 for w in w1[1]])
    args = (shape, game.num_distinct_actions(), game.num_players(), w1, w2, a)
    one = _run(1, *args)
    many = _run(a.servers, *args)
    changed = min(_diff({s: one[0][s]}, {s: many[1][s]}) for s in one[0])
    want = a.slots * a.rounds
    checks = [
        ("same answers as one server", _diff(one[0], many[0]) < 1e-3, f"max difference {_diff(one[0], many[0]):.2g}"),
        ("same answers after new weights", _diff(one[1], many[1]) < 1e-3, f"max difference {_diff(one[1], many[1]):.2g}"),
        ("new weights reached every slot", changed > 1e-3, f"smallest change {changed:.2g}"),
        ("every request counted once", one[2] == many[2] == want, f"{one[2]} and {many[2]}, expected {want}"),
        ("servers stopped", not one[3] and not many[3], ""),
    ]
    for name, ok, note in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {note}")
    sys.exit(0 if all(ok for _, ok, _ in checks) else 1)


if __name__ == "__main__":
    mp.set_start_method("spawn")
    main()
