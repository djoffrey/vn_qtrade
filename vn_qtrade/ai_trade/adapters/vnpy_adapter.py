"""vnpy adapter: the only file in this package that knows vnpy exists.

Everything else speaks Bar / MarketSnapshot / Decision. This module translates:

    vnpy TickData + ContractData  ->  MarketSnapshot
    ai_trade Decision             ->  order arguments for CryptoEngineBase

Why an adapter and not an engine: vnpy's EventEngine processes every handler on ONE thread
(packages/vnpy/event/engine.py: _run -> _process -> [handler(event) for handler in ...]).
A model call inside a handler freezes market data, order reports and position updates for
the duration of the call. The strategy thread, by contrast, is a plain WorkingThread and is
safe to block. So the desk is called from the strategy, not from an event handler.

Nothing here imports ai_trade into vnpy and nothing here is imported by the core.
"""
from __future__ import annotations

from typing import Optional

from ..contracts import Bar, Event, MarketSnapshot, Position


def _interval_seconds(frequency: str) -> int:
    table = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200,
             "4h": 14400, "6h": 21600, "1d": 86400, "1w": 604800}
    f = (frequency or "1h").lower()
    if f in table:
        return table[f]
    if f.endswith("m") and f[:-1].isdigit():
        return int(f[:-1]) * 60
    if f.endswith("h") and f[:-1].isdigit():
        return int(f[:-1]) * 3600
    if f.endswith("d") and f[:-1].isdigit():
        return int(f[:-1]) * 86400
    raise ValueError("unknown vnpy interval {!r}".format(frequency))


def bars_from_dataframe(df) -> tuple:
    """Engine.get_kline() returns a DataFrame indexed by datetime with o/h/l/c/v columns.

    The index is the bar OPEN time. vnpy and OKX both give us the still-forming last bar, so
    it is passed through unchanged: MarketSnapshot.closed_bars drops it.
    """
    if df is None or len(df) == 0:
        return ()
    out = []
    cols = {c.lower(): c for c in df.columns}
    for ts, row in df.iterrows():
        ms = int(ts.timestamp() * 1000) if hasattr(ts, "timestamp") else int(ts)
        o = float(row[cols["open"]])
        h = float(row[cols["high"]])
        l = float(row[cols["low"]])
        c = float(row[cols["close"]])
        v = float(row[cols["volume"]]) if "volume" in cols else 0.0
        out.append(Bar(ms, o, h, l, c, v, v * c))   # quote volume approximated from close
    return tuple(out)


def snapshot_from_engine(engine, vt_symbol: str, interval: str = "1h",
                         equity: Optional[float] = None,
                         funding_rate: Optional[float] = None,
                         funding_interval_h: float = 8.0,
                         events: tuple = (), now_ms: int = 0,
                         hedge_mode: bool = True) -> MarketSnapshot:
    """Build a MarketSnapshot from a CryptoEngineBase and its ccxt kline helper.

    Contract precision is read from the engine so the min-size and min-notional rules have
    something real to check against. A missing contract is not fatal: the rules then skip
    the venue-precision checks instead of inventing a default that could pass.

    `hedge_mode` describes the ACCOUNT (OKX/Binance dual-side position mode), not the
    venue's capability, so the caller passes it: the engine cannot read it off a contract.
    """
    import time as _time

    df = engine.get_kline(vt_symbol, frequency=interval, as_df=True)
    if df is None or len(df) == 0:
        raise ValueError("no kline data for {} {}: refusing to decide on an empty series".format(
                         vt_symbol, interval))
    bars = bars_from_dataframe(df)

    contract = None
    try:
        contract = engine.get_contract(vt_symbol)
    except Exception:
        contract = None

    tick = None
    try:
        tick = engine.get_tick(vt_symbol)
    except Exception:
        tick = None

    # Hedge mode: collect EVERY leg, not the first one. A one-way account still reports
    # one position here; a dual-side account reports the long and the short separately,
    # and collapsing them to "the first match" would silently understate gross exposure.
    positions = []
    try:
        for p in engine.get_all_positions():
            if getattr(p, "vt_symbol", None) != vt_symbol or not getattr(p, "volume", 0):
                continue
            side = str(getattr(getattr(p, "direction", None), "value", p.direction)).lower()
            if side not in ("long", "short"):
                continue
            positions.append(Position(
                side=side,
                size=float(p.volume),
                entry=float(getattr(p, "price", 0) or 0) or None,
            ))
    except Exception:
        pass

    if equity is None:
        try:
            accts = engine.get_all_accounts()
            equity = float(accts[0].balance) if accts else None
        except Exception:
            equity = None

    return MarketSnapshot(
        symbol=vt_symbol,
        interval_s=_interval_seconds(interval),
        bars=bars,
        events=tuple(events),
        equity=float(equity) if equity else 10_000.0,
        positions=tuple(positions),
        hedge_mode=bool(hedge_mode),
        funding_rate=funding_rate,
        funding_interval_h=funding_interval_h,
        min_size=float(getattr(contract, "min_volume", 0) or 0) if contract else 0.0,
        min_notional=0.0,
        lot=float(getattr(contract, "min_volume", 0) or 0) if contract else 0.0,
        tick=float(getattr(contract, "price_tick", 0) or 0) if contract else 0.0,
        now_ms=now_ms or int(_time.time() * 1000),
    )


def order_args(decision, vt_symbol: str) -> Optional[dict]:
    """Translate a Decision into arguments for buy/sell/short/cover. None means do nothing.

    A GO_SMALLER decision is still a GO: the size factor has already been applied to
    `quantity` inside the gate chain, so the caller does not multiply again.
    """
    if decision.verdict not in ("GO", "GO_SMALLER"):
        return None
    if not decision.quantity or not decision.entry:
        return None
    return {
        "vt_symbol": vt_symbol,
        "price": float(decision.entry),
        "volume": float(decision.quantity),
        "direction": decision.direction,
        "verdict": decision.verdict,
        "stop": decision.stop,
        "target_1": decision.target_1,
        "target_2": decision.target_2,
    }


def sync_sltp(engine, vt_symbol: str, decision, offset: float = 0.0) -> None:
    """Hand the stop and target to the engine's own SL/TP machinery.

    OKXEngine already runs a stop-loss / take-profit worker over sltp_cfg. Rather than
    duplicating that, the adapter writes the validated levels into it. The numbers come from
    the gate chain, not from the model, so the exchange-side protection agrees with the
    Python-side risk calculation.
    """
    if decision.verdict not in ("GO", "GO_SMALLER") or not decision.stop or not decision.entry:
        return
    try:
        sl_pct = (decision.stop / decision.entry - 1) * 100
        tp_pct = (decision.target_1 / decision.entry - 1) * 100 if decision.target_1 else None
        cfg = engine.sltp_cfg.setdefault(vt_symbol, {})
        cfg["stoploss"] = round(sl_pct, 4)
        if tp_pct is not None:
            cfg["takeprofit"] = round(tp_pct, 4)
    except Exception:
        pass