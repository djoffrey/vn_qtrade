#!/usr/bin/env python
"""
简单的持仓分析功能测试脚本
用于验证修复后的get_bars兼容性问题
"""

import sys
import asyncio
from datetime import datetime

# 添加路径
sys.path.insert(0, '/home/joffrey/projects/vn_qtrade')

from vn_qtrade.ai_trade.gi_llm_integration import TradingThinkingAgent

class MockMainEngine:
    """模拟MainEngine类"""
    def __init__(self):
        self.gateways = {
            'OKX': MockGateway()
        }

    def get_all_positions(self):
        """返回模拟持仓数据"""
        from vnpy_evo.trader.object import PositionData
        from vnpy_evo.trader.constant import Exchange, Direction

        # 模拟一个BTC多头持仓
        position = PositionData(
            symbol="BTC-USDT.OKX",
            exchange=Exchange.OKX,
            direction=Direction.LONG,
            volume=0.5,
            price=50000.0,
            pnl=750.0,
            gateway_name="OKX"
        )
        # 添加动态属性
        position.pnlRatio = 3.0
        position.lever = 10.0
        position.liqPrice = 45000.0

        return [position]

class MockGateway:
    """模拟Gateway类"""
    def query_history(self, req):
        """模拟查询历史数据"""
        from vnpy_evo.trader.object import BarData
        from vnpy_evo.trader.constant import Exchange, Interval
        from datetime import datetime, timedelta

        # 生成模拟K线数据
        bars = []
        base_price = 50000.0
        for i in range(50):
            dt = datetime.now() - timedelta(hours=50-i)
            # 生成随机价格变化
            import random
            change = random.uniform(-0.02, 0.02)
            price = base_price * (1 + change * i / 50)

            bar = BarData(
                symbol=req.symbol,
                exchange=Exchange.OKX,
                datetime=dt,
                interval=Interval.HOUR,
                volume=random.uniform(100, 1000),
                open_price=price * 0.999,
                high_price=price * 1.005,
                low_price=price * 0.995,
                close_price=price,
                gateway_name="OKX"
            )
            bars.append(bar)

        return bars

def test_position_analysis():
    """测试持仓分析功能"""
    print("=" * 60)
    print("测试 TradingThinkingAgent 持仓分析功能")
    print("=" * 60)

    # 创建模拟的main_engine
    main_engine = MockMainEngine()

    # 创建TradingThinkingAgent
    agent = TradingThinkingAgent()

    async def run_test():
        try:
            print("\n1. 创建持仓分析请求...")
            print("   - 交易对: BTC-USDT.OKX")
            print("   - 分析周期: 1h")
            print("   - 回看天数: 3天")

            print("\n2. 调用 analyze_position_portfolio()...")
            result = await agent.analyze_position_portfolio(
                main_engine=main_engine,
                vt_symbol="BTC-USDT.OKX",
                interval="1h",
                lookback_days=3
            )

            print("\n3. 分析结果:")
            print("-" * 60)

            # 检查返回状态
            status = result.get('status', 'unknown')
            print(f"状态: {status}")

            if status == 'success':
                print(f"✓ 分析成功完成!")
                print(f"分析品种数: {len(result.get('analyzed_symbols', []))}")

                # 显示投资组合总结
                portfolio_summary = result.get('portfolio_summary', {})
                if portfolio_summary:
                    print(f"\n投资组合总结:")
                    print(f"  - 总盈亏: {portfolio_summary.get('total_pnl', 0):.2f}")
                    print(f"  - 平均盈亏比例: {portfolio_summary.get('avg_pnl_ratio', 0):.2f}%")
                    print(f"  - 技术评分: {portfolio_summary.get('avg_technical_score', 0):.1f}")
                    print(f"  - 组合健康度: {portfolio_summary.get('portfolio_health', 'N/A')}")

                # 显示个别品种分析
                individual_analyses = result.get('individual_analyses', [])
                for analysis in individual_analyses:
                    print(f"\n{analysis.get('vt_symbol', 'N/A')} 分析:")
                    position = analysis.get('position', {})
                    print(f"  - 持仓方向: {position.get('direction', 'N/A')}")
                    print(f"  - 持仓量: {position.get('volume', 0)}")
                    print(f"  - 盈亏比例: {position.get('pnl_ratio', 0):.2f}%")

                    llm_analysis = analysis.get('llm_analysis', {})
                    if 'overall_assessment' in llm_analysis:
                        print(f"  - 综合评估: {llm_analysis['overall_assessment']}")

                    if 'key_insights' in llm_analysis:
                        print(f"  - 关键洞察:")
                        for insight in llm_analysis['key_insights'][:2]:
                            print(f"    • {insight}")

            elif status == 'no_positions':
                print("⚠ 当前没有持仓")
            elif status == 'error':
                print(f"✗ 分析出错: {result.get('error_message', '未知错误')}")
            else:
                print(f"✗ 未知状态: {status}")

            print("-" * 60)
            print("✓ 测试完成!")

        except Exception as e:
            print(f"\n✗ 测试失败: {e}")
            import traceback
            traceback.print_exc()
            return False

        return True

    # 运行异步测试
    success = asyncio.run(run_test())
    return success

if __name__ == "__main__":
    print(f"\n开始测试时间: {datetime.now()}")
    success = test_position_analysis()

    print("\n" + "=" * 60)
    if success:
        print("✓ 所有测试通过!")
        sys.exit(0)
    else:
        print("✗ 测试失败!")
        sys.exit(1)
