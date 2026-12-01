"""Journal: every decision on disk, so the model can be scored later.

Ported from gemini_tradingagents/score.py (MIT). One row per decision, then resolve past calls
against later bars: target before stop is a win, stop first is a loss, both inside one bar is
a loss (the cautious reading). Brier score and a calibration table follow.

The calibration feedback loop is the only part of this architecture that can make a model
better over time, and the part a local model needs most: small models are badly calibrated
and will say p=0.75 forever until something multiplies it by their actual hit rate.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

COLUMNS = [
    "id", "ts_ms", "symbol", "verdict", "direction", "entry", "stop", "target_1", "target_2",
    "quantity", "notional", "p_win", "model", "size_factor", "latency_ms",
    "gates_not_passed", "proposal_json",
]


def append(path, decision, p_win=None):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    did = "{}_{}".format(decision.ts_ms, decision.symbol.replace("/", "-"))
    failed = "; ".join("{}={}".format(g.gate, g.status) for g in decision.gates
                       if g.status != "pass")
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        if new:
            w.writeheader()
        w.writerow({
            "id": did, "ts_ms": decision.ts_ms, "symbol": decision.symbol,
            "verdict": decision.verdict, "direction": decision.direction,
            "entry": decision.entry, "stop": decision.stop,
            "target_1": decision.target_1, "target_2": decision.target_2,
            "quantity": decision.quantity, "notional": decision.notional,
            "p_win": p_win if p_win is not None else (decision.proposal.p_win if decision.proposal else ""),
            "model": decision.model, "size_factor": decision.size_factor,
            "latency_ms": decision.latency_ms,
            "gates_not_passed": failed,
            "proposal_json": json.dumps(decision.proposal.raw) if decision.proposal else "",
        })
    return did


def load(path):
    p = Path(path)
    if not p.exists():
        return []
    with p.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def resolve(row, bars):
    """bars: list of Bar strictly after the decision. Target 1 before the stop is a win."""
    t1, stop = _f(row.get("target_1")), _f(row.get("stop"))
    if t1 is None or stop is None:
        return "open"
    long = row.get("direction") == "long"
    for b in bars:
        if b.ts <= int(row["ts_ms"]):
            continue
        if long:
            stop_hit, t1_hit = b.l <= stop, b.h >= t1
        else:
            stop_hit, t1_hit = b.h >= stop, b.l <= t1
        if stop_hit:
            return "loss"
        if t1_hit:
            return "win"
    return "open"


def history(rows, bars_by_symbol=None):
    """Calibration inputs for the laws: hit rate, mean predicted p, Brier, loss streak."""
    done = []
    for r in rows:
        if r.get("verdict") == "NO-GO":
            continue
        outcome = "open"
        if bars_by_symbol is not None:
            outcome = resolve(r, bars_by_symbol.get(r["symbol"], []))
        elif r.get("outcome"):
            outcome = r["outcome"]
        if outcome in ("win", "loss"):
            p = _f(r.get("p_win"))
            if p is not None:
                done.append((p, outcome, int(r["ts_ms"])))
    h = {"resolved": len(done), "loss_streak": 0, "last_loss_ts": None}
    if not done:
        return h
    y = [1.0 if o == "win" else 0.0 for _, o, _ in done]
    h.update(hit_rate=sum(y) / len(y),
             mean_p=sum(p for p, _, _ in done) / len(done),
             brier=sum((p - o) ** 2 for (p, _, _), o in zip(done, y)) / len(done))
    for p, o, ts in sorted(done, key=lambda x: x[2], reverse=True):
        if o != "loss":
            break
        h["loss_streak"] += 1
        h["last_loss_ts"] = h["last_loss_ts"] or ts
    return h


def calibration_table(rows, bars_by_symbol=None):
    bins = [(0.0, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 1.01)]
    lines = ["predicted p | calls | hit rate"]
    for lo, hi in bins:
        g = []
        for r in rows:
            p = _f(r.get("p_win"))
            if p is None or not (lo <= p < hi):
                continue
            outcome = resolve(r, (bars_by_symbol or {}).get(r["symbol"], [])) if bars_by_symbol else r.get("outcome")
            if outcome in ("win", "loss"):
                g.append(outcome)
        hr = "{:.2f}".format(sum(1 for o in g if o == "win") / len(g)) if g else "  - "
        lines.append("{:.1f} - {:.1f}   | {:5d} | {}".format(lo, min(hi, 1.0), len(g), hr))
    return "\n".join(lines)