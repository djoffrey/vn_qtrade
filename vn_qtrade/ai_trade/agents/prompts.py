"""All prompts in one file, so a reviewer can read the entire model surface at once.

House rules that every prompt here obeys:
  1. the model reads a fact sheet Python produced; it never computes a number;
  2. the model never sees a limit it is allowed to change;
  3. the model answers in JSON, and a schema is enforced on the way in;
  4. the critic may only negate. It cannot propose a bigger position.
"""
from __future__ import annotations

PROPOSER_SYSTEM = (
    "You are the lead analyst of a crypto trading desk. "
    "You are given a fact sheet computed by Python from real market data. "
    "You may not invent prices, indicators or events: use only the numbers in the fact sheet. "
    "Answer with one JSON object and nothing else."
)

PROPOSER_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["long", "short", "no_trade"]},
        "entry": {"type": "number"},
        "stop": {"type": "number"},
        "target": {"type": "number"},
        "p_win": {"type": "number"},
        "thesis": {"type": "string"},
        "edge": {"type": "string"},
        "other_side": {"type": "string"},
        "invalidation": {"type": "string"},
        "unpaid_risks": {"type": "array", "items": {"type": "string"}},
        "paid_risks": {"type": "array", "items": {"type": "string"}},
        "horizon_bars": {"type": "number"},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    },
    "required": ["decision", "thesis", "edge", "other_side", "invalidation"],
}


def proposer_prompt(facts_text, limits, events_text=""):
    return "\n".join([
        facts_text,
        "",
        "FROZEN LIMITS (you cannot change these and must not propose changing them):",
        "  max risk per trade {max_risk_pct}% of equity".format(**limits),
        "  max position {max_position_pct}% of equity, max leverage {max_leverage}x".format(**limits),
        "  max gross leverage {max_gross_leverage}x (both legs count), net {max_net_leverage}x".format(**limits),
        "  hedge mode: {}".format("allowed, both legs count toward gross" if limits.get("allow_hedge") else "disabled"),
        "  minimum reward:risk {min_reward_risk}".format(**limits),
        "  stop at least {min_stop_atr} ATR away".format(**limits),
        "",
        "Write the desk view for the next 5-30 bars.",
        "Rules you will be judged on:",
        "  - thesis: one or two sentences on why you would trade at all.",
        "  - edge: at most five sentences on why the market is wrong. A backtest is not an edge.",
        "  - other_side: who is on the other side of this trade and why they are willing.",
        "  - invalidation: the price or event that proves the thesis wrong.",
        "  - p_win: your calibrated probability (0-1) that the first target is hit before the stop.",
        "    Most real edges are 0.40-0.60. A confident 0.8 will be treated as a red flag.",
        "  - unpaid_risks: anything that could hit the trade and is not part of the thesis.",
        "  - entry/stop/target must be numbers near the last close, not round numbers.",
        "If you would not trade, return decision=no_trade and leave the price fields out.",
    ])


CRITIC_SYSTEM = (
    "You are the risk officer of a crypto trading desk. "
    "You may only argue against the proposal. You may not propose a direction, a size or a level. "
    "Answer in plain text with exactly the four sections requested."
)


def critic_prompt(facts_text, proposal_json, critique_target=""):
    return "\n".join([
        facts_text,
        "",
        "PROPOSAL UNDER REVIEW",
        proposal_json,
        "",
        "Write exactly four sections:",
        "BULL: up to 3 points that support the proposal (you are still allowed to concede these).",
        "BEAR: at least 3 points against it, each citing a number from the fact sheet.",
        "RISK: who is on the other side and why; which risks are paid for and which are not;",
        "      what happens if price gaps through the stop.",
        "PM DECISION: one of long / short / no trade, plus size small / normal / none, and why.",
        "              You may not argue for a larger position than proposed.",
        "Under 300 words. Use only the numbers above.",
    ])


RESEARCHER_SYSTEM = (
    "You describe market structure from a fact sheet and a bar history. "
    "You do not give a direction and you do not give levels."
)


def researcher_prompt(facts_text, bars_text):
    return "\n".join([
        facts_text,
        "",
        "RECENT BARS (open, high, low, close, volume)",
        bars_text,
        "",
        "In at most 200 words describe: the prevailing structure (trend, range, transition),",
        "the key levels that price has repeatedly respected, and any anomaly worth flagging.",
        "Do not give a trade direction. Do not give entry, stop or target levels.",
    ])