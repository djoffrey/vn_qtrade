
"""OKX Engine - OKX exchange trading engine with SL/TP management, trigger orders, and AI signal support."""

import importlib
import sys
import traceback
from typing import Sequence, Any
from pathlib import Path
from datetime import datetime, timezone
import time
import threading
import signal
from threading import Thread
from functools import partial
import atexit
from dataclasses import dataclass, field
import queue

import pandas as pd
from pandas import DataFrame

from vnpy_evo.event import Event, EventEngine
from vnpy_evo.trader.engine import BaseEngine
from vnpy.trader.engine import MainEngine
from vnpy_evo.trader.constant import Direction, Offset, OrderType, Interval
from vnpy_evo.trader.object import (
    OrderRequest,
    HistoryRequest,
    SubscribeRequest,
    TickData,
    OrderData,
    TradeData,
    PositionData,
    AccountData,
    ContractData,
    LogData,
    BarData
)
from vnpy_evo.trader.event import (
    EVENT_TICK,
    EVENT_ORDER,
    EVENT_TRADE,
    EVENT_POSITION
)
from vn_qtrade.ai_trade.base import EVENT_AI_SIGNAL
from .utils import get_data, to_df
from vnpy_evo.trader.constant import (
    Direction,
    OrderType,
    Interval,
    Exchange,
    Offset,
    Status
)

from vnpy_evo.trader.utility import load_json, save_json, extract_vt_symbol, round_to
from concurrent.futures import ThreadPoolExecutor
from .base import CryptoEngineBase

from copy import copy
from tzlocal import get_localzone

import inspect 

import ccxt

APP_NAME = "CryptoTrader"

EVENT_CRYPTO_LOG = "eCryptoLog"


@dataclass
class TTOrder:
    vt_symbol: str
    direction: Direction
    offset: Offset
    price: float
    volume: float
    datetime: datetime
    lock: bool = False
    net: bool = False
    vt_orderids: list = field(default_factory=list)


