"""Checks GameSession.pay() and cancel_payment() (the goods popup, 2026-12-23) by playing
random all-human games and, at every payment (an upgrade, or a post on a hex with no
meeple), testing:

  * wrong payments are refused and change nothing (too few or too many goods, a rare good
    for a post, a rare good mixed with common goods, a good not held);
  * Cancel puts the game back to just before the upgrade or post, history included;
  * a right payment, sent in one go, finishes it.

Run from the open_spiel directory (after building):
  PYTHONPATH=build/python:open_spiel/python/games:. \\
      python -m mali_ba.play.test_payment --games 20
"""
import argparse
import json
import os
import random

from mali_ba.play.session import GameSession, IllegalMove, PAYMENT_KINDS

INI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mali_ba.ini")


def held(s, seat):
    sj = s.state_json()
    common = {g: c for g, c in (sj.get("commonGoods") or [{}])[seat].items() if c > 0}
    rare = {g: c for g, c in (sj.get("rareGoods") or [{}])[seat].items() if c > 0}
    return common, rare


def a_payment(rng, common, owed):
    """owed common goods drawn at random from what is held."""
    pool = [g for g, c in common.items() for _ in range(c)]
    rng.shuffle(pool)
    out = {}
    for g in pool[:owed]:
        out[g] = out.get(g, 0) + 1
    return out


def refused(s, goods, why, stats):
    before = (s._ms().serialize(), len(s.history))
    try:
        s.pay(goods)
    except IllegalMove:
        assert (s._ms().serialize(), len(s.history)) == before, f"a refused payment changed the game ({why})"
        stats["refused"] += 1
        return
    raise AssertionError(f"payment accepted but should be refused: {why}: {goods}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", type=int, default=20)
    ap.add_argument("--max_moves", type=int, default=800)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    stats = {"upgrade_payment": 0, "post_payment": 0, "rare_paid": 0, "cancelled": 0, "refused": 0}
    game = None
    for gi in range(args.games):
        s = GameSession(INI, seats=[{"type": "human"}] * 3, seed=args.seed + gi, game=game)
        game = s.game
        if not s.choice_seats:
            raise SystemExit("this engine build has no goods choices (SetGoodsChoiceSeats)")
        for _ in range(args.max_moves):
            if s.is_over():
                break
            if s.awaiting_complete is not None:
                s.complete_turn()
                continue
            c = s.choice_info()
            if c and c["kind"] in PAYMENT_KINDS:
                v = s.view()
                assert v["choice"]["can_cancel"], "a payment should be cancellable"
                seat = s.current_seat()
                common, rare = held(s, seat)
                owed = c["cost"] - c["paid"]
                stats[c["kind"]] += 1
                # wrong payments
                if sum(common.values()) > owed:
                    refused(s, a_payment(rng, common, owed + 1), "one good too many", stats)
                if owed > 1:
                    refused(s, a_payment(rng, common, owed - 1), "one good too few", stats)
                refused(s, {}, "nothing chosen", stats)
                missing = next((g for g in s.goods_list if g not in common), None)
                if missing:
                    refused(s, {missing: owed}, "a good not held", stats)
                if rare:
                    r = next(iter(rare))
                    if c["kind"] == "post_payment":
                        refused(s, {r: 1}, "a rare good for a post", stats)
                    elif common:
                        refused(s, {r: 1, next(iter(common)): 1}, "rare and common mixed", stats)
                # Cancel (half the time): back to before the upgrade / post
                if rng.random() < 0.5:
                    b = s._before_payment
                    s.cancel_payment()
                    assert s._ms().serialize() == b["state"].serialize()
                    assert len(s.history) == b["history_len"]
                    assert s.choice_info() is None or s.choice_info()["kind"] not in PAYMENT_KINDS
                    stats["cancelled"] += 1
                    continue
                # a right payment
                must_rare = sum(common.values()) < owed      # too few common goods to pay
                if rare and c["kind"] == "upgrade_payment" and not c["paid"] and (
                        must_rare or rng.random() < 0.4):
                    goods = {next(iter(rare)): 1}
                    stats["rare_paid"] += 1
                else:
                    goods = a_payment(rng, common, owed)
                total_before = sum(common.values()) + sum(rare.values())
                n_hist = len(s.history)
                recs = s.pay(goods)
                assert len(recs) == sum(goods.values()) == len(s.history) - n_hist
                c2 = s.choice_info()
                assert not (c2 and c2["kind"] in PAYMENT_KINDS), "still paying after a full payment"
                common2, rare2 = held(s, seat)
                # (an end-of-turn income could add goods, but a payment never ends a turn
                # with income; posts and upgrades never pay out)
                assert sum(common2.values()) + sum(rare2.values()) == total_before - sum(goods.values())
                continue
            moves = s.legal_moves()
            # Favour upgrades and posts so payments come up often.
            pick = [m for m in moves if m["kind"] in ("upgrade", "place_post")]
            m = rng.choice(pick if pick and rng.random() < 0.7 else moves)
            s.apply(m["action"])
    print(f"{args.games} random games: {json.dumps(stats)}")
    assert stats["upgrade_payment"] and stats["post_payment"], "both payments should come up"
    assert stats["cancelled"] and stats["refused"]
    print("OK")


if __name__ == "__main__":
    main()
