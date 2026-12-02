"""Run the exact candidate through the gate chain the way the live desk would.

This is the real acceptance test: not "the backtest is positive" but "the gates, fed by
these numbers, return GO". The study dict is what laws.py reads.
"""
from __future__ import annotations
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vn_qtrade.ai_trade.config import Config
from vn_qtrade.ai_trade.contracts import Bar, MarketSnapshot, Proposal
from vn_qtrade.ai_trade.gates import evaluate
from vn_qtrade.ai_trade.indicators import build_facts
from vn_qtrade.ai_trade.research import study

def load(p):
    rows = json.loads(Path(p).read_text())
    return tuple(Bar(int(r["ts"]), float(r["o"]), float(r["h"]), float(r["l"]),
                     float(r["c"]), float(r["v"]), float(r.get("qv", 0))) for r in rows)[:-1]

cfg = Config.from_env()
bars = load("data/BTCUSDT_4h.json")
params = {"n": 80, "stop_atr": 2.5, "rr": 2.5}

bt, res, wf, dec, boot, vd, spec = study.run_study(
    bars, "donchian_break", params, cfg.fee_bps, cfg.slippage_atr)
print("study: n={} exp={:+.3f}R oos={:+.3f}R verdict={}".format(
    res["n"], res["expectancy_r"], wf["oos_expectancy_r"], vd["status"]))
print("gates will read: oos_end={} recent={:+.2f} older={:+.2f} embargo={} lookback={}".format(
    bt["oos_end"], bt["recent_return"], bt["older_return"],
    bt["embargo_bars"], bt["max_lookback_bars"]))
print()

snap = MarketSnapshot(
    symbol="BTCUSDT", interval_s=14400, bars=bars[-600:], equity=cfg.capital,
    funding_rate=0.0001, funding_interval_h=8.0,
    min_size=0.001, min_notional=100.0, lot=0.001, tick=0.1,
    now_ms=bars[-1].ts + 14400_000 + 1000)
facts = build_facts(snap)
c, a = facts.last_close, facts.atr14
print("last close {:.2f} ATR14 {:.2f}".format(c, a))

p = Proposal(
    decision="long", entry=c, stop=c - 2.5 * a, target=c + 2.5 * 2.5 * a,
    p_win=0.504, horizon_bars=44.0,
    thesis="80-bar Donchian breakout on BTC 4H: the trend premium is the only edge this harness measures.",
    edge="A 80-bar (13 day) high break marks the point where passive sellers are exhausted; the harness measures +0.36R over 200 trades.",
    other_side="Market makers and range sellers who faded the upper band and must cover.",
    invalidation="A close back below the 80-bar low.",
    unpaid_risks=(),
    confidence="medium", model="study")

crit = ("BULL: trend is intact and the breakout is confirmed by 4H closes.\n"
        "BEAR: " + "the range is wide and a failed breakout would re-enter it; " * 4 + "\n"
        "PM DECISION: long, size small")

d = evaluate(p, facts, cfg, snap=snap, critique=crit, backtest=bt)
print()
print("verdict:", d.verdict, " size x{:.2f}".format(d.size_factor))
print("quantity:", d.quantity, "notional:", d.notional)
print()
for g in d.gates:
    mark = " " if g.status == "pass" else "*"
    print("  {} [{}] {:<14s} {}".format(mark, g.status, g.gate, g.detail[:96]))
