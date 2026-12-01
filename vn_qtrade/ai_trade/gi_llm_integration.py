"""
Native LLM Integration Module

A lightweight, dependency-free LLM integration for vn_qtrade trading decisions.
This module provides direct LLM API integration without external frameworks.
"""

import os
import sys
import asyncio
import json
from typing import Dict, Any, List, Optional
from datetime import datetime
from dotenv import load_dotenv

from vnpy_evo.trader.constant import Direction
from vnpy_evo.trader.object import TickData

# Load environment variables from .env file
load_dotenv()


class TradingThinkingAgent:
    """
    Native LLM-driven trading agent.

    A lightweight, dependency-free agent that directly integrates with LLM APIs
    to analyze market data and generate trading decisions.
    """

    def __init__(
        self,
        model_id: str = None,
        api_base: str = None,
        api_key: str = None,
    ):
        """
        Initialize the TradingThinkingAgent with native LLM capabilities.

        Args:
            model_id: LLM model identifier (loaded from .env if not provided)
            api_base: API base URL for OpenAI-compatible LLM (loaded from .env if not provided)
            api_key: API key for the LLM service (loaded from .env if not provided)
        """
        # Load configuration from environment variables
        self.model_id = model_id or os.getenv("LLM_MODEL_ID", "deepseek-chat")
        self.api_base = api_base or os.getenv("LLM_API_BASE", "https://api.deepseek.com/v1")
        self.api_key = api_key or os.getenv("LLM_API_KEY", "")
        self.temperature = float(os.getenv("LLM_TEMPERATURE", "0.3"))
        self.max_tokens = int(os.getenv("LLM_MAX_TOKENS", "2000"))
        self.timeout = int(os.getenv("API_TIMEOUT_MS", "60000")) / 1000  # Convert to seconds

        # Print configuration
        print(f"\n{'='*60}")
        print("Native LLM Trading Agent - Configuration")
        print(f"{'='*60}")
        print(f"Model ID: {self.model_id}")
        print(f"API Base: {self.api_base}")
        print(f"API Key: {'*' * (len(self.api_key) - 4) + self.api_key[-4:] if len(self.api_key) > 4 else 'Not set'}")
        print(f"Temperature: {self.temperature}")
        print(f"Max Tokens: {self.max_tokens}")
        print(f"Timeout: {self.timeout}s")
        print(f"{'='*60}\n")

        # Initialize client if possible
        self.client = None
        self.has_api_key = bool(self.api_key and self.api_key != "")

        if self.has_api_key:
            try:
                from openai import AsyncOpenAI
                self.client = AsyncOpenAI(
                    api_key=self.api_key,
                    base_url=self.api_base
                )
                print("[TradingThinkingAgent] ✓ LLM client initialized")
            except Exception as e:
                print(f"[TradingThinkingAgent] ⚠ Failed to initialize LLM client: {e}")
                self.has_api_key = False
        else:
            print("[TradingThinkingAgent] ℹ No API key found - using rule-based mode")

        # Market data cache
        self.market_data_cache = {}
        self.thought_history = []

    async def analyze_market_situation(
        self,
        tick: TickData,
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        """
        Analyze market situation using native LLM integration.

        Args:
            tick: Current market tick data
            context: Additional market context (positions, orders, etc.)

        Returns:
            Analysis result with reasoning and decision
        """
        # Update market data cache
        self.market_data_cache[tick.vt_symbol] = {
            "price": tick.last_price,
            "bid": tick.bid_price_1,
            "ask": tick.ask_price_1,
            "volume": tick.volume,
            "timestamp": tick.datetime
        }

        # Build analysis prompt
        analysis_prompt = self._build_analysis_prompt(tick, context or {})

        try:
            # Use native LLM for analysis
            if self.has_api_key and self.client:
                result = await self._call_llm_analysis(analysis_prompt, context or {})
            else:
                result = await self._fallback_reasoning(analysis_prompt)

            # Store thought in history
            self.thought_history.append({
                "timestamp": datetime.now(),
                "vt_symbol": tick.vt_symbol,
                "analysis": result,
                "price": tick.last_price
            })

            # Limit history size
            max_history = int(os.getenv("COGNITIVE_MAX_THOUGHT_HISTORY", "100"))
            if len(self.thought_history) > max_history:
                self.thought_history = self.thought_history[-max_history:]

            return result

        except Exception as e:
            print(f"[TradingThinkingAgent] Error in analysis: {e}")
            import traceback
            traceback.print_exc()
            return self._get_default_analysis(tick)

    async def _call_llm_analysis(
        self,
        prompt: str,
        context: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Call native LLM for market analysis."""
        try:
            # Prepare messages for LLM
            messages = [
                {
                    "role": "system",
                    "content": self._get_system_prompt()
                },
                {
                    "role": "user",
                    "content": prompt
                }
            ]

            # Make async LLM call
            response = await self.client.chat.completions.create(
                model=self.model_id,
                messages=messages,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                timeout=self.timeout
            )

            # Parse LLM response
            llm_response = response.choices[0].message.content

            # Extract JSON from markdown code blocks if present
            import re
            json_match = re.search(r'```(?:json)?\s*\n?({.*?})\n?```', llm_response, re.DOTALL)
            if json_match:
                llm_response = json_match.group(1)

            # Try to parse as JSON
            try:
                import json
                result = json.loads(llm_response)

                # Validate and normalize the result
                if "decision" not in result:
                    result["decision"] = {
                        "action": "hold",
                        "rationale": "No clear signal from LLM",
                        "risk_level": "moderate"
                    }

                result["reasoning_type"] = "native_llm"
                return result

            except json.JSONDecodeError:
                # If not JSON, create structured response
                return {
                    "reasoning_type": "native_llm",
                    "raw_response": llm_response,
                    "decision": {
                        "action": "monitor",
                        "rationale": f"LLM Analysis: {llm_response[:200]}",
                        "risk_level": "moderate"
                    },
                    "confidence": 0.6
                }

        except Exception as e:
            print(f"[TradingThinkingAgent] LLM call failed: {e}")
            raise

    def _get_system_prompt(self) -> str:
        """Get system prompt for LLM trading agent."""
        return """你是一个专业的加密货币交易分析专家。

你的任务是基于实时市场数据做出交易决策。请始终以JSON格式返回分析结果，包含以下字段：

{
  "understanding": {
    "market_regime": "趋势类型（trend_up/trend_down/sideways）",
    "confidence": "置信度（0.0-1.0）",
    "key_factors": ["关键因素1", "关键因素2"]
  },
  "decision": {
    "action": "交易动作（buy/sell/hold/monitor）",
    "rationale": "详细理由说明",
    "risk_level": "风险级别（low/moderate/high）",
    "expected_move": "预期走势"
  },
  "confidence": "整体置信度（0.0-1.0）"
}

重要原则：
1. 只在有明确信号时建议买入或卖出
2. 在市场不确定时保持观望
3. 始终考虑风险管理
4. 保持冷静理性，不受情绪影响
5. 回答简洁明了，理由充分
"""

    async def _fallback_reasoning(self, prompt: str) -> Dict[str, Any]:
        """Fallback reasoning when LLM is not available."""
        # Simple rule-based fallback without external dependencies
        return {
            "reasoning_type": "rule_based_fallback",
            "decision": {
                "action": "monitor",
                "rationale": "No API key configured - using rule-based mode",
                "risk_level": "low"
            },
            "confidence": 0.5,
            "understanding": {
                "market_regime": "unknown",
                "confidence": 0.5,
                "key_factors": ["no_data"]
            }
        }

    def _build_analysis_prompt(self, tick: TickData, context: Dict[str, Any]) -> str:
        """Build comprehensive analysis prompt from market data."""
        prompt = f"""
        分析以下加密货币市场数据并做出交易决策：

        当前数据：
        - 交易对: {tick.vt_symbol}
        - 最新价格: {tick.last_price}
        - 买一价: {tick.bid_price_1}
        - 卖一价: {tick.ask_price_1}
        - 成交量: {tick.volume}
        - 时间: {tick.datetime}

        市场上下文：
        {json.dumps(context, ensure_ascii=False, indent=2)}

        请基于以下框架进行分析：
        1. 市场态势理解（趋势、震荡、突破等）
        2. 技术分析（价格行为、成交量、波动率）
        3. 风险评估（潜在损失、最大回撤）
        4. 交易决策（买入、卖出、持有）
        5. 理由说明

        请以JSON格式返回分析结果。
        """
        return prompt

    def _get_default_analysis(self, tick: TickData) -> Dict[str, Any]:
        """Get default analysis when error occurs."""
        return {
            "reasoning_type": "default",
            "decision": {
                "action": "hold",
                "rationale": "分析系统暂时不可用，维持当前状态",
                "risk_level": "moderate"
            }
        }

    def should_trade(self, analysis: Dict[str, Any]) -> bool:
        """Determine if trading action should be taken."""
        decision = analysis.get("decision", {})
        action = decision.get("action", "hold").lower()

        # Only trade on strong signals
        strong_actions = ["buy", "sell", "long", "short"]

        # Check if action is in strong actions
        if action not in strong_actions:
            return False

        # Check confidence threshold
        confidence = analysis.get("confidence", 0.0)
        min_confidence = float(os.getenv("AI_MIN_CONFIDENCE", "0.6"))

        if confidence < min_confidence:
            return False

        # Check risk level
        risk_level = decision.get("risk_level", "").lower()
        if risk_level == "high":
            return False

        return True

    def get_trading_signal(self, analysis: Dict[str, Any], tick: TickData, tick_volume: float = 0.001) -> Optional[Dict[str, Any]]:
        """
        Extract trading signal from analysis.

        Args:
            analysis: The LLM analysis result.
            tick: Current tick data.
            tick_volume: Base volume unit (adjust for contract min size).

        Returns:
            Trading signal dict or None
        """
        if not self.should_trade(analysis):
            return None

        decision = analysis.get("decision", {})
        action = decision.get("action", "").lower()

        # Map action to direction
        direction_map = {
            "buy": Direction.LONG,
            "long": Direction.LONG,
            "sell": Direction.SHORT,
            "short": Direction.SHORT,
        }

        direction = direction_map.get(action)
        if not direction:
            return None

        # Extract or calculate trade parameters
        price = tick.last_price
        # Use LLM suggested volume or default to a small test amount
        # For production, should be dynamically calculated from account balance and risk %
        volume = signal_analysis.get("volume", tick_volume)

        return {
            "vt_symbol": tick.vt_symbol,
            "direction": direction,
            "price": price,
            "volume": volume,
            "rationale": decision.get("rationale", ""),
            "confidence": analysis.get("understanding", {}).get("confidence", 0.5),
            "tqr_score": analysis.get("tqr_score", 0.0),
            "analysis": analysis
        }

    def get_thought_history(self) -> List[Dict[str, Any]]:
        """Get the complete thought history."""
        return self.thought_history

    def clear_history(self):
        """Clear thought history."""
        self.thought_history = []

    async def analyze_position_portfolio(
        self,
        main_engine,
        vt_symbol: str = None,
        interval: str = "1h",
        lookback_days: int = 7,
        force_analysis: bool = False
    ) -> Dict[str, Any]:
        """
        分析持仓品种的LLM思考分析（一次性分析，不生成交易信号）

        Args:
            main_engine: 主引擎实例，用于获取持仓和K线数据
            vt_symbol: 要分析的品种代码，如果为None则分析所有持仓品种
            interval: K线时间周期 (1m, 5m, 15m, 1h, 4h, 1d)
            lookback_days: 回看天数
            force_analysis: 是否强制分析（即使没有持仓也允许分析指定品种）

        Returns:
            Dict[str, Any]: 包含分析结果的字典
        """
        try:
            # 获取当前持仓
            all_positions = main_engine.get_all_positions()

            # 过滤有持仓的品种（添加类型检查）
            active_positions = []
            for p in all_positions:
                # 检查是否为 PositionData 对象
                if not hasattr(p, 'volume') or not hasattr(p, 'vt_symbol'):
                    print(f"[TradingThinkingAgent] 警告: 跳过无效的持仓对象: {type(p)}")
                    continue

                # 检查是否有有效持仓量
                try:
                    if p.volume > 0 and (vt_symbol is None or p.vt_symbol == vt_symbol):
                        active_positions.append(p)
                except (TypeError, AttributeError) as e:
                    print(f"[TradingThinkingAgent] 警告: 跳过无效持仓 (错误: {e}): {p}")
                    continue

            # 如果没有持仓且不是强制分析，返回空
            if not active_positions:
                # 如果指定了具体品种且允许强制分析，则创建虚拟持仓进行分析
                if vt_symbol and force_analysis:
                    # 创建虚拟持仓（用于分析，没有实际持仓）
                    virtual_position = self._create_virtual_position(
                        main_engine, vt_symbol
                    )
                    if virtual_position:
                        active_positions = [virtual_position]
                        print(f"[TradingThinkingAgent] 无持仓分析模式: {vt_symbol}")
                    else:
                        return {
                            "analysis_type": "position_portfolio",
                            "status": "error",
                            "error_message": f"无法分析 {vt_symbol}，交易对不存在或无法获取数据"
                        }
                else:
                    return {
                        "analysis_type": "position_portfolio",
                        "status": "no_positions",
                        "message": "当前没有持仓或指定品种无持仓"
                    }

            # 存储所有品种的分析结果
            all_analysis = {
                "analysis_type": "position_portfolio",
                "timestamp": datetime.now().isoformat(),
                "analyzed_symbols": [],
                "portfolio_summary": {},
                "individual_analyses": []
            }

            # 逐个分析持仓品种
            for position in active_positions:
                # 再次验证位置对象类型
                if not hasattr(position, 'vt_symbol'):
                    print(f"[TradingThinkingAgent] 警告: 跳过无效的持仓对象 (无vt_symbol): {type(position)}")
                    continue

                vt_symbol = position.vt_symbol

                try:
                    # 获取K线数据
                    bars = self._get_kline_data(main_engine, vt_symbol, interval, lookback_days)

                    if not bars or len(bars) < 10:
                        continue

                    # 生成K线上下文
                    kline_context = self._generate_kline_context(bars, position)

                    # 构建分析提示词
                    analysis_prompt = self._build_position_analysis_prompt(
                        vt_symbol, position, kline_context
                    )

                    # 调用LLM进行思考分析
                    if self.has_api_key and self.client:
                        llm_analysis = await self._call_llm_analysis(analysis_prompt, {
                            "position": position.__dict__,
                            "kline_context": kline_context
                        })
                    else:
                        llm_analysis = await self._fallback_reasoning(analysis_prompt)

                    # 记录分析结果（不生成交易信号）
                    analysis_result = {
                        "vt_symbol": vt_symbol,
                        "position": {
                            "direction": position.direction.value,
                            "volume": position.volume,
                            "price": position.price,
                            "pnl": position.pnl,
                            "pnl_ratio": getattr(position, 'pnlRatio', 0.0)
                        },
                        "kline_context": kline_context,
                        "llm_analysis": llm_analysis,
                        "analysis_timestamp": datetime.now().isoformat()
                    }

                    all_analysis["individual_analyses"].append(analysis_result)
                    all_analysis["analyzed_symbols"].append(vt_symbol)

                except Exception as e:
                    print(f"[TradingThinkingAgent] 分析品种 {vt_symbol} 时出错: {e}")
                    continue

            # 生成组合总结
            if all_analysis["individual_analyses"]:
                all_analysis["portfolio_summary"] = self._generate_portfolio_summary(
                    all_analysis["individual_analyses"]
                )

            return all_analysis

        except Exception as e:
            print(f"[TradingThinkingAgent] 持仓分析出错: {e}")
            import traceback
            traceback.print_exc()
            return {
                "analysis_type": "position_portfolio",
                "status": "error",
                "error_message": str(e),
                "timestamp": datetime.now().isoformat()
            }

    def _get_kline_data(
        self,
        main_engine,
        vt_symbol: str,
        interval: str,
        lookback_days: int
    ) -> List[Dict[str, Any]]:
        """获取K线数据"""
        try:
            from vnpy_evo.trader.constant import Interval

            # 转换间隔格式
            interval_map = {
                "1m": Interval.MINUTE,
                "5m": Interval.MINUTE,
                "15m": Interval.MINUTE,
                "1h": Interval.HOUR,
                "4h": Interval.HOUR,
                "1d": Interval.DAILY
            }

            vnpy_interval = interval_map.get(interval, Interval.HOUR)

            # 计算开始日期
            from datetime import datetime, timedelta
            end_date = datetime.now()
            start_date = end_date - timedelta(days=lookback_days)
            start_str = start_date.strftime("%Y%m%d")

            # 尝试从CryptoEngineBase获取K线数据（如果存在）
            # CryptoEngineBase是OKXEngine的基类，有get_kline方法
            try:
                # 检查main_engine是否有get_kline方法（CryptoEngineBase）
                if hasattr(main_engine, 'get_kline'):
                    df = main_engine.get_kline(vt_symbol, interval, as_df=True)
                    if df is not None and not df.empty:
                        # 转换为字典格式
                        kline_data = []
                        for index, row in df.iterrows():
                            kline_data.append({
                                "datetime": index.isoformat(),
                                "open": float(row['open']),
                                "high": float(row['high']),
                                "low": float(row['low']),
                                "close": float(row['close']),
                                "volume": float(row['volume'])
                            })
                        return kline_data
            except Exception as e:
                print(f"[TradingThinkingAgent] CryptoEngineBase方式获取K线失败: {e}")

            # 如果CryptoEngineBase方法失败，尝试通过gateway查询
            try:
                # 获取交易所名称和合约代码
                from vnpy_evo.trader.utility import extract_vt_symbol
                symbol, exchange_name = extract_vt_symbol(vt_symbol)

                # 找到OKX gateway
                gateway = None
                for gw_name, gw in main_engine.gateways.items():
                    if 'OKX' in gw_name.upper():
                        gateway = gw
                        break

                if gateway:
                    from vnpy_evo.trader.object import HistoryRequest
                    from vnpy_evo.trader.constant import Exchange

                    # 创建历史数据请求
                    history_req = HistoryRequest(
                        symbol=vt_symbol,
                        exchange=Exchange.OKX,
                        start=start_date,
                        end=end_date,
                        interval=vnpy_interval
                    )

                    # 通过gateway查询历史数据
                    bars = gateway.query_history(history_req)

                    if bars:
                        # 转换为字典格式
                        kline_data = []
                        for bar in bars:
                            kline_data.append({
                                "datetime": bar.datetime.isoformat(),
                                "open": bar.open_price,
                                "high": bar.high_price,
                                "low": bar.low_price,
                                "close": bar.close_price,
                                "volume": bar.volume,
                                "turnover": getattr(bar, 'turnover', 0.0)
                            })
                        return kline_data
            except Exception as e:
                print(f"[TradingThinkingAgent] Gateway方式获取K线失败: {e}")

            # 如果都失败，返回空列表
            print(f"[TradingThinkingAgent] 无法获取{vt_symbol}的K线数据")
            return []

        except Exception as e:
            print(f"[TradingThinkingAgent] 获取K线数据失败: {e}")
            import traceback
            traceback.print_exc()
            return []

    def _generate_kline_context(self, bars: List[Dict], position) -> Dict[str, Any]:
        """生成K线上下文分析"""
        if not bars:
            return {}

        try:
            # 基础统计
            closes = [bar["close"] for bar in bars]
            volumes = [bar["volume"] for bar in bars]
            highs = [bar["high"] for bar in bars]
            lows = [bar["low"] for bar in bars]

            # 计算技术指标
            current_price = closes[-1]
            price_change = current_price - closes[0]
            price_change_pct = (price_change / closes[0]) * 100

            # 计算波动率
            price_changes = [(closes[i] - closes[i-1]) / closes[i-1] for i in range(1, len(closes))]
            volatility = (sum([x**2 for x in price_changes]) / len(price_changes)) ** 0.5 * 100

            # 计算移动平均线
            def moving_average(data, window):
                if len(data) < window:
                    return sum(data) / len(data)
                return sum(data[-window:]) / window

            ma5 = moving_average(closes, min(5, len(closes)))
            ma20 = moving_average(closes, min(20, len(closes)))

            # 计算RSI
            def calculate_rsi(prices, window=14):
                if len(prices) < window + 1:
                    return 50.0

                deltas = [prices[i] - prices[i-1] for i in range(1, len(prices))]
                gains = [d if d > 0 else 0 for d in deltas]
                losses = [-d if d < 0 else 0 for d in deltas]

                avg_gain = sum(gains[-window:]) / window
                avg_loss = sum(losses[-window:]) / window

                if avg_loss == 0:
                    return 100.0

                rs = avg_gain / avg_loss
                rsi = 100 - (100 / (1 + rs))
                return rsi

            rsi = calculate_rsi(closes)

            # 价格位置（在近期高低点中的位置）
            recent_high = max(highs[-20:]) if len(highs) >= 20 else max(highs)
            recent_low = min(lows[-20:]) if len(lows) >= 20 else min(lows)
            price_position = ((current_price - recent_low) / (recent_high - recent_low)) * 100

            # 成交量分析
            avg_volume = sum(volumes) / len(volumes)
            recent_volume = volumes[-1]
            volume_ratio = recent_volume / avg_volume if avg_volume > 0 else 1.0

            # 趋势判断
            def get_trend(ma_fast, ma_slow):
                if ma_fast > ma_slow * 1.02:
                    return "上升趋势"
                elif ma_fast < ma_slow * 0.98:
                    return "下降趋势"
                else:
                    return "震荡"

            trend = get_trend(ma5, ma20)

            return {
                "price_analysis": {
                    "current_price": current_price,
                    "price_change": price_change,
                    "price_change_pct": price_change_pct,
                    "volatility_pct": volatility,
                    "price_position_pct": price_position
                },
                "technical_indicators": {
                    "ma5": ma5,
                    "ma20": ma20,
                    "rsi": rsi,
                    "trend": trend
                },
                "volume_analysis": {
                    "avg_volume": avg_volume,
                    "recent_volume": recent_volume,
                    "volume_ratio": volume_ratio
                },
                "bars_count": len(bars),
                "period_start": bars[0]["datetime"],
                "period_end": bars[-1]["datetime"]
            }

        except Exception as e:
            print(f"[TradingThinkingAgent] 生成K线上下文失败: {e}")
            return {}

    def _build_position_analysis_prompt(
        self,
        vt_symbol: str,
        position,
        kline_context: Dict[str, Any]
    ) -> str:
        """构建持仓分析提示词"""
        pos_direction = position.direction.value
        pos_volume = position.volume
        pos_price = position.price
        pos_pnl = position.pnl
        pos_pnl_ratio = getattr(position, 'pnlRatio', 0.0)

        # 技术指标摘要
        tech_summary = ""
        if kline_context:
            tech = kline_context.get("technical_indicators", {})
            price_analysis = kline_context.get("price_analysis", {})
            volume_analysis = kline_context.get("volume_analysis", {})

            tech_summary = f"""
技术指标摘要：
- 当前价格: {price_analysis.get('current_price', 'N/A')}
- 价格变动: {price_analysis.get('price_change_pct', 0):.2f}%
- 波动率: {price_analysis.get('volatility_pct', 0):.2f}%
- MA5: {tech.get('ma5', 'N/A')}
- MA20: {tech.get('ma20', 'N/A')}
- RSI: {tech.get('rsi', 50):.2f}
- 趋势: {tech.get('trend', '未知')}
- 成交量比率: {volume_analysis.get('volume_ratio', 1.0):.2f}
- 价格位置: {price_analysis.get('price_position_pct', 50):.2f}% (在近期高低点中)
            """

        prompt = f"""
作为专业的加密货币交易分析师，请对以下持仓进行深入思考分析：

【持仓信息】
- 交易对: {vt_symbol}
- 持仓方向: {pos_direction}
- 持仓量: {pos_volume}
- 开仓价格: {pos_price}
- 当前盈亏: {pos_pnl:.2f}
- 盈亏比例: {pos_pnl_ratio:.2f}%

【技术面分析】
{tech_summary}

请从以下维度进行深度思考分析：
1. 当前持仓的风险收益状况评估
2. 基于技术指标的价格走势判断
3. 市场情绪和资金流向分析
4. 潜在的关键价位（支撑/阻力）
5. 风险管理建议和注意事项
6. 后市可能的发展情景

注意：这是纯粹的分析思考，不涉及具体的买卖信号生成。

请以JSON格式返回分析结果：
{{
  "analysis_type": "position_thinking",
  "risk_assessment": {{
    "risk_level": "风险级别(low/moderate/high)",
    "risk_factors": ["风险因素1", "风险因素2"],
    "max_potential_loss": "最大潜在损失评估"
  }},
  "technical_outlook": {{
    "trend_assessment": "趋势评估",
    "key_levels": ["关键支撑位", "关键阻力位"],
    "technical_score": "技术面评分(0-100)"
  }},
  "market_sentiment": {{
    "sentiment": "市场情绪(bullish/bearish/neutral)",
    "momentum": "动量状况(strong/moderate/weak)",
    "liquidity": "流动性状况"
  }},
  "scenarios": [
    {{
      "scenario": "情景描述",
      "probability": "概率评估",
      "action_plan": "应对策略"
    }}
  ],
  "overall_assessment": "综合评估总结",
  "key_insights": ["关键洞察1", "关键洞察2"]
}}
        """

        return prompt

    def _create_virtual_position(self, main_engine, vt_symbol: str):
        """
        创建虚拟持仓（用于无持仓分析模式）

        Args:
            main_engine: 主引擎实例
            vt_symbol: 要分析的品种代码

        Returns:
            PositionData or None: 虚拟持仓对象，如果失败返回None
        """
        try:
            # 获取合约信息
            okx_gateway = None
            for gw_name, gw in main_engine.gateways.items():
                if 'OKX' in gw_name.upper():
                    okx_gateway = gw
                    break

            if not okx_gateway:
                return None

            # 检查交易对是否存在
            contract = okx_gateway.get_contract_by_symbol(vt_symbol)
            if not contract:
                print(f"[TradingThinkingAgent] 交易对不存在: {vt_symbol}")
                return None

            # 创建虚拟持仓对象
            from vnpy_evo.trader.object import PositionData
            from vnpy_evo.trader.constant import Exchange, Direction

            # 从合约信息中推断当前价格（使用合约名称）
            current_price = 50000.0  # 默认价格，实际分析时使用K线数据中的最新价格

            position = PositionData(
                symbol=vt_symbol,
                exchange=Exchange.OKX,
                direction=Direction.NET,  # 无持仓方向
                volume=0.0,  # 虚拟持仓量为0
                price=current_price,
                pnl=0.0,
                gateway_name=contract.gateway_name
            )

            # 添加虚拟持仓标识
            position.is_virtual = True
            position.virtual_note = f"无持仓分析模式 - 仅技术面分析，无持仓风险"
            position.lever = 1.0  # 无持仓杠杆
            position.liqPrice = 0.0  # 无强平价

            return position

        except Exception as e:
            print(f"[TradingThinkingAgent] 创建虚拟持仓失败: {e}")
            return None

    async def analyze_market_symbol(
        self,
        main_engine,
        vt_symbol: str,
        interval: str = "1h",
        lookback_days: int = 7
    ) -> Dict[str, Any]:
        """
        分析特定交易对的市场行情（无需持仓）

        这是一个专门用于分析指定交易对的技术面分析功能，
        即使没有持仓也可以使用。适用于：
        - 市场监控
        - 技术面分析
        - 入场点评估

        Args:
            main_engine: 主引擎实例，用于获取K线数据
            vt_symbol: 要分析的品种代码，如 "BTCUSDT_SWAP_OKX"
            interval: K线时间周期 (1m, 5m, 15m, 1h, 4h, 1d)
            lookback_days: 回看天数

        Returns:
            Dict[str, Any]: 包含分析结果的字典
        """
        try:
            print(f"[TradingThinkingAgent] 开始市场行情分析: {vt_symbol}")

            # 使用强制分析模式分析指定交易对
            result = await self.analyze_position_portfolio(
                main_engine=main_engine,
                vt_symbol=vt_symbol,
                interval=interval,
                lookback_days=lookback_days,
                force_analysis=True  # 启用强制分析模式
            )

            # 标记为市场分析模式
            if result.get("status") == "success":
                result["analysis_mode"] = "market_symbol_analysis"
                result["note"] = f"市场行情分析模式 - 无持仓，仅技术面分析"

                # 更新各品种的分析标记
                for analysis in result.get("individual_analyses", []):
                    analysis["analysis_mode"] = "market_analysis"
                    position = analysis.get("position", {})
                    # 在市场分析模式下，添加说明
                    position["note"] = "无持仓 - 纯技术面分析"

                print(f"[TradingThinkingAgent] 市场行情分析完成: {vt_symbol}")

            return result

        except Exception as e:
            print(f"[TradingThinkingAgent] 市场分析出错: {e}")
            import traceback
            traceback.print_exc()
            return {
                "analysis_type": "market_symbol_analysis",
                "status": "error",
                "error_message": str(e),
                "timestamp": datetime.now().isoformat()
            }

    def _generate_portfolio_summary(self, individual_analyses: List[Dict]) -> Dict[str, Any]:
        """生成投资组合总结"""
        try:
            total_pnl = sum([a["position"]["pnl"] for a in individual_analyses])
            avg_pnl_ratio = sum([a["position"]["pnl_ratio"] for a in individual_analyses]) / len(individual_analyses)

            # 统计持仓方向
            long_positions = len([a for a in individual_analyses if a["position"]["direction"] == "LONG"])
            short_positions = len([a for a in individual_analyses if a["position"]["direction"] == "SHORT"])

            # 技术面评分统计
            technical_scores = []
            for analysis in individual_analyses:
                llm = analysis.get("llm_analysis", {})
                if "technical_outlook" in llm and "technical_score" in llm["technical_outlook"]:
                    try:
                        score = float(llm["technical_outlook"]["technical_score"])
                        technical_scores.append(score)
                    except:
                        pass

            avg_technical_score = sum(technical_scores) / len(technical_scores) if technical_scores else 50.0

            # 风险统计
            high_risk_count = 0
            for analysis in individual_analyses:
                llm = analysis.get("llm_analysis", {})
                if "risk_assessment" in llm and llm["risk_assessment"].get("risk_level") == "high":
                    high_risk_count += 1

            return {
                "total_pnl": total_pnl,
                "avg_pnl_ratio": avg_pnl_ratio,
                "position_distribution": {
                    "long": long_positions,
                    "short": short_positions,
                    "total": len(individual_analyses)
                },
                "avg_technical_score": avg_technical_score,
                "high_risk_positions": high_risk_count,
                "portfolio_health": "良好" if avg_pnl_ratio > 0 and high_risk_count == 0 else "需要关注"
            }

        except Exception as e:
            print(f"[TradingThinkingAgent] 生成组合总结失败: {e}")
            return {}
