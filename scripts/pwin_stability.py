"""Is the 1R win rate stable out of sample? If it is not, using it as p_win is circular."""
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
costs = backtest.Costs(cfg.fee_bps, cfg.slippage_atr)
split = int(len(bars) * 0.70)

print("1R win rate (p_win) by window -- must be stable for the calibration to be honest")
print("{:<22s} {:>5s} {:>9s} {:>9s}".format("window", "n", "win_1R", "exp_1R"))
for label, seg in (("select (2019-2024)", bars[:split]),
                   ("holdout (2024-2026)", bars[split-400:]),
                   ("full sample", bars)):
    atr_s = I.atr(seg, 14)
    r = backtest.run(seg, donchian_filtered(seg, 80, 2.5, 1.0, 0), atr_s, costs)
    print("{:<22s} {:>5d} {:>8.1%} {:>+9.3f}".format(
        label, r["n"], r["win_rate"] or 0, r["expectancy_r"] or 0))
print()
print("note: a drop in the holdout win rate is the edge decaying, and it is visible here")
