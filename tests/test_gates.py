"""Adversarial gates: prove each rule blocks what it claims to block.

A rule that has never blocked anything is a comment. Each test takes a proposal that would
otherwise pass, injects exactly one known defect, and asserts that the specific gate fires.
"""
from __future__ import annotations

import time

import pytest

from vn_qtrade.ai_trade.config import Config
from vn_qtrade.ai_trade.contracts import Bar, Event, MarketSnapshot, Position, Proposal
from vn_qtrade.ai_trade.gates import evaluate
from vn_qtrade.ai_trade.indicators import build_facts


def cfg(**kw):
    base = dict(capital=10_000.0, max_risk_pct=1.0, max_position_pct=20.0, max_leverage=3.0,
                max_gross_leverage=4.0, max_net_leverage=3.0, allow_hedge=True,
                min_reward_risk=1.5, min_stop_atr=0.5, max_entry_gap_pct=3.0,
                max_data_age_bars=2.5, kill_switch_file="/nonexistent/KILL",
                model_cutoff="2025-01-01")
    base.update(kw)
    return Config(**base)


def synth(n=300, start=60_000.0, step=3_600_000, seed=7, drift=0.0002, vol=0.004):
    x, px, bars = seed, start, []
    now = int(time.time() * 1000)
    t0 = now - n * step
    for i in range(n):
        x = (1103515245 * x + 12345) % (2 ** 31)
        r = (x / 2 ** 31 - 0.5) * 2 * vol + drift
        px = px * (1 + r)
        bars.append(Bar(t0 + i * step, px, px * 1.002, px * 0.998, px, 100.0, 100.0 * px))
    return tuple(bars)


def snap(bars=None, **kw):
    bars = bars or synth()
    s = dict(symbol="BTCUSDT", interval_s=3600, bars=bars,
             now_ms=bars[-1].ts + 3600_000 + 1000, equity=10_000.0,
             funding_rate=0.00006, funding_interval_h=8.0,
             min_size=0.001, min_notional=50.0, lot=0.001)
    s.update(kw)
    return MarketSnapshot(**s)


def proposal_for(s, **kw):
    f = build_facts(s)
    c = f.last_close
    a = f.atr14
    p = dict(decision="long", entry=c, stop=c - 2 * a, target=c + 5 * a, p_win=0.55,
             thesis="trend continuation", edge="momentum persists after a clean stack",
             other_side="a hedger unwinding", invalidation="close below the stop",
             unpaid_risks=(), horizon_bars=24.0, model="test")
    p.update(kw)
    return Proposal(**p)


def run(p=None, s=None, c=None, **kw):
    s = s or snap()
    c = c or cfg()
    f = build_facts(s)
    p = p or proposal_for(s)
    d = evaluate(p, f, c, snap=s, **kw)
    return d, {g.gate: g.status for g in d.gates}


# ---------------- baseline ----------------

def test_clean_case_can_pass():
    d, g = run(critique="BULL: ok\nBEAR: " + "risk words " * 30 + "\nPM DECISION: long, size small")
    failed = [k for k, v in g.items() if v == "fail"]
    assert not failed, "clean case should not fail: {} -> {}".format(failed, d.gates)


# ---------------- hard rules ----------------

def test_kill_switch_blocks(tmp_path):
    k = tmp_path / "KILL"
    k.write_text("1")
    d, g = run(c=cfg(kill_switch_file=str(k)))
    assert d.verdict == "NO-GO" and d.size_factor == 0.0
    assert g["kill_switch"] == "fail"


def test_daily_loss_blocks():
    d, g = run(s=snap(daily_pnl_pct=-2.5))
    assert d.verdict == "NO-GO"
    assert g["daily_loss"] == "fail"


def test_reward_risk_blocks():
    s = snap()
    f = build_facts(s)
    c, a = f.last_close, f.atr14
    p = proposal_for(s, entry=c, stop=c - 2 * a, target=c + 1 * a)
    d, g = run(p=p, s=s)
    assert d.verdict == "NO-GO"
    assert g["reward_risk"] == "fail"


