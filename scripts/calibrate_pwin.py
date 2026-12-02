"""Calibrate p_win empirically instead of guessing it.

p_win is defined (prompts.py:57) as P(the FIRST target is hit before the stop), and the
first target is 1R. So the honest measurement is: take the SAME entries and exit them at a
1R target, then read the win rate. That number is what the proposer should be told.
"""
from __future__ import annotations
import json, sys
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

cfg = Config.from_env()
bars = load("data/BTCUSDT_4h.json")
atr_s = I.atr(bars, 14)
costs = backtest.Costs(cfg.fee_bps, cfg.slippage_atr)

print("Same entries (n=80 donchian, stop 2.5 ATR), different exit target:")
print("{:>6s} {:>5s} {:>8s} {:>8s} {:>8s} {:>10s}".format(
    "target", "n", "win_rate", "exp_R", "cost_R", "note"))
for rr in (1.0, 1.5, 2.0, 2.5):
    r = backtest.run(bars, donchian_filtered(bars, 80, 2.5, rr, 0), atr_s, costs)
    print("{:>6.1f} {:>5d} {:>7.1%} {:>+8.3f} {:>8.3f} {:>10s}".format(
        rr, r["n"], r["win_rate"] or 0, r["expectancy_r"] or 0, r["avg_cost_r"] or 0,
        "<- 1R: this is p_win" if rr == 1.0 else ""))
print()
print("p_win = win rate of the 1R exit. Anything higher is a different question.")
