# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

`vn_qtrade` is a server-side trading engine for cryptocurrency exchanges, built on top of `vnpy` and `ccxt` frameworks. It features an event-driven architecture with real-time trading capabilities, support for automated strategies, and an interactive REPL for debugging and manual control.

### Key Features
- Event-driven architecture using vnpy's EventEngine
- OKX exchange integration with advanced order types (stop-loss, take-profit, conditional orders)
- AI/LLM trading agent capabilities (see `vn_qtrade/ai_trade/`)
- Threaded strategy execution with interactive debugging
- CCXT integration for extended trading functionality

## Development Commands

### Running a Trading Strategy
```bash
python strategy/run.py
```

This loads and executes the strategy defined in `strategy/demo.py`. Press `Ctrl+C` once to enter the interactive REPL (IPython), and press `Ctrl+C` twice to exit.

### Running Tests
```bash
pytest tests/test_okx_engine.py -v
# or
python -m pytest tests/ -v
```

Note: Tests may have dependency issues requiring `vnpy_evo` to be properly installed.

### Installing the Package
```bash
pip install -e .
```

### Building Distribution
```bash
python setup.py sdist bdist_wheel
```

## Project Architecture

### Core Modules

**`vn_qtrade/base.py`** (vn_qtrade/base.py:103-371)
- `CryptoEngineBase`: Base class for all crypto trading engines
- Provides fundamental trading operations (buy, sell, short, cover)
- Manages strategy threads with interrupt handling for REPL
- Handles event-driven communication via vnpy framework

**`vn_qtrade/okx_engine.py`** (vn_qtrade/okx_engine.py:84+)
- `OKXEngine`: Extends `CryptoEngineBase` for OKX exchange
- CCXT integration for advanced order types
- Built-in stop-loss and take-profit management
- Support for conditional/algorithmic orders
- Trailing stop functionality

**`vn_qtrade/ai_trade/`**
- AI trading capabilities with LLM integration
- `engine.py`: AIAgentEngine - listens to market events and generates signals
- `base.py`: Core AI data structures and event definitions
- `gi_llm_integration.py`: LLM-powered trading agent

### Strategy Execution

**`strategy/run.py`** (strategy/run.py:45-91)
- Entry point for running trading strategies
- Initializes MainEngine, EventEngine, and OKXGateway
- Sets up both OKXEngine and AIAgentEngine
- Connects to OKX exchange using settings from `local_setting.py`

**`strategy/demo.py`** (strategy/demo.py:5-41)
- Example strategy demonstrating basic usage
- Subscribes to BTC/ETH perpetual swaps
- Configures stop-loss and take-profit
- Continuously polls market data and account state

### Configuration

**`local_setting.py`** (strategy/local_setting.py)
Required configuration file (not in git) with OKX API credentials:
```python
okx_setting: dict = {
    "API Key": "YOUR_API_KEY",
    "Secret Key": "YOUR_SECRET_KEY",
    "Passphrase": "YOUR_PASSPHRASE",
    "Server": "AWS",  # REAL, AWS, or DEMO
    "Proxy Host": "",
    "Proxy Port": "",
}
```

**`.env`** (strategy/.env)
Environment configuration for LLM models and API endpoints (DeepSeek, OpenAI-compatible, etc.)

## Key Components & Patterns

### Event System
The project uses vnpy's event-driven architecture:
- `EVENT_TICK`: Market data updates
- `EVENT_ORDER`: Order status changes
- `EVENT_TRADE`: Trade executions
- `EVENT_POSITION`: Position updates
- `EVENT_CRYPTO_LOG`: Custom logging events

### Threading Model
- Main strategy runs in a separate `WorkingThread` (vn_qtrade/base.py:87-101)
- Interrupt signal handling for REPL entry
- Graceful shutdown with cleanup

### Order Management
CCXT integration enables advanced order types beyond vnpy standard:
- Conditional/algorithmic orders
- Stop-loss and take-profit triggers
- Position-based automatic exits

## Dependencies

Key dependencies from `setup.cfg`:
- `vnpy_evo`: Event-driven trading framework
- `vnpy_rest`, `vnpy_websocket`: REST and WebSocket APIs
- `ccxt`: Cryptocurrency exchange trading library
- Additional: `pandas`, `nest_asyncio`, `ipython`, `tzlocal`

## Testing

The test suite (`tests/`) uses pytest with extensive mocking:
- `conftest.py`: Fixtures for MainEngine, EventEngine, and CCXT mock
- `test_okx_engine.py`: Tests for OKX-specific functionality

## Common Development Tasks

### Creating a New Strategy
1. Create a new `.py` file in `strategy/`
2. Define a `run(engine)` function accepting an `OKXEngine` instance
3. Use `engine.subscribe()` to subscribe to symbols
4. Implement your trading logic in a loop checking `engine.strategy_active`
5. Update `strategy/run.py` to load your new strategy

### Adding New Features to OKXEngine
- Extend `OKXEngine` class in `vn_qtrade/okx_engine.py`
- Use CCXT for exchange-specific functionality
- Follow event-driven pattern for market data updates
- Add appropriate logging via `engine.write_log()`

### Modifying AI Agent
- AI agent logic lives in `vn_qtrade/ai_trade/engine.py`
- LLM integration in `vn_qtrade/ai_trade/gi_llm_integration.py`
- AI signals are emitted as `EVENT_AI_SIGNAL` events
