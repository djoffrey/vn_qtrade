"""
Test suite for vn_qtrade.okx_engine.OKXEngine.

All exchange interaction goes through ``MockOKX`` (see conftest.py), which
emulates the ccxt >= 4 implicit-method surface against the current OKX v5
REST specification:

- POST /api/v5/trade/order            (market close via cover_position)
- POST /api/v5/trade/order-algo       (conditional SL/TP + trigger orders)
- GET  /api/v5/trade/orders-algo-pending
- POST /api/v5/trade/cancel-algos     (array body, max 10 per request)
- POST /api/v5/account/set-leverage
- fetch_ohlcv                         (unified OHLCV, ccxt symbol format)

Every request is validated against the documented contract, so parameter
regressions fail loudly. No network access is required.
"""

import ccxt
import pandas as pd
import pytest
from vnpy_evo.event import Event
from vnpy_evo.trader.constant import Direction, Offset, OrderType
from vnpy_evo.trader.event import EVENT_POSITION, EVENT_TICK
from vnpy_evo.trader.object import OrderRequest

# Import from conftest as a top-level module so we share the exact same
# module object pytest loaded (keeps exception classes identical).
from conftest import (
    GatewayStub,
    MockOKXBadRequest,
    make_contract,
    make_position,
    make_tick,
    put_tick,
    wait_until,
)
from vn_qtrade.ai_trade.base import EVENT_AI_SIGNAL, SignalData
from vn_qtrade.okx_engine import OKXEngine

BTC = "BTC-USDT-SWAP.OKX"
ETH = "ETH-USDT-SWAP.OKX"


def ai_signal(vt_symbol: str, direction: Direction, price=50000.0, volume=1.0):
    return SignalData(
        vt_symbol=vt_symbol,
        direction=direction,
        price=price,
        volume=volume,
        rationale="unit-test signal",
    )


# ---------------------------------------------------------------------------
# ccxt client wiring (init_ccxt)
# ---------------------------------------------------------------------------
class TestInitCCXT:
    def test_credentials_and_rate_limit_wiring(self, contracts):
        main = __import__("unittest").mock.MagicMock(name="MainEngine")
        main.gateways = {"OKX": GatewayStub()}
        main.get_contract.side_effect = lambda s, use_df=False: contracts.get(s)

        from vnpy_evo.event import EventEngine

        engine = OKXEngine(main, EventEngine(), terminal=False)
        assert isinstance(engine.ccxt, ccxt.okx)
        assert engine.ccxt.apiKey == "test-api-key"
        assert engine.ccxt.secret == "test-secret"
        assert engine.ccxt.password == "test-passphrase"
        # documented default in init_ccxt config dict
        assert engine.ccxt.enableRateLimit is True

    def test_proxy_wiring(self, contracts):
        from unittest.mock import MagicMock

        from vnpy_evo.event import EventEngine

        main = MagicMock(name="MainEngine")
        gateway = GatewayStub()
        gateway.proxy_host = "127.0.0.1"
        gateway.proxy_port = "7890"
        main.gateways = {"OKX": gateway}
        main.get_contract.side_effect = lambda s, use_df=False: contracts.get(s)

        engine = OKXEngine(main, EventEngine(), terminal=False)
        proxies = engine.ccxt.proxies
        assert "127.0.0.1:7890" in proxies["http"]
        assert "127.0.0.1:7890" in proxies["https"]

    def test_no_gateway_leaves_ccxt_unset(self):
        from unittest.mock import MagicMock

        from vnpy_evo.event import EventEngine

        main = MagicMock(name="MainEngine")
        main.gateways = {}
        engine = OKXEngine(main, EventEngine(), terminal=False)
        assert engine.ccxt is None


# ---------------------------------------------------------------------------
# POST /api/v5/account/set-leverage
# ---------------------------------------------------------------------------
class TestSetLeverage:
    def test_set_lever_sends_documented_params(self, okx_engine, mock_ccxt):
        result = okx_engine.set_lever(BTC, 10)

        call = mock_ccxt.last_call("private_post_account_set_leverage")
        assert call == {
            "instId": "BTC-USDT-SWAP",
            "mgnMode": "cross",
            "lever": 10,
        }
        assert result["code"] == "0"

    def test_set_lever_unknown_instrument(self, okx_engine, mock_ccxt):
        result = okx_engine.set_lever("INVALID.OKX", 10)
        assert result is None
        assert mock_ccxt.calls_of("private_post_account_set_leverage") == []

    def test_set_lever_api_failure_returns_none(self, okx_engine, mock_ccxt):
        mock_ccxt.fail_next_call(ccxt.ExchangeError("boom"))
        assert okx_engine.set_lever(BTC, 20) is None


