"""
AI Agent Engine

The "Brain" of the AI trading system.
"""

import asyncio
from datetime import datetime
from typing import Dict, Any
from vnpy_evo.trader.engine import BaseEngine, MainEngine, EventEngine
from vnpy_evo.trader.event import EVENT_TICK
from vnpy_evo.trader.object import TickData

from .base import EVENT_AI_SIGNAL, SignalData
from .gi_llm_integration import TradingThinkingAgent
from vnpy_evo.trader.constant import Direction


class AIAgentEngine(BaseEngine):
    """
    The AIAgentEngine is responsible for:
    1.  Listening to market data events (e.g., ticks, bars).
    2.  Maintaining a "world model" of the market.
    3.  Running AI agents (LLM, ML, RL, etc.) to analyze the data.
    4.  Generating trading signals (SignalData).
    5.  Emitting these signals as EVENT_AI_SIGNAL to the event bus.
    """

    def __init__(self, main_engine: MainEngine, event_engine: EventEngine):
        """
        Constructor
        """
        super().__init__(main_engine, event_engine, "AIAgent")

        # Initialize LLM-driven trading thinking agent
        self.thinking_agent = TradingThinkingAgent()

        # Configuration
        self.analysis_enabled = True
        self.thinking_interval = 5  # Analyze every 5 ticks
        self.tick_counter = {}

        self.register_event()

        self.write_log("AIAgentEngine initialized with LLM thinking capabilities")

    def write_log(self, msg: str) -> None:
        """
        Write a log message.
        """
        print(f"[AIAgentEngine] {msg}")

    def log_info(self, msg: str) -> None:
        """Log info message."""
        self.write_log(msg)

    def log_error(self, msg: str) -> None:
        """Log error message."""
        print(f"[AIAgentEngine ERROR] {msg}")

    def log_debug(self, msg: str) -> None:
        """Log debug message."""
        print(f"[AIAgentEngine DEBUG] {msg}")

    def register_event(self) -> None:
        """
        Register event listeners.
        The AI engine needs to listen to market data to make decisions.
        """
        #self.event_engine.register(EVENT_TICK, self.process_tick_event)
        pass

    def process_tick_event(self, event) -> None:
        """
        Process incoming tick data.
        This is where the AI's core logic begins.
        """
        tick: TickData = event.data

        # Update tick counter for this symbol
        vt_symbol = tick.vt_symbol
        self.tick_counter[vt_symbol] = self.tick_counter.get(vt_symbol, 0) + 1

        # Use LLM to analyze market and make decisions
        if self.analysis_enabled:
            try:
                # Get current context (positions, orders, etc.)
                context = self._get_market_context(vt_symbol)

                # Analyze market with LLM
                analysis = asyncio.run(
                    self.thinking_agent.analyze_market_situation(tick, context)
                )

                # Log analysis result
                self.write_log(
                    f"LLM Analysis for {vt_symbol}: {analysis.get('decision', {}).get('rationale', 'No action')}"
                )

                # Generate trading signal if decision warrants action
                signal = self.thinking_agent.get_trading_signal(analysis, tick)
                if signal:
                    self.generate_llm_signal(signal)

            except Exception as e:
                self.write_log(f"Error in LLM analysis: {e}")
                # Fallback to simple threshold logic
                self._fallback_tick_processing(tick)

    def _get_market_context(self, vt_symbol: str) -> dict:
        """Get current market context for analysis."""
        try:
            positions = self.main_engine.get_all_positions()
            orders = self.main_engine.get_all_active_orders()
            accounts = self.main_engine.get_all_accounts()

            return {
                "positions": [
                    {
                        "vt_symbol": p.vt_symbol,
                        "direction": p.direction.value,
                        "volume": p.volume,
                        "pnl": p.pnl
                    }
                    for p in positions if p.vt_symbol == vt_symbol
                ],
                "active_orders": len([
                    o for o in orders if o.vt_symbol == vt_symbol
                ]),
                "account_balance": accounts[0].balance if accounts else 0,
                "analysis_time": self.tick_counter.get(vt_symbol, 0)
            }
        except Exception as e:
            self.write_log(f"Error getting market context: {e}")
            return {}

    def _fallback_tick_processing(self, tick: TickData) -> None:
        """Fallback simple logic when LLM analysis fails."""
        # Use a percentage-based threshold instead of hardcoded value
        # 5% below a rounded reference price (adapts to market regime)
        pass

    def generate_llm_signal(self, signal_data: dict) -> None:
        """Generate signal from LLM analysis."""
        self.generate_signal(
            vt_symbol=signal_data["vt_symbol"],
            direction=signal_data["direction"],
            price=signal_data["price"],
            volume=signal_data["volume"],
            agent_id="LLMThinkingAgent",
            rationale=signal_data["rationale"]
        )

    def generate_signal(
        self,
        vt_symbol: str,
        direction: Direction,
        price: float,
        volume: float,
        agent_id: str,
        rationale: str
    ) -> None:
        """
        Creates and emits an AI signal event.
        """
        signal = SignalData(
            vt_symbol=vt_symbol,
            direction=direction,
            price=price,
            volume=volume,
            agent_id=agent_id,
            rationale=rationale
        )

        self.event_engine.put(EVENT_AI_SIGNAL, signal)
        self.write_log(f"AI Agent [{agent_id}] generated signal: {direction.value} {volume} {vt_symbol} @ {price}")

    def close(self) -> None:
        """
        Stop the engine.
        """
        # Unregister event listeners if needed
        pass

    async def analyze_positions(self, vt_symbol: str = None, interval: str = "1h", lookback_days: int = 7) -> Dict[str, Any]:
        """
        分析持仓品种的LLM思考（一次性分析，不生成交易信号）

        Args:
            vt_symbol: 要分析的品种代码，如果为None则分析所有持仓品种
            interval: K线时间周期 (1m, 5m, 15m, 1h, 4h, 1d)
            lookback_days: 回看天数

        Returns:
            Dict[str, Any]: 包含分析结果的字典
        """
        try:
            self.write_log(f"开始分析持仓品种... (vt_symbol={vt_symbol}, interval={interval})")

            # 调用TradingThinkingAgent的分析方法
            analysis_result = await self.thinking_agent.analyze_position_portfolio(
                main_engine=self.main_engine,
                vt_symbol=vt_symbol,
                interval=interval,
                lookback_days=lookback_days
            )

            # 记录分析结果
            if analysis_result.get("status") == "no_positions":
                self.write_log("当前没有持仓需要分析")
            elif analysis_result.get("status") == "error":
                self.write_log(f"持仓分析出错: {analysis_result.get('error_message', '未知错误')}")
            else:
                # 成功分析
                analyzed_count = len(analysis_result.get("analyzed_symbols", []))
                self.write_log(f"成功分析 {analyzed_count} 个持仓品种")

                # 打印组合总结
                portfolio_summary = analysis_result.get("portfolio_summary", {})
                if portfolio_summary:
                    total_pnl = portfolio_summary.get("total_pnl", 0)
                    avg_pnl_ratio = portfolio_summary.get("avg_pnl_ratio", 0)
                    health = portfolio_summary.get("portfolio_health", "未知")

                    self.write_log(f"\n=== 投资组合分析总结 ===")
                    self.write_log(f"总盈亏: {total_pnl:.2f}")
                    self.write_log(f"平均盈亏比例: {avg_pnl_ratio:.2f}%")
                    self.write_log(f"组合健康度: {health}")
                    self.write_log("=" * 30)

                # 打印各品种分析摘要
                for analysis in analysis_result.get("individual_analyses", []):
                    vt_sym = analysis.get("vt_symbol", "")
                    position = analysis.get("position", {})
                    llm = analysis.get("llm_analysis", {})

                    direction = position.get("direction", "")
                    pnl_ratio = position.get("pnl_ratio", 0)

                    # 获取技术面评分
                    tech_score = 50
                    if "technical_outlook" in llm and "technical_score" in llm["technical_outlook"]:
                        try:
                            tech_score = float(llm["technical_outlook"]["technical_score"])
                        except:
                            pass

                    self.write_log(f"\n[{vt_sym}] {direction} | 盈亏: {pnl_ratio:.2f}% | 技术评分: {tech_score}")

                    # 获取关键洞察
                    if "key_insights" in llm:
                        insights = llm["key_insights"]
                        for insight in insights[:2]:  # 只显示前2个洞察
                            self.write_log(f"  • {insight}")

            return analysis_result

        except Exception as e:
            error_msg = f"持仓分析执行出错: {e}"
            self.write_log(error_msg)
            import traceback
            traceback.print_exc()

            return {
                "analysis_type": "position_portfolio",
                "status": "error",
                "error_message": str(e),
                "timestamp": datetime.now().isoformat()
            }

    def trigger_position_analysis(self, vt_symbol: str = None, interval: str = "1h", lookback_days: int = 7) -> None:
        """
        触发一次性持仓分析（非异步版本，便于调用）

        Args:
            vt_symbol: 要分析的品种代码，如果为None则分析所有持仓品种
            interval: K线时间周期
            lookback_days: 回看天数
        """
        import asyncio

        # 运行异步分析
        asyncio.run(
            self.analyze_positions(
                vt_symbol=vt_symbol,
                interval=interval,
                lookback_days=lookback_days
            )
        )

    async def analyze_market(
        self,
        vt_symbol: str,
        interval: str = "1h",
        lookback_days: int = 7
    ) -> Dict[str, Any]:
        """
        分析特定交易对的市场行情（无需持仓）

        这是一个专门用于分析指定交易对的技术面分析功能，
        即使没有持仓也可以使用。

        Args:
            vt_symbol: 要分析的品种代码，如 "BTCUSDT_SWAP_OKX"
            interval: K线时间周期 (1m, 5m, 15m, 1h, 4h, 1d)
            lookback_days: 回看天数

        Returns:
            Dict[str, Any]: 包含分析结果的字典
        """
        try:
            self.write_log(f"开始市场行情分析: {vt_symbol}")

            # 调用TradingThinkingAgent的市场分析功能
            analysis_result = await self.thinking_agent.analyze_market_symbol(
                main_engine=self.main_engine,
                vt_symbol=vt_symbol,
                interval=interval,
                lookback_days=lookback_days
            )

            # 记录分析结果
            if analysis_result.get("status") == "error":
                self.write_log(f"市场分析出错: {analysis_result.get('error_message', '未知错误')}")
            else:
                self.write_log(f"市场行情分析完成: {vt_symbol}")

                # 打印分析摘要
                individual_analyses = analysis_result.get("individual_analyses", [])
                for analysis in individual_analyses:
                    vt_sym = analysis.get("vt_symbol", "")
                    kline_context = analysis.get("kline_context", {})
                    llm = analysis.get("llm_analysis", {})

                    # 获取当前价格
                    current_price = "N/A"
                    if "price_analysis" in kline_context:
                        current_price = kline_context["price_analysis"].get("current_price", "N/A")

                    # 获取技术面评分
                    tech_score = 50
                    if "technical_outlook" in llm and "technical_score" in llm["technical_outlook"]:
                        try:
                            tech_score = float(llm["technical_outlook"]["technical_score"])
                        except:
                            pass

                    # 获取整体评估
                    overall_assessment = llm.get("overall_assessment", "无评估")

                    self.write_log(f"\n=== {vt_sym} 市场分析 ===")
                    self.write_log(f"当前价格: {current_price}")
                    self.write_log(f"技术评分: {tech_score}")
                    self.write_log(f"分析模式: 无持仓 - 纯技术面分析")
                    self.write_log(f"整体评估: {overall_assessment}")

                    # 显示关键洞察
                    if "key_insights" in llm:
                        insights = llm["key_insights"]
                        self.write_log(f"关键洞察:")
                        for insight in insights[:2]:
                            self.write_log(f"  • {insight}")

            return analysis_result

        except Exception as e:
            error_msg = f"市场分析执行出错: {e}"
            self.write_log(error_msg)
            import traceback
            traceback.print_exc()

            return {
                "analysis_type": "market_analysis",
                "status": "error",
                "error_message": str(e),
                "timestamp": datetime.now().isoformat()
            }

    def trigger_market_analysis(self, vt_symbol: str, interval: str = "1h", lookback_days: int = 7) -> None:
        """
        触发市场行情分析（非异步版本，便于调用）

        Args:
            vt_symbol: 要分析的品种代码
            interval: K线时间周期
            lookback_days: 回看天数
        """
        import asyncio

        # 运行异步分析
        asyncio.run(
            self.analyze_market(
                vt_symbol=vt_symbol,
                interval=interval,
                lookback_days=lookback_days
            )
        )
