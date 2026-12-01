"""Report formatting. The module's visible output.

Two formats on purpose:
  render_text  human readable, the thing you read after a run
  render_json  machine readable, the thing a caller or a dashboard consumes

Both are pure functions of a Decision. Nothing here calls a model or touches the network.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

ICON = {"pass": "OK  ", "cut": "CUT ", "fail": "FAIL", "skip": "SKIP"}


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _num(x, p="{:.2f}"):
    return "n/a" if x is None else p.format(x)


def render_text(d):
    """The one-screen answer: what to do, at what levels, and why the rest was refused."""
    L = []
    L.append("=" * 74)
    L.append("  {}   {}".format(d.symbol, _iso(d.ts_ms)))
    L.append("=" * 74)
    L.append("")
    L.append("  VERDICT      {}".format(d.verdict))
    if d.verdict != "NO-GO":
        L.append("  DIRECTION    {}".format(d.direction))
        L.append("  ENTRY        {}".format(_num(d.entry)))
        L.append("  STOP         {}   (risk {:.2f}%)".format(
            _num(d.stop), 0.0 if not d.entry or not d.stop else abs(d.entry - d.stop) / d.entry * 100))
        L.append("  TARGET 1     {}   (1R)".format(_num(d.target_1)))
        L.append("  TARGET 2     {}".format(_num(d.target_2)))
        L.append("  REWARD:RISK  {}".format(_num(d.reward_risk)))
        L.append("  QUANTITY     {}".format(_num(d.quantity, "{:.6f}")))
        L.append("  NOTIONAL     {}".format(_num(d.notional)))
        L.append("  SIZE FACTOR  x{:.2f}".format(d.size_factor))
    else:
        L.append("  (no position)")
    L.append("")

    f = d.facts
    L.append("  FACTS (computed in Python, the model only read these)")
    L.append("    last close {}   ATR14 {}   RSI14 {}".format(
        _num(f.last_close), _num(f.atr14), _num(f.rsi14, "{:.1f}")))
    L.append("    SMA20 {}   SMA50 {}   SMA200 {}".format(
        _num(f.sma20), _num(f.sma50), _num(f.sma200)))
    L.append("    vol {}   max DD {}   bars {}".format(
        _num(f.vol_ann, "{:+.1%}"), _num(f.max_drawdown, "{:+.1%}"), f.bars))
    L.append("    funding {} every {}h".format(
        "n/a" if f.funding_rate is None else "{:+.4%}".format(f.funding_rate), f.funding_interval_h))
    if f.events:
        L.append("    events supplied (context for the model, never arithmetic):")
        for e in f.events:
            L.append("      [{}] {:<13s} {}".format(
                e.dt[11:16], e.kind, (e.text[:72] + "...") if len(e.text) > 75 else e.text))
    L.append("")

    if d.gates:
        bad = [g for g in d.gates if g.status != "pass"]
        L.append("  GATES  {} checked, {} not passed".format(len(d.gates), len(bad)))
        for g in d.gates:
            if g.status == "pass":
                continue
            L.append("    [{}] {:<14s} {}".format(ICON.get(g.status, g.status), g.gate, g.detail))
        if not bad:
            L.append("    all gates passed")
        L.append("")

    if d.proposal:
        p = d.proposal
        L.append("  PROPOSAL (model: {})".format(d.model or "rule-based"))
        L.append("    decision     {}".format(p.decision))
        if p.thesis:
            L.append("    thesis       {}".format(_wrap(p.thesis, 58, "                 ")))
        if p.edge:
            L.append("    edge         {}".format(_wrap(p.edge, 58, "                 ")))
        if p.other_side:
            L.append("    other side   {}".format(_wrap(p.other_side, 58, "                 ")))
        if p.invalidation:
            L.append("    invalidation {}".format(_wrap(p.invalidation, 58, "                 ")))
        if p.unpaid_risks:
            L.append("    unpaid risks {}".format("; ".join(p.unpaid_risks)[:58]))
        L.append("")

    if d.critique:
        L.append("  CRITIQUE")
        for line in d.critique.strip().splitlines():
            if line.strip():
                L.append("    " + line.strip()[:100])
        L.append("")

    L.append("  latency {} ms".format(d.latency_ms))
    L.append("=" * 74)
    return "\n".join(L)


def _wrap(text, width, indent):
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    return ("\n" + indent).join(lines) if lines else ""


def render_json(d, indent=1):
    return json.dumps(d.to_dict(), indent=indent, ensure_ascii=False, default=str)


def render_markdown(d):
    """A one-page markdown record, for appending to a research log."""
    f = d.facts
    lines = [
        "# {} - {}".format(d.symbol, _iso(d.ts_ms)),
        "",
        "**Verdict: {}**".format(d.verdict),
        "",
    ]
    if d.verdict != "NO-GO":
        lines += [
            "| field | value |",
            "|---|---|",
            "| direction | {} |".format(d.direction),
            "| entry | {} |".format(_num(d.entry)),
            "| stop | {} |".format(_num(d.stop)),
            "| target 1 | {} |".format(_num(d.target_1)),
            "| target 2 | {} |".format(_num(d.target_2)),
            "| reward:risk | {} |".format(_num(d.reward_risk)),
            "| quantity | {} |".format(_num(d.quantity, "{:.6f}")),
            "| notional | {} |".format(_num(d.notional)),
            "| size factor | x{:.2f} |".format(d.size_factor),
            "",
        ]
    lines += ["## Gates", "", "| gate | status | detail |", "|---|---|---|"]
    for g in d.gates:
        lines.append("| {} | {} | {} |".format(g.gate, g.status, g.detail.replace("|", "/")))
    lines += ["", "## Facts", "", "```", f.to_text(), "```"]
    if d.proposal:
        lines += ["", "## Proposal ({})".format(d.model), "", "```json",
                  json.dumps({k: v for k, v in d.proposal.raw.items()} if d.proposal.raw
                             else {"decision": d.proposal.decision}, indent=1, ensure_ascii=False), "```"]
    if d.critique:
        lines += ["", "## Critique", "", d.critique]
    return "\n".join(lines)