"""Cross-asset check: does the 4H donchian cell work on anything other than BTC?

A cell tuned on BTC that fails everywhere else is a BTC sample artifact. A cell that is
positive on 4 independent majors is more likely a real, slow, trend-following premium.
"""
from __future__ import annotations
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vn_qtrade.ai_trade import indicators as I
from vn_qtrade.ai_trade.config import Config
from vn_qtrade.ai_trade.contracts import Bar
from vn_qtrade.ai_trade.research import backtest, validation
from grid_4h import donchian_filtered

def load(p):
    rows = json.loads(Path(p).read_text())
    return tuple(Bar(int(r["ts"]), float(r["o"]), float(r["h"]), float(r["l"]),
                     float(r["c"]), float(r["v"]), float(r.get("qv", 0))) for r in rows)[:-1]

cfg = Config.from_env()
CELL = dict(n=80, stop_atr=2.5, rr=2.5, trend=0)
print("{:<10s} {:>5s} {:>8s} {:>8s} {:>7s} {:>8s} {:>8s}".format(
    "symbol", "n", "exp_R", "oos_R", "folds", "ci_lo", "ci_hi"))
pos = 0
total = 0
for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"):
    p = Path("data/{}_4h.json".format(sym))
    if not p.exists():
        print("{:<10s} no data".format(sym)); continue
    bars = load(p)
    atr_s = I.atr(bars, 14)
    res = backtest.run(bars, donchian_filtered(bars, **CELL), atr_s,
                       backtest.Costs(cfg.fee_bps, cfg.slippage_atr))
    hold = int(res["avg_bars"] or 500)
    emb = max(94, hold)
    folds = validation.make_folds(len(bars), 5, embargo=emb)
    wf = validation.walk_forward(res["trades"], folds, bars)
    boot = validation.bootstrap(res["trades"])
    ci = boot.get("ci95")
    total += 1
    if (res["expectancy_r"] or 0) > 0:
        pos += 1
    print("{:<10s} {:>5d} {:>+8.3f} {:>8s} {:>7s} {:>8.3f} {:>8.3f}".format(
        sym, res["n"], res["expectancy_r"] or 0.0,
        "n/a" if wf["oos_expectancy_r"] is None else "{:+.3f}".format(wf["oos_expectancy_r"]),
        "{}/{}".format(wf["positive_folds"], wf["n_folds_usable"]),
        ci[0] if ci else 0.0, ci[1] if ci else 0.0))
print()
print("positive expectancy on {}/{} assets".format(pos, total))