# ---------------------------------------------------------------------------
# POST /api/v5/trade/order-algo with ordType=conditional (SL / TP)
# ---------------------------------------------------------------------------
class TestConditionalAlgoOrders:
    def test_trigger_sl_sell_closes_long(self, okx_engine, mock_ccxt):
        result = okx_engine.trigger_sl(
            vt_symbol=BTC, side="sell", price=49000.0, volume=1
        )

        # slOrdPx=-1 => execute stop-loss at market price (v5 spec)
        assert mock_ccxt.last_call("private_post_trade_order_algo") == {
            "instId": "BTC-USDT-SWAP",
            "tdMode": "cross",
            "side": "sell",
            "posSide": "long",
            "ordType": "conditional",
            "slTriggerPx": 49000.0,
            "sz": "1",
            "slOrdPx": -1,
        }
        assert result["code"] == "0"
        # the algo order must now sit on the exchange book
        assert any(
            a.ordType == "conditional" and a.slTriggerPx == "49000.0"
            for a in mock_ccxt.pending_algos.values()
        )

    def test_trigger_sl_buy_closes_short(self, okx_engine, mock_ccxt):
        okx_engine.trigger_sl(vt_symbol=BTC, side="buy", price=52000.0, volume=2)
        params = mock_ccxt.last_call("private_post_trade_order_algo")
        assert params["side"] == "buy"
        assert params["posSide"] == "short"
        assert params["slTriggerPx"] == 52000.0
        assert params["sz"] == "2"

    def test_trigger_tp_buy_closes_short_at_market(self, okx_engine, mock_ccxt):
        result = okx_engine.trigger_tp(
            vt_symbol=BTC, side="buy", price=51000.0, volume=1
        )

        # tpOrdPx=-1 => execute take-profit at market price (v5 spec)
        assert mock_ccxt.last_call("private_post_trade_order_algo") == {
            "instId": "BTC-USDT-SWAP",
            "tdMode": "cross",
            "side": "buy",
            "posSide": "short",
            "ordType": "conditional",
            "tpTriggerPx": 51000.0,
            "sz": "1",
            "tpOrdPx": -1,
        }
        assert result["code"] == "0"

    def test_conditional_sz_is_string_per_v5_spec(self, okx_engine, mock_ccxt):
        okx_engine.trigger_sl(BTC, "sell", 49000.0, volume=3.7)
        params = mock_ccxt.last_call("private_post_trade_order_algo")
        assert isinstance(params["sz"], str)

    def test_invalid_symbol_sends_nothing(self, okx_engine, mock_ccxt):
        assert okx_engine.trigger_sl("INVALID.OKX", "sell", 1.0, 1) is None
        assert okx_engine.trigger_tp("INVALID.OKX", "sell", 1.0, 1) is None
        assert mock_ccxt.calls_of("private_post_trade_order_algo") == []

    def test_api_failure_swallowed_and_logged(self, okx_engine, mock_ccxt):
        mock_ccxt.fail_next_call(ccxt.ExchangeError("algo rejected"))
        assert okx_engine.trigger_sl(BTC, "sell", 49000.0, 1) is None