def test_tight_stop_blocks():
    s = snap()
    f = build_facts(s)
    c, a = f.last_close, f.atr14
    p = proposal_for(s, entry=c, stop=c - 0.1 * a, target=c + 5 * a)
    d, g = run(p=p, s=s)
    assert d.verdict == "NO-GO"
    assert g["stop_atr"] == "fail"


def test_entry_gap_blocks():
    s = snap()
    f = build_facts(s)
    c, a = f.last_close, f.atr14
    p = proposal_for(s, entry=c * 1.10, stop=c * 1.05, target=c * 1.20)
    d, g = run(p=p, s=s)
    assert d.verdict == "NO-GO"
    assert g["entry_gap"] == "fail"


def test_leverage_cap_cuts():
    c = cfg(max_risk_pct=50.0, max_leverage=1.0, max_position_pct=1000.0)
    d, g = run(c=c)
    assert d.size_factor < 1.0
    assert g["leverage_cap"] == "cut"


def test_min_notional_blocks():
    s = snap(equity=100.0)
    c = cfg(capital=100.0, max_risk_pct=1.0)
    d, g = run(s=s, c=c)
    assert d.verdict == "NO-GO"
    assert g["min_notional"] == "fail" or g["min_size"] == "fail"


# ---------------- laws ----------------

def test_stale_data_blocks():
    b = synth()
    s = snap(bars=b, now_ms=b[-1].ts + 10 * 3_600_000)
    d, g = run(s=s)
    assert d.verdict == "NO-GO"
    assert g["data"] == "fail"


def test_missing_thesis_blocks():
    d, g = run(p=proposal_for(snap(), thesis=""))
    assert d.verdict == "NO-GO"
    assert g["why"] == "fail"


def test_missing_other_side_blocks():
    d, g = run(p=proposal_for(snap(), other_side=""))
    assert d.verdict == "NO-GO"
    assert g["other_side"] == "fail"


def test_long_edge_text_blocks():
    d, g = run(p=proposal_for(snap(), edge=". ".join(["claim"] * 9)))
    assert d.verdict == "NO-GO"
    assert g["edge"] == "fail"


def test_no_critic_cuts_size():
    d, g = run(critique=None)
    assert g["two_yes"] == "cut"
    assert d.size_factor <= 0.5


def test_opposite_critic_blocks():
    txt = "BEAR: " + "risk words " * 30 + "\nPM DECISION: short, size small"
    d, g = run(critique=txt)
    assert d.verdict == "NO-GO"
    assert g["two_yes"] == "fail"


def test_entry_far_below_market_blocks():
    s = snap()
    f = build_facts(s)
    c = f.last_close
    p = proposal_for(s, entry=c * 0.5, stop=c * 0.45, target=c * 0.6)
    d, g = run(p=p, s=s)
    assert d.verdict == "NO-GO"
    assert g["chase"] == "fail"


def test_negative_ev_blocks():
    d, g = run(p=proposal_for(snap(), p_win=0.30))
    assert d.verdict == "NO-GO"
    assert g["ev"] == "fail"


def test_unpaid_risk_cuts_size():
    d, g = run(p=proposal_for(snap(), unpaid_risks=("exchange listing", "macro CPI")))
    assert g["paid_risk"] == "cut"
    assert d.size_factor <= 0.5


def test_half_cuts_do_not_compound():
    """Five half-size laws must not multiply into 1/32.

    The size factor is min() across laws, never a product. This is asserted by adding laws
    one at a time and checking the factor does not move once it is already 0.5. The position
    cap is given enough headroom that it does not bind, so only the half-cut laws act.
    """
    roomy = cfg(max_position_pct=10_000.0, max_leverage=10_000.0, max_risk_pct=0.05)
    s = snap()

    # one half-cut law active
    d1, g1 = run(s=s, c=roomy, critique=None, backtest={"oos_end": "2026-01-01",
                                                        "recent_return": 5, "older_return": 5,
                                                        "embargo_bars": 60, "max_lookback_bars": 50})
    assert g1["two_yes"] == "cut"
    assert d1.size_factor == pytest.approx(0.5)

    # five half-cut laws active at once
    p5 = proposal_for(s, unpaid_risks=("macro",))
    d5, g5 = run(p=p5, s=s, c=roomy, critique=None, backtest={})
    active = [k for k, v in g5.items() if v == "cut"]
    assert len(active) >= 4, active
    assert d5.size_factor == pytest.approx(0.5), (
        "{} half-cut laws produced {} instead of 0.5: they compounded".format(len(active), d5.size_factor))


