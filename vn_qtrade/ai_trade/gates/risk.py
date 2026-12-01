"""Hard risk rules. They run after the proposal and win over it.

Ported from gemini_tradingagents/rules.py (MIT) with two crypto additions:
  * a leverage cap, because a perp venue will happily let you run 20x;
  * a minimum size / minimum notional check, because venues reject dust orders.

The verdict ordering is NO-GO < GO_SMALLER < GO and the combination rule is min():
a model can be stricter, never looser.
"""
from __future__ import annotations

from pathlib import Path

ORDER = {"NO-GO": 0, "GO_SMALLER": 1, "GO": 2}


def check(proposal, calc, cfg, facts, snap=None):
    """Returns (verdict, results, size_factor). size_factor < 1 means cut, 0 means block."""
    out = []
    verdict, factor = "GO", 1.0

    def res(gate, status, detail):
        nonlocal verdict, factor
        out.append((gate, status, detail))
        if status == "fail":
            verdict = "NO-GO"
        elif status == "cut" and verdict == "GO":
            verdict = "GO_SMALLER"

    if Path(cfg.kill_switch_file).exists():
        res("kill_switch", "fail", "kill switch file {!r} exists".format(cfg.kill_switch_file))
        return "NO-GO", out, 0.0

    if facts.daily_pnl_pct <= -cfg.max_daily_loss_pct:
        res("daily_loss", "fail", "daily loss {:.2f}% hit the {:.1f}% limit".format(
            facts.daily_pnl_pct, cfg.max_daily_loss_pct))
        return "NO-GO", out, 0.0

    if proposal.decision not in ("long", "short"):
        res("decision", "fail", "no trade proposed")
        return "NO-GO", out, 0.0

    if not calc:
        res("levels", "fail", "no complete entry/stop/target: risk cannot be computed")
        return "NO-GO", out, 0.0

    e, s, t = float(proposal.entry), float(proposal.stop), float(proposal.target)
    long = proposal.decision == "long"
    if not ((s < e < t) if long else (t < e < s)):
        res("levels", "fail", "levels do not fit a {}: entry {} stop {} target {}".format(
            proposal.decision, e, s, t))
        return "NO-GO", out, 0.0

    rr = calc.get("reward_risk") or 0.0
    if rr < cfg.min_reward_risk:
        res("reward_risk", "fail", "reward:risk {:.2f} < minimum {:.1f}".format(rr, cfg.min_reward_risk))

    st = calc.get("stop_in_atr")
    if st is not None and st < cfg.min_stop_atr:
        res("stop_atr", "fail", "stop is {:.2f} ATR away, inside normal noise (min {:.1f})".format(
            st, cfg.min_stop_atr))

    gap = calc.get("entry_vs_last_pct") or 0.0
    if abs(gap) > cfg.max_entry_gap_pct:
        res("entry_gap", "fail", "entry is {:+.2f}% from last close (max {:.1f}%)".format(
            gap, cfg.max_entry_gap_pct))

    pos_pct = calc.get("position_pct_capital") or 0.0
    if pos_pct > cfg.max_position_pct:
        f = cfg.max_position_pct / pos_pct
        factor = min(factor, f)
        res("position_cap", "cut", "position {:.1f}% of equity > cap {:.1f}%: size x{:.2f}".format(
            pos_pct, cfg.max_position_pct, f))

    lev = calc.get("leverage") or 0.0
    if lev > cfg.max_leverage:
        f = cfg.max_leverage / lev
        factor = min(factor, f)
        res("leverage_cap", "cut", "leverage {:.2f}x > cap {:.1f}x: size x{:.2f}".format(
            lev, cfg.max_leverage, f))

    if snap is not None:
        qty = (calc.get("quantity") or 0.0) * factor
        if snap.min_size and qty < snap.min_size:
            res("min_size", "fail", "quantity {:.8f} < venue min size {}".format(qty, snap.min_size))
        if snap.min_notional and qty * e < snap.min_notional:
            res("min_notional", "fail", "notional {:.2f} < venue min notional {}".format(
                qty * e, snap.min_notional))

    if not out:
        res("hard_rules", "pass", "all hard rules pass")
    if verdict == "NO-GO":
        factor = 0.0
    return verdict, out, factor


def combine(a, b):
    return a if ORDER.get(a, 0) <= ORDER.get(b, 0) else b