# ---------------------------------------------------------------------------
# POST /api/v5/trade/order-algo with ordType=trigger (+ pending query)
# ---------------------------------------------------------------------------
class TestTriggerOrders:
    def test_send_trigger_order_documented_params(self, okx_engine, mock_ccxt):
        result = okx_engine.send_trigger_order(
            vt_symbol=BTC, side="sell", posSide="long",
            price=48000.0, volume="1",
        )

        # triggerPx required for ordType=trigger; orderPx=-1 => market
        assert mock_ccxt.last_call("private_post_trade_order_algo") == {
            "instId": "BTC-USDT-SWAP",
            "tdMode": "cross",
            "side": "sell",
            "posSide": "long",
            "ordType": "trigger",
            "triggerPx": 48000.0,
            "sz": "1",
            "orderPx": -1,
        }
        assert result["code"] == "0"

    def test_send_trigger_order_without_trigger_price_rejected_by_contract(
        self, okx_engine
    ):
        # MockOKX enforces the v5 rule that trigger orders need triggerPx;
        # the engine always supplies it, so this guards regressions indirectly.
        with pytest.raises(MockOKXBadRequest):
            okx_engine.ccxt.private_post_trade_order_algo(
                params={"instId": "BTC-USDT-SWAP", "tdMode": "cross",
                        "side": "sell", "posSide": "long", "ordType": "trigger",
                        "sz": "1"}  # triggerPx deliberately omitted
            )

    def test_send_trigger_order_invalid_symbol(self, okx_engine, mock_ccxt):
        result = okx_engine.send_trigger_order(
            "INVALID.OKX", "buy", "long", 49000.0, 1
        )
        assert result is None
        assert mock_ccxt.calls_of("private_post_trade_order_algo") == []

    def test_get_trigger_orders_for_symbol(self, okx_engine, mock_ccxt):
        mock_ccxt.add_pending_algo("algo_1")

        result = okx_engine.get_trigger_orders(BTC)

        assert mock_ccxt.last_call("private_get_trade_orders_algo_pending") == {
            "instId": "BTC-USDT-SWAP",
            "ordType": "trigger",
        }
        assert result["code"] == "0"
        assert len(result["data"]) == 1
        assert result["data"][0]["algoId"] == "algo_1"

    def test_get_trigger_orders_all_symbols(self, okx_engine, mock_ccxt):
        mock_ccxt.add_pending_algo("a1", instId="BTC-USDT-SWAP")
        mock_ccxt.add_pending_algo("a2", instId="ETH-USDT-SWAP")

        result = okx_engine.get_trigger_orders()

        assert mock_ccxt.last_call("private_get_trade_orders_algo_pending") == {
            "ordType": "trigger",
        }
        assert len(result["data"]) == 2

    def test_get_trigger_orders_custom_ordtype(self, okx_engine, mock_ccxt):
        okx_engine.get_trigger_orders(ETH, ordType="conditional")
        assert mock_ccxt.last_call("private_get_trade_orders_algo_pending") == {
            "instId": "ETH-USDT-SWAP",
            "ordType": "conditional",
        }

    def test_get_trigger_orders_invalid_symbol_returns_empty(self, okx_engine, mock_ccxt):
        assert okx_engine.get_trigger_orders("INVALID.OKX") == {"data": []}
        assert mock_ccxt.calls_of("private_get_trade_orders_algo_pending") == []

    def test_get_trigger_orders_api_error_returns_empty(self, okx_engine, mock_ccxt):
        mock_ccxt.fail_next_call(ccxt.ExchangeError("timeout"))
        assert okx_engine.get_trigger_orders() == {"data": []}


# ---------------------------------------------------------------------------
# POST /api/v5/trade/cancel-algos (array body, max 10 items per docs)
# ---------------------------------------------------------------------------
class TestCancelTriggerOrders:
    def test_cancel_passes_array_body(self, okx_engine, mock_ccxt):
        order_ids = [{"algoId": "123", "instId": "BTC-USDT-SWAP"}]

        result = okx_engine.cancel_trigger_orders(order_ids)

        assert mock_ccxt.last_call("private_post_trade_cancel_algos") == order_ids
        assert result["code"] == "0"

    def test_cancel_all_filters_by_symbol_and_side_all(self, okx_engine, mock_ccxt):
        mock_ccxt.add_pending_algo("btc_l", posSide="long")
        mock_ccxt.add_pending_algo("btc_s", posSide="short")
        eth_algo = mock_ccxt.add_pending_algo("eth_l", instId="ETH-USDT-SWAP")

        okx_engine.cancel_all_trigger_orders(BTC, side="all")

        assert "btc_l" not in mock_ccxt.pending_algos
        assert "btc_s" not in mock_ccxt.pending_algos
        assert eth_algo.algoId in mock_ccxt.pending_algos  # other symbol untouched

    def test_cancel_all_only_long_side(self, okx_engine, mock_ccxt):
        mock_ccxt.add_pending_algo("btc_l", posSide="long")
        btc_s = mock_ccxt.add_pending_algo("btc_s", posSide="short")

        okx_engine.cancel_all_trigger_orders(BTC, side="long")

        assert "btc_l" not in mock_ccxt.pending_algos
        assert btc_s.algoId in mock_ccxt.pending_algos

    def test_cancel_all_only_short_side(self, okx_engine, mock_ccxt):
        btc_l = mock_ccxt.add_pending_algo("btc_l", posSide="long")
        mock_ccxt.add_pending_algo("btc_s", posSide="short")

        okx_engine.cancel_all_trigger_orders(BTC, side="short")

        assert btc_l.algoId in mock_ccxt.pending_algos
        assert "btc_s" not in mock_ccxt.pending_algos

    def test_cancel_all_batches_max_ten_per_request(self, okx_engine, mock_ccxt):
        """v5 spec: at most 10 algo orders can be cancelled per request."""
        for i in range(12):  # forces two batches: 10 + 2
            mock_ccxt.add_pending_algo(f"eth_{i}", instId="ETH-USDT-SWAP")

        okx_engine.cancel_all_trigger_orders(ETH, side="all")

        batches = mock_ccxt.calls_of("private_post_trade_cancel_algos")
        assert [len(b) for b in batches] == [10, 2]
        assert mock_ccxt.pending_algos == {}

    def test_cancel_all_without_pending_orders_is_noop(self, okx_engine, mock_ccxt):
        okx_engine.cancel_all_trigger_orders(BTC)
        assert mock_ccxt.calls_of("private_post_trade_cancel_algos") == []


