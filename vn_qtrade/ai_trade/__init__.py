"""ai_trade: an executable, model-agnostic crypto decision desk.

Two generations live here side by side, on purpose:

  OLD (kept, unchanged): base.py, engine.py, gi_llm_integration.py
      AIAgentEngine + TradingThinkingAgent. Tick-driven, model decides, no gates.
      Still works. Still imported by strategy/run.py. Not the recommended path.

  NEW: desk.py, contracts.py, gates/, agents/, research/, adapters/
      Desk.decide(snapshot) -> Decision. Bar-driven, model proposes, Python disposes.
      Runs with no model, no vnpy and no network in rule-based mode.

The old names are exported first so existing imports keep working; the new names are added
alongside them. Nothing in the new package imports the old modules.
"""

# --- old surface, unchanged ---
from .base import EVENT_AI_SIGNAL, SignalData  # noqa: F401

# --- new surface ---
from .config import Config  # noqa: F401
from .contracts import (  # noqa: F401
    Bar, Decision, Event, FactSheet, GateResult, MarketSnapshot, Proposal,
)
from .desk import Desk  # noqa: F401
from .llm import Llm  # noqa: F401

__version__ = "0.2.0"