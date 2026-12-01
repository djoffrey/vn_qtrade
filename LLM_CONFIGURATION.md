# LLM Configuration Guide

## 📋 Overview

The TradingThinkingAgent uses environment variables from `.env` files to configure the LLM integration. The configuration has been **fixed** to ensure proper loading of API credentials and settings.

## ✅ Configuration Fixed

**Problem**: The `.env` files were using `OPENAI_*` variable names, but the code was looking for `LLM_*` variables.

**Solution**: Updated both `.env` files to use the correct variable names that match what the code expects.

## 🔧 Required Environment Variables

### Primary Configuration (Required)

| Variable | Description | Example Value |
|----------|-------------|---------------|
| `LLM_API_KEY` | Your LLM API key | `sk-0517af05e61841e4a76340b41f77e647` |
| `LLM_API_BASE` | API base URL | `https://api.deepseek.com/v1` |
| `LLM_MODEL_ID` | Model identifier | `deepseek-chat` |

### Optional Configuration

| Variable | Description | Default Value |
|----------|-------------|---------------|
| `LLM_TEMPERATURE` | Creativity level (0.0-1.0) | `0.3` |
| `LLM_MAX_TOKENS` | Maximum response tokens | `2000` |
| `COGNITIVE_MAX_THOUGHT_HISTORY` | Max thought history entries | `100` |
| `API_TIMEOUT_MS` | Request timeout in milliseconds | `60000` |

## 📁 File Locations

The `.env` files exist in two locations:

1. **Main directory**: `/home/joffrey/projects/vn_qtrade/.env`
2. **Strategy directory**: `/home/joffrey/projects/vn_qtrade/strategy/.env`

Both files contain the same LLM configuration.

## 🚀 Current Configuration

```bash
# LLM API Key
LLM_API_KEY="sk-0517af05e61841e4a76340b41f77e647"

# LLM API Base URL
LLM_API_BASE="https://api.deepseek.com/v1"

# LLM Model ID
LLM_MODEL_ID="deepseek-chat"

# LLM Configuration
LLM_TEMPERATURE=0.3
LLM_MAX_TOKENS=2000
COGNITIVE_MAX_THOUGHT_HISTORY=100
API_TIMEOUT_MS=60000
```

## 🔍 How It Works

1. **Loading**: The `TradingThinkingAgent.__init__()` method calls `load_dotenv()` at module import time
2. **Reading**: It reads environment variables using `os.getenv()`
3. **Initialization**: If an API key is found, it initializes the AsyncOpenAI client
4. **Fallback**: If no API key is found, it operates in "rule-based mode"

## ✅ Verification

When you start the system, you should see output like:

```
============================================================
Native LLM Trading Agent - Configuration
============================================================
Model ID: deepseek-chat
API Base: https://api.deepseek.com/v1
API Key: ************************e647
Temperature: 0.3
Max Tokens: 2000
Timeout: 60.0s
============================================================

[TradingThinkingAgent] ✓ LLM client initialized
```

## 🧪 Testing LLM Configuration

### Test 1: Check if environment variables are loaded

```python
import os
from dotenv import load_dotenv

load_dotenv()

print(f"LLM_API_KEY: {os.getenv('LLM_API_KEY', 'NOT SET')}")
print(f"LLM_API_BASE: {os.getenv('LLM_API_BASE', 'NOT SET')}")
print(f"LLM_MODEL_ID: {os.getenv('LLM_MODEL_ID', 'NOT SET')}")
```

### Test 2: Initialize TradingThinkingAgent

```python
from vn_qtrade.ai_trade.gi_llm_integration import TradingThinkingAgent

agent = TradingThinkingAgent()
print(f"Has API key: {agent.has_api_key}")
print(f"Client initialized: {agent.client is not None}")
```

### Test 3: Run a simple analysis

```python
import asyncio
from vn_qtrade.ai_trade.gi_llm_integration import TradingThinkingAgent

async def test_llm():
    agent = TradingThinkingAgent()
    result = await agent._fallback_reasoning("test prompt")
    print(f"Result: {result}")

asyncio.run(test_llm())
```

## 🔄 Changing LLM Provider

To use a different LLM provider, update the `.env` file:

### DeepSeek (Current)
```bash
LLM_API_KEY="your_deepseek_key"
LLM_API_BASE="https://api.deepseek.com/v1"
LLM_MODEL_ID="deepseek-chat"
```

### OpenAI
```bash
LLM_API_KEY="sk-your_openai_key"
LLM_API_BASE="https://api.openai.com/v1"
LLM_MODEL_ID="gpt-4"
```

### ModelScope
```bash
LLM_API_KEY="your_modelscope_key"
LLM_API_BASE="https://api-inference.modelscope.cn/v1/"
LLM_MODEL_ID="Qwen/Qwen3-235B-A22B-Instruct-2507"
```

### MiniMax
```bash
LLM_API_KEY="your_minimax_key"
LLM_API_BASE="https://api.minimax.io/v1"
LLM_MODEL_ID="MiniMax-M2"
```

### Moonshot (Kimi)
```bash
LLM_API_KEY="sk-your_moonshot_key"
LLM_API_BASE="https://api.moonshot.cn"
LLM_MODEL_ID="kimi-k2-turbo-preview"
```

## ⚠️ Important Notes

1. **API Key Security**: Never commit your `.env` file to version control
2. **Loading Time**: Environment variables are loaded when the module is imported
3. **Multiple .env files**: The `load_dotenv()` function searches up the directory tree, so having `.env` in both locations is fine
4. **Required for Full Functionality**: Without an API key, the system falls back to rule-based mode

## 🎯 Usage with Trading System

When you run `python strategy/run.py`, the system will:

1. Load the `.env` file from the strategy directory
2. Initialize `TradingThinkingAgent` with your LLM configuration
3. Make the agent available as `thinking_agent` in REPL
4. Enable full LLM-powered market analysis

## 📚 See Also

- `AI_POSITION_ANALYSIS_USAGE.md` - How to use the analysis features
- `ENHANCEMENT_SUMMARY.md` - Feature enhancement details
- `gi_llm_integration.py` - Source code for LLM integration

---

**Status**: ✅ Configuration Fixed and Ready
**Updated**: 2025-11-05
