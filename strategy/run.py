#!/usr/bin/env python
import importlib
from vn_qtrade import okx_engine
importlib.reload(okx_engine)

import logging
import time
from IPython.core.debugger import set_trace
from IPython.terminal.embed import embed

from vnpy_evo.trader.constant import (
    Direction,
    Exchange,
    Interval,
    Offset,
    OrderType,
    Product,
    Status,
    OptionType
)


from vnpy_evo.event import EventEngine
from vnpy.trader.engine import MainEngine
from vnpy_evo.trader.event import EVENT_LOG, EVENT_ACCOUNT
from vnpy_evo.trader.setting import SETTINGS

from vn_qtrade.okx_engine import EVENT_CRYPTO_LOG, OKXEngine
from vnpy_okx import OkxGateway

# Import AI Agent Engine
from vn_qtrade.ai_trade.engine import AIAgentEngine
from vn_qtrade.ai_trade.gi_llm_integration import TradingThinkingAgent

try:
    from local_setting import (okx_setting)
except ImportError:
    raise

import asyncio
import nest_asyncio
nest_asyncio.apply()

SETTINGS["log.level"] = logging.INFO

def init_engine():
    gateways = [OkxGateway]

    event_engine = EventEngine()

    main_engine = MainEngine(event_engine)
    for gateway in gateways:
        main_engine.add_gateway(gateway)

    # Initialize OKX trading engine
    engine = OKXEngine(main_engine, event_engine, terminal=False)

    # Initialize AI Agent Engine with LLM capabilities
    ai_engine = AIAgentEngine(main_engine, event_engine)

    # Initialize TradingThinkingAgent for direct access
    thinking_agent = TradingThinkingAgent()

    engine.connect_gateway(okx_setting, "OKX")
    engine.init_ccxt()

    # Store references for easy access in REPL and strategies
    engine.ai_agent_engine = ai_engine
    engine.thinking_agent = thinking_agent

    # Log initialization
    engine.write_log("=== Trading System Initialized ===")
    engine.write_log("OKX Trading Engine: Ready")
    engine.write_log("AI Agent Engine: LLM thinking enabled")
    engine.write_log("TradingThinkingAgent: Direct LLM access ready")

    return engine, ai_engine, thinking_agent

def main():

    engine, ai_engine, thinking_agent = init_engine()

    time.sleep(1)
    engine.start_strategy('demo.py')

    engine.write_log("=== System Running ===")
    engine.write_log("Press Ctrl+C once to enter REPL")
    engine.write_log("Press Ctrl+C twice to exit")
    engine.write_log("")
    engine.write_log("=== Available AI Analysis Methods ===")
    engine.write_log("1. Market Analysis (no position needed):")
    engine.write_log("   ai_engine.trigger_market_analysis('BTCUSDT_SWAP_OKX', '1h', 7)")
    engine.write_log("")
    engine.write_log("2. Position Analysis (with position):")
    engine.write_log("   ai_engine.trigger_position_analysis('BTCUSDT_SWAP_OKX', '1h', 7)")
    engine.write_log("")
    engine.write_log("3. Direct LLM Analysis:")
    engine.write_log("   import asyncio")
    engine.write_log("   result = asyncio.run(thinking_agent.analyze_market_symbol(main_engine, 'BTCUSDT_SWAP_OKX', '1h', 7))")
    engine.write_log("")

    # Start AI engine monitoring
    while True:
        if engine.monitor_thread.is_set():
            embed(colors="Linux")
            engine.monitor_thread.unset()
        time.sleep(5)


if __name__ == '__main__':
    #asyncio.get_event_loop().run_until_complete(main())
    main()