# ---------------------------------------------------------------------------
# POST /api/v5/trade/order (market close)
# ---------------------------------------------------------------------------
class TestCoverPosition:
    def test_cover_long_sells_market(self, okx_engine, mock_ccxt):
        position = make_position(BTC, Direction.LONG, volume=1, price=50000.0)

        result = okx_engine.cover_position(position)

        assert mock_ccxt.last_call("private_post_trade_order") == {
            "instId": "BTC-USDT-SWAP",
            "tdMode": "cross",
            "side": "sell",
            "posSide": "long",
            "ordType": "market",
            "sz": "1",
        }
        assert result["code"] == "0"
        assert len(mock_ccxt.plain_orders) == 1

    def test_cover_short_buys_market(self, okx_engine, mock_ccxt):
        position = make_position(BTC, Direction.SHORT, volume=2, price=49000.0)

        okx_engine.cover_position(position)

        params = mock_ccxt.last_call("private_post_trade_order")
        assert params["side"] == "buy"
        assert params["posSide"] == "short"
        assert params["sz"] == "2"
        assert params["ordType"] == "market"

    def test_cover_fractional_volume_keeps_two_decimals(self, okx_engine, mock_ccxt):
        position = make_position(BTC, Direction.LONG, volume=1.25, price=50000.0)
        okx_engine.cover_position(position)
        assert mock_ccxt.last_call("private_post_trade_order")["sz"] == "1.25"

    def test_cover_unknown_symbol_returns_none(self, okx_engine, mock_ccxt):
        position = make_position("INVALID.OKX", Direction.LONG, 1, 100.0)
        assert okx_engine.cover_position(position) is None
        assert mock_ccxt.plain_orders == []

    def test_cover_api_error_returns_none(self, okx_engine, mock_ccxt):
        mock_ccxt.fail_next_call(ccxt.ExchangeError("insufficient balance"))
        position = make_position(BTC, Direction.LONG, 1, 50000.0)
        assert okx_engine.cover_position(position) is None

    def test_cover_nonzero_code_returns_none(self, okx_engine, mock_ccxt):
        mock_ccxt.stub_next_response({"code": "51119", "msg": "insufficient funds"})
        position = make_position(BTC, Direction.LONG, 1, 50000.0)
        assert okx_engine.cover_position(position) is None


# ---------------------------------------------------------------------------
# SL/TP configuration helpers
# ---------------------------------------------------------------------------
class TestSLTPConfig:
    def test_set_sl_creates_entry_if_missing(self, okx_engine):
        okx_engine.set_sl(BTC, -0.5)
        assert okx_engine.sltp_cfg[BTC]["stoploss"] == -0.5

    def test_set_tp_creates_entry_if_missing(self, okx_engine):
        okx_engine.set_tp(BTC, 2.0)
        assert okx_engine.sltp_cfg[BTC]["takeprofit"] == 2.0

    def test_set_all_sl_applies_to_every_symbol(self, okx_engine):
        okx_engine.sltp_cfg[BTC] = {"stoploss": -0.3}
        okx_engine.sltp_cfg[ETH] = {"stoploss": -0.2}

        okx_engine.set_all_sl(-0.5)

        assert okx_engine.sltp_cfg[BTC]["stoploss"] == -0.5
        assert okx_engine.sltp_cfg[ETH]["stoploss"] == -0.5

    def test_set_all_tp_applies_to_every_symbol(self, okx_engine):
        okx_engine.sltp_cfg[BTC] = {"takeprofit": 1.0}
        okx_engine.sltp_cfg[ETH] = {"takeprofit": 2.0}

        okx_engine.set_all_tp(3.0)

        assert okx_engine.sltp_cfg[BTC]["takeprofit"] == 3.0
        assert okx_engine.sltp_cfg[ETH]["takeprofit"] == 3.0

    def test_adjust_tp_single_uses_abs_stoploss_times_multiplier(self, okx_engine):
        okx_engine.sltp_cfg[BTC] = {"stoploss": -0.5, "takeprofit": 99.0}

        okx_engine.adjust_tp(vt_symbol=BTC, mul=2.0)

        assert okx_engine.sltp_cfg[BTC]["takeprofit"] == 1.0

    def test_adjust_tp_all_symbols(self, okx_engine):
        okx_engine.sltp_cfg[BTC] = {"stoploss": -0.3, "takeprofit": 9.0}
        okx_engine.sltp_cfg[ETH] = {"stoploss": -0.5, "takeprofit": 9.0}

        okx_engine.adjust_tp(mul=1.5)

        assert okx_engine.sltp_cfg[BTC]["takeprofit"] == pytest.approx(0.45)
        assert okx_engine.sltp_cfg[ETH]["takeprofit"] == pytest.approx(0.75)

    def test_adjust_tp_unknown_symbol_is_noop(self, okx_engine):
        okx_engine.adjust_tp(vt_symbol="MISSING.OKX", mul=1.5)  # must not raise


