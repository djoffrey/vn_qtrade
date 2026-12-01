"""The gate chain. This is the one function the live path and the research path share.

CONTRACT: pure. No IO, no wall clock, no globals, no mutation of its inputs.
Everything time-related comes from snap.now_ms. That purity is what lets a backtest and a
live decision be the same computation rather than two similar ones.
"""
from __future__ import annotations

from ..contracts import Decision, GateResult
from . import laws, risk, sizing


def evaluate(proposal, facts, cfg, snap=None, critique=None, backtest=None, history=None):
    """Run the hard rules, then the laws, then size. Returns a Decision with no side effects."""
    import time

    t0 = time.perf_counter()

    calc = sizing.compute(proposal, facts, cfg, snap) if proposal.decision in ("long", "short") else {}

    r_verdict, r_results, r_factor = risk.check(proposal, calc, cfg, facts, snap)
    factor = r_factor

    hold_bars = proposal.horizon_bars or 24.0
    fcost = None
    if calc and snap is not None:
        fcost = sizing.funding_cost_r(facts, cfg, proposal.entry, proposal.stop,
                                      proposal.decision, hold_bars, snap.interval_s)

    l_verdict, l_results, l_factor, nums = laws.check(
        proposal, calc, cfg, facts, snap=snap, critique=critique,
        backtest=backtest, history=history, funding_cost_r=fcost)

    factor = min(factor, l_factor)
    verdict = laws.combine(r_verdict, l_verdict)
    verdict = laws.combine(verdict, proposal_verdict(proposal))

    gates = tuple(GateResult(g, s, d) for g, s, d in (r_results + l_results))

    qty = (calc.get("quantity") or 0.0) * factor
    notional = qty * (proposal.entry or 0.0)

    if verdict == "NO-GO":
        qty, notional = None, None

    direction = proposal.decision if verdict != "NO-GO" else "none"
    t1 = nums.get("target_1")
    t2 = nums.get("target_2")

    return Decision(
        symbol=facts.symbol,
        ts_ms=snap.now_ms if snap else facts.bar_close_ms,
        verdict=verdict,
        direction=direction,
        entry=proposal.entry if verdict != "NO-GO" else None,
        stop=proposal.stop if verdict != "NO-GO" else None,
        target_1=t1 if verdict != "NO-GO" else None,
        target_2=t2 if verdict != "NO-GO" else None,
        quantity=qty,
        notional=notional,
        reward_risk=calc.get("reward_risk"),
        size_factor=factor,
        gates=gates,
        proposal=proposal,
        critique=critique,
        facts=facts,
        model=proposal.model,
        latency_ms=int((time.perf_counter() - t0) * 1000),
    )


def proposal_verdict(proposal):
    """A proposal has no verdict field on purpose: it proposes, it does not decide.

    The only thing it can do here is veto itself by declining to trade.
    """
    if proposal.decision not in ("long", "short"):
        return "NO-GO"
    return "GO"