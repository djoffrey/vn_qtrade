"""Trading laws. Plain-Python checks that run after the proposal and after the hard rules.

Ported from gemini_tradingagents/laws.py (MIT). Same "only ever stricter" contract, with
three crypto changes:

  1. staleness is measured in BARS, not hours: the last closed daily bar is legitimately up
     to 24h old, while a 1h bar older than 2.5 bars means the feed stopped. One global
     hour threshold would either block daily strategies or miss a dead hourly feed.
  2. a funding-cost law: a carry that pays 0.3R of funding per trade is not the same trade
     as one that pays 0.02R.
  3. the "model may remember the test period" cutoff is the model's knowledge cutoff, which
     for a self-hosted model is usually older, so this law bites more often. That is correct.

Several "half size" laws do NOT compound: the factor is min() across them, never a product.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timezone

ORDER = {"NO-GO": 0, "GO_SMALLER": 1, "GO": 2}


def _num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _sentences(t):
    return len([s for s in str(t).replace("!", ".").replace("?", ".").split(".") if s.strip()])


def check(proposal, calc, cfg, facts, snap=None, critique=None, backtest=None, history=None,
          funding_cost_r=None):
    """Returns (verdict, results, size_factor, numbers). size_factor only ever shrinks."""
    out, verdict, factor, nums = [], "GO", 1.0, {}

    def res(gate, status, detail):
        nonlocal verdict
        out.append((gate, status, detail))
        if status == "fail":
            verdict = "NO-GO"
        elif status == "cut" and verdict == "GO":
            verdict = "GO_SMALLER"

    if proposal.decision not in ("long", "short"):
        res("why", "fail", "no trade proposed")
        return "NO-GO", out, 0.0, nums

    e, s, t = _num(proposal.entry), _num(proposal.stop), _num(proposal.target)
    atr, last = _num(facts.atr14), _num(facts.last_close)

    # 1. data: fail closed, in bars
    problems = []
    if None in (e, s, t):
        problems.append("entry, stop or target missing")
    if not atr or atr <= 0 or not last:
        problems.append("ATR14 or last close missing")
    age_bars = None
    if snap is not None and snap.interval_s > 0:
        age_ms = snap.now_ms - facts.bar_close_ms
        age_bars = age_ms / (snap.interval_s * 1000.0)
        if age_bars > cfg.max_data_age_bars:
            problems.append("last closed bar is {:.1f} bars old (max {:.1f})".format(
                            age_bars, cfg.max_data_age_bars))
    res("data", "fail" if problems else "pass",
        "; ".join(problems) or "last bar {:.1f} bars old, ATR14 {:.2f}".format(age_bars or 0, atr))
    if problems:
        return "NO-GO", out, 0.0, nums

    sign = 1 if proposal.decision == "long" else -1
    R = abs(e - s)

    # 2-4. why, edge, other side
    why = str(proposal.thesis or "").strip()
    res("why", "pass" if why and str(proposal.invalidation or "").strip() else "fail",
        why[:160] if why else "no thesis or no invalidation")
    edge = str(proposal.edge or "").strip()
    n = _sentences(edge)
    res("edge", "pass" if edge and n <= cfg.max_edge_sentences else "fail",
        "{} sentence(s): {}".format(n, edge[:160]) if edge else "no edge stated")
    other = str(proposal.other_side or "").strip()
    res("other_side", "pass" if other else "fail", other[:160] or "no counterparty named")

    # 5. two independent yeses: the proposal and the critique must not contradict
    if critique is None:
        factor = min(factor, cfg.half_cut)
        res("two_yes", "cut", "no critique ran: one yes only, size x{:.2f}".format(cfg.half_cut))
    else:
        cdir, bear = committee_view(critique)
        nums["critic"] = cdir
        opp = {"long": "short", "short": "long"}[proposal.decision]
        if cdir == opp:
            res("two_yes", "fail", "the critic says {}, the proposal says {}".format(
                cdir, proposal.decision))
        elif cdir in ("neutral", "split", "unknown") or not bear:
            factor = min(factor, cfg.half_cut)
            res("two_yes", "cut", "critic is {} with no real bear case: size x{:.2f}".format(
                cdir, cfg.half_cut))
        else:
            res("two_yes", "pass", "proposal {}, critic {}, bear case on record".format(
                proposal.decision, cdir))

    # 6. do not chase, and do not accept a level that does not belong to this market
    gap_atr = sign * (e - last) / atr
    nums["entry_vs_last_atr"] = gap_atr
    if gap_atr > cfg.max_entry_atr:
        res("chase", "fail", "entry is {:+.2f} ATR beyond the last close in the trade direction".format(gap_atr))
    elif gap_atr < -cfg.max_entry_atr:
        res("chase", "fail",
            "entry is {:+.2f} ATR below the last close: the level does not belong to this market".format(gap_atr))
    else:
        res("chase", "pass", "entry is {:+.2f} ATR from the last close".format(gap_atr))

    # 7-8. journal: cool-off and calibration
    h = history or {}
    if h.get("loss_streak", 0) >= cfg.cooloff_losses and h.get("last_loss_ts"):
        hours = (snap.now_ms - h["last_loss_ts"]) / 3_600_000 if snap else 999
        if hours <= cfg.cooloff_hours:
            res("cooloff", "fail", "{} losses in a row, the last {:.1f}h ago".format(
                h["loss_streak"], hours))
        else:
            res("cooloff", "pass", "loss streak {} but the last loss was {:.1f}h ago".format(
                h["loss_streak"], hours))
    else:
        res("cooloff", "pass", "loss streak {}".format(h.get("loss_streak", 0)))

    cost = e * (2 * cfg.fee_bps) / 10000.0 + (2 * cfg.slippage_atr) * atr
    cost_r = cost / R
    p_raw = _num(proposal.p_win)
    if p_raw is None or not 0 < p_raw < 1:
        res("ev", "fail", "no win probability, so EV cannot be computed")
        return "NO-GO", out, 0.0, nums
    p_cal = p_raw
    n_res = h.get("resolved", 0)
    if n_res >= cfg.min_resolved and h.get("mean_p"):
        p_cal = min(0.99, max(0.01, p_raw * h["hit_rate"] / h["mean_p"]))
        p_cal = min(p_cal, p_raw)
        res("score", "cut" if p_cal < p_raw else "pass",
            "{} resolved: hit {:.2f} vs predicted {:.2f}; p {:.2f} -> {:.2f}".format(
            n_res, h["hit_rate"], h["mean_p"], p_raw, p_cal))
    else:
        res("score", "pass", "{} resolved calls (correction starts at {:.0f})".format(
            n_res, cfg.min_resolved))
    p = max(0.0, p_cal - cfg.p_margin)

    # target 1 is 1R; target 2 is the proposal target (or 2.5R if it gave none)
    t1 = e + sign * R
    t2 = t if t else e + sign * 2.5 * R
    win_r = 0.5 * abs(t1 - e) / R + 0.5 * abs(t2 - e) / R
    ev_r = p * win_r - (1 - p) * 1.0 - cost_r
    nums.update(p_win=p_raw, p_used=p, avg_win_r=win_r, cost_r=cost_r, ev_r=ev_r,
                target_1=t1, target_2=t2)
    res("ev", "pass" if ev_r > 0 else "fail",
        "EV {:+.2f}R = {:.2f} x {:.2f}R - {:.2f} x 1R - costs {:.2f}R".format(
            ev_r, p, win_r, 1 - p, cost_r))

    # 10. never pay above value
    value = p * t1 + (1 - p) * s
    nums["fair_value"] = value
    bad = e > value if sign > 0 else e < value
    res("value", "fail" if bad else "pass",
        "fair value {:.2f}; entry {:.2f} {}".format(value, e, "pays above it" if bad else "is within it"))

    # 11. quarter Kelly, capped by the risk rule
    net_b = win_r - cost_r
    base_risk_pct = (calc.get("risk_usd", 0) / cfg.capital * 100) if calc else 1.0
    if net_b <= 1e-6:
        nums.update(kelly=None, kelly_risk_pct=0.0)
        res("kelly", "fail", "costs {:.2f}R leave no positive win to size against (win {:.2f}R)".format(
            cost_r, win_r))
    else:
        kelly = p - (1 - p) / net_b
        risk_pct = kelly * cfg.kelly_fraction * 100
        nums.update(kelly=kelly, kelly_risk_pct=risk_pct)
        if kelly <= 0:
            res("kelly", "fail", "Kelly fraction {:.3f} <= 0: no edge to size".format(kelly))
        elif risk_pct < base_risk_pct:
            f = risk_pct / base_risk_pct
            factor = min(factor, f)
            res("kelly", "cut", "quarter Kelly risks {:.2f}% < the {:.2f}% rule: size x{:.2f}".format(
                risk_pct, base_risk_pct, f))
        else:
            res("kelly", "pass", "quarter Kelly allows {:.2f}%; the {:.2f}% rule is the ceiling".format(
                risk_pct, base_risk_pct))

    # 12. paid risks only.
    #    Two sources, and the caller's wins: an event the caller tagged kind="unpaid_risk"
    #    is a fact the model may have ignored. If a supplied event says there is an unpaid
    #    risk, the size is cut whether or not the model remembered to mention it.
    from_events = [e.text for e in (facts.events or ()) if e.kind == "unpaid_risk"]
    unpaid = [str(x) for x in (proposal.unpaid_risks or ()) if str(x).strip()]
    merged = unpaid + [t for t in from_events if t not in unpaid]
    if merged:
        factor = min(factor, cfg.unpaid_risk_cut)
        src = " (including {} supplied by the caller)".format(len(from_events)) if from_events else ""
        res("paid_risk", "cut", "unpaid risks{}: {} -> size x{:.2f}".format(
            src, "; ".join(merged)[:160], cfg.unpaid_risk_cut))
    else:
        res("paid_risk", "pass", "no unpaid risks listed and none supplied")

    # 13. the model may remember the test period
    try:
        cutoff = date.fromisoformat(cfg.model_cutoff)
    except ValueError:
        cutoff = date(2025, 1, 1)
    oos_end = None
    if backtest and backtest.get("oos_end"):
        try:
            oos_end = date.fromisoformat(str(backtest["oos_end"])[:10])
        except ValueError:
            oos_end = None
    if oos_end and oos_end > cutoff:
        res("memory", "pass", "out-of-sample data runs to {}, after the cutoff {}".format(oos_end, cutoff))
    else:
        factor = min(factor, cfg.half_cut)
        res("memory", "cut",
            "no out-of-sample data after the cutoff {}: size x{:.2f}".format(cutoff, cfg.half_cut))

    # 14. edges decay
    rec = _num((backtest or {}).get("recent_return"))
    old = _num((backtest or {}).get("older_return"))
    if rec is None or old is None:
        factor = min(factor, cfg.half_cut)
        res("decay", "cut", "backtest halves not reported: size x{:.2f}".format(cfg.half_cut))
    elif rec <= 0 or (old > 0 and rec < cfg.decay_ratio * old):
        factor = min(factor, cfg.half_cut)
        res("decay", "cut", "recent half {:+.2f}R vs older {:+.2f}R: edge fading, size x{:.2f}".format(
            rec, old, cfg.half_cut))
    else:
        res("decay", "pass", "recent half {:+.2f}R vs older {:+.2f}R".format(rec, old))

    # 15. purged walk-forward
    emb = _num((backtest or {}).get("embargo_bars"))
    need = _num((backtest or {}).get("max_lookback_bars"))
    hor = _num(proposal.horizon_bars)
    need = max([x for x in (need, hor) if x is not None], default=None)
    if emb is None or need is None:
        factor = min(factor, cfg.half_cut)
        res("embargo", "cut", "embargo or lookback not reported: size x{:.2f}".format(cfg.half_cut))
    elif emb < need:
        factor = min(factor, cfg.half_cut)
        res("embargo", "cut", "embargo {:.0f} < needed {:.0f}: size x{:.2f}".format(
            emb, need, cfg.half_cut))
    else:
        res("embargo", "pass", "embargo {:.0f} bars >= {:.0f}".format(emb, need))

    # 16. liquidity
    dv = _num(facts.avg_quote_volume)
    qty = (calc or {}).get("quantity", 0) * factor
    pos = qty * e
    if dv:
        pct = pos / dv * 100
        nums["pct_of_adv"] = pct
        if pct > cfg.max_adv_pct:
            f = cfg.max_adv_pct / pct
            factor *= f
            qty *= f
            res("liquidity", "cut", "position is {:.4f}% of 20-bar quote volume > {:.1f}%: size x{:.2f}".format(
                pct, cfg.max_adv_pct, f))
        else:
            res("liquidity", "pass", "position is {:.4f}% of 20-bar average quote volume".format(pct))
    else:
        res("liquidity", "fail", "no volume data: cannot check liquidity")

    # 17. tail: a gap through the stop
    gap_loss = qty * (R + cfg.gap_atr * atr)
    gap_pct = gap_loss / cfg.capital * 100
    nums["gap_loss_pct"] = gap_pct
    if gap_pct > cfg.max_gap_loss_pct:
        f = cfg.max_gap_loss_pct / gap_pct
        factor *= f
        res("tail", "cut", "a {:.0f} ATR gap past the stop loses {:.2f}% > {:.1f}%: size x{:.2f}".format(
            cfg.gap_atr, gap_pct, cfg.max_gap_loss_pct, f))
    else:
        res("tail", "pass", "a {:.0f} ATR gap past the stop loses {:.2f}% of equity".format(
            cfg.gap_atr, gap_pct))

    # 18. crypto: funding is a real cost
    fc = _num(funding_cost_r)
    if fc is None:
        factor = min(factor, cfg.half_cut)
        res("funding", "cut", "funding cost not measured: size x{:.2f}".format(cfg.half_cut))
    elif abs(fc) > cfg.max_funding_cost_r:
        f = cfg.max_funding_cost_r / abs(fc)
        factor *= f
        res("funding", "cut", "funding costs {:+.2f}R per trade > {:.2f}R: size x{:.2f}".format(
            fc, cfg.max_funding_cost_r, f))
    else:
        res("funding", "pass", "funding costs {:+.3f}R per trade".format(fc))

    if verdict == "NO-GO":
        factor = 0.0
    return verdict, out, factor, nums


def committee_view(text):
    """(direction, has_bear_case) from the critic's prose.

    A local model writes prose, not JSON, so this is a heuristic, and it is allowed to fail
    closed: unknown -> treated as neutral -> size cut.
    """
    t = (text or "").lower()
    i = t.rfind("pm decision")
    seg = t[i:i + 300] if i >= 0 else ""
    if not seg:
        d = "unknown"
    elif "no trade" in seg or "flat" in seg or "neutral" in seg:
        d = "neutral"
    elif "long" in seg and "short" in seg:
        d = "split"
    elif "long" in seg or "buy" in seg:
        d = "long"
    elif "short" in seg or "sell" in seg:
        d = "short"
    else:
        d = "unknown"
    j = t.find("bear")
    bear_words = len(re.findall(r"[a-z0-9%$.]+", t[j:j + 400])) if j >= 0 else 0
    return d, bear_words >= 15


def combine(a, b):
    return a if ORDER.get(a, 0) <= ORDER.get(b, 0) else b