# ---------------------------------------------------------------------------
# Trigger-trigger orders (TTO): local two-stage triggers evaluated on ticks
# ---------------------------------------------------------------------------
class TestTriggerTriggerOrders:
    def _seed_tick(self, okx_engine, price=50000.0):
        tick = make_tick(BTC, last_price=price)
        put_tick(okx_engine, tick)
        return tick

    def test_tto_alias(self, okx_engine):
        self._seed_tick(okx_engine)
        okx_engine.tto(BTC, "buy", trigPx1=49000.0, trigPx2=48800.0, volume=1)
        assert BTC in okx_engine.trigger_trigger_orders

    def test_set_tto_buy_below_last_price(self, okx_engine):
        self._seed_tick(okx_engine, price=50000.0)

        okx_engine.set_trigger_trigger_order(
            BTC, side="buy", trigPx1=49000.0, trigPx2=48800.0, volume=1
        )

        ttos = okx_engine.trigger_trigger_orders[BTC]
        assert len(ttos) == 1
        assert ttos[0]["trigPx1"] == 49000.0
        assert ttos[0]["trigPx2"] == 48800.0

    def test_set_tto_buy_above_price_is_rejected(self, okx_engine):
        self._seed_tick(okx_engine, price=48000.0)  # below trigPx1 -> invalid for buy

        okx_engine.set_trigger_trigger_order(
            BTC, side="buy", trigPx1=49000.0, trigPx2=48800.0, volume=1
        )

        assert BTC not in okx_engine.trigger_trigger_orders

    def test_set_tto_sell_below_price_is_rejected(self, okx_engine):
        self._seed_tick(okx_engine, price=48000.0)  # trigPx1 must be above for sell

        okx_engine.set_trigger_trigger_order(
            BTC, side="sell", trigPx1=47000.0, trigPx2=47200.0, volume=1
        )

        assert BTC not in okx_engine.trigger_trigger_orders

    def test_set_tto_without_tick_data_is_rejected(self, okx_engine):
        okx_engine.set_trigger_trigger_order(
            BTC, side="buy", trigPx1=49000.0, trigPx2=48800.0, volume=1
        )
        assert BTC not in okx_engine.trigger_trigger_orders

    def test_clean_others_replaces_existing_ttos(self, okx_engine):
        self._seed_tick(okx_engine)
        okx_engine.set_trigger_trigger_order(BTC, "buy", 49000.0, 48800.0, 1)

        okx_engine.set_trigger_trigger_order(
            BTC, "sell", 51000.0, 51200.0, 1, clean_others=True
        )

        ttos = okx_engine.trigger_trigger_orders[BTC]
        assert len(ttos) == 1
        assert ttos[0]["side"] == "sell"

    def test_cleanup_clears_everything(self, okx_engine):
        self._seed_tick(okx_engine)
        okx_engine.set_trigger_trigger_order(BTC, "buy", 49000.0, 48800.0, 1)

        okx_engine.cleanup_ttos()

        assert okx_engine.trigger_trigger_orders == {}

    def test_buy_tto_fires_when_tick_crosses_below(self, okx_engine, mock_ccxt):
        self._seed_tick(okx_engine, price=50000.0)
        okx_engine.set_trigger_trigger_order(BTC, "buy", 49000.0, 48800.0, 1)

        crossing = make_tick(BTC, last_price=48900.0)
        put_tick(okx_engine, crossing)

        params = mock_ccxt.last_call("private_post_trade_order_algo")
        assert params["ordType"] == "trigger"
        assert params["side"] == "buy"
        assert params["posSide"] == "long"
        assert params["triggerPx"] == 48800.0
        # fired TTOs are consumed
        assert BTC not in okx_engine.trigger_trigger_orders

    def test_sell_tto_fires_when_tick_crosses_above(self, okx_engine, mock_ccxt):
        self._seed_tick(okx_engine, price=50000.0)
        okx_engine.set_trigger_trigger_order(BTC, "sell", 51000.0, 51200.0, 2)

        put_tick(okx_engine, make_tick(BTC, last_price=51050.0))

        params = mock_ccxt.last_call("private_post_trade_order_algo")
        assert params["side"] == "sell"
        assert params["posSide"] == "short"
        assert params["triggerPx"] == 51200.0
        assert BTC not in okx_engine.trigger_trigger_orders

    def test_failed_dispatch_keeps_tto_for_retry(self, okx_engine, mock_ccxt):
        self._seed_tick(okx_engine, price=50000.0)
        okx_engine.set_trigger_trigger_order(BTC, "buy", 49000.0, 48800.0, 1)
        mock_ccxt.fail_next_call(ccxt.ExchangeError("rate limited"))

        put_tick(okx_engine, make_tick(BTC, last_price=48900.0))

        # still queued for the next tick
        assert len(okx_engine.trigger_trigger_orders[BTC]) == 1


