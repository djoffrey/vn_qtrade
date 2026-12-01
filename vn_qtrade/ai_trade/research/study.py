"""Study: the bridge between the research layer and the gates.

The gates need four numbers they cannot compute themselves:
    oos_end                last out-of-sample date, so the memory law knows whether the
                           model could have memorised the test period
    recent_return          return of the recent half of the trades, in R
    older_return           return of the older half, in R
    embargo_bars           the gap actually enforced between train and test
    max_lookback_bars      the longest lookback the strategy uses

This module produces exactly that dict, from real bars. It is the only thing that turns
those five laws from "always cut" into a real measurement.
"""
from __future__ import annotations

from datetime import datetime, timezone

from .. import indicators as I
from . import backtest, strategies, validation


LOOKBACK = {
    "sma_cross": lambda p: int(p["slow"]) + 14,
    "donchian_break": lambda p: int(p["n"]) + 14,
    "rsi_reversal": lambda p: int(p["n"]) + 14,
    "vol_shock_reversal": lambda p: 14,
}


def run_study(bars, strategy="sma_cross", params=None, fee_bps=5.0, slippage_atr=0.02,
              n_folds=5, max_bars=500):
    """Backtest + walk-forward + bootstrap + decay, returned as the gates' backtest dict."""
    fn, spec = strategies.build(strategy, params)
    atr_series = I.atr(bars, 14)
    costs = backtest.Costs(fee_bps, slippage_atr)
    res = backtest.run(bars, fn(bars), atr_series, costs, max_bars=max_bars)

    lookback = LOOKBACK.get(spec.name, lambda p: 50)(spec.params)
    hold = int(res["avg_bars"] or max_bars)
    embargo = max(lookback, hold)
    folds = validation.make_folds(len(bars), n_folds, embargo=embargo)
    wf = validation.walk_forward(res["trades"], folds, bars)
    dec = validation.halves(res["trades"])
    boot = validation.bootstrap(res["trades"])
    vd = validation.verdict(wf, boot, dec)

    last_test = folds[-1].test[1] if folds else None
    oos_end = None
    if last_test is not None:
        idx = min(last_test, len(bars) - 1)
        oos_end = datetime.fromtimestamp(bars[idx].ts / 1000, timezone.utc).strftime("%Y-%m-%d")

    backtest_dict = {
        "oos_end": oos_end,
        "recent_return": dec.get("recent"),
        "older_return": dec.get("older"),
        "embargo_bars": embargo,
        "max_lookback_bars": lookback,
        "oos_trades": wf.get("oos_trades"),
        "oos_expectancy_r": wf.get("oos_expectancy_r"),
        "positive_folds": wf.get("positive_folds"),
        "n_folds_usable": wf.get("n_folds_usable"),
        "trades": res.get("n"),
        "expectancy_r": res.get("expectancy_r"),
        "win_rate": res.get("win_rate"),
        "t_stat": res.get("t_stat"),
        "avg_bars": res.get("avg_bars"),
        "avg_cost_r": res.get("avg_cost_r"),
        "ci95": boot.get("ci95"),
        "validation": vd,
        "strategy": spec.name,
        "params": spec.params,
        "rejected_params": spec.rejected,
    }
    return backtest_dict, res, wf, dec, boot, vd, spec