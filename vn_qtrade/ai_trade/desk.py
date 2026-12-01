"""Desk: the module's front door.

Everything below this file is a pure function or a narrow adapter. Desk is the only place
that sequences them, and the only place that knows about a model client.

Two rules this file enforces:
  1. it never places an order. It returns a Decision; the caller decides what to do.
  2. it never lets a model see a number Python did not compute.
"""
from __future__ import annotations

import time
from typing import Optional

from . import journal, report
from .agents.critic import critique
from .agents.proposer import propose
from .config import Config
from .contracts import Decision, FactSheet, MarketSnapshot, Proposal
from .gates import evaluate
from .indicators import build_facts
from .llm import Llm


class Desk:
    """A decision desk. Construct once, call decide() as often as you like.

    `llm` may be None, in which case the module runs in rule-based mode: no network, no key,
    and the same gates. That mode exists so the whole pipeline is testable and so a strategy
    can keep running when the model provider is down.
    """

    def __init__(self, cfg: Optional[Config] = None, llm: Optional[Llm] = None,
                 journal_path: Optional[str] = None, history: Optional[dict] = None,
                 backtest: Optional[dict] = None):
        self.cfg = cfg or Config.from_env()
        self.llm = llm
        self.journal_path = journal_path
        self.history = history or {}
        self.backtest = backtest or {}
        self._last_decision_ms = {}
        self._last_bar_close_ms = {}
        self.last_meta = {}

    # ---- the main entry ----
    def decide(self, snap: MarketSnapshot, force: bool = False) -> Decision:
        """Build the facts, ask the model, run the gates, return a Decision.

        Never raises for model problems: a failed model becomes a rule-based proposal, and a
        failed rule-based proposal becomes NO-GO. It raises only for unusable market data,
        because a decision on 5 bars is not a decision.
        """
        t0 = time.perf_counter()
        facts = build_facts(snap)

        proposal, p_meta = propose(facts, self.cfg, self.llm)
        crit_text, c_meta = critique(facts, proposal, self.cfg, self.llm)

        d = evaluate(proposal, facts, self.cfg, snap=snap, critique=crit_text,
                     backtest=self.backtest, history=self.history)

        d = Decision(
            symbol=d.symbol, ts_ms=d.ts_ms, verdict=d.verdict, direction=d.direction,
            entry=d.entry, stop=d.stop, target_1=d.target_1, target_2=d.target_2,
            quantity=d.quantity, notional=d.notional, reward_risk=d.reward_risk,
            size_factor=d.size_factor, gates=d.gates, proposal=d.proposal,
            critique=d.critique, facts=d.facts, model=d.model,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

        self.last_meta = {"proposer": p_meta, "critic": c_meta}
        self._last_decision_ms[snap.symbol] = snap.now_ms
        self._last_bar_close_ms[snap.symbol] = facts.bar_close_ms

        if self.journal_path:
            did = journal.append(self.journal_path, d)
            d = Decision(**{**d.__dict__, "journal_id": did})
        return d

    # ---- pacing ----
    def should_decide(self, symbol: str, snap: MarketSnapshot) -> bool:
        """True when a NEW closed bar exists since the last decision.

        This is the guard that keeps a tick-driven caller from calling the model thousands of
        times an hour. It compares bar-close timestamps, not wall-clock elapsed time, so a
        strategy that runs every 5 seconds still decides exactly once per bar.
        """
        facts_close = snap.closed_bars[-1].ts + snap.interval_s * 1000 if snap.closed_bars else 0
        return facts_close > self._last_bar_close_ms.get(symbol, 0)

    # ---- batch ----
    def decide_many(self, snaps):
        """Serial on purpose: concurrent model calls fight over rate limits and account state."""
        return {s.symbol: self.decide(s) for s in snaps}

    # ---- observation ----
    def render(self, d: Decision, fmt: str = "text") -> str:
        if fmt == "json":
            return report.render_json(d)
        if fmt == "md":
            return report.render_markdown(d)
        return report.render_text(d)

    def score(self, bars_by_symbol=None) -> dict:
        """Hit rate, Brier and calibration over the journal."""
        if not self.journal_path:
            return {"error": "no journal configured"}
        rows = journal.load(self.journal_path)
        h = journal.history(rows, bars_by_symbol)
        return {**h, "rows": len(rows),
                "calibration": journal.calibration_table(rows, bars_by_symbol)}