"""Critic: argues against the proposal. May only negate.

This is the structural reason the module is safe: the critic has no channel through which it
could argue for a bigger position. Its only measurable output is 'did it state a real bear
case', which the two_yes law reads, and 'unpaid_risks', which halves the size.
"""
from __future__ import annotations

import json
from dataclasses import asdict

from ..llm import ModelError
from .prompts import CRITIC_SYSTEM, critic_prompt


def critique(facts, proposal, cfg, llm=None):
    """Returns (text or None, meta). None means no critique ran and the size gets halved."""
    if not cfg.use_critic:
        return None, {"stage": "critic", "status": "disabled", "model": ""}
    if llm is None:
        return None, {"stage": "critic", "status": "no model", "model": ""}
    if proposal.decision not in ("long", "short"):
        return None, {"stage": "critic", "status": "skipped: no trade proposed", "model": ""}

    brief = {k: v for k, v in asdict(proposal).items() if k not in ("raw",)}
    prompt = critic_prompt(facts.to_text(), json.dumps(brief, indent=1))
    try:
        text = llm.ask("critic", CRITIC_SYSTEM, prompt)
        return text, {"stage": "critic", "status": "ok", "model": llm.model}
    except ModelError as e:
        return None, {"stage": "critic", "status": "failed: {}".format(str(e)[:160]),
                      "model": llm.model}