"""Research layer gates.

Same discipline as test_gates.py: every claim gets a test that would fail if the claim
were false. The most important one is test_embargo_is_actually_enforced: an embargo that is
merely documented is not an embargo.
"""
from __future__ import annotations

import math

import pytest

from vn_qtrade.ai_trade import Bar
from vn_qtrade.ai_trade.research import backtest, strategies, study, validation


def synth(n=1200, start=60_000.0, step=3_600_000, seed=11, drift=0.00015, vol=0.005):
    x, px, out = seed, start, []
    for i in range(n):
        x = (1103515245 * x + 12345) % (2 ** 31)
        r = (x / 2 ** 31 - 0.5) * 2 * vol + drift
        px = px * (1 + r)
        out.append(Bar(1_600_000_000_000 + i * step, px, px * 1.003, px * 0.997, px,
                       100.0, 100.0 * px))
    return tuple(out)


# ---------------- strategy registry ----------------

def test_unknown_strategy_raises():
    with pytest.raises(KeyError):
        strategies.build("magic_cross")


def test_invented_param_is_dropped_not_applied():
    fn, spec = strategies.build("sma_cross", {"fast": 10, "atr_stop_mult": 3.0})
    assert spec.params["fast"] == 10
    assert spec.params["slow"] == 50
    assert "atr_stop_mult" in spec.rejected
    assert "atr_stop_mult" not in spec.params


def test_int_params_stay_int():
    fn, spec = strategies.build("sma_cross", {"fast": 20.0, "slow": "50"})
    assert isinstance(spec.params["fast"], int) and spec.params["fast"] == 20
    assert isinstance(spec.params["slow"], int) and spec.params["slow"] == 50
    fn(synth(200))   # must not raise on a float-derived slice


def test_registry_is_closed():
    assert set(strategies.REGISTRY) == {
        "sma_cross", "donchian_break", "rsi_reversal", "vol_shock_reversal"}


# ---------------- backtest engine ----------------

def test_signal_fills_next_bar_not_same_bar():
    bars = list(synth(260))
    bars[249] = Bar(bars[249].ts, 100.0, 100.0, 100.0, 100.0, 1.0, 100.0)
    bars[250] = Bar(bars[250].ts, 110.0, 110.0, 110.0, 110.0, 1.0, 110.0)
    atr = [1.0] * len(bars)
    sig = [None] * len(bars)
    sig[249] = {"side": "long", "stop": 90.0, "target": 200.0}
    r = backtest.run(bars, sig, atr, backtest.Costs(0, 0), start=1, max_bars=5)
    assert r["trades"][0].entry_ts == bars[250].ts
    assert r["trades"][0].entry == pytest.approx(110.0)


def test_stop_wins_when_both_touched_in_one_bar():
    bars = list(synth(250))
    bars[249] = Bar(bars[249].ts, 100.0, 100.0, 100.0, 100.0, 1.0, 100.0)
    bars.append(Bar(bars[-1].ts + 3_600_000, 100.0, 120.0, 80.0, 100.0, 1.0, 100.0))
    bars.append(Bar(bars[-1].ts + 3_600_000, 100.0, 100.0, 100.0, 100.0, 1.0, 100.0))
    atr = [1.0] * len(bars)
    sig = [None] * len(bars)
    sig[248] = {"side": "long", "stop": 95.0, "target": 105.0}
    r = backtest.run(bars, sig, atr, backtest.Costs(0, 0), start=1, max_bars=10)
    assert r["trades"][0].reason == "stop"
    assert r["trades"][0].r_multiple == pytest.approx(-1.0)


def test_costs_reduce_expectancy():
    bars = synth(600)
    from vn_qtrade.ai_trade import indicators as I
    atr = I.atr(bars, 14)
    fn, _ = strategies.build("sma_cross")
    sig = fn(bars)
    free = backtest.run(bars, sig, atr, backtest.Costs(0.0, 0.0))
    paid = backtest.run(bars, sig, atr, backtest.Costs(5.0, 0.02))
    if free["n"] and paid["n"]:
        assert paid["expectancy_r"] < free["expectancy_r"]


def test_engine_is_deterministic():
    bars = synth()
    from vn_qtrade.ai_trade import indicators as I
    atr = I.atr(bars, 14)
    fn, _ = strategies.build("sma_cross")
    a = backtest.run(bars, fn(bars), atr, backtest.Costs(5.0, 0.02))
    b = backtest.run(bars, fn(bars), atr, backtest.Costs(5.0, 0.02))
    assert a["n"] == b["n"] and a["total_r"] == b["total_r"]


