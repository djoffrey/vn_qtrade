"""Backtest engine: event-driven, single position, next-bar fills, explicit costs.

Design choices that are deliberately unfashionable and deliberately correct:

  * a signal computed on bar i is filled at bar i+1 open. Never the same bar.
  * costs are charged on both legs: fees in bps of notional, slippage in ATR.
  * the stop is checked against the bar low/high; if both stop and target are inside the
    same bar, the stop wins (the cautious reading).
  * the last bar cannot be entered, because there is no next bar to fill at.

This module is pure: it takes bars and returns trades. It does not know what a model is.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class Trade:
    side: str
    entry_ts: int
    entry: float
    exit_ts: int = 0
    exit: float = 0.0
    reason: str = ""
    bars_held: int = 0
    r_multiple: float = 0.0
    gross: float = 0.0
    costs: float = 0.0


@dataclass(frozen=True)
class Costs:
    """Per side. The engine charges both legs: round trip = 2 x fee_bps, 2 x slippage_atr."""
    fee_bps: float = 5.0
    slippage_atr: float = 0.02


def run(bars, signals, atr_series, costs=None, max_bars=500, start=200):
    """signals[i] = None | {"side": "long"|"short", "stop": float, "target": float}.

    The signal on bar i is executed at bars[i+1].open.
    """
    costs = costs or Costs()
    trades = []
    pos = None
    equity_r = 0.0
    peak_r, max_dd_r = 0.0, 0.0

    for i in range(start, len(bars) - 1):
        bar, nxt = bars[i], bars[i + 1]
        atr = atr_series[i]

        if pos is not None:
            hit_stop = (bar.l <= pos["stop"]) if pos["side"] == "long" else (bar.h >= pos["stop"])
            hit_tgt = (bar.h >= pos["target"]) if pos["side"] == "long" else (bar.l <= pos["target"])
            pos["bars"] += 1
            if hit_stop or hit_tgt:
                # both inside one bar -> stop wins (cautious)
                px = pos["stop"] if hit_stop else pos["target"]
                t = _close(pos, bar, px, "stop" if hit_stop else "target", costs)
                trades.append(t)
                equity_r += t.r_multiple
                peak_r = max(peak_r, equity_r)
                max_dd_r = min(max_dd_r, equity_r - peak_r)
                pos = None
            elif pos["bars"] >= max_bars:
                t = _close(pos, bar, bar.c, "time", costs)
                trades.append(t)
                equity_r += t.r_multiple
                peak_r = max(peak_r, equity_r)
                max_dd_r = min(max_dd_r, equity_r - peak_r)
                pos = None

        if pos is None:
            sig = signals[i]
            if sig and atr and atr > 0:
                fill = nxt.o
                risk = abs(fill - sig["stop"])
                if risk > 0:
                    pos = {"side": sig["side"], "entry": fill, "stop": sig["stop"],
                           "target": sig["target"], "ts": nxt.ts, "bars": 0, "atr": atr}

    if pos is not None:
        trades.append(_close(pos, bars[-1], bars[-1].c, "open", costs))

    return {"trades": trades, **stats(trades, max_dd_r)}


def _close(pos, bar, px, reason, costs):
    sign = 1.0 if pos["side"] == "long" else -1.0
    risk = abs(pos["entry"] - pos["stop"])
    gross = sign * (px - pos["entry"]) / risk
    fee_r = (costs.fee_bps / 10000.0) * 2 * pos["entry"] / risk
    slip_r = (costs.slippage_atr * 2 * pos["atr"]) / risk
    return Trade(side=pos["side"], entry_ts=pos["ts"], entry=pos["entry"],
                 exit_ts=bar.ts, exit=px, reason=reason, bars_held=pos["bars"],
                 r_multiple=gross - fee_r - slip_r, gross=gross, costs=fee_r + slip_r)


def stats(trades, max_dd_r=0.0):
    n = len(trades)
    if not n:
        return {"n": 0, "win_rate": None, "expectancy_r": None, "total_r": 0.0,
                "t_stat": None, "max_dd_r": 0.0, "avg_bars": None,
                "profit_factor": None, "avg_cost_r": None}
    rs = [t.r_multiple for t in trades]
    mean = sum(rs) / n
    var = sum((x - mean) ** 2 for x in rs) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(var)
    wins = [x for x in rs if x > 0]
    losses = [x for x in rs if x <= 0]
    return {
        "n": n,
        "win_rate": len(wins) / n,
        "expectancy_r": mean,
        "total_r": sum(rs),
        "t_stat": (mean / (sd / math.sqrt(n))) if sd > 0 and n > 2 else None,
        "max_dd_r": max_dd_r,
        "avg_bars": sum(t.bars_held for t in trades) / n,
        "profit_factor": (sum(wins) / abs(sum(losses))) if (losses and sum(losses)) else None,
        "avg_cost_r": sum(t.costs for t in trades) / n,
    }