# ---------------------------------------------------------------------------
# Tick / position event plumbing
# ---------------------------------------------------------------------------
class TestEventPlumbing:
    def test_tick_event_updates_last_tick(self, okx_engine):
        tick = make_tick(BTC, last_price=51000.0)

        okx_engine.process_tick_event(Event(EVENT_TICK, tick))

        with okx_engine._lock:
            assert okx_engine.last_tick[BTC] is tick

    def test_pause_resume_guards_sltp_processing(self, okx_engine):
        assert okx_engine._pause is False

        okx_engine.pause()
        assert okx_engine._pause is True

        okx_engine.resume()
        assert okx_engine._pause is False

    def test_position_event_updates_state_and_drains_worker(self, okx_engine):
        pos = make_position(BTC, Direction.LONG, 1, 50000.0)

        okx_engine.process_position_event(Event(EVENT_POSITION, pos))

        assert wait_until(lambda: okx_engine._sltp_queue.unfinished_tasks == 0)
        with okx_engine._lock:
            assert okx_engine.last_position[BTC] is pos

    def test_paused_engine_skips_sltp_queue(self, okx_engine):
        okx_engine.pause()
        pos = make_position(BTC, Direction.LONG, 1, 50000.0)

        okx_engine.process_position_event(Event(EVENT_POSITION, pos))

        assert okx_engine._sltp_queue.unfinished_tasks == 0
        with okx_engine._lock:
            assert okx_engine.last_position[BTC] is pos  # state still tracked

    def test_worker_executes_sltp_check_end_to_end(self, okx_engine, mock_ccxt):
        okx_engine.sltp_cfg[BTC] = {"stoploss": -0.35, "takeprofit": None}
        pos = make_position(
            BTC, Direction.LONG, volume=1, price=50000.0, pnl_ratio=-0.40
        )
        with okx_engine._lock:
            okx_engine.last_position[BTC] = pos

        okx_engine._enqueue_sltp_check(pos)
        assert wait_until(lambda: len(mock_ccxt.plain_orders) == 1)