# ---------------- embargo ----------------

def test_embargo_is_actually_enforced():
    """An embargo that is merely documented is not an embargo."""
    folds = validation.make_folds(3000, 5, embargo=100)
    assert folds, "expected folds"
    for f in folds:
        assert f.test[0] - f.train[1] == 100


def test_embargo_covers_lookback_and_hold():
    """The embargo the study enforces must be at least max(lookback, hold)."""
    bars = synth(1500)
    bd, *_ = study.run_study(bars, "sma_cross")
    assert bd["embargo_bars"] >= bd["max_lookback_bars"]
    assert bd["embargo_bars"] >= 64, "sma_cross(20,50) needs at least 50+14 bars of embargo"


def test_no_folds_when_history_is_short():
    assert validation.make_folds(200, 5, embargo=50) == []


# ---------------- verdicts ----------------

def test_verdict_fails_without_oos():
    assert validation.verdict({"oos_trades": 0}, {}, {})["status"] == "fail"


def test_verdict_fails_on_negative_oos():
    assert validation.verdict({"oos_trades": 40, "oos_expectancy_r": -0.1}, {}, {})["status"] == "fail"


def test_verdict_passes_a_clean_result():
    wf = {"oos_trades": 40, "oos_expectancy_r": 0.1, "positive_folds": 4, "n_folds_usable": 5}
    boot = {"ci95": (0.02, 0.2)}
    dec = {"ratio": 0.9, "n": 40}
    assert validation.verdict(wf, boot, dec)["status"] == "pass"


def test_bootstrap_detects_noise():
    import random
    rng = random.Random(1)
    trades = [backtest.Trade("long", 0, 1.0, r_multiple=rng.gauss(0, 1)) for _ in range(200)]
    b = validation.bootstrap(trades)
    assert b["ci95"][0] < 0 < b["ci95"][1]


# ---------------- study -> gates ----------------

def test_study_supplies_every_number_the_gates_need():
    bars = synth(1500)
    bd, res, wf, dec, boot, vd, spec = study.run_study(bars, "sma_cross")
    for key in ("oos_end", "recent_return", "older_return", "embargo_bars",
                "max_lookback_bars", "trades", "validation"):
        assert key in bd, key
    assert bd["oos_end"] is not None, "a study over enough bars must report an OOS end date"
    assert bd["max_lookback_bars"] == 64


def test_study_flips_the_three_data_laws():
    """Without a study those laws always cut. With one they become a measurement."""
    from vn_qtrade.ai_trade.config import Config
    from vn_qtrade.ai_trade.contracts import MarketSnapshot, Proposal
    from vn_qtrade.ai_trade.gates import evaluate
    from vn_qtrade.ai_trade.indicators import build_facts

    bars = synth(1500)
    bd, *_ = study.run_study(bars, "sma_cross")
    cutoff = "2020-01-01"   # before this synthetic series, so the law measures data not calendar
    snap = MarketSnapshot(symbol="BTCUSDT", interval_s=3600, bars=bars, equity=10_000.0,
                          funding_rate=0.00006, min_size=0.001, min_notional=50.0, lot=0.001,
                          now_ms=bars[-1].ts + 3_600_000 + 1000)
    f = build_facts(snap)
    c, a = f.last_close, f.atr14
    p = Proposal(decision="long", entry=c, stop=c - 2 * a, target=c + 5 * a, p_win=0.55,
                 thesis="t", edge="e", other_side="o", invalidation="i",
                 horizon_bars=24.0, model="test")
    crit = "BEAR: " + "risk words " * 30 + "\nPM DECISION: long, size small"

    c = Config(model_cutoff=cutoff)

    def status(bt):
        d = evaluate(p, f, c, snap=snap, critique=crit, backtest=bt)
        return {g.gate: g.status for g in d.gates}

    without = status({})
    withstudy = status(bd)

    assert without["memory"] == "cut" and without["decay"] == "cut" and without["embargo"] == "cut"
    assert withstudy["memory"] == "pass", withstudy
    assert withstudy["embargo"] == "pass", withstudy
    # decay may pass or cut depending on the sample, but it must no longer be "not reported"
    decay_detail = [g.detail for g in
                    evaluate(p, f, c, snap=snap, critique=crit, backtest=bd).gates
                    if g.gate == "decay"][0]
    assert "not reported" not in decay_detail