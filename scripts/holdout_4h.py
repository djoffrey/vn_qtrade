"""Honest holdout: choose on the older window, judge on the untouched recent window.

The grid above selected on the full sample, which is exactly the selection effect this
harness exists to catch. Here the split is fixed BEFORE looking at any result:

    select  : 2019-09 .. 2024-01  (the first 70% of bars)
    holdout : 2024-01 .. 2026-12  (the last 30%, never used to pick anything)

If the winner chosen on the select window is still positive on the holdout, the edge is
not a curve fit. If it is not, the grid above was a selection effect and must be discarded.
"""
from __future__ import annotations

import itertools, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vn_qtrade.ai_trade import indicators as I
from vn_qtrade.ai_trade.config import Config
from vn_qtrade.ai_trade.contracts import Bar
from vn_qtrade.ai_trade.research import backtest

from grid_4h import donchian_filtered


def load(p):
    rows = json.loads(Path(p).read_text())
    return tuple(Bar(int(r["ts"]), float(r["o"]), float(r["h"]), float(r["l"]),
                     float(r["c"]), float(r["v"]), float(r.get("qv", 0))) for r in rows)[:-1]


def run(bars, n, stop_atr, rr, trend, cfg):
    atr_s = I.atr(bars, 14)
    fn = lambda b: donchian_filtered(b, n, stop_atr, rr, trend)
    return backtest.run(bars, fn(bars), atr_s, backtest.Costs(cfg.fee_bps, cfg.slippage_atr))


cfg = Config.from_env()
bars = load("data/BTCUSDT_4h.json")
split = int(len(bars) * 0.70)
select_bars, hold_bars = bars[:split], bars[split - 400:]   # 400-bar warmup carried over
print("select : {} bars  {} .. {}".format(
    split, __import__("datetime").datetime.utcfromtimestamp(bars[0].ts/1000).strftime("%Y-%m-%d"),
    __import__("datetime").datetime.utcfromtimestamp(bars[split-1].ts/1000).strftime("%Y-%m-%d")))
print("holdout: {} bars  {} .. {}".format(
    len(bars)-split,
    __import__("datetime").datetime.utcfromtimestamp(bars[split].ts/1000).strftime("%Y-%m-%d"),
    __import__("datetime").datetime.utcfromtimestamp(bars[-1].ts/1000).strftime("%Y-%m-%d")))
print()

cells = []
for n, stop_atr, rr, trend in itertools.product(
        (20, 30, 55, 80), (1.5, 2.0, 2.5), (1.5, 2.0, 2.5), (0, 100, 200)):
    r = run(select_bars, n, stop_atr, rr, trend, cfg)
    if not r["n"] or r["n"] < 20:
        continue
    cells.append(dict(n=n, stop=stop_atr, rr=rr, trend=trend,
                      sel_n=r["n"], sel_exp=r["expectancy_r"]))

cells.sort(key=lambda x: -x["sel_exp"])
print("winner on the SELECT window (chosen without seeing the holdout):")
w = cells[0]
print("  n={n} stop={stop} rr={rr} trend={trend}  select: n={sel_n} exp={sel_exp:+.3f}".format(**w))
print()

print("holdout result for that exact cell:")
h = run(hold_bars, w["n"], w["stop"], w["rr"], w["trend"], cfg)
print("  n={} exp={:+.3f}R total={:+.1f}R win={:.0%} maxDD={:.1f}R".format(
    h["n"], h["expectancy_r"] or 0, h["total_r"], h["win_rate"] or 0, h["max_dd_r"]))
print()

print("holdout for the top 8 select-window cells (does the ranking survive?):")
print("{:>3s} {:>5s} {:>4s} {:>6s} {:>10s} {:>10s} {:>8s}".format(
    "n", "stop", "rr", "trend", "select_exp", "holdout_exp", "holdout_n"))
for c in cells[:8]:
    hh = run(hold_bars, c["n"], c["stop"], c["rr"], c["trend"], cfg)
    print("{n:>3d} {stop:>5.1f} {rr:>4.1f} {trend:>6d} {sel_exp:>+10.3f} {he:>+10.3f} {hn:>8d}".format(
        he=(hh["expectancy_r"] or 0.0), hn=hh["n"], **c))