# ---------------------------------------------------------------------------
# check_sl_tp: stop-loss closes immediately, take-profit re-arms trigger
# ---------------------------------------------------------------------------
class TestCheckSLTP:
    @pytest.fixture()
    def armed_long(self, okx_engine):
        # raise the profit cap so pnl_ratio=1.2 stays in the normal TP branch
        okx_engine.max_tp = 2.0
        pos = make_position(
            BTC, Direction.LONG, volume=1, price=50000.0,
            lever=10.0, pnl_ratio=-0.10, liq_price=40000.0,
        )
        with okx_engine._lock:
            okx_engine.last_position[BTC] = pos
        okx_engine.sltp_cfg[BTC] = {"stoploss": -0.35, "takeprofit": 1.0}
        return pos

    def test_stoploss_breach_closes_position_immediately(
        self, okx_engine, mock_ccxt, armed_long
    ):
        breached = make_position(
            BTC, Direction.LONG, volume=1, price=50000.0,
            lever=10.0, pnl_ratio=-0.40,
        )

        okx_engine.check_sl_tp(breached)

        params = mock_ccxt.last_call("private_post_trade_order")
        assert params["ordType"] == "market"
        assert params["side"] == "sell"      # close long
        assert params["posSide"] == "long"

    def test_within_band_does_nothing(self, okx_engine, mock_ccxt, armed_long):
        okx_engine.check_sl_tp(armed_long)   # pnlRatio -0.10 inside (-0.35, 1.0)
        assert mock_ccxt.calls == []

    def test_zero_volume_returns_false_early(self, okx_engine, mock_ccxt, armed_long):
        flat = make_position(BTC, Direction.LONG, volume=0, price=50000.0)
        assert okx_engine.check_sl_tp(flat) is False
        assert mock_ccxt.calls == []

    def test_take_profit_places_trigger_at_discounted_tick(
        self, okx_engine, mock_ccxt, armed_long
    ):
        put_tick(okx_engine, make_tick(BTC, last_price=55000.0))
        winner = make_position(
            BTC, Direction.LONG, volume=1, price=50000.0,
            lever=10.0, pnl_ratio=1.2,
        )

        okx_engine.check_sl_tp(winner)

        # LONG TP: tick * (1 - offset/lever) = 55000 * (1 - 0.1/10) = 54450
        params = mock_ccxt.last_call("private_post_trade_order_algo")
        assert params["ordType"] == "trigger"
        assert params["side"] == "sell"
        assert params["posSide"] == "long"
        assert params["triggerPx"] == pytest.approx(54450.0)

    def test_take_profit_cancels_stale_tp_first(self, okx_engine, mock_ccxt, armed_long):
        stale = mock_ccxt.add_pending_algo("stale_tp", posSide="long")
        put_tick(okx_engine, make_tick(BTC, last_price=55000.0))
        winner = make_position(
            BTC, Direction.LONG, volume=1, price=50000.0,
            lever=10.0, pnl_ratio=1.2,
        )

        okx_engine.check_sl_tp(winner)

        assert stale.algoId not in mock_ccxt.pending_algos
        assert mock_ccxt.calls_of("private_post_trade_cancel_algos")

    def test_take_profit_over_max_tp_caps_trigger(
        self, okx_engine, mock_ccxt, armed_long
    ):
        okx_engine.max_tp = 1.0  # restore documented default for the cap branch
        put_tick(okx_engine, make_tick(BTC, last_price=60000.0))
        mooning = make_position(
            BTC, Direction.LONG, volume=1, price=50000.0,
            lever=10.0, pnl_ratio=5.0,          # > max_tp (1.0)
        )

        okx_engine.check_sl_tp(mooning)

        # capped: price * (1 + (max_tp - offset)/lever) = 50000 * 1.09 = 54500
        params = mock_ccxt.last_call("private_post_trade_order_algo")
        assert params["triggerPx"] == pytest.approx(54500.0)

    def test_take_profit_short_side_formulas(
        self, okx_engine, mock_ccxt, armed_long
    ):
        short_cfg_pos = make_position(
            BTC, Direction.SHORT, volume=1, price=50000.0,
            lever=10.0, pnl_ratio=-0.10,
        )
        with okx_engine._lock:
            okx_engine.last_position[BTC] = short_cfg_pos
        okx_engine.sltp_cfg[BTC] = {"stoploss": -0.35, "takeprofit": 1.0}

        put_tick(okx_engine, make_tick(BTC, last_price=45000.0))
        winner = make_position(
            BTC, Direction.SHORT, volume=1, price=50000.0,
            lever=10.0, pnl_ratio=1.2,
        )

        okx_engine.check_sl_tp(winner)

        # SHORT TP: tick * (1 + offset/lever) = 45000 * 1.01 = 45450
        params = mock_ccxt.last_call("private_post_trade_order_algo")
        assert params["side"] == "buy"
        assert params["posSide"] == "short"
        assert params["triggerPx"] == pytest.approx(45450.0)

    def test_take_profit_without_tick_data_is_skipped(
        self, okx_engine, mock_ccxt, armed_long
    ):
        winner = make_position(
            BTC, Direction.LONG, volume=1, price=50000.0,
            lever=10.0, pnl_ratio=1.2,
        )

        okx_engine.check_sl_tp(winner)

        assert mock_ccxt.calls_of("private_post_trade_order_algo") == []
        assert mock_ccxt.calls_of("private_post_trade_cancel_algos") == []


