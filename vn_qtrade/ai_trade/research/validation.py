"""Validation: purged walk-forward with an embargo, plus bootstrap and decay.

The embargo is the most important line of code in a research harness. Without it, a strategy
with a 20-bar lookback and a 24-bar hold is tested on data it has already seen, and every
number that follows is fiction. Gemini-TradingAgents encoded this as a prompt instruction to
an LLM; here it is arithmetic the LLM cannot talk its way out of.
"""
from __future__ import annotations

import random
from dataclasses import dataclass

from .backtest import stats


@dataclass(frozen=True)
class Fold:
    idx: int
    train: tuple
    test: tuple
    embargo: int


def make_folds(n_bars, n_folds=5, embargo=48, min_train=300):
    """Expanding-window walk-forward: train [0, t), embargo, test [t+embargo, t+embargo+step)."""
    if n_bars <= min_train + embargo + 10:
        return []
    step = (n_bars - min_train) // n_folds
    out = []
    for k in range(n_folds):
        t0 = min_train + k * step
        t1 = min(t0 + step, n_bars)
        if t1 - (t0 + embargo) < 10:
            break
        out.append(Fold(idx=k, train=(0, t0), test=(t0 + embargo, t1), embargo=embargo))
    return out


def walk_forward(trades, folds, bars):
    """Bucket trades into folds by entry timestamp; only trades inside a test window count."""
    rows = []
    for f in folds:
        lo = bars[f.test[0]].ts
        hi = bars[min(f.test[1], len(bars) - 1)].ts
        sel = [t for t in trades if lo <= t.entry_ts <= hi]
        rows.append({"fold": f.idx,
                     "from": bars[f.test[0]].dt,
                     "to": bars[min(f.test[1], len(bars) - 1)].dt,
                     "embargo_bars": f.embargo, **stats(sel)})
    usable = [r for r in rows if r["n"] >= 5]
    if not usable:
        return {"folds": rows, "oos_trades": 0, "oos_expectancy_r": None,
                "positive_folds": 0, "n_folds_usable": 0,
                "note": "too few out-of-sample trades to judge"}
    tot = sum(r["n"] for r in usable)
    weighted = sum((r["expectancy_r"] or 0) * r["n"] for r in usable) / tot
    return {
        "folds": rows,
        "oos_trades": tot,
        "oos_expectancy_r": weighted,
        "oos_total_r": sum(r["total_r"] for r in usable),
        "positive_folds": sum(1 for r in usable if (r["total_r"] or 0) > 0),
        "n_folds_usable": len(usable),
        "note": "expectancy is trade-weighted across folds",
    }


def halves(trades):
    """Return of the recent half vs the older half: the decay test the gates read."""
    if len(trades) < 10:
        return {"recent": None, "older": None, "ratio": None, "n": len(trades)}
    mid = len(trades) // 2
    old = sum(t.r_multiple for t in trades[:mid])
    rec = sum(t.r_multiple for t in trades[mid:])
    return {"older": old, "recent": rec,
            "ratio": (rec / old) if old > 0 else None,
            "n": len(trades), "old_n": mid, "recent_n": len(trades) - mid}


def bootstrap(trades, n=2000, seed=7):
    """Percentile bootstrap of expectancy. Answers: how much of this is luck?"""
    rs = [t.r_multiple for t in trades]
    if len(rs) < 10:
        return {"n": len(rs), "ci95": None}
    rng = random.Random(seed)
    means = []
    for _ in range(n):
        s = [rs[rng.randrange(len(rs))] for _ in range(len(rs))]
        means.append(sum(s) / len(s))
    means.sort()
    return {"n": len(rs), "mean": sum(rs) / len(rs),
            "ci95": (means[int(0.025 * n)], means[int(0.975 * n)]),
            "p_le_zero": sum(1 for m in means if m <= 0) / n}


def verdict(wf, boot, dec):
    """A blunt, auditable rubric. No model input: this is the number that ends the argument."""
    fails, cuts = [], []
    if not wf.get("oos_trades"):
        fails.append("no out-of-sample trades")
    elif wf.get("oos_expectancy_r") is None or wf["oos_expectancy_r"] <= 0:
        fails.append("OOS expectancy {} <= 0".format(wf.get("oos_expectancy_r")))
    if wf.get("n_folds_usable") and wf.get("positive_folds", 0) < max(1, wf["n_folds_usable"] // 2):
        cuts.append("only {}/{} folds positive".format(
            wf["positive_folds"], wf["n_folds_usable"]))
    if boot.get("ci95") and boot["ci95"][0] <= 0:
        cuts.append("bootstrap CI includes 0: {}".format(boot["ci95"]))
    if dec.get("ratio") is not None and dec["ratio"] < 0.5:
        cuts.append("recent half is {:.2f}x the older half (edge decaying)".format(dec["ratio"]))
    elif dec.get("ratio") is None and dec.get("n", 0) >= 10 and (dec.get("recent") or 0) <= 0:
        cuts.append("recent half of the sample loses money")
    if fails:
        return {"status": "fail", "reasons": fails + cuts}
    if cuts:
        return {"status": "cut", "reasons": cuts}
    return {"status": "pass", "reasons": ["OOS positive, folds consistent, CI excludes 0, no decay"]}