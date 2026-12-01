"""Configuration. Every threshold lives here and nowhere else.

HOUSE RULE inherited from Gemini-TradingAgents: limits are frozen. They come from this file,
never from a model output. A model may only make a decision stricter.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, fields


def _f(key, default):
    try:
        return float(os.environ.get(key, default))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Config:
    # ---- capital and hard limits ----
    capital: float = 10_000.0
    max_risk_pct: float = 1.0
    max_position_pct: float = 20.0
    max_leverage: float = 3.0
    max_gross_leverage: float = 4.0     # hedge mode: long + short notional both count
    max_net_leverage: float = 3.0       # signed exposure after netting the two legs
    allow_hedge: bool = True            # may hold a long and a short on the same symbol
    min_reward_risk: float = 1.5
    min_stop_atr: float = 0.5
    max_entry_gap_pct: float = 3.0
    max_daily_loss_pct: float = 2.0
    kill_switch_file: str = "KILL"

    # ---- costs, PER SIDE (the engine charges both legs) ----
    fee_bps: float = 5.0
    slippage_atr: float = 0.02

    # ---- laws ----
    p_margin: float = 0.05
    kelly_fraction: float = 0.25
    max_entry_atr: float = 1.0
    max_adv_pct: float = 1.0
    gap_atr: float = 2.0
    max_gap_loss_pct: float = 3.0
    max_data_age_bars: float = 2.5
    unpaid_risk_cut: float = 0.5
    half_cut: float = 0.5
    max_edge_sentences: float = 5.0
    model_cutoff: str = "2025-01-01"
    decay_ratio: float = 0.5
    min_resolved: float = 20.0
    cooloff_losses: float = 3.0
    cooloff_hours: float = 24.0
    max_funding_cost_r: float = 0.25
    max_hold_bars: float = 500.0

    # ---- model ----
    llm_base_url: str = "http://127.0.0.1:8000/v1"
    llm_api_key: str = "local"
    llm_model: str = "Qwen/Qwen2.5-14B-Instruct"
    llm_timeout_s: int = 120
    llm_temperature: float = 0.2
    use_critic: bool = True
    use_researcher: bool = False

    @classmethod
    def from_env(cls, **overrides):
        d = {f.name: getattr(cls, f.name) for f in fields(cls)}
        for name in list(d):
            env = "AI_" + name.upper()
            if env not in os.environ:
                continue
            raw = os.environ[env]
            cur = d[name]
            try:
                if isinstance(cur, bool):
                    d[name] = raw.lower() in ("1", "true", "yes", "on")
                elif isinstance(cur, int):
                    d[name] = int(raw)
                elif isinstance(cur, float):
                    d[name] = float(raw)
                else:
                    d[name] = raw
            except ValueError:
                pass
        d.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**d)

    def limits(self) -> dict:
        """The subset a model may see and is forbidden to change."""
        return {
            "max_risk_pct": self.max_risk_pct,
            "max_position_pct": self.max_position_pct,
            "max_leverage": self.max_leverage,
            "max_gross_leverage": self.max_gross_leverage,
            "max_net_leverage": self.max_net_leverage,
            "allow_hedge": self.allow_hedge,
            "min_reward_risk": self.min_reward_risk,
            "min_stop_atr": self.min_stop_atr,
            "max_entry_gap_pct": self.max_entry_gap_pct,
            "max_daily_loss_pct": self.max_daily_loss_pct,
        }