def test_funding_cost_cuts_size():
    s = snap(funding_rate=0.02)
    d, g = run(s=s)
    assert g["funding"] == "cut"


def test_kelly_never_reports_infinity():
    c = cfg(fee_bps=5000.0)
    d, g = run(c=c)
    assert g["kelly"] == "fail"
    assert d.verdict == "NO-GO"


# ---------------- contracts ----------------

def test_unclosed_bar_is_excluded():
    b = synth(n=100)
    s = snap(bars=b, now_ms=b[-1].ts + 1000)   # last bar still forming
    assert len(s.closed_bars) == 99
    s2 = snap(bars=b, now_ms=b[-1].ts + 3600_000 + 1000)
    assert len(s2.closed_bars) == 100


def test_decision_never_carries_a_position_on_no_go():
    d, _ = run(p=proposal_for(snap(), p_win=0.1))
    assert d.verdict == "NO-GO"
    assert d.entry is None and d.quantity is None and d.notional is None


def test_gate_chain_is_pure():
    s = snap()
    f = build_facts(s)
    p = proposal_for(s)
    a = evaluate(p, f, cfg(), snap=s)
    b = evaluate(p, f, cfg(), snap=s)
    assert a.verdict == b.verdict
    assert a.size_factor == b.size_factor
    assert [g.gate for g in a.gates] == [g.gate for g in b.gates]


def test_caller_supplied_unpaid_risk_cuts_even_if_model_forgets():
    """The caller can know something the model does not.

    An event tagged unpaid_risk is a fact supplied by the operator. The model may ignore it;
    the law may not.
    """
    s = snap(events=(Event(1_700_000_000_000, "unpaid_risk", "token unlock in 6 hours"),))
    roomy = cfg(max_position_pct=10_000.0, max_leverage=10_000.0, max_risk_pct=0.05)
    p = proposal_for(s, unpaid_risks=())
    d, g = run(p=p, s=s, c=roomy, critique="BEAR: " + "risk words " * 30 + "\nPM DECISION: long, size small",
               backtest={"oos_end": "2026-01-01", "recent_return": 5, "older_return": 5,
                         "embargo_bars": 60, "max_lookback_bars": 50})
    assert g["paid_risk"] == "cut"
    assert "token unlock" in [x.detail for x in d.gates if x.gate == "paid_risk"][0]


def test_events_reach_the_fact_sheet():
    s = snap(events=(Event(1_700_000_000_000, "funding_spike", "funding hit 0.3%"),))
    f = build_facts(s)
    assert "funding_spike" in f.to_text()

# ---------------- hedge mode ----------------

def book(long=0.0, short=0.0, price=60_000.0):
    """A book with both legs possible. Size is in units, so notional is size * price."""
    out = []
    if long:
        out.append(Position("long", long, price))
    if short:
        out.append(Position("short", short, price))
    return tuple(out)


def test_flat_book_passes_hedge_gates():
    d, g = run()
    assert g["hedge_mode"] == "pass"
    assert g["gross_leverage"] == "pass"
    assert g["net_leverage"] == "pass"


def test_both_legs_open_is_reported_as_hedged():
    s = snap(positions=book(long=0.02, short=0.01), hedge_mode=True)
    d, g = run(s=s)
    assert g["hedge_mode"] == "pass"
    detail = [x.detail for x in d.gates if x.gate == "hedge_mode"][0]
    assert "net +0.010000" in detail and "gross 0.030000" in detail


def test_one_way_account_refuses_the_opposite_leg():
    """A one-way account cannot hold long and short at once.

    A 'long' proposal against an open short would net the short out on a one-way venue,
    not hedge it, so the order means something different from what the proposal claims.
    """
    s = snap(positions=book(short=0.05), hedge_mode=False)
    d, g = run(s=s)
    assert d.verdict == "NO-GO"
    assert g["hedge_mode"] == "fail"


