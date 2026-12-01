"""
Shared fixtures for the vn_qtrade test suite.

The central piece is ``MockOKX``, an offline emulation of the subset of the
``ccxt`` okx instance that :class:`vn_qtrade.okx_engine.OKXEngine` uses.

It is modelled on the current OKX v5 REST specification (okx.com/docs-v5)
and ccxt >= 4 implicit-method conventions:

- ``private_post_trade_order``         -> POST /api/v5/trade/order
- ``private_post_trade_order_algo``    -> POST /api/v5/trade/order-algo
- ``private_get_trade_orders_algo_pending``
                                        -> GET  /api/v5/trade/orders-algo-pending
- ``private_post_trade_cancel_algos``  -> POST /api/v5/trade/cancel-algos
- ``private_post_account_set_leverage``-> POST /api/v5/account/set-leverage
- ``fetch_ohlcv(symbol, timeframe)``   -> unified OHLCV endpoint

Responses mirror real OKX envelopes: ``{"code": "0", "msg": "", "data": [...]}``.
Requests are *validated against the documented contract* (required fields,
ordType enums, array-body limits), so a regression in engine parameters fails
loudly instead of silently passing.
"""

from dataclasses import dataclass
from datetime import datetime

import pytest
from unittest.mock import MagicMock

from vnpy_evo.event import EventEngine
from vnpy_evo.trader.constant import Direction, Exchange, Product
from vnpy_evo.trader.object import ContractData, PositionData, TickData
from vnpy_evo.trader.utility import extract_vt_symbol


# ---------------------------------------------------------------------------
# Validation errors (loosely mimic the ccxt exception hierarchy)
# ---------------------------------------------------------------------------
class MockOKXError(Exception):
    """Base class for mocked transport/validation failures."""


class MockOKXBadRequest(MockOKXError):
    """Request violates the OKX v5 API contract."""


class MockOKXRateLimit(MockOKXError):
    """Request exceeds a documented rate/batch limit."""


# ---------------------------------------------------------------------------
# Gateway stub (mirrors vnpy_okx OkxGateway credential attributes)
# ---------------------------------------------------------------------------
class GatewayStub:
    def __init__(self):
        self.key = "test-api-key"
        self.secret = "test-secret"
        self.passphrase = "test-passphrase"
        self.proxy_host = ""
        self.proxy_port = ""


# ---------------------------------------------------------------------------
# MockOKX - validated emulation of ccxt.okx() used by OKXEngine
# ---------------------------------------------------------------------------
@dataclass
class AlgoOrder:
    algoId: str
    instId: str
    ordType: str
    posSide: str
    sz: str
    side: str
    tdMode: str
    triggerPx: str = ""
    orderPx: str = ""
    slTriggerPx: str = ""
    slOrdPx: str = ""
    tpTriggerPx: str = ""
    tpOrdPx: str = ""