# ---------------------------------------------------------------------------
# AI signal routing (process_ai_signal_event)
# ---------------------------------------------------------------------------
class TestAISignalRouting:
    def _route_and_capture(self, okx_engine, signal):
        captured = []

        original = okx_engine.main_engine.send_order
        original.side_effect = (
            lambda req, gateway: captured.append(req) or "vt_orderid_1"
        )

        okx_engine.process_ai_signal_event(Event(EVENT_AI_SIGNAL, signal))
        return captured

    def _set_position(self, okx_engine, position):
        with okx_engine._lock:
            if position is None:
                okx_engine.last_position.pop(signal_symbol(), None)
            else:
                okx_engine.last_position[position.vt_symbol] = position

    def test_open_long_when_flat(self, okx_engine):
        self._set_position(okx_engine, None)

        reqs = self._route_and_capture(okx_engine, ai_signal(BTC, Direction.LONG))

        assert len(reqs) == 1
        assert reqs[0].direction == Direction.LONG
        assert reqs[0].offset == Offset.OPEN
        assert isinstance(reqs[0], OrderRequest)

    def test_open_short_when_flat(self, okx_engine):
        self._set_position(okx_engine, None)

        reqs = self._route_and_capture(okx_engine, ai_signal(BTC, Direction.SHORT))

        assert reqs[0].direction == Direction.SHORT
        assert reqs[0].offset == Offset.OPEN

    def test_close_long_on_short_signal(self, okx_engine):
        self._set_position(
            okx_engine, make_position(BTC, Direction.LONG, 1, 50000.0)
        )

        reqs = self._route_and_capture(okx_engine, ai_signal(BTC, Direction.SHORT))

        assert reqs[0].direction == Direction.SHORT
        assert reqs[0].offset == Offset.CLOSE

    def test_close_short_on_long_signal(self, okx_engine):
        self._set_position(
            okx_engine, make_position(BTC, Direction.SHORT, 1, 50000.0)
        )

        reqs = self._route_and_capture(okx_engine, ai_signal(BTC, Direction.LONG))

        assert reqs[0].direction == Direction.LONG
        assert reqs[0].offset == Offset.CLOSE

    def test_pyramid_into_existing_long(self, okx_engine):
        self._set_position(
            okx_engine, make_position(BTC, Direction.LONG, 1, 50000.0)
        )

        reqs = self._route_and_capture(okx_engine, ai_signal(BTC, Direction.LONG))

        assert reqs[0].direction == Direction.LONG
        assert reqs[0].offset == Offset.OPEN

    def test_pyramid_into_existing_short(self, okx_engine):
        self._set_position(
            okx_engine, make_position(BTC, Direction.SHORT, 1, 50000.0)
        )

        reqs = self._route_and_capture(okx_engine, ai_signal(BTC, Direction.SHORT))

        assert reqs[0].direction == Direction.SHORT
        assert reqs[0].offset == Offset.OPEN

    def test_zero_volume_position_counts_as_flat(self, okx_engine):
        self._set_position(
            okx_engine, make_position(BTC, Direction.LONG, 0, 50000.0)
        )

        reqs = self._route_and_capture(okx_engine, ai_signal(BTC, Direction.LONG))

        assert reqs[0].offset == Offset.OPEN  # treated as fresh open

    def test_handler_survives_internal_errors(self, okx_engine, monkeypatch):
        monkeypatch.setattr(
            okx_engine, "buy", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
        )
        # must not raise even though buy() exploded
        okx_engine.process_ai_signal_event(Event(EVENT_AI_SIGNAL, ai_signal(BTC, Direction.LONG)))


def signal_symbol():
    return "BTC-USDT-SWAP.OKX"


# ---------------------------------------------------------------------------
# get_kline: vt_symbol -> ccxt unified symbol conversion + DataFrame output
# ---------------------------------------------------------------------------
class TestGetKline:
    def test_swap_symbol_converted_to_ccxt_unified(self, okx_engine, mock_ccxt):
        df = okx_engine.get_kline(BTC, frequency="1h")

        assert mock_ccxt.last_call("fetch_ohlcv") == {
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
        }
        assert df is not None and len(df) == 3
        for col in ("ts", "open", "high", "low", "close", "volume"):
            assert col in df.columns

    def test_spot_symbol_conversion(self, okx_engine, mock_ccxt, contracts):
        contracts["BTC-USDT.OKX"] = make_contract("BTC-USDT.OKX")

        okx_engine.get_kline("BTC-USDT.OKX")

        assert mock_ccxt.last_call("fetch_ohlcv") == {
            "symbol": "BTC/USDT",
            "timeframe": "1h",
        }

    def test_dated_futures_symbol_conversion(self, okx_engine, mock_ccxt, contracts):
        contracts["BTC-USDT-240328-FUTURES.OKX"] = make_contract(
            "BTC-USDT-240328-FUTURES.OKX"
        )

        okx_engine.get_kline("BTC-USDT-240328-FUTURES.OKX")

        assert mock_ccxt.last_call("fetch_ohlcv") == {
            "symbol": "BTC/USDT:240328",
            "timeframe": "1h",
        }

    def test_custom_candles_flow_through_dataframe(self, okx_engine, mock_ccxt):
        mock_ccxt.candles["BTC/USDT:USDT"] = [
            [1700000000000, 50000.0, 50100.0, 49900.0, 50050.0, 100.0],
            [1700003600000, 50050.0, 50200.0, 50000.0, 50100.0, 150.0],
        ]

        df = okx_engine.get_kline(BTC, frequency="1h")

        assert len(df) == 2
        assert df.iloc[0]["open"] == 50000.0
        assert df.iloc[-1]["close"] == 50100.0
        # naive datetime index built from ms epoch (UTC wall time)
        assert df.index[0] == pd.Timestamp("2023-11-14 22:13:20")

    def test_invalid_symbol_returns_none(self, okx_engine, mock_ccxt):
        assert okx_engine.get_kline("INVALID.OKX") is None
        assert mock_ccxt.calls_of("fetch_ohlcv") == []