def test_one_way_account_allows_adding_to_the_same_leg():
    s = snap(positions=book(long=0.01), hedge_mode=False)
    d, g = run(s=s)
    assert g["hedge_mode"] == "pass"


def test_hedging_disabled_blocks_the_opposite_leg():
    s = snap(positions=book(short=0.05), hedge_mode=True)
    d, g = run(s=s, c=cfg(allow_hedge=False))
    assert d.verdict == "NO-GO"
    assert g["hedge_mode"] == "fail"


def test_gross_leverage_cuts_when_the_book_is_already_large():
    """The new order alone fits; the book does not. That is the whole point of the gate.

    Equity 10k, cap 4x gross = 40k. A 0.5 long + 0.5 short book is 60k already, so there
    is no room left and a 'long' proposal must be blocked, not sized as if the book were
    empty. The legacy per-order leverage_cap cannot see this: the order itself is small.
    """
    roomy = cfg(max_position_pct=10_000.0, max_leverage=1_000.0, max_gross_leverage=4.0)
    s = snap(positions=book(long=0.5, short=0.5), hedge_mode=True)
    d, g = run(s=s, c=roomy)
    assert d.verdict == "NO-GO"
    assert g["gross_leverage"] == "fail"


def test_gross_leverage_cuts_a_partial_overage():
    """Some room left: the gate shrinks the order to the remaining budget, not to zero."""
    roomy = cfg(max_position_pct=10_000.0, max_leverage=1_000.0, max_gross_leverage=4.0,
                max_net_leverage=100.0)
    s = snap(positions=book(long=0.30, short=0.20), hedge_mode=True)
    d, g = run(s=s, c=roomy)
    assert g["gross_leverage"] == "cut"
    assert 0 < d.size_factor < 1.0


def test_net_leverage_cuts_a_one_sided_book():
    """Gross can be fine while net is not: a big long against a small short."""
    roomy = cfg(max_position_pct=10_000.0, max_leverage=1_000.0, max_gross_leverage=100.0,
                max_net_leverage=1.0)
    s = snap(positions=book(long=0.15, short=0.01), hedge_mode=True)
    d, g = run(s=s, c=roomy)
    assert g["net_leverage"] in ("cut", "fail")
    assert d.size_factor < 1.0


def test_net_leverage_fails_when_the_book_cannot_take_the_side():
    roomy = cfg(max_position_pct=10_000.0, max_leverage=1_000.0, max_gross_leverage=100.0,
                max_net_leverage=0.5)
    s = snap(positions=book(long=0.2), hedge_mode=True)
    d, g = run(s=s, c=roomy)
    assert d.verdict == "NO-GO"
    assert g["net_leverage"] == "fail"


def test_hedge_book_can_go_short_while_long_is_open():
    """Hedging is not a violation: the short reduces net while gross stays capped."""
    roomy = cfg(max_position_pct=10_000.0, max_leverage=1_000.0, max_gross_leverage=100.0,
                max_net_leverage=100.0)
    s = snap(positions=book(long=0.02), hedge_mode=True)
    p = proposal_for(s, decision="short", entry=s.closed_bars[-1].c,
                     stop=s.closed_bars[-1].c + 2 * build_facts(s).atr14,
                     target=s.closed_bars[-1].c - 5 * build_facts(s).atr14)
    d, g = run(p=p, s=s, c=roomy)
    assert g["hedge_mode"] == "pass"
    assert g["net_leverage"] == "pass"


def test_duplicate_legs_are_summed_not_shadowed():
    """Two 'long' entries must add up: a caller merging venue positions cannot hide size."""
    roomy = cfg(max_position_pct=10_000.0, max_leverage=1_000.0, max_gross_leverage=1.0)
    s = snap(positions=(Position("long", 0.10), Position("long", 0.10)), hedge_mode=True)
    d, g = run(s=s, c=roomy)
    assert s.long_size == pytest.approx(0.20)
    assert g["gross_leverage"] == "fail"


def test_hedge_helpers_do_not_lie_about_a_flat_book():
    s = snap()
    assert s.is_flat and s.gross_size == 0.0 and s.net_size == 0.0
    assert s.leg("long") is None
