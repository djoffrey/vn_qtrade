"""A runnable demo: feed it a JSON file of market data, get a formatted recommendation.

  python -m ai_trade.cli --bars demo_btc.json --offline
  python -m ai_trade.cli --fetch BTCUSDT --venue binance --offline
  python -m ai_trade.cli --fetch BTCUSDT --llm-base http://127.0.0.1:8000/v1 --model Qwen/Qwen2.5-14B-Instruct

Nothing here is required by the library: the library takes a MarketSnapshot and returns a
Decision. The CLI exists so the module can be demonstrated without writing any code.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

from .config import Config
from .contracts import Bar, Event, MarketSnapshot, Position
from .desk import Desk
from .llm import Llm


def bars_from_json(path):
    """Accepts either [{"ts":..,"o":..}, ...] or [[ts,o,h,l,c,v,qv], ...]."""
    raw = json.loads(open(path, encoding="utf-8").read())
    if isinstance(raw, dict):
        raw = raw.get("bars", raw.get("data", []))
    out = []
    for r in raw:
        if isinstance(r, dict):
            out.append(Bar(int(r["ts"]), float(r["o"]), float(r["h"]), float(r["l"]),
                           float(r["c"]), float(r.get("v", 0)), float(r.get("qv", 0))))
        else:
            out.append(Bar(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]),
                           float(r[5]) if len(r) > 5 else 0.0,
                           float(r[6]) if len(r) > 6 else 0.0))
    return tuple(out)


def events_from_json(path):
    raw = json.loads(open(path, encoding="utf-8").read())
    out = []
    for r in raw:
        out.append(Event(int(r.get("ts", 0)), str(r.get("kind", "news")),
                         str(r.get("text", "")), str(r.get("source", ""))))
    return tuple(out)


def fetch_bars(symbol, venue, interval, limit):
    """Public REST only, stdlib only. This is the one place the CLI touches the network."""
    import urllib.request
    if venue == "binance":
        path = "/fapi/v1/klines" if symbol.upper().endswith(("USDT", "USDC")) else "/api/v3/klines"
        host = "https://fapi.binance.com" if path.startswith("/fapi") else "https://data-api.binance.vision"
        url = "{}{}?symbol={}&interval={}&limit={}".format(host, path, symbol.upper(), interval, min(limit, 1500))
        raw = json.loads(urllib.request.urlopen(url, timeout=20).read())
        return tuple(Bar(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]),
                         float(k[5]), float(k[7])) for k in raw)
    if venue == "okx":
        bar = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1H", "4h": "4H", "1d": "1D"}[interval]
        url = ("https://www.okx.com/api/v5/market/history-candles?instId={}&bar={}&limit={}"
               .format(symbol, bar, min(limit, 300)))
        j = json.loads(urllib.request.urlopen(url, timeout=20).read())
        if j.get("code") != "0":
            raise RuntimeError("okx: {} {}".format(j.get("code"), j.get("msg")))
        rows = [Bar(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]),
                    float(r[5]), float(r[7] or 0)) for r in j["data"]]
        return tuple(sorted(rows, key=lambda b: b.ts))
    raise ValueError("unknown venue {}".format(venue))


INTERVAL_S = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ai_trade", description="standalone AI trading desk")
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--venue", default="binance", choices=["binance", "okx"])
    ap.add_argument("--interval", default="1h", choices=sorted(INTERVAL_S))
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--bars", help="JSON file of bars (skips the network)")
    ap.add_argument("--events", help="JSON file of events")
    ap.add_argument("--fetch", action="store_true", help="pull bars from the venue")
    ap.add_argument("--offline", action="store_true", help="rule-based mode, no model calls")
    ap.add_argument("--llm-base", default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--equity", type=float, default=None)
    ap.add_argument("--long-size", type=float, default=0.0,
                    help="units already long on this symbol (hedge mode)")
    ap.add_argument("--short-size", type=float, default=0.0,
                    help="units already short on this symbol (hedge mode)")
    ap.add_argument("--one-way", action="store_true",
                    help="account is one-way: it cannot hold both legs at once")
    ap.add_argument("--funding", type=float, default=None)
    ap.add_argument("--funding-interval", type=float, default=8.0)
    ap.add_argument("--format", default="text", choices=["text", "json", "md"])
    ap.add_argument("--journal", default=None)
    ap.add_argument("--json-out", default=None, help="write the decision JSON here")
    ap.add_argument("--study", default=None,
                    help="run the research layer for this strategy and feed its numbers to the gates")
    ap.add_argument("--study-params", default=None, help="JSON object of strategy params")
    args = ap.parse_args(argv)

    if args.bars:
        bars = bars_from_json(args.bars)
    elif args.fetch:
        bars = fetch_bars(args.symbol, args.venue, args.interval, args.limit)
    else:
        ap.error("give --bars FILE or --fetch")

    events = events_from_json(args.events) if args.events else ()
    cfg = Config.from_env(capital=args.equity)

    llm = None
    if not args.offline:
        llm = Llm(args.llm_base or cfg.llm_base_url, args.model or cfg.llm_model,
                  args.api_key or cfg.llm_api_key, cfg.llm_timeout_s, cfg.llm_temperature)

    # Hedge mode is an ACCOUNT property, so both legs are supplied by the caller.
    positions = tuple(p for p in (
        Position("long", args.long_size) if args.long_size else None,
        Position("short", args.short_size) if args.short_size else None,
    ) if p is not None)

    snap = MarketSnapshot(
        symbol=args.symbol,
        interval_s=INTERVAL_S[args.interval],
        bars=bars,
        events=events,
        equity=cfg.capital,
        positions=positions,
        hedge_mode=not args.one_way,
        funding_rate=args.funding,
        funding_interval_h=args.funding_interval,
        now_ms=int(datetime.now(timezone.utc).timestamp() * 1000),
    )

    backtest = {}
    if args.study:
        from .research import run_study
        params = json.loads(args.study_params) if args.study_params else None
        backtest, res, wf, dec, boot, vd, spec = run_study(
            bars, args.study, params, cfg.fee_bps, cfg.slippage_atr)
        if not args.offline:
            print("  research: {} trades, expectancy {}, OOS {} ({}), verdict {}".format(
                backtest["trades"],
                "n/a" if backtest["expectancy_r"] is None else "{:+.3f}R".format(backtest["expectancy_r"]),
                "n/a" if backtest["oos_expectancy_r"] is None else "{:+.3f}R".format(backtest["oos_expectancy_r"]),
                backtest["validation"]["status"], backtest["validation"]["status"]))
            print()

    desk = Desk(cfg=cfg, llm=llm, journal_path=args.journal, backtest=backtest)
    d = desk.decide(snap)

    if args.format == "json":
        print(desk.render(d, "json"))
    elif args.format == "md":
        print(desk.render(d, "md"))
    else:
        print(desk.render(d, "text"))
        meta = desk.last_meta
        for k in ("proposer", "critic"):
            m = meta.get(k) or {}
            if m:
                print("  {}: {} ({})".format(k, m.get("status"), m.get("model", "")))

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            f.write(desk.render(d, "json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())