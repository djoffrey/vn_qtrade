"""Adapter tests. No vnpy installed: the adapter is exercised with stand-in objects.

That is the point of the adapter boundary. If these tests needed vnpy they would also need
a gateway, an account and a live connection, which is exactly what makes AI paths untested
in most trading repos.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from vn_qtrade.ai_trade.adapters import bars_from_dataframe, order_args, snapshot_from_engine
from vn_qtrade.ai_trade.contracts import Decision


class FakeFrame:
    """Minimal stand-in for a pandas DataFrame with a DatetimeIndex."""

    def __init__(self, rows):
        self._rows = rows
        self.columns = ["open", "high", "low", "close", "volume"]

    def __len__(self):
        return len(self._rows)

    def iterrows(self):
        for ts, row in self._rows:
            yield ts, dict(zip(self.columns, row))


class FakeContract:
    min_volume = 0.001
    price_tick = 0.1


class FakePosition:
    def __init__(self, vt_symbol, side, volume, price):
        self.vt_symbol = vt_symbol
        self.direction = type("D", (), {"value": side})()
        self.volume = volume
        self.price = price


class FakeAccount:
    balance = 25_000.0


class FakeEngine:
    def __init__(self, df, contract=True, position=None, tick=True):
        self._df = df
        self._contract = FakeContract() if contract else None
        self._position = position
        self._tick = object() if tick else None

    def get_kline(self, vt_symbol, frequency="1h", as_df=True):
        return self._df

    def get_contract(self, vt_symbol):
        return self._contract

    def get_tick(self, vt_symbol):
        return self._tick

    def get_all_positions(self):
        if getattr(self, "_positions", None) is not None:
            return list(self._positions)
        return [self._position] if self._position else []

    def get_all_accounts(self):
        return [FakeAccount()]


def frame(n=300, interval_s=3600, start_price=60_000.0):
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    px = start_price
    for i in range(n):
        px *= 1.0002
        rows.append((t0 + timedelta(seconds=i * interval_s),
                     [px, px * 1.002, px * 0.998, px, 100.0]))
    return FakeFrame(rows)


def decision(**kw):
    base = dict(symbol="BTCUSDT", ts_ms=1_700_000_000_000, verdict="GO", direction="long",
                entry=60_000.0, stop=58_800.0, target_1=61_200.0, target_2=63_000.0,
                quantity=0.05, notional=3_000.0, reward_risk=2.0, size_factor=1.0,
                gates=(), proposal=None, critique=None, facts=None, model="test", latency_ms=10)
    base.update(kw)
    return Decision(**base)


# ---------------- bars ----------------

def test_dataframe_becomes_bars():
    bars = bars_from_dataframe(frame(10))
    assert len(bars) == 10
    assert bars[0].c > 0 and bars[-1].c > bars[0].c
    assert bars[1].ts - bars[0].ts == 3_600_000


def test_empty_dataframe_gives_no_bars():
    assert bars_from_dataframe(FakeFrame([])) == ()
    assert bars_from_dataframe(None) == ()


def test_interval_parsing():
    from vn_qtrade.ai_trade.adapters.vnpy_adapter import _interval_seconds
    assert _interval_seconds("1h") == 3600
    assert _interval_seconds("15m") == 900
    assert _interval_seconds("4h") == 14400
    assert _interval_seconds("1d") == 86400
    with pytest.raises(ValueError):
        _interval_seconds("7x")


# ---------------- snapshot ----------------

def test_snapshot_from_engine_reads_contract_and_account():
    e = FakeEngine(frame(300))
    s = snapshot_from_engine(e, "BTC-USDT-SWAP.OKX", interval="1h")
    assert s.symbol == "BTC-USDT-SWAP.OKX"
    assert s.interval_s == 3600
    assert len(s.bars) == 300
    assert s.equity == 25_000.0
    assert s.min_size == 0.001 and s.tick == 0.1


def test_snapshot_survives_a_missing_contract():
    e = FakeEngine(frame(300), contract=False)
    s = snapshot_from_engine(e, "BTCUSDT")
    assert s.min_size == 0.0 and s.tick == 0.0


def test_snapshot_reads_an_open_position():
    pos = FakePosition("BTCUSDT", "long", 0.3, 59_000.0)
    s = snapshot_from_engine(FakeEngine(frame(300), position=pos), "BTCUSDT")
    assert s.long_size == 0.3 and s.short_size == 0.0
    assert s.net_size == 0.3 and s.gross_size == 0.3
    assert s.leg("long").entry == 59_000.0


def test_snapshot_reads_both_legs_in_hedge_mode():
    """Dual-side: the adapter must not collapse the book to the first position it sees."""
    e = FakeEngine(frame(300), position=FakePosition("BTCUSDT", "long", 1.0, 59_000.0))
    e._positions = [FakePosition("BTCUSDT", "long", 1.0, 59_000.0),
                    FakePosition("BTCUSDT", "short", 0.8, 60_000.0)]
    s = snapshot_from_engine(e, "BTCUSDT", hedge_mode=True)
    assert s.long_size == 1.0 and s.short_size == 0.8
    assert s.net_size == pytest.approx(0.2)
    assert s.gross_size == pytest.approx(1.8)


def test_snapshot_ignores_other_symbols_and_flat_legs():
    e = FakeEngine(frame(300), position=FakePosition("BTCUSDT", "long", 1.0, 59_000.0))
    e._positions = [FakePosition("BTCUSDT", "long", 1.0, 59_000.0),
                    FakePosition("ETHUSDT", "short", 5.0, 3_000.0),
                    FakePosition("BTCUSDT", "short", 0.0, 0.0)]
    s = snapshot_from_engine(e, "BTCUSDT")
    assert s.long_size == 1.0 and s.short_size == 0.0


def test_snapshot_refuses_an_empty_series():
    with pytest.raises(ValueError):
        snapshot_from_engine(FakeEngine(FakeFrame([])), "BTCUSDT")


# ---------------- order translation ----------------

def test_go_becomes_order_args():
    o = order_args(decision(), "BTCUSDT")
    assert o["volume"] == 0.05
    assert o["price"] == 60_000.0
    assert o["stop"] == 58_800.0


def test_go_smaller_is_still_an_order():
    o = order_args(decision(verdict="GO_SMALLER", size_factor=0.5, quantity=0.025), "BTCUSDT")
    assert o is not None
    assert o["volume"] == 0.025, "size factor is already applied; do not multiply again"


def test_no_go_produces_no_order():
    assert order_args(decision(verdict="NO-GO", direction="none", quantity=None), "BTCUSDT") is None


def test_zero_quantity_produces_no_order():
    assert order_args(decision(quantity=0.0), "BTCUSDT") is None


def test_sync_sltp_writes_percentage_levels():
    from vn_qtrade.ai_trade.adapters import sync_sltp

    class E:
        sltp_cfg = {}

    e = E()
    sync_sltp(e, "BTCUSDT", decision())
    assert e.sltp_cfg["BTCUSDT"]["stoploss"] == pytest.approx(-2.0, abs=1e-6)
    assert e.sltp_cfg["BTCUSDT"]["takeprofit"] == pytest.approx(2.0, abs=1e-6)


def test_sync_sltp_ignores_a_refused_decision():
    from vn_qtrade.ai_trade.adapters import sync_sltp

    class E:
        sltp_cfg = {}

    e = E()
    sync_sltp(e, "BTCUSDT", decision(verdict="NO-GO"))
    assert "BTCUSDT" not in e.sltp_cfg