class MockOKX:
    """
    Offline stand-in for ``ccxt.okx()``.

    Behaviour follows the official OKX v5 docs:

    * POST /trade/order-algo requires instId/tdMode/side/ordType/sz.
      Valid ordType: conditional, oco, chase, trigger, move_order_stop,
      twap, smart_iceberg. Rate limit: 20 requests / 2 seconds.
      - ordType=trigger -> triggerPx required; orderPx=-1 => market order.
      - ordType=conditional -> slTriggerPx/slOrdPx and tpTriggerPx/tpOrdPx
        are paired; px of -1 means execute at market price.
    * GET /trade/orders-algo-pending requires ordType; instId optional.
      Rate limit: 20 requests / 2 seconds.
    * POST /trade/cancel-algos takes a JSON ARRAY body of {algoId, instId}
      objects, max 10 per request.
    * POST /account/set-leverage requires instId/lever/mgnMode,
      mgnMode in {cross, isolated}.
    * POST /trade/order requires instId/tdMode/side/ordType/sz.
      Valid ordType here includes market/limit/post_only/fok/ioc
      (trigger orders belong to order-algo instead).
    """

    VALID_ALGO_ORDTYPES = {
        "conditional", "oco", "chase", "trigger",
        "move_order_stop", "twap", "smart_iceberg",
    }
    VALID_ORDER_ORDTYPES = {"market", "limit", "post_only", "fok", "ioc"}
    VALID_MGN_MODES = {"cross", "isolated"}
    CANCEL_ALGOS_MAX_BATCH = 10

    def __init__(self):
        self.pending_algos: dict[str, AlgoOrder] = {}
        self.plain_orders: list[dict] = []
        self.candles: dict[str, list[list]] = {}
        # every call: (method_name, params)
        self.calls: list[tuple[str, object]] = []
        # when set, the next endpoint call raises this instead of executing
        self._next_error: Exception | None = None
        # when set, the next endpoint returns this envelope verbatim
        self._next_response: dict | None = None
        self._algo_seq = 0
        self._ord_seq = 0

    # ------------------------------------------------------------------
    # test helpers
    # ------------------------------------------------------------------
    def fail_next_call(self, exc: Exception) -> None:
        self._next_error = exc

    def stub_next_response(self, response: dict) -> None:
        """Force the next endpoint to return this envelope (e.g. code != '0')."""
        self._next_response = response

    def calls_of(self, method: str) -> list[object]:
        return [params for name, params in self.calls if name == method]

    def last_call(self, method: str) -> object | None:
        relevant = self.calls_of(method)
        return relevant[-1] if relevant else None

    def add_pending_algo(
        self,
        algoId: str,
        instId: str = "BTC-USDT-SWAP",
        ordType: str = "trigger",
        posSide: str = "long",
    ) -> AlgoOrder:
        algo = AlgoOrder(
            algoId=algoId,
            instId=instId,
            ordType=ordType,
            posSide=posSide,
            sz="1",
            side="sell" if posSide == "long" else "buy",
            tdMode="cross",
        )
        self.pending_algos[algoId] = algo
        return algo

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _begin(self, method: str, params) -> None:
        self.calls.append((method, params))
        if self._next_error is not None:
            exc, self._next_error = self._next_error, None
            raise exc

    def _finish(self, data: list) -> dict:
        if self._next_response is not None:
            resp, self._next_response = self._next_response, None
            return resp
        return {"code": "0", "msg": "", "data": data}

    @staticmethod
    def _require(params: dict, keys: tuple[str, ...]) -> None:
        for key in keys:
            if key not in params or params[key] in (None, ""):
                raise MockOKXBadRequest(f"missing required parameter '{key}'")

    # ------------------------------------------------------------------
    # POST /api/v5/trade/order
    # ------------------------------------------------------------------
    def private_post_trade_order(self, params=None):
        params = params or {}
        self._begin("private_post_trade_order", params)
        self._require(params, ("instId", "tdMode", "side", "ordType", "sz"))
        if params["ordType"] not in self.VALID_ORDER_ORDTYPES:
            raise MockOKXBadRequest(f"invalid ordType {params['ordType']!r}")
        self._ord_seq += 1
        self.plain_orders.append(dict(params))
        return self._finish([{
            "ordId": f"100{self._ord_seq:09d}", "clOrdId": "", "tag": "",
            "sCode": "0", "sMsg": "Order placed",
        }])

    # ------------------------------------------------------------------
    # POST /api/v5/trade/order-algo
    # ------------------------------------------------------------------
    def private_post_trade_order_algo(self, params=None):
        params = params or {}
        self._begin("private_post_trade_order_algo", params)
        self._require(params, ("instId", "tdMode", "side", "ordType", "sz"))
        if params["ordType"] not in self.VALID_ALGO_ORDTYPES:
            raise MockOKXBadRequest(f"invalid ordType {params['ordType']!r}")
        if params["tdMode"] not in {"cross", "isolated", "cash"}:
            raise MockOKXBadRequest(f"invalid tdMode {params['tdMode']!r}")

        if params["ordType"] == "trigger":
            # v5 spec: trigger orders must carry triggerPx
            self._require(params, ("triggerPx",))
        elif params["ordType"] == "conditional":
            has_sl = ("slTriggerPx" in params) or ("slOrdPx" in params)
            has_tp = ("tpTriggerPx" in params) or ("tpOrdPx" in params)
            if not (has_sl or has_tp):
                raise MockOKXBadRequest("conditional order needs sl* and/or tp* prices")
            if ("slTriggerPx" in params) != ("slOrdPx" in params):
                raise MockOKXBadRequest("slTriggerPx and slOrdPx must be paired")
            if ("tpTriggerPx" in params) != ("tpOrdPx" in params):
                raise MockOKXBadRequest("tpTriggerPx and tpOrdPx must be paired")

        self._algo_seq += 1
        algo_id = f"2000{self._algo_seq:09d}"
        self.pending_algos[algo_id] = AlgoOrder(
            algoId=algo_id,
            instId=params["instId"],
            ordType=params["ordType"],
            posSide=params.get("posSide", "net"),
            sz=str(params["sz"]),
            side=params["side"],
            tdMode=params["tdMode"],
            triggerPx=str(params.get("triggerPx", "")),
            orderPx=str(params.get("orderPx", "")),
            slTriggerPx=str(params.get("slTriggerPx", "")),
            slOrdPx=str(params.get("slOrdPx", "")),
            tpTriggerPx=str(params.get("tpTriggerPx", "")),
            tpOrdPx=str(params.get("tpOrdPx", "")),
        )
        return self._finish([{
            "algoId": algo_id, "algoClOrdId": "",
            "sCode": "0", "sMsg": "algo order placed",
        }])

    # ------------------------------------------------------------------
    # GET /api/v5/trade/orders-algo-pending
    # ------------------------------------------------------------------
    def private_get_trade_orders_algo_pending(self, params=None):
        params = params or {}
        self._begin("private_get_trade_orders_algo_pending", params)
        # ordType is mandatory per the v5 spec
        self._require(params, ("ordType",))
        rows = [
            {
                "algoId": a.algoId, "instId": a.instId,
                "ordType": a.ordType, "posSide": a.posSide,
                "side": a.side, "sz": a.sz, "tdMode": a.tdMode,
                "triggerPx": a.triggerPx, "orderPx": a.orderPx,
                "slTriggerPx": a.slTriggerPx, "slOrdPx": a.slOrdPx,
                "tpTriggerPx": a.tpTriggerPx, "tpOrdPx": a.tpOrdPx,
                "state": "live",
            }
            for a in self.pending_algos.values()
            if a.ordType == params["ordType"]
            and (params.get("instId") is None or a.instId == params["instId"])
        ]
        return self._finish(rows)

    # ------------------------------------------------------------------
    # POST /api/v5/trade/cancel-algos  (array body, max 10 items)
    # ------------------------------------------------------------------
    def private_post_trade_cancel_algos(self, params=None):
        params = params or []
        self._begin("private_post_trade_cancel_algos", params)
        if not isinstance(params, list):
            raise MockOKXBadRequest("cancel-algos request body must be an array")
        if len(params) > self.CANCEL_ALGOS_MAX_BATCH:
            raise MockOKXRateLimit(
                f"at most {self.CANCEL_ALGOS_MAX_BATCH} cancels per request"
            )
        results = []
        for item in params:
            if "instId" not in item or not ("algoId" in item or "algoClOrdId" in item):
                raise MockOKXBadRequest(
                    "each cancel item needs instId + (algoId|algoClOrdId)"
                )
            existed = self.pending_algos.pop(item.get("algoId"), None) is not None
            results.append({
                "algoId": item.get("algoId", ""),
                "sCode": "0" if existed else "51400",
                "sMsg": "" if existed else "cancellation failed: algo not found",
            })
        return self._finish(results)

    # ------------------------------------------------------------------
    # POST /api/v5/account/set-leverage
    # ------------------------------------------------------------------
    def private_post_account_set_leverage(self, params=None):
        params = params or {}
        self._begin("private_post_account_set_leverage", params)
        self._require(params, ("instId", "lever", "mgnMode"))
        if params["mgnMode"] not in self.VALID_MGN_MODES:
            raise MockOKXBadRequest(f"invalid mgnMode {params['mgnMode']!r}")
        return self._finish([{
            "instId": params["instId"],
            "lever": str(params["lever"]),
            "mgnMode": params["mgnMode"],
            "posSide": params.get("posSide", ""),
        }])

    # ------------------------------------------------------------------
    # Unified: fetch_ohlcv(symbol, timeframe='1h', ...)
    # ------------------------------------------------------------------
    def fetch_ohlcv(self, symbol, timeframe="1h", since=None, limit=None, params=None):
        self.calls.append(("fetch_ohlcv", {"symbol": symbol, "timeframe": timeframe}))
        if self._next_error is not None:
            exc, self._next_error = self._next_error, None
            raise exc
        default = [
            [1700000000000 + i * 3_600_000, 50000.0 + i, 50200.0 + i,
             49900.0 + i, 50100.0 + i, 120.0]
            for i in range(3)
        ]
        rows = self.candles.get(symbol, default)
        return [list(row) for row in rows]


# ---------------------------------------------------------------------------
# Factories for vnpy data objects
# ---------------------------------------------------------------------------
def make_contract(vt_symbol: str) -> ContractData:
    """Build a ContractData whose .name equals the OKX instId."""
    symbol, exchange = extract_vt_symbol(vt_symbol)
    return ContractData(
        gateway_name="OKX",
        symbol=symbol,
        exchange=exchange,
        name=symbol,          # e.g. 'BTC-USDT-SWAP' -> instId
        product=Product.SWAP,
        size=1.0,
        pricetick=0.01,
        min_volume=1,
        net_position=True,
    )


def make_tick(vt_symbol: str, last_price: float) -> TickData:
    symbol, exchange = extract_vt_symbol(vt_symbol)
    return TickData(
        gateway_name="OKX",
        symbol=symbol,
        exchange=exchange,
        datetime=datetime.now(),
        last_price=last_price,
    )


def make_position(
    vt_symbol: str,
    direction: Direction,
    volume: float,
    price: float,
    lever: float = 10.0,
    pnl_ratio: float = 0.0,
    liq_price: float = 0.0,
    pnl: float = 0.0,
) -> PositionData:
    """PositionData plus the crypto extensions OKXEngine relies on
    (lever / pnlRatio / liqPrice)."""
    symbol, exchange = extract_vt_symbol(vt_symbol)
    pos = PositionData(
        gateway_name="OKX",
        symbol=symbol,
        exchange=exchange,
        direction=direction,
        volume=volume,
        price=price,
        pnl=pnl,
    )
    pos.lever = lever
    pos.pnlRatio = pnl_ratio
    pos.liqPrice = liq_price
    return pos


