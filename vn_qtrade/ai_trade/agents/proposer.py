"""Proposer: turns a fact sheet into a Proposal. Falls back deterministically."""
from __future__ import annotations

import json

from ..contracts import Proposal
from ..llm import ModelError, parse_json
from .prompts import PROPOSER_SCHEMA, PROPOSER_SYSTEM, proposer_prompt


def _coerce(j, facts, model):
    """Validate and normalise. Never trusts the model to have obeyed the schema."""
    decision = str(j.get("decision", "no_trade")).lower()
    if decision not in ("long", "short", "no_trade"):
        decision = "no_trade"

    def num(k):
        v = j.get(k)
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    unpaid = j.get("unpaid_risks") or []
    if isinstance(unpaid, str):
        unpaid = [unpaid]
    paid = j.get("paid_risks") or []
    if isinstance(paid, str):
        paid = [paid]

    return Proposal(
        decision=decision,
        entry=num("entry"), stop=num("stop"), target=num("target"),
        p_win=num("p_win"), horizon_bars=num("horizon_bars"),
        thesis=str(j.get("thesis") or ""),
        edge=str(j.get("edge") or ""),
        other_side=str(j.get("other_side") or ""),
        invalidation=str(j.get("invalidation") or ""),
        unpaid_risks=tuple(str(x) for x in unpaid if str(x).strip()),
        paid_risks=tuple(str(x) for x in paid if str(x).strip()),
        confidence=str(j.get("confidence") or "medium"),
        model=model,
        raw=j,
    )


def rule_based(facts, cfg):
    """Deterministic proposal used when no model is available.

    Deliberately simple and deliberately conservative: it proposes a trend-following entry
    only when the moving averages are stacked and the stop can clear 1 ATR. It is not a good
    trader; it exists so the gates can be exercised without a model.
    """
    if not facts.atr14 or facts.atr14 <= 0:
        return Proposal.no_trade("no ATR: cannot size a stop", model="rule-based")
    if facts.sma20 is None or facts.sma50 is None:
        return Proposal.no_trade("not enough bars for SMA50", model="rule-based")

    c = facts.last_close
    stacked_up = facts.sma20 > facts.sma50 and c > facts.sma20
    stacked_down = facts.sma20 < facts.sma50 and c < facts.sma20
    if not (stacked_up or stacked_down):
        return Proposal.no_trade("moving averages are not stacked", model="rule-based")

    side = "long" if stacked_up else "short"
    sign = 1 if side == "long" else -1
    stop = c - sign * 2.0 * facts.atr14
    target = c + sign * 4.0 * facts.atr14
    return Proposal(
        decision=side, entry=c, stop=stop, target=target, p_win=0.45,
        horizon_bars=24.0,
        thesis="{} while price holds above the {} moving average".format(
            "Trend continuation" if side == "long" else "Downtrend continuation",
            "faster" if side == "long" else "faster"),
        edge="Momentum persists after a clean moving-average stack because passive flow lags the move.",
        other_side="A hedger or market maker unwinding inventory at a worse price.",
        invalidation="A close back through the faster moving average.",
        unpaid_risks=(),
        paid_risks=("trend risk",),
        confidence="low",
        model="rule-based",
    )


def propose(facts, cfg, llm=None):
    """Returns (Proposal, meta dict). Never raises: a failure becomes a rule-based proposal."""
    if llm is None:
        return rule_based(facts, cfg), {"stage": "proposer", "status": "rule-based", "model": "rule-based"}
    prompt = proposer_prompt(facts.to_text(), cfg.limits())
    try:
        text = llm.ask("proposer", PROPOSER_SYSTEM, prompt, PROPOSER_SCHEMA)
        j = parse_json(text)
        p = _coerce(j, facts, llm.model)
        if p.decision in ("long", "short") and None in (p.entry, p.stop):
            raise ValueError("decision needs entry and stop")
        return p, {"stage": "proposer", "status": "ok", "model": llm.model}
    except (ModelError, ValueError) as e:
        p = rule_based(facts, cfg)
        return p, {"stage": "proposer", "status": "fallback: {}".format(str(e)[:160]),
                   "model": llm.model}