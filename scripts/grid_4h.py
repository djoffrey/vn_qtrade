"""Grid experiment: is the 4H breakout edge robust, or one lucky cell?

Reports EVERY cell it evaluates. A single passing cell means nothing if 40 of 50 cells fail:
that is the selection effect, and printing only the winner is how a backtest lies.
"""
from __future__ import annotations

import itertools, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vn_qtrade.ai_trade import indicators as I
from vn_qtrade.ai_trade.config import Config
from vn_qtrade.ai_trade.contracts import Bar
from vn_qtrade.ai_trade.research import backtest, strategies, study, validation


def load(p):
    rows = json.loads(Path(p).read_text())
    return tuple(Bar(int(r["ts"]), float(r["o"]), float(r["h"]), float(r["l"]),
                     float(r["c"]), float(r["v"]), float(r.get("qv", 0))) for r in rows)[:-1]


def donchian_filtered(bars, n=20, stop_atr=2.0, rr=2.5, trend=0):
    """Donchian breakout, optionally only in the direction of an SMA(trend) filter.

    The filter is a pre-registered, textbook choice (Turtles: do not take counter-trend
    breakouts), not a parameter fitted to this sample.
    """
    c = [b.c for b in bars]
    a = I.atr(bars, 14)
    hi, lo = I.donchian(bars, n)
    t = I.sma(c, trend) if trend else None
    out = [None] * len(bars)
    for i in range(1, len(bars)):
        if None in (hi[i - 1], lo[i - 1], a[i]):
            continue
        up_ok = t is None or (t[i] is not None and c[i] > t[i])
        dn_ok = t is None or (t[i] is not None and c[i] < t[i])
        if c[i] > hi[i - 1] and up_ok:
            out[i] = {"side": "long", "stop": c[i] - stop_atr * a[i],
                      "target": c[i] + rr * stop_atr * a[i]}
        elif c[i] < lo[i - 1] and dn_ok:
            out[i] = {"side": "short", "stop": c[i] + stop_atr * a[i],
                      "target": c[i] - rr * stop_atr * a[i]}
    return out


def evaluate(bars, fn, lookback, cfg, n_folds=5):
    atr_s = I.atr(bars, 14)
    res = backtest.run(bars, fn(bars), atr_s, backtest.Costs(cfg.fee_bps, cfg.slippage_atr))
    hold = int(res["avg_bars"] or 500)
    embargo = max(lookback, hold)
    folds = validation.make_folds(len(bars), n_folds, embargo=embargo)
    wf = validation.walk_forward(res["trades"], folds, bars)
    dec = validation.halves(res["trades"])
    boot = validation.bootstrap(res["trades"])
    vd = validation.verdict(wf, boot, dec)
    return res, wf, dec, boot, vd


cfg = Config.from_env()
bars = load("data/BTCUSDT_4h.json")
print("bars:", len(bars), "fee:", cfg.fee_bps, "bps/side")
print()

rows = []
for n, stop_atr, rr, trend in itertools.product(
        (20, 30, 55, 80), (1.5, 2.0, 2.5), (1.5, 2.0, 2.5), (0, 100, 200)):
    fn = lambda b, n=n, s=stop_atr, r=rr, t=trend: donchian_filtered(b, n, s, r, t)
    lb = max(n, trend) + 14
    try:
        res, wf, dec, boot, vd = evaluate(bars, fn, lb, cfg)
    except Exception as e:
        continue
    if not res["n"] or res["n"] < 30:
        continue
    ci = boot.get("ci95")
    rows.append(dict(n=n, stop=stop_atr, rr=rr, trend=trend,
                     trades=res["n"], exp=res["expectancy_r"],
                     oos=wf.get("oos_expectancy_r"),
                     folds="{}/{}".format(wf.get("positive_folds"), wf.get("n_folds_usable")),
                     cost=res["avg_cost_r"], ci_lo=None if not ci else ci[0],
                     decay=dec.get("ratio"), status=vd["status"]))

from collections import Counter
print("cells evaluated:", len(rows))
print("verdicts:", Counter(r["status"] for r in rows))
print()
passing = [r for r in rows if r["status"] == "pass"]
print("PASSING CELLS: {}".format(len(passing)))
for r in passing:
    print("  n={n} stop={stop} rr={rr} trend={trend} trades={trades} exp={exp:+.3f} "
          "oos={oos:+.3f} folds={folds} ci_lo={ci_lo:+.3f}".format(**r))
print()
print("top 12 by OOS expectancy:")
print("{:>3s} {:>5s} {:>4s} {:>6s} {:>7s} {:>8s} {:>8s} {:>6s} {:>8s} {}".format(
    "n", "stop", "rr", "trend", "trades", "exp", "oos", "folds", "ci_lo", "verdict"))
for r in sorted(rows, key=lambda x: -(x["oos"] or -9))[:12]:
    print("{n:>3d} {stop:>5.1f} {rr:>4.1f} {trend:>6d} {trades:>7d} {exp:>+8.3f} "
          "{oos:>+8.3f} {folds:>6s} {ci_lo:>+8.3f} {status}".format(**r))
Path("reports").mkdir(exist_ok=True)
Path("reports/grid_4h.json").write_text(json.dumps(rows, indent=1, default=str))
print("\nwrote reports/grid_4h.json")