def put_tick(engine, tick) -> None:
    """Feed a tick through the engine's tick event handler."""
    from vnpy_evo.event import Event
    from vnpy_evo.trader.event import EVENT_TICK

    engine.process_tick_event(Event(EVENT_TICK, tick))


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture()
def mock_ccxt():
    return MockOKX()


@pytest.fixture()
def contracts():
    return {
        "BTC-USDT-SWAP.OKX": make_contract("BTC-USDT-SWAP.OKX"),
        "ETH-USDT-SWAP.OKX": make_contract("ETH-USDT-SWAP.OKX"),
    }


@pytest.fixture()
def main_engine(contracts):
    """Mocked vnpy MainEngine exposing what OKXEngine touches."""
    engine = MagicMock(name="MainEngine")
    engine.gateways = {"OKX": GatewayStub()}
    engine.get_contract.side_effect = (
        lambda vt_symbol, use_df=False: contracts.get(vt_symbol)
    )
    engine.send_order.return_value = "OKX.1_BTC-USDT-SWAP_000001"
    engine.get_all_positions.return_value = []
    return engine


@pytest.fixture()
def event_engine():
    """Real (not started) vnpy EventEngine: register/put work without threads."""
    return EventEngine()


@pytest.fixture()
def okx_engine(main_engine, event_engine, mock_ccxt):
    """Fully wired OKXEngine with its ccxt client replaced by MockOKX."""
    from vn_qtrade.okx_engine import OKXEngine

    engine = OKXEngine(main_engine, event_engine, terminal=False)
    engine.ccxt = mock_ccxt
    yield engine

    engine.stop_strategy()
    engine.cleanup_ttos()


# ---------------------------------------------------------------------------
# Helpers available to tests via direct import
# ---------------------------------------------------------------------------
def wait_until(predicate, timeout: float = 2.0, interval: float = 0.005) -> bool:
    """Poll predicate until truthy or timeout; used for async worker paths."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
