"""Strategy registry. A CLOSED set, on purpose.

A model may choose a name from here and tune the parameters it already has. It may not
invent a strategy, and it may not invent a parameter. Both failures are handled explicitly
rather than silently, because both have happened (see tests/test_research.py).

Every strategy is a pure function bars -> signals. signals[i] is computed from bars[0..i] and
executed at bars[i+1].open by the engine. A strategy that needs future data cannot be
expressed here.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .. import indicators as I


@dataclass(frozen=True)
class StrategySpec:
    name: str
    family: str
    params: dict
    note: str = ""
    rejected: dict = field(default_factory=dict)


def _levels(side, px, atr, stop_atr, rr):
    k = 1.0 if side == "long" else -1.0
    return {"side": side, "stop": px - k * stop_atr * atr, "target": px + k * rr * stop_atr * atr}


def sma_cross(bars, fast=20, slow=50, stop_atr=2.0, rr=2.0):
    c = [b.c for b in bars]
    a = I.atr(bars, 14)
    f, s = I.sma(c, fast), I.sma(c, slow)
    out = [None] * len(bars)
    for i in range(1, len(bars)):
        if None in (f[i], s[i], f[i - 1], s[i - 1], a[i]):
            continue
        if f[i - 1] <= s[i - 1] and f[i] > s[i]:
            out[i] = _levels("long", c[i], a[i], stop_atr, rr)
        elif f[i - 1] >= s[i - 1] and f[i] < s[i]:
            out[i] = _levels("short", c[i], a[i], stop_atr, rr)
    return out


def donchian_break(bars, n=20, stop_atr=2.0, rr=2.5):
    c = [b.c for b in bars]
    a = I.atr(bars, 14)
    hi, lo = I.donchian(bars, n)
    out = [None] * len(bars)
    for i in range(1, len(bars)):
        if None in (hi[i - 1], lo[i - 1], a[i]):
            continue
        if c[i] > hi[i - 1]:
            out[i] = _levels("long", c[i], a[i], stop_atr, rr)
        elif c[i] < lo[i - 1]:
            out[i] = _levels("short", c[i], a[i], stop_atr, rr)
    return out


def rsi_reversal(bars, n=14, low=30.0, high=70.0, stop_atr=1.5, rr=2.0):
    c = [b.c for b in bars]
    a = I.atr(bars, 14)
    r = I.rsi(c, n)
    out = [None] * len(bars)
    for i in range(1, len(bars)):
        if None in (r[i], r[i - 1], a[i]):
            continue
        if r[i - 1] <= low and r[i] > low:
            out[i] = _levels("long", c[i], a[i], stop_atr, rr)
        elif r[i - 1] >= high and r[i] < high:
            out[i] = _levels("short", c[i], a[i], stop_atr, rr)
    return out


def vol_shock_reversal(bars, shock_pct=3.5, stop_atr=2.0, rr=1.5):
    """A documented prior: a >=3.5% single-bar log drop, then long the next open.

    Kept because it is a known, small-capacity edge whose decay is measurable. If the
    harness cannot reproduce that decay, the harness is not measuring anything.
    """
    import math
    a = I.atr(bars, 14)
    out = [None] * len(bars)
    thr = math.log(1 - shock_pct / 100.0)
    for i in range(1, len(bars)):
        if a[i] is None or bars[i - 1].c <= 0:
            continue
        if math.log(bars[i].c / bars[i - 1].c) <= thr:
            out[i] = _levels("long", bars[i].c, a[i], stop_atr, rr)
    return out


REGISTRY = {
    "sma_cross": (sma_cross, "trend", {"fast": 20, "slow": 50, "stop_atr": 2.0, "rr": 2.0}),
    "donchian_break": (donchian_break, "breakout", {"n": 20, "stop_atr": 2.0, "rr": 2.5}),
    "rsi_reversal": (rsi_reversal, "meanrev",
                     {"n": 14, "low": 30.0, "high": 70.0, "stop_atr": 1.5, "rr": 2.0}),
    "vol_shock_reversal": (vol_shock_reversal, "meanrev",
                           {"shock_pct": 3.5, "stop_atr": 2.0, "rr": 1.5}),
}


def build(name, params=None):
    """Build a strategy, blocking two different kinds of hallucination.

      1. an unknown strategy name -> KeyError. Loud, because there is nothing sensible to run.
      2. an unknown PARAMETER name -> dropped and recorded, and the run continues with the
         default. A model that invents 'atr_stop_mult' is telling you it does not understand
         the tool; crashing hides that signal, and accepting it would change the strategy
         behind your back. So it is dropped, named, and reported.

    Types are coerced to the declared default's type: a model that writes 20.0 for a period
    must not turn every list index downstream into a float.
    """
    if name not in REGISTRY:
        raise KeyError("unknown strategy {!r}; known: {}".format(name, sorted(REGISTRY)))
    fn, family, default = REGISTRY[name]
    clean, rejected = {}, {}
    for k, v in (params or {}).items():
        if k not in default:
            rejected[k] = v
            continue
        d = default[k]
        try:
            if isinstance(d, bool):
                clean[k] = bool(v)
            elif isinstance(d, int):
                clean[k] = int(round(float(v)))
            elif isinstance(d, float):
                clean[k] = float(v)
            else:
                clean[k] = v
        except (TypeError, ValueError):
            rejected[k] = v
    p = {**default, **clean}
    note = (fn.__doc__ or "").strip().splitlines()[0] if fn.__doc__ else ""
    return (lambda bars: fn(bars, **p)), StrategySpec(name, family, p, note, rejected)