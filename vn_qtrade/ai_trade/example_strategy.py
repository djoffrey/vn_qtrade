"""Drop-in strategy for vn_qtrade: the AI desk behind the existing engine.

This is the file that replaces strategy/demo.py. It keeps the demo's shape (run(engine),
a while loop over engine.strategy_active) so it drops into CryptoEngineBase.start_strategy()
unchanged, and it adds the AI decision path.

Everything blocking happens HERE, on the strategy thread, where blocking is safe. No event
handler is registered and no model call runs on the EventEngine thread.
"""
from __future__ import annotations

import os
import time

from ai_trade import Config, Desk, Llm
from ai_trade.adapters import order_args, snapshot_from_engine, sync_sltp


def run(engine):
    vt_symbols = os.getenv("AI_SYMBOLS", "BTC-USDT-SWAP.OKX,ETH-USDT-SWAP.OKX").split(",")
    vt_symbols = [s.strip() for s in vt_symbols if s.strip()]
    interval = os.getenv("AI_INTERVAL", "1h")
    poll_s = int(os.getenv("AI_POLL_SECONDS", "30"))

    cfg = Config.from_env()
    llm = None
    if not os.getenv("AI_OFFLINE"):
        llm = Llm(cfg.llm_base_url, cfg.llm_model, cfg.llm_api_key,
                  cfg.llm_timeout_s, cfg.llm_temperature)

    desk = Desk(cfg=cfg, llm=llm, journal_path=os.getenv("AI_JOURNAL", "reports/ai_journal.csv"))

    engine.subscribe(vt_symbols)
    engine.write_log("AI desk: {} symbols, interval {}, model {}".format(
        len(vt_symbols), interval, cfg.llm_model if llm else "rule-based"))

    while engine.strategy_active:
        for vt_symbol in vt_symbols:
            try:
                snap = snapshot_from_engine(engine, vt_symbol, interval=interval)
            except Exception as e:
                engine.write_log("AI desk: cannot build a snapshot for {}: {}".format(vt_symbol, e))
                continue

            # Decide once per closed bar, not once per poll.
            if not desk.should_decide(vt_symbol, snap):
                continue

            try:
                d = desk.decide(snap)
            except Exception as e:
                engine.write_log("AI desk: decision failed for {}: {}".format(vt_symbol, e))
                continue

            engine.write_log("AI desk {}: {} ({})".format(vt_symbol, d.verdict,
                                                         d.proposal.model if d.proposal else ""))
            for g in d.gates:
                if g.status != "pass":
                    engine.write_log("   {} {}: {}".format(g.status.upper(), g.gate, g.detail))

            args = order_args(d, vt_symbol)
            if args is None:
                continue

            if args["direction"] == "long":
                engine.buy(vt_symbol, args["price"], args["volume"])
            else:
                engine.short(vt_symbol, args["price"], args["volume"])
            engine.write_log("AI desk: sent {} {} {} @ {}".format(
                args["direction"], args["volume"], vt_symbol, args["price"]))

            # hand the validated levels to the engine's own SL/TP worker
            sync_sltp(engine, vt_symbol, d)

        time.sleep(poll_s)