"""Hard risk rules. They run after the proposal and win over it.

Ported from gemini_tradingagents/rules.py (MIT) with three crypto additions:
  * a leverage cap, because a perp venue will happily let you run 20x;
  * a minimum size / minimum notional check, because venues reject dust orders;
  * hedge-mode exposure: a long 1.0 + short 0.8 is a net +0.2 but a gross 1.8, and the
    venue charges margin, fees and funding on 1.8. A cap that only looks at the order
    being placed is therefore wrong by construction.

The verdict ordering is NO-GO < GO_SMALLER < GO and the combination rule is min():
a model can be stricter, never looser.
"""
from __future__ import annotations

from pathlib import Path

ORDER = {"NO-GO": 0, "GO_SMALLER": 1, "GO": 2}


def _legs(snap):
    """(long_size, short_size) of the book, aggregated over duplicate entries.

    A snapshot may carry one entry per position; a caller that merges several venue
    positions for the same side should not be able to hide exposure behind a duplicate.
    """
    positions = tuple(getattr(snap, "positions", ()) or ()) if snap is not None else ()
    long_size = sum(float(p.size) for p in positions if p.side == "long")
    short_size = sum(float(p.size) for p in positions if p.side == "short")
    return long_size, short_size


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

    # ---- hedge mode: exposure is measured on BOTH legs ----
    # The order above is only half the story. In hedge mode the book may already carry a
    # long and a short on this symbol, and both consume margin and pay funding. So the caps
    # are applied to the resulting book, not to the new order in isolation.
    side = proposal.decision
    opposite = "short" if long else "long"
    sign = 1.0 if long else -1.0
    long_size, short_size = _legs(snap)
    same_size = long_size if long else short_size
    other_size = short_size if long else long_size
    hedge_ok = bool(getattr(snap, "hedge_mode", True)) if snap is not None else True

    if other_size > 0 and not hedge_ok:
        res("hedge_mode", "fail",
            "account is one-way but holds {:.6f} {}: a {} here would net that leg out, "
            "not hedge it".format(other_size, opposite, side))
    elif other_size > 0 and hedge_ok and not cfg.allow_hedge:
        res("hedge_mode", "fail",
            "hedging is disabled (allow_hedge=False) but a {:.6f} {} leg is open".format(
            other_size, opposite))
    elif same_size > 0 and other_size > 0:
        res("hedge_mode", "pass",
            "hedge mode: adding to the {} leg while {:.6f} {} is open (net {:+.6f}, gross {:.6f})".format(
            side, other_size, opposite, long_size - short_size, long_size + short_size))
    elif same_size > 0:
        res("hedge_mode", "pass", "adding to an open {} leg of {:.6f}".format(side, same_size))
    else:
        res("hedge_mode", "pass", "flat on this symbol: a {} leg opens a new position".format(side))

    qty_new = (calc.get("quantity") or 0.0) * factor
    new_notional = qty_new * e
    existing_gross = (long_size + short_size) * e
    gross_lev = (existing_gross + new_notional) / cfg.capital if cfg.capital > 0 else float("inf")
    net_before = long_size - short_size
    net_units = net_before + sign * qty_new
    net_lev = abs(net_units) * e / cfg.capital if cfg.capital > 0 else float("inf")

    if gross_lev > cfg.max_gross_leverage:
        budget = cfg.max_gross_leverage * cfg.capital - existing_gross
        if budget <= 0 or new_notional <= 0:
            res("gross_leverage", "fail",
                "book is already {:.2f}x gross, cap {:.1f}x: no room for a new leg".format(
                existing_gross / cfg.capital, cfg.max_gross_leverage))
        else:
            f = budget / new_notional
            factor = min(factor, f)
            res("gross_leverage", "cut",
                "gross {:.2f}x > cap {:.1f}x (long {:.6f} + short {:.6f} + new {:.6f}): "
                "size x{:.2f}".format(gross_lev, cfg.max_gross_leverage, long_size, short_size,
                                       qty_new, f))
    else:
        res("gross_leverage", "pass", "gross {:.2f}x within cap {:.1f}x".format(
            gross_lev, cfg.max_gross_leverage))

    if net_lev > cfg.max_net_leverage:
        cap_units = cfg.max_net_leverage * cfg.capital / e if e > 0 else 0.0
        allowed = (cap_units - net_before) if long else (cap_units + net_before)
        if allowed <= 0 or qty_new <= 0:
            res("net_leverage", "fail",
                "net exposure is already {:+.2f}x, cap {:.1f}x: the book cannot take this side".format(
                abs(net_before) * e / cfg.capital, cfg.max_net_leverage))
        else:
            f = allowed / qty_new
            factor = min(factor, f)
            res("net_leverage", "cut",
                "net {:.2f}x > cap {:.1f}x (net was {:+.6f}): size x{:.2f}".format(
                net_lev, cfg.max_net_leverage, net_before, f))
    else:
        res("net_leverage", "pass", "net {:+.2f}x within cap {:.1f}x".format(
            abs(net_units) * e / cfg.capital, cfg.max_net_leverage))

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