class OKXEngine(CryptoEngineBase):
    def __init__(self, main_engine: MainEngine, event_engine: EventEngine, terminal:bool=True):
        """"""
        super().__init__(main_engine, event_engine, APP_NAME)
        self.ccxt = None
        self.init_ccxt()

        self.sltp_cfg = {}  # should be {vt-symbol: config}
        self.default_sl = -0.35
        self.default_tp = 1.55
        self.trigger_trigger_orders = {} # tto
        self.tp_with_trigger = True # take profit using trigger orders
        self.max_tp = 1

        self.tp_trigger_orders = {}
        self.last_position = {}
        self.offset = 0.1
        self.cancel_tp = True

        self.register_event()

        self.last_tick = {}
        self._pause = False

        # HIGH-14: Shared state lock for thread safety
        self._lock = threading.Lock()

        # HIGH-15: SL/TP check worker queue to avoid blocking event loop
        self._sltp_queue = queue.Queue()
        self._sltp_worker = threading.Thread(target=self._sltp_worker_loop, daemon=True)
        self._sltp_worker.start()

    def init_ccxt(self):
        okx_gw = self.main_engine.gateways.get('OKX')
        if okx_gw:
            self.ccxt = ccxt.okx(
                {
                    'enableRateLimit': True,
                    'apiKey': okx_gw.key,
                    'secret': okx_gw.secret,
                    'password': okx_gw.passphrase,
                    # 'verbose': True,  # for debug output
            }
            )
            if okx_gw.proxy_host:
                self.ccxt.proxies = {
                    'http': f'http://{okx_gw.proxy_host}:{okx_gw.proxy_port}',
                    'https': f'http://{okx_gw.proxy_host}:{okx_gw.proxy_port}'
                }

    def register_event(self):
        self.event_engine.register(EVENT_TICK, self.process_tick_event)
        self.event_engine.register(EVENT_ORDER, self.process_order_event)
        self.event_engine.register(EVENT_TRADE, self.process_trade_event)
        self.event_engine.register(EVENT_POSITION, self.process_position_event)
        # Register AI signal event listener
        self.event_engine.register(EVENT_AI_SIGNAL, self.process_ai_signal_event)

    def process_tick_event(self, event: Event):
        """"""
        tick = event.data
        with self._lock:
            self.last_tick[tick.vt_symbol] = tick
        # self.check_latency(tick)
        try:
            self.check_trigger_trigger_order(tick)
        except Exception as e:
            self.write_log(f'tick error {e}')

    def check_latency(self, tick: TickData):
        """
        Checks the latency between the tick timestamp and the current time.
        """
        now = datetime.now(timezone.utc)

        # OKX sends UTC time, but the datetime object is naive. Attach timezone info.
        aware_tick_datetime = tick.datetime.replace(tzinfo=timezone.utc)

        latency = now - aware_tick_datetime
        latency_ms = latency.total_seconds() * 1000
        self.write_log(f"Market data latency for {tick.vt_symbol}: {latency_ms:.2f} ms")

    def pause(self):
        with self._lock:
            if self._pause is False:
                self._pause = True

    def resume(self):
        with self._lock:
            if self._pause is True:
                self._pause = False

    def process_order_event(self, event: Event):
        """"""
        order = event.data
        self.write_log(f'received order event: {order}')

    def process_trade_event(self, event: Event):
        """"""
        trade = event.data
        self.write_log(f'received trade event: {trade}')

    def process_position_event(self, event: Event):
        """"""
        position = event.data
        try:
            # HIGH-15: Offload SL/TP check to worker thread to avoid blocking event loop
            with self._lock:
                paused = self._pause
            if not paused:
                self._enqueue_sltp_check(position)
        except Exception as e:
            self.write_log(f'position error {e}')
        with self._lock:
            self.last_position[position.vt_symbol] = position

    # HIGH-15: Worker thread loop for offloaded SL/TP checks
    def _sltp_worker_loop(self):
        while True:
            position = self._sltp_queue.get()
            try:
                self.check_sl_tp(position)
            except Exception as e:
                self.write_log(f'sltp worker error {e}')
            finally:
                self._sltp_queue.task_done()

    # HIGH-15: Enqueue position for async SL/TP check
    def _enqueue_sltp_check(self, position: PositionData):
        self._sltp_queue.put(position)

    # CRITICAL-1: Fix AI signal direction mapping
    def process_ai_signal_event(self, event: Event):
        """
        Process AI-generated trading signals.

        This method is triggered when AIAgentEngine emits an EVENT_AI_SIGNAL.
        It executes the trading action recommended by the LLM.

        Fixed mapping (CRITICAL-1):
        - No position + signal=LONG  -> buy() (open long)
        - No position + signal=SHORT -> short() (open short)
        - Has long  + signal=SHORT -> sell() (close long)
        - Has short + signal=LONG  -> cover() (close short)
        - Has long  + signal=LONG  -> buy() (add to long)
        - Has short + signal=SHORT -> short() (add to short)
        """
        signal = event.data

        try:
            self.write_log(f"Received AI Signal: {signal.vt_symbol} {signal.direction.value} {signal.volume} @ {signal.price}")
            self.write_log(f"AI Rationale: {signal.rationale}")

            # Determine current position state
            with self._lock:
                current_position = self.last_position.get(signal.vt_symbol)
            has_long = current_position is not None and current_position.direction == Direction.LONG and current_position.volume > 0
            has_short = current_position is not None and current_position.direction == Direction.SHORT and current_position.volume > 0
            no_position = not has_long and not has_short

            if no_position and signal.direction == Direction.LONG:
                # Open long
                order_id = self.buy(signal.vt_symbol, signal.price, signal.volume)
            elif no_position and signal.direction == Direction.SHORT:
                # Open short
                order_id = self.short(signal.vt_symbol, signal.price, signal.volume)
            elif has_long and signal.direction == Direction.SHORT:
                # Close long
                order_id = self.sell(signal.vt_symbol, signal.price, signal.volume)
            elif has_short and signal.direction == Direction.LONG:
                # Close short
                order_id = self.cover(signal.vt_symbol, signal.price, signal.volume)
            elif has_long and signal.direction == Direction.LONG:
                # Add to long
                order_id = self.buy(signal.vt_symbol, signal.price, signal.volume)
            elif has_short and signal.direction == Direction.SHORT:
                # Add to short
                order_id = self.short(signal.vt_symbol, signal.price, signal.volume)
            else:
                self.write_log(f"AI signal {signal.direction.value} not executed - unknown position state for {signal.vt_symbol}")
                order_id = None

            if order_id:
                self.write_log(f"AI trade executed successfully: {order_id}")
            else:
                self.write_log(f"AI trade failed to execute")

        except Exception as e:
            self.write_log(f"Error processing AI signal: {e}")
            self.write_log(f"Signal details: {signal}")

    def set_lever(self, vt_symbol, lever):
        # Get contract by vt_symbol to get the correct instId
        contract = self.get_contract(vt_symbol)
        if not contract:
            self.write_log(f'Contract not found for {vt_symbol}')
            return None

        params = {
            'instId': contract.name,
            'mgnMode': 'cross',
            'lever': lever
        }
        try:
            data = self.ccxt.private_post_account_set_leverage(params=params)
            return data
        except Exception as e:
            self.write_log(f'set level error {e}')

    # HIGH-6: Fix KeyError protection for set_sl/set_tp
    def set_sl(self, vt_symbol, sl):
        with self._lock:
            self.sltp_cfg.setdefault(vt_symbol, {})['stoploss'] = sl
        self.set_trigger_cover_positions(vt_symbol=vt_symbol)

    def set_all_sl(self, sl):
        with self._lock:
            for (k, v) in self.sltp_cfg.items():
                self.sltp_cfg[k]['stoploss'] = sl
        self.set_trigger_cover_positions()

    # HIGH-6: Fix KeyError protection for set_tp
    def set_tp(self, vt_symbol, tp):
        with self._lock:
            self.sltp_cfg.setdefault(vt_symbol, {})['takeprofit'] = tp
        self.set_trigger_cover_positions(vt_symbol=vt_symbol)

    def set_all_tp(self, tp):
        with self._lock:
            for (k, v) in self.sltp_cfg.items():
                self.sltp_cfg[k]['takeprofit'] = tp
        self.set_trigger_cover_positions()

    # CRITICAL-3: Fix sz type (str) in trigger_sl
    def trigger_sl(self, vt_symbol: str, side:str, price: float, volume: float) -> str:
        # Get contract by vt_symbol to get the correct instId
        contract = self.get_contract(vt_symbol)
        if not contract:
            self.write_log(f'Contract not found for {vt_symbol}')
            return None

        assert side in ['buy', 'sell']
        # For stop-loss orders, posSide should be opposite to the side
        posSide = 'short' if side == 'buy' else 'long'
        params = {
            'instId': contract.name,
            'tdMode': 'cross',
            'side': side,
            'posSide': posSide,
            'ordType': 'conditional',
            'slTriggerPx': price,
            'sz': str(round(volume)),
            'slOrdPx': -1
        }
        try:
            data = self.ccxt.private_post_trade_order_algo(params=params)
            return data
        except Exception as e:
            self.write_log(f'trigger sl error {e}')

    # CRITICAL-3: Fix sz type (str) in trigger_tp
    def trigger_tp(self, vt_symbol: str, side:str, price: float, volume: float) -> str:
        # Get contract by vt_symbol to get the correct instId
        contract = self.get_contract(vt_symbol)
        if not contract:
            self.write_log(f'Contract not found for {vt_symbol}')
            return None

        assert side in ['buy', 'sell']
        # For take-profit orders, posSide should be opposite to the side
        posSide = 'short' if side == 'buy' else 'long'
        params = {
            'instId': contract.name,
            'tdMode': 'cross',
            'side': side,
            'posSide': posSide,
            'ordType': 'conditional',
            'tpTriggerPx': price,
            'sz': str(round(volume)),
            'tpOrdPx': -1
        }
        try:
            data = self.ccxt.private_post_trade_order_algo(params=params)
            return data
        except Exception as e:
            self.write_log(f'trigger tp error {e}')

    # MEDIUM-27: Fix precision loss in round(position.volume)
    def cover_position(self, position: PositionData, trigger:bool=False):
        # Get contract by position symbol to get the correct instId
        contract = self.get_contract(position.vt_symbol)
        if not contract:
            self.write_log(f'Contract not found for {position.vt_symbol}')
            return None

        side = 'sell' if position.direction == Direction.LONG else 'buy'
        sz = str(round(position.volume, 2))

        params = {
            'instId': contract.name,
            'tdMode': 'cross',
            'side': side,
            'posSide': 'long' if position.direction == Direction.LONG else 'short',
            'ordType': 'market',
            'sz': sz
        }
        try:
            data = self.ccxt.private_post_trade_order(params=params)
            #data= self.ccxt.create_order(symbol, 'market', side, sz)
            if data['code'] == "0":
                return data
        except Exception as e:
            self.write_log(f'cover position error {e}')

    def set_trigger_cover_current_positions(self, offset=0.05, vt_symbol:str=None):
        return self.set_trigger_cover_positions(cancel_all=False, offset=offset, use_tick_price=True, vt_symbol=vt_symbol)

    def set_trigger_cover_positions(self, cancel_all=True, offset=0.0, use_tick_price=False, use_max_tp=False, vt_symbol=None):
        positions = self.get_all_positions(use_df=False)
        for position in positions:
            if vt_symbol is not None and position.vt_symbol!=vt_symbol: continue
            if cancel_all:
                side = 'short' if position.direction == Direction.SHORT else 'long'
                self.cancel_all_trigger_orders(position.vt_symbol, side=side)
            if position.volume == 0: continue
            # Get contract by vt_symbol to get the correct instId
            contract = self.get_contract(position.vt_symbol)
            if not contract:
                self.write_log(f'Contract not found for {position.vt_symbol}')
                continue

            side = 'sell' if position.direction == Direction.LONG else 'buy'
            sz = str(round(position.volume, 2))
            with self._lock:
                cfg = self.sltp_cfg.get(position.vt_symbol)
            if cfg is None:
                sl = self.default_sl
                tp = self.default_tp
                # add subscribe for new symbol
                self.subscribe([position.vt_symbol])
                with self._lock:
                    self.sltp_cfg[position.vt_symbol] = {}
                    self.sltp_cfg[position.vt_symbol]['stoploss'] = sl
                    self.sltp_cfg[position.vt_symbol]['takeprofit'] = tp
            else:
                sl = cfg.get('stoploss')
                tp = cfg.get('takeprofit')

            assert not (use_tick_price and use_max_tp), "use_tick_price and use_max_tp should not both set"

            liqPrice = position.liqPrice
            # stop loss
            if sl is not None:
                with self._lock:
                    tick = self.last_tick.get(position.vt_symbol)
                if position.direction == Direction.SHORT:
                    if use_tick_price:
                        if tick is None:
                            continue
                        trigger_price = tick.last_price * (1 + offset / position.lever)
                        if trigger_price >= liqPrice:
                            trigger_price = liqPrice * (1 - self.offset / position.lever)
                    else:
                        trigger_price = position.price * (1 - (sl - offset) / position.lever)
                        if trigger_price >= liqPrice:
                            trigger_price = liqPrice * (1 - self.offset / position.lever)
                        if use_max_tp:
                            if position.pnlRatio > self.max_tp:
                                trigger_price = position.price * (1 + (self.max_tp - self.offset) / position.lever)
                else:
                    if use_tick_price:
                        if tick is None:
                            continue
                        trigger_price = tick.last_price * (1 - offset / position.lever)
                        if trigger_price <= liqPrice:
                            trigger_price = liqPrice * (1 + self.offset / position.lever)
                    else:
                        trigger_price = position.price * (1 + (sl + offset) / position.lever)
                        if trigger_price <= liqPrice:
                            trigger_price = liqPrice * (1 + self.offset / position.lever)
                        if use_max_tp:
                            if position.pnlRatio > self.max_tp:
                                trigger_price = position.price * (1 - (self.max_tp + self.offset) / position.lever)

                params = {
                    'instId': contract.name,
                    'tdMode': 'cross',
                    'side': side,
                    'posSide': 'long' if position.direction == Direction.LONG else 'short',
                    'ordType': 'trigger',
                    'triggerPx': trigger_price,
                    'sz': sz,
                    'orderPx': -1
                }
                data = self.send_trigger_order(position.vt_symbol,
                                               side,
                                               'short' if side=='buy' else 'long',
                                               trigger_price,
                                               sz
                )
                # MEDIUM-16: Check for None return from send_trigger_order
                if data is not None and data.get('code') == "0":
                    self.write_log(f'place sl trigger order {params}')
                else:
                    self.write_log(f'place sl trigger order error {data}')
            # take profit
            if tp is not None and not self.tp_with_trigger:
                if position.direction == Direction.SHORT:
                    trigger_price = position.price * (1 - (tp - offset) / position.lever)
                else:
                    trigger_price = position.price * (1 + (tp + offset) / position.lever)
                if position.volume>0:
                    params = {
                        'instId': contract.name,
                        'tdMode': 'cross',
                        'side': side,
                        'posSide': 'long' if position.direction == Direction.LONG else 'short',
                        'ordType': 'trigger',
                        'triggerPx': trigger_price,
                        'sz': sz,
                        'orderPx': -1
                    }
                    data = self.send_trigger_order(position.vt_symbol,
                                                   side,
                                                   'short' if side=='buy' else 'long',
                                                   trigger_price,
                                                   sz
                    )
                    # MEDIUM-16: Check for None return from send_trigger_order
                    if data is not None and data.get('code') == "0":
                        self.write_log(f'place tp trigger order {params}')
                    else:
                        self.write_log(f'error place tp trigger order {params}')

    # Plus: Fix duplicated code in send_trigger_order (buy/sell branches identical)
    def send_trigger_order(self, vt_symbol: str, side:str, posSide:str, price: float, volume: float) -> str:
        # Get contract by vt_symbol to get the correct instId
        contract = self.get_contract(vt_symbol)
        if not contract:
            self.write_log(f'Contract not found for {vt_symbol}')
            return None

        # Use contract.name (which is the OKX instId) instead of symbol
        inst_id = contract.name
        assert side in ['buy', 'sell']
        params = {
            'instId': inst_id,
            'tdMode': 'cross',
            'side': side,
            'posSide': posSide,
            'ordType': 'trigger',
            'triggerPx': price,
            'sz': volume,
            'orderPx': -1
        }
        try:
            data = self.ccxt.private_post_trade_order_algo(params=params)
            if data['code'] == "0":
                return data
            else:
                return data
        except Exception as e:
            self.write_log(f'send trigger order error {e}')

    # Plus: Return empty data on API error instead of None/exception
    def get_trigger_orders(self, vt_symbol:str=None, instType:str='SWAP', ordType:str='trigger'):
        """
        请求示例

        GET /api/v5/trade/orders-algo-pending?ordType=conditional

        请求参数
        参数名	类型	是否必须	描述
        algoId	String	可选	策略委托单ID
        instType	String	否	产品类型
        SPOT：币币
        SWAP：永续合约
        FUTURES：交割合约
        MARGIN：杠杆
        instId	String	否	产品ID，BTC-USD-190927
        ordType	String	是	订单类型
        conditional：单向止盈止损
        oco：双向止盈止损
        trigger：计划委托
        iceberg：冰山委托
        twap：时间加权委托
        after	String	否	请求此ID之前（更旧的数据）的分页内容，传的值为对应接口的algoId
        before	String	否	请求此ID之后（更新的数据）的分页内容，传的值为对应接口的algoId
        limit	String	否	返回结果的数量，默认100条
        """
        if vt_symbol is None:
            params = {
                'ordType': ordType
            }
        else:
            # Get contract by vt_symbol to get the correct instId
            contract = self.get_contract(vt_symbol)
            if not contract:
                self.write_log(f'Contract not found for {vt_symbol}')
                return {'data': []}

            params = {
                'instId': contract.name,
                'ordType': ordType
            }
        try:
            data = self.ccxt.private_get_trade_orders_algo_pending(params=params)
            return data
        except Exception as e:
            self.write_log(f'get trigger orders error {e}')
            return {'data': []}

    def cancel_trigger_orders(self, ordIds:list):
        param = ordIds
        try:
            data = self.ccxt.private_post_trade_cancel_algos(params=param)
            return data
        except Exception as e:
            self.write_log(f'cancel trigger order error {e}')

    # HIGH-4: Use .get('data', []) to protect against missing data key
    def cancel_all_trigger_orders(self, symbol:str=None, side:str='all'):
        tg_orders = self.get_trigger_orders(symbol)
        orders = []
        orders_data = tg_orders.get('data', []) if tg_orders else []
        if not orders_data:
            return
        for od in orders_data:
            if side == 'all':
                orders.append({'algoId': od['algoId'], 'instId': od['instId']})
            elif side == 'long':
                if od['posSide'] == 'long':
                    orders.append({'algoId': od['algoId'], 'instId': od['instId']})
            elif side == 'short':
                if od['posSide'] == 'short':
                    orders.append({'algoId': od['algoId'], 'instId': od['instId']})

        for i in range(0, len(orders), 10):
            od_list = orders[i:i+10]
            data = self.cancel_trigger_orders(od_list)
            time.sleep(0.1)
            self.write_log(f'cancel trigger orders {data}')

    # MEDIUM-12: Remove dead code check_stop_order that references non-existent attributes
    # (Entire method removed)

    # MEDIUM-13: Fix last_tick KeyError with .get() and early return
    def set_trigger_trigger_order(self, vt_symbol: str, side:str,
                                  trigPx1: float, trigPx2: float, volume: float, orderPx: float=-1,
                                  clean_others:bool=False):
        """
        Trigger a trigger order when price could rapidly reverse
        """
        tto_data = {
            "vt_symbol": vt_symbol,
            "side": side,
            "trigPx1": trigPx1,
            "trigPx2": trigPx2,
            "volume": volume,
            "orderPx": orderPx
        }
        with self._lock:
            tick = self.last_tick.get(vt_symbol)
        if tick is None:
            self.write_log(f'No tick data for {vt_symbol}, cannot set trigger trigger order')
            return
        if side == 'buy' and trigPx1 > tick.last_price:
            self.write_log(f'trigPx1 {trigPx1} should < {tick.last_price}')
            return
        elif side == 'sell' and trigPx1 < tick.last_price:
            self.write_log(f'trigPx1 {trigPx1} should > {tick.last_price}')
            return
        with self._lock:
            if self.trigger_trigger_orders.get(vt_symbol) is None or clean_others:
                self.trigger_trigger_orders[vt_symbol] = []
            self.trigger_trigger_orders[vt_symbol].append(tto_data)

    def tto(self, vt_symbol: str, side:str,
                                  trigPx1: float, trigPx2: float, volume: float, orderPx: float=-1,
                                  clean_others:bool=False):
        return self.set_trigger_trigger_order(vt_symbol, side, trigPx1, trigPx2,
                                              volume, orderPx=orderPx,
                                              clean_others=clean_others)

    def set_trigger_tto_around_price(self, trigger_price, offset):
        pass

    def lock_pos(self, offset: float=None, vt_symbol:str=None):
        if offset is not None:
            self.set_trigger_cover_current_positions(offset, vt_symbol=vt_symbol)
        else:
            self.set_trigger_cover_current_positions(self.offset, vt_symbol=vt_symbol)

    # HIGH-5: Fix list modification during iteration in check_trigger_trigger_order
    def check_trigger_trigger_order(self, tick: TickData):
        """
        Check if current tick is cross the preset price
        """
        with self._lock:
            # Snapshot the trigger orders for this tick's symbol to avoid holding lock during I/O
            ttos = list(self.trigger_trigger_orders.get(tick.vt_symbol, []))
            orig_vt_symbol_ttos = ttos[:]

        if not ttos:
            return

        # HIGH-5: Collect indices to remove, then remove in reverse order to avoid index shift
        indices_to_remove = []
        for i, tto in enumerate(ttos):
            if tto['side'] == 'buy':
                if tick.last_price < tto['trigPx1']:
                    self.write_log(f'triggered {tto}')
                    data = self.send_trigger_order(
                        tick.vt_symbol,
                        tto['side'],
                        'long',
                        tto['trigPx2'],
                        tto['volume']
                    )
                    # MEDIUM-16: Check for None return from send_trigger_order
                    if data is not None and data.get('code') == '0':
                        indices_to_remove.append(i)
                        self.write_log(f'{tto} trigger order sent')
                    else:
                        self.write_log(f'tto error {data}')
            elif tto['side'] == 'sell':
                if tick.last_price > tto['trigPx1']:
                    self.write_log(f'triggered {tto}')
                    data = self.send_trigger_order(
                        tick.vt_symbol,
                        tto['side'],
                        'short',
                        tto['trigPx2'],
                        tto['volume']
                    )
                    # MEDIUM-16: Check for None return from send_trigger_order
                    if data is not None and data.get('code') == '0':
                        indices_to_remove.append(i)
                        self.write_log(f'{tto} trigger order sent')
                    else:
                        self.write_log(f'tto error {data}')
            else:
                self.write_log('not valid')

        # Remove processed items in reverse order to maintain correct indices
        if indices_to_remove:
            with self._lock:
                remaining = self.trigger_trigger_orders.get(tick.vt_symbol, [])
                for idx in reversed(indices_to_remove):
                    if idx < len(remaining):
                        remaining.pop(idx)
                if remaining:
                    self.trigger_trigger_orders[tick.vt_symbol] = remaining
                else:
                    self.trigger_trigger_orders.pop(tick.vt_symbol, None)

    def cleanup_ttos(self):
        with self._lock:
            self.trigger_trigger_orders = {}

    def adjust_tp(self, vt_symbol: str=None, mul: float = 1.5):
        """
        set takeprofit to stoploss * multiplier, default 1.5
        """
        # LOW-24: Fix spelling of "negative"
        assert mul > 0, "mul should not be negative"
        with self._lock:
            # change it for single symbol
            if vt_symbol:
                if self.sltp_cfg.get(vt_symbol) is None:
                    return
                # CRITICAL-2: Use abs() to ensure TP is positive even when stoploss is negative
                self.sltp_cfg[vt_symbol]['takeprofit'] = abs(self.sltp_cfg[vt_symbol]['stoploss']) * mul
            # change for all symbols
            else:
                for config in self.sltp_cfg.values():
                    # CRITICAL-2: Use abs() to ensure TP is positive even when stoploss is negative
                    config['takeprofit'] = abs(config['stoploss']) * mul
        # done

    # HIGH-7: Fix last_tick KeyError with .get() and None check
    def check_sl_tp(self, position: PositionData):
        #self.write_log("sltp")
        # create sl tp trigger orders first
        with self._lock:
            last_position = self.last_position.get(position.vt_symbol)
        if last_position is None:
            self.set_trigger_cover_positions(vt_symbol=position.vt_symbol)
        elif position.volume != last_position.volume:
            self.set_trigger_cover_positions(vt_symbol=position.vt_symbol)
        # check if volume valid
        if not position.volume > 0: return False
        with self._lock:
            # Copy sltp_cfg for safe iteration
            sltp_cfg_snapshot = dict(self.sltp_cfg)
        for (vt_symbol, sltp_cfg) in sltp_cfg_snapshot.items():
            if vt_symbol != position.vt_symbol:
                continue
            elif position.volume == 0:
                continue
            sl = sltp_cfg.get('stoploss')
            tp = sltp_cfg.get('takeprofit')
            if sl and position.pnlRatio < sl:
                self.write_log('trigger stoploss')
                self.cover_position(position)
            if tp and position.pnlRatio > tp:
                if self.tp_with_trigger is True:
                    # self.set_trigger_cover_positions(cancel_all=True, use_max_tp=True, vt_symbol=position.vt_symbol)
                    with self._lock:
                        tick = self.last_tick.get(vt_symbol)
                    # HIGH-7: Check for None before accessing last_price
                    if tick is None:
                        self.write_log(f'No tick data for {vt_symbol}, cannot set TP trigger order')
                        continue
                    if position.direction == Direction.LONG:
                        trigger_price = tick.last_price * (1 - self.offset / position.lever)
                        if position.pnlRatio > self.max_tp:
                            trigger_price = position.price * (1 + (self.max_tp - self.offset) / position.lever)
                    else:
                        trigger_price = tick.last_price * (1 + self.offset / position.lever)
                        if position.pnlRatio > self.max_tp:
                            trigger_price = position.price * (1 - (self.max_tp + self.offset) / position.lever)

                    symbol, exchange_name = extract_vt_symbol(position.vt_symbol)
                    side = 'sell' if position.direction == Direction.LONG else 'buy'
                    # MEDIUM-27: Fix precision loss in round
                    sz = str(round(position.volume, 2))
                    params = {
                        'instId': symbol,
                        'tdMode': 'cross',
                        'side': side,
                        'posSide': 'long' if position.direction == Direction.LONG else 'short',
                        'ordType': 'trigger',
                        'triggerPx': trigger_price,
                        'sz': sz,
                        'orderPx': -1
                    }
                    #if self.last_tick[vt_symbol].last_price - position.price
                    if self.cancel_tp:
                        self.cancel_all_trigger_orders(position.vt_symbol,
                                                        side='long' if position.direction == Direction.LONG else 'short')
                    data = self.send_trigger_order(position.vt_symbol,
                                                side,
                                                'long' if position.direction == Direction.LONG else 'short',
                                                trigger_price,
                                                sz
                    )
                    # MEDIUM-16: Check for None return from send_trigger_order
                    if data is not None and data.get('code') == "0":
                        self.write_log(f'place tp trigger order {params}')
                    else:
                        self.write_log('trigger takeprofit')
                        self.cover_position(position)

    def get_kline(self, vt_symbol, frequency:str="1h", as_df:bool=True):
        # Get contract by vt_symbol to get the correct instId
        contract = self.get_contract(vt_symbol)
        if not contract:
            self.write_log(f'Contract not found for {vt_symbol}')
            return None

        # CCXT OKX uses format like "BTC/USDT" or "BTC-USDT-SWAP"
        # We need to convert from contract.name (e.g., "BTC-USDT-SWAP") to CCXT format
        inst_id = contract.name

        # For CCXT, swap symbols should be like "BTC/USDT:USDT"
        if inst_id.endswith('-SWAP'):
            base_quote = inst_id.replace('-SWAP', '')
            base, quote = base_quote.split('-')
            ccxt_symbol = f"{base}/{quote}:{quote}"
        elif inst_id.endswith('-FUTURES'):
            base_quote_expiry = inst_id.replace('-FUTURES', '')
            parts = base_quote_expiry.split('-')
            base, quote, expiry = parts[0], parts[1], parts[2]
            ccxt_symbol = f"{base}/{quote}:{expiry}"
        else:
            # For SPOT
            base, quote = inst_id.split('-')
            ccxt_symbol = f"{base}/{quote}"

        kline = self.ccxt.fetch_ohlcv(ccxt_symbol, frequency)
        df = pd.DataFrame(kline, columns=['ts', 'open', 'high', 'low', 'close', 'volume'])
        df['datetime'] = pd.to_datetime(df['ts'], unit='ms')
        df.index = df['datetime']
        del df['datetime']
        return df
