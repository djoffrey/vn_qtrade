#!/usr/bin/env python
"""
检查可用的交易对和合约
"""

import sys
sys.path.insert(0, '/home/joffrey/projects/vn_qtrade')

def check_available_symbols():
    """检查系统中的可用交易对"""
    try:
        from vnpy.trader.engine import MainEngine
        from vnpy.event import EventEngine

        # 初始化引擎（简化版）
        event_engine = EventEngine()
        main_engine = MainEngine(event_engine)

        print("=" * 60)
        print("检查可用的交易对和合约")
        print("=" * 60)

        # 获取所有合约
        print("\n1. 已注册的合约:")
        contracts = main_engine.get_all_contracts()
        if contracts:
            for contract in contracts:
                print(f"  - {contract.symbol} | {contract.exchange} | {contract.name}")
        else:
            print("  未找到任何合约")

        # 获取所有网关
        print("\n2. 已连接的网关:")
        for gw_name in main_engine.gateways.keys():
            print(f"  - {gw_name}")

        # 检查OKX网关中的合约
        print("\n3. OKX网关合约详情:")
        if 'OKX' in main_engine.gateways:
            okx_gateway = main_engine.gateways['OKX']
            if hasattr(okx_gateway, 'symbol_contract_map'):
                for symbol, contract in okx_gateway.symbol_contract_map.items():
                    print(f"  - Symbol: {symbol}")
                    print(f"    Name: {contract.name}")
                    print(f"    Exchange: {contract.exchange}")
                    print(f"    Product: {contract.product}")
                    print()
        else:
            print("  未找到OKX网关")

        print("=" * 60)

    except Exception as e:
        print(f"检查过程中出现错误: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    check_available_symbols()
