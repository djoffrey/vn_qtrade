"""Indicators. Pure functions, no state, no lookahead.

Every function returns a list the same length as its input, padded with None at the front.
That padding is the anti-lookahead contract: index i only ever sees data up to i.
"""
from __future__ import annotations

import math
from statistics import pstdev

from .contracts import Bar


def sma(xs, n):
    out = [None] * len(xs)
    s = 0.0
    for i, x in enumerate(xs):
        s += x
        if i >= n:
            s -= xs[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def rsi(closes, n=14):
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(closes)):
        if i > n:
            ag = (ag * (n - 1) + gains[i - 1]) / n
            al = (al * (n - 1) + losses[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr(bars, n=14):
    out = [None] * len(bars)
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i].h, bars[i].l, bars[i - 1].c
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        if len(trs) >= n:
            out[i] = sum(trs[-n:]) / n
    return out


def log_returns(closes):
    out = [None] * len(closes)
    for i in range(1, len(closes)):
        if closes[i - 1] > 0 and closes[i] > 0:
            out[i] = math.log(closes[i] / closes[i - 1])
    return out


def realized_vol(closes, n, periods_per_year):
    r = log_returns(closes)
    out = [None] * len(closes)
    for i in range(n, len(closes)):
        w = [x for x in r[i - n + 1:i + 1] if x is not None]
        if len(w) >= max(5, n // 2):
            out[i] = pstdev(w) * math.sqrt(periods_per_year)
    return out


def donchian(bars, n):
    """Rolling high/low of the previous n bars, exclusive of the current one at index i."""
    hi, lo = [None] * len(bars), [None] * len(bars)
    for i in range(n - 1, len(bars)):
        w = bars[i - n + 1:i + 1]
        hi[i] = max(b.h for b in w)
        lo[i] = min(b.l for b in w)
    return hi, lo


def _last(xs):
    for v in reversed(xs):
        if v is not None:
            return v
    return None


def build_facts(snap) -> "FactSheet":
    """Turn a MarketSnapshot into the fact sheet every model call reads."""
    from .contracts import FactSheet

    bars = snap.closed_bars
    if len(bars) < 20:
        raise ValueError("need at least 20 closed bars, got {}".format(len(bars)))
    c = [b.c for b in bars]
    per_year = 365 * 24 * 3600 / snap.interval_s
    a14, r14 = atr(bars, 14), rsi(c, 14)
    s20, s50, s200 = sma(c, 20), sma(c, 50), sma(c, 200)
    v20 = realized_vol(c, 20, per_year)
    peak, mdd = c[0], 0.0
    for x in c:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)

    def chg(n):
        return (c[-1] / c[-n - 1] - 1) if len(c) > n else None

    w = bars[-252:] if len(bars) >= 20 else bars
    return FactSheet(
        symbol=snap.symbol,
        bar_close_ms=bars[-1].ts + snap.interval_s * 1000,
        bars=len(bars),
        last_close=c[-1],
        atr14=_last(a14), sma20=_last(s20), sma50=_last(s50), sma200=_last(s200),
        rsi14=_last(r14), vol_ann=_last(v20),
        avg_quote_volume=sum(b.qv for b in bars[-20:]) / min(20, len(bars)),
        high_52=max(b.h for b in w), low_52=min(b.l for b in w),
        max_drawdown=mdd, chg_5=chg(5), chg_20=chg(20),
        equity=snap.equity,
        long_size=snap.long_size, short_size=snap.short_size,
        net_size=snap.net_size, gross_size=snap.gross_size,
        hedge_mode=snap.hedge_mode,
        daily_pnl_pct=snap.daily_pnl_pct,
        funding_rate=snap.funding_rate, funding_interval_h=snap.funding_interval_h,
        events=snap.events,
    )