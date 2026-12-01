"""Data contracts. The whole module speaks these and nothing else.

DESIGN RULE: this file imports nothing from vnpy, from pandas, or from the network.
The core must be runnable from a bare python interpreter with a JSON file. The vnpy
adapter lives in adapters/ and does the translation.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Literal, Optional


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


@dataclass(frozen=True)
class Bar:
    ts: int          # open time, ms epoch
    o: float
    h: float
    l: float
    c: float
    v: float
    qv: float = 0.0  # quote volume (USDT); 0 = unknown

    @property
    def dt(self) -> str:
        return _iso(self.ts)


@dataclass(frozen=True)
class Event:
    """Something that happened near this market that a model should know about.

    `kind` is deliberately open: funding_spike, listing, unlock, macro, news, maintenance.
    The gates treat an event with kind="unpaid_risk" as an explicit unpaid risk; everything
    else is context for the model and never enters the arithmetic.
    """
    ts: int
    kind: str
    text: str
    source: str = ""

    @property
    def dt(self) -> str:
        return _iso(self.ts)


@dataclass(frozen=True)
class Position:
    """One leg of a position. Crypto perpetuals in hedge mode hold long and short at once.

    Binance and OKX both support "hedge mode" (dual-side position), where a single symbol
    can carry an open long AND an open short simultaneously. A desk that assumes one
    position per symbol cannot express that, and worse, its exposure arithmetic is wrong:
    a long 1 BTC + short 0.8 BTC is a net 0.2 BTC long, not "no position".
    """
    side: str                # "long" | "short"
    size: float
    entry: Optional[float] = None

    @property
    def sign(self) -> int:
        return 1 if self.side == "long" else -1


@dataclass(frozen=True)
class MarketSnapshot:
    """Everything the module needs, handed in by the caller. No IO inside the core."""
    symbol: str
    interval_s: int
    bars: tuple[Bar, ...]
    events: tuple[Event, ...] = ()

    # account context, optional: a pure research run has none
    equity: float = 10_000.0
    positions: tuple[Position, ...] = ()     # hedge mode: long and short may both be present
    daily_pnl_pct: float = 0.0
    hedge_mode: bool = True                  # venue allows simultaneous long and short

    # venue context
    funding_rate: Optional[float] = None
    funding_interval_h: float = 8.0
    min_size: float = 0.0
    min_notional: float = 0.0
    lot: float = 0.0
    tick: float = 0.0
    taker_fee_bps: float = 5.0

    # what time is it, from the caller (the core never reads the wall clock)
    now_ms: int = 0

    def __post_init__(self):
        if not self.now_ms:
            object.__setattr__(self, "now_ms", int(datetime.now(timezone.utc).timestamp() * 1000))

    # ---- hedge-mode exposure helpers ----
    def leg(self, side: str) -> Optional[Position]:
        """The position on one side, or None. Duplicate entries are summed."""
        total = sum(float(p.size) for p in self.positions if p.side == side)
        if not total:
            return None
        entries = [p.entry for p in self.positions if p.side == side and p.entry]
        entry = sum(entries) / len(entries) if entries else None
        return Position(side, total, entry)

    @property
    def long_size(self) -> float:
        return sum(float(p.size) for p in self.positions if p.side == "long")

    @property
    def short_size(self) -> float:
        return sum(float(p.size) for p in self.positions if p.side == "short")

    @property
    def gross_size(self) -> float:
        """Both legs counted: this is what the venue charges margin and fees on."""
        return self.long_size + self.short_size

    @property
    def net_size(self) -> float:
        """Signed: +1.0 long, -0.8 short -> +0.2 net long."""
        return self.long_size - self.short_size

    @property
    def is_flat(self) -> bool:
        return not self.positions

    @property
    def closed_bars(self) -> tuple[Bar, ...]:
        """Drop the still-forming candle.

        Every venue returns the current unclosed bar as the last row and its close is a live
        mid-bar price. Verified on a 1h feed: the last bar's close moved between two calls six
        seconds apart while its open time stayed fixed. A decision built on it is built on a
        number that did not exist when the bar opened.
        """
        if not self.bars:
            return ()
        if self.bars[-1].ts + self.interval_s * 1000 > self.now_ms:
            return self.bars[:-1]
        return self.bars


@dataclass(frozen=True)
class FactSheet:
    """Numbers computed in Python. A model may read these; it may never write them."""
    symbol: str
    bar_close_ms: int
    bars: int
    last_close: float
    atr14: Optional[float]
    sma20: Optional[float]
    sma50: Optional[float]
    sma200: Optional[float]
    rsi14: Optional[float]
    vol_ann: Optional[float]
    avg_quote_volume: float
    high_52: float
    low_52: float
    max_drawdown: float
    chg_5: Optional[float]
    chg_20: Optional[float]
    equity: float
    long_size: float
    short_size: float
    net_size: float
    gross_size: float
    hedge_mode: bool
    daily_pnl_pct: float
    funding_rate: Optional[float]
    funding_interval_h: float
    events: tuple[Event, ...] = ()

    def to_dict(self) -> dict:
        d = asdict(self)
        d["events"] = [asdict(e) for e in self.events]
        d["bar_close_utc"] = _iso(self.bar_close_ms)
        return d

    def to_text(self) -> str:
        """The fact sheet as the model sees it: plain lines, no JSON, no room to hallucinate."""
        f = lambda x, p="{:.2f}": "n/a" if x is None else p.format(x)
        pct = lambda x: "n/a" if x is None else "{:+.2f}%".format(x * 100)
        lines = [
            "Symbol {} | {} bars | last closed bar {}".format(self.symbol, self.bars, _iso(self.bar_close_ms)),
            "Last close {} | ATR14 {} | RSI14 {}".format(f(self.last_close), f(self.atr14), f(self.rsi14, "{:.1f}")),
            "SMA20 {} | SMA50 {} | SMA200 {}".format(f(self.sma20), f(self.sma50), f(self.sma200)),
            "Volatility annualised {} | max drawdown {}".format(pct(self.vol_ann), pct(self.max_drawdown)),
            "Change 5 bars {} | 20 bars {}".format(pct(self.chg_5), pct(self.chg_20)),
            "Range 52: {} - {} | avg quote volume {:.0f}".format(f(self.low_52), f(self.high_52), self.avg_quote_volume),
            "Equity {:.2f} | daily PnL {}".format(self.equity, pct(self.daily_pnl_pct)),
            "Positions: long {:.6f} / short {:.6f} -> net {:+.6f}, gross {:.6f}{}".format(
                self.long_size, self.short_size, self.net_size, self.gross_size,
                "  (hedge mode: both legs can be open at once)" if self.hedge_mode else ""),
            "Funding {} every {}h".format(
                "n/a" if self.funding_rate is None else "{:+.4%}".format(self.funding_rate),
                self.funding_interval_h),
        ]
        if self.events:
            lines.append("Recent events:")
            for e in self.events:
                lines.append("  [{}] {} {}".format(e.dt, e.kind, e.text[:160]))
        else:
            lines.append("Recent events: none supplied")
        return "\n".join(lines)


@dataclass(frozen=True)
class Proposal:
    """What a model is allowed to say. Nothing outside this shape reaches the gates."""
    decision: str                      # "long" | "short" | "no_trade"
    entry: Optional[float] = None
    stop: Optional[float] = None
    target: Optional[float] = None
    p_win: Optional[float] = None
    thesis: str = ""
    edge: str = ""
    other_side: str = ""
    invalidation: str = ""
    unpaid_risks: tuple[str, ...] = ()
    paid_risks: tuple[str, ...] = ()
    horizon_bars: Optional[float] = None
    confidence: str = "medium"
    model: str = ""
    raw: dict = field(default_factory=dict, compare=False)

    @classmethod
    def no_trade(cls, reason: str = "", model: str = "") -> "Proposal":
        return cls(decision="no_trade", thesis=reason, model=model)


@dataclass(frozen=True)
class GateResult:
    gate: str
    status: str        # "pass" | "cut" | "fail" | "skip"
    detail: str


@dataclass(frozen=True)
class Decision:
    """The module's output. Formatting lives in report.py; execution belongs to the caller."""
    symbol: str
    ts_ms: int
    verdict: str                       # "GO" | "GO_SMALLER" | "NO-GO"
    direction: str                     # "long" | "short" | "none"
    entry: Optional[float]
    stop: Optional[float]
    target_1: Optional[float]
    target_2: Optional[float]
    quantity: Optional[float]
    notional: Optional[float]
    reward_risk: Optional[float]
    size_factor: float
    gates: tuple[GateResult, ...]
    proposal: Optional[Proposal]
    critique: Optional[str]
    facts: FactSheet
    model: str
    latency_ms: int
    journal_id: str = ""

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "ts_utc": _iso(self.ts_ms),
            "verdict": self.verdict,
            "direction": self.direction,
            "entry": self.entry, "stop": self.stop,
            "target_1": self.target_1, "target_2": self.target_2,
            "quantity": self.quantity, "notional": self.notional,
            "reward_risk": self.reward_risk, "size_factor": self.size_factor,
            "gates": [asdict(g) for g in self.gates],
            "proposal": asdict(self.proposal) if self.proposal else None,
            "critique": self.critique,
            "facts": self.facts.to_dict(),
            "model": self.model, "latency_ms": self.latency_ms,
            "journal_id": self.journal_id,
        }