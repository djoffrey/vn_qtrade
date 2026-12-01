"""Sizing. Risk first, computed in Python, never by a model."""
from __future__ import annotations


def compute(proposal, facts, cfg, snap=None) -> dict:
    """Position size from the proposed levels. Returns {} when the levels are unusable."""
    try:
        e, s, t = float(proposal.entry), float(proposal.stop), float(proposal.target)
    except (TypeError, ValueError):
        return {}
    if e <= 0:
        return {}
    per_unit = abs(e - s)
    if per_unit <= 0:
        return {}
    risk_usd = cfg.capital * cfg.max_risk_pct / 100.0
    qty = risk_usd / per_unit
    lot = (snap.lot if snap else 0.0) or 0.0
    if lot > 0:
        qty = int(qty / lot) * lot
    notional = qty * e
    return {
        "risk_usd": risk_usd,
        "risk_per_unit": per_unit,
        "quantity": qty,
        "notional": notional,
        "position_pct_capital": notional / cfg.capital * 100,
        "leverage": notional / cfg.capital,
        "reward_risk": abs(t - e) / per_unit,
        "stop_in_atr": (per_unit / facts.atr14) if facts.atr14 else None,
        "entry_vs_last_pct": (e / facts.last_close - 1) * 100 if facts.last_close else None,
        "entry_vs_last_atr": (e - facts.last_close) / facts.atr14 if facts.atr14 else None,
    }


def funding_cost_r(facts, cfg, entry, stop, side, expected_hold_bars, interval_s):
    """Expected funding paid over the hold, in R. Long pays a positive rate."""
    if facts.funding_rate is None or facts.funding_interval_h <= 0:
        return None
    R = abs(entry - stop)
    if R <= 0:
        return None
    hold_h = expected_hold_bars * interval_s / 3600.0
    stamps = hold_h / facts.funding_interval_h
    sign = 1.0 if side == "long" else -1.0
    return facts.funding_rate * stamps * sign * entry / R