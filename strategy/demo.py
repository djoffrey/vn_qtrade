from time import sleep
from vn_qtrade.okx_engine import OKXEngine


def run(engine: OKXEngine):
    """
    简单的示例策略 - 系统连接测试
    """
    vt_symbols = ["BTC-USDT-SWAP.OKX", "ETH-USDT-SWAP.OKX"]
    sleep(1)

    engine.write_log("开始订阅行情...")
    engine.subscribe(vt_symbols)
    engine.offset = 0.1

    for vt_symbol in vt_symbols:
        engine.sltp_cfg[vt_symbol] = {'stoploss': -0.5, 'takeprofit': 4.5}

    # 持续运行，使用strategy_active来判断是否要退出程序
    counter = 0
    while engine.strategy_active:
        counter += 1

        # 定期输出状态
        if counter % 10 == 0:
            accounts = engine.get_all_accounts(use_df=True)
            positions = engine.get_all_positions(use_df=True)
            orders = engine.get_all_active_orders(use_df=True)

            engine.write_log(f"状态更新 #{counter} - 系统运行中...")
            engine.write_log(f"账户数: {len(accounts) if accounts is not None else 0}")
            engine.write_log(f"持仓数: {len(positions) if positions is not None else 0}")
            engine.write_log(f"订单数: {len(orders) if orders is not None else 0}")

        # 等待
        sleep(1)
