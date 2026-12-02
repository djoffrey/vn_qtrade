"""Live scan: top-N USDT-M perps by 24h quote volume, one decision per interval.

  python scripts/ai_scan.py --top 10 --intervals 15m,1h --model deepseek-chat

Why a separate script and not the CLI: the CLI decides one symbol from a file. A scan is the
batch path, and it needs three things the CLI does not: a venue-ranked universe, funding and
contract precision per symbol, and a summary table at the end.

Everything is public REST (Binance futures), so no key is needed for the market data. The
model call is the only authenticated part and it comes from LLM_API_KEY / LLM_API_BASE.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vn_qtrade.ai_trade.config import Config  # noqa: E402
from vn_qtrade.ai_trade.contracts import Bar, MarketSnapshot, Position  # noqa: E402
from vn_qtrade.ai_trade.desk import Desk  # noqa: E402
from vn_qtrade.ai_trade.llm import Llm  # noqa: E402

FAPI = "https://fapi.binance.com"
INTERVAL_S = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400}


def _get(path, **params):
    url = FAPI + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": "vn_qtrade-ai-scan/1.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read())


def load_dotenv():
    """Read the repo .env without adding a dependency. Existing env wins."""
    for name in (".env", "strategy/.env"):
        p = ROOT / name
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            line = line.replace("export ", "", 1)
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip("'\"")
            os.environ.setdefault(k, v)


def top_symbols(n=10):
    """Rank by 24h quote volume, perps only, USDT-margined, excluding dead books."""
    info = {s["symbol"]: s for s in _get("/fapi/v1/exchangeInfo")["symbols"]}
    tickers = _get("/fapi/v1/ticker/24hr")
    rows = []
    for t in tickers:
        s = info.get(t["symbol"])
        if not s or s.get("status") != "TRADING":
            continue
        if s.get("quoteAsset") != "USDT" or s.get("contractType") != "PERPETUAL":
            continue
        try:
            qv = float(t["quoteVolume"])
        except (KeyError, TypeError, ValueError):
            continue
        rows.append((qv, t["symbol"], s))
    rows.sort(reverse=True)
    return rows[:n]


def bars(symbol, interval, limit=500):
    raw = _get("/fapi/v1/klines", symbol=symbol, interval=interval, limit=limit)
    return tuple(Bar(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]),
                     float(k[5]), float(k[7])) for k in raw)


def funding(symbol):
    """(rate, interval_h). The interval is measured, not assumed: Binance lists both 4h
    and 8h contracts and a hardcoded 8 would misprice every 4h one by 2x."""
    try:
        j = _get("/fapi/v1/premiumIndex", symbol=symbol)
        rate = float(j["lastFundingRate"])
    except Exception:
        return None, 8.0
    hours = 8.0
    try:
        hist = _get("/fapi/v1/fundingRate", symbol=symbol, limit=5)
        ts = [int(h["fundingTime"]) for h in hist]
        if len(ts) >= 2:
            gaps = [(a - b) / 3_600_000 for a, b in zip(ts[1:], ts[:-1]) if a > b]
            if gaps:
                hours = round(sum(gaps) / len(gaps), 2)
    except Exception:
        pass
    return rate, hours


def snapshot(symbol, interval, contract, cfg, long_size=0.0, short_size=0.0):
    rate, interval_h = funding(symbol)
    positions = tuple(p for p in (
        Position("long", long_size) if long_size else None,
        Position("short", short_size) if short_size else None,
    ) if p is not None)
    return MarketSnapshot(
        symbol=symbol,
        interval_s=INTERVAL_S[interval],
        bars=bars(symbol, interval),
        equity=cfg.capital,
        positions=positions,
        hedge_mode=True,
        funding_rate=rate,
        funding_interval_h=interval_h,
        min_size=float(contract.get("LOT_SIZE", {}).get("minQty", 0) or 0),
        lot=float(contract.get("LOT_SIZE", {}).get("stepSize", 0) or 0),
        tick=float(contract.get("PRICE_FILTER", {}).get("tickSize", 0) or 0),
        taker_fee_bps=5.0,
        now_ms=int(time.time() * 1000),
    )


def run(args):
    load_dotenv()
    cfg = Config.from_env(capital=args.equity)
    llm = None
    if not args.offline:
        llm = Llm(
            base_url=args.llm_base or cfg.llm_base_url,
            model=args.model or cfg.llm_model,
            api_key=args.api_key or cfg.llm_api_key,
            timeout=cfg.llm_timeout_s,
            temperature=cfg.llm_temperature,
        )
    desk = Desk(cfg=cfg, llm=llm)

    universe = top_symbols(args.top)
    print("universe (24h quote volume, USDT perp):")
    for i, (qv, sym, _) in enumerate(universe, 1):
        print("  {:>2}. {:<12s} {:>12,.0f} USDT".format(i, sym, qv))
    print()

    rows, decisions = [], []
    for qv, sym, contract in universe:
        for interval in args.intervals:
            t0 = time.time()
            try:
                snap = snapshot(sym, interval, contract, cfg)
                d = desk.decide(snap)
            except Exception as e:
                print("  {:<12s} {:<4s} ERROR {}".format(sym, interval, str(e)[:110]))
                rows.append((sym, interval, "ERROR", "-", "", "", str(e)[:60]))
                continue
            gates = {g.gate: g for g in d.gates}
            failed = [g.gate for g in d.gates if g.status == "fail"]
            cut = [g.gate for g in d.gates if g.status == "cut"]
            status = desk.last_meta.get("proposer", {}).get("status", "")
            rows.append((
                sym, interval, d.verdict,
                d.direction if d.verdict != "NO-GO" else "-",
                "{:.2f}x".format(d.size_factor),
                ",".join(failed) or "-",
                ",".join(cut) or "-",
            ))
            decisions.append({
                "symbol": sym, "interval": interval, "verdict": d.verdict,
                "direction": d.direction, "size_factor": d.size_factor,
                "entry": d.entry, "stop": d.stop, "target_1": d.target_1,
                "quantity": d.quantity, "notional": d.notional,
                "reward_risk": d.reward_risk,
                "model_status": status,
                # The model's own answer, recorded verbatim. Without these three fields a
                # "no trade" decision can only be inferred from the gate signature, which
                # silently breaks the moment the gate order changes.
                "model_decision": d.proposal.decision if d.proposal else None,
                "model_p_win": d.proposal.p_win if d.proposal else None,
                "model_confidence": d.proposal.confidence if d.proposal else None,
                "model_horizon_bars": d.proposal.horizon_bars if d.proposal else None,
                "proposer": desk.last_meta.get("proposer", {}),
                "critic": desk.last_meta.get("critic", {}),
                "gates": [{"gate": g.gate, "status": g.status, "detail": g.detail} for g in d.gates],
                "proposal": (d.proposal.thesis if d.proposal else ""),
                "latency_ms": d.latency_ms,
            })
            said = d.proposal.decision if d.proposal else "?"
            print("  {:<12s} {:<4s} said={:<9s} {:<11s} {:>5s}  {:>6s}  {:.1f}s".format(
                sym, interval, said, d.verdict, d.direction, "{:.2f}".format(d.size_factor),
                time.time() - t0))
            if failed:
                print("       blocked by: {}".format(", ".join(failed)))

    print()
    print("{:<12s} {:<4s} {:<11s} {:<6s} {:>6s}  {}".format(
        "symbol", "tf", "verdict", "dir", "factor", "not passed"))
    for r in rows:
        print("{:<12s} {:<4s} {:<11s} {:<6s} {:>6s}  {}".format(*r))

    said = {}
    for x in decisions:
        said[x.get("model_decision")] = said.get(x.get("model_decision"), 0) + 1
    print("\nmodel said: {}".format(", ".join("{} {}".format(k, v) for k, v in said.items())))

    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps({
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "model": (args.model or cfg.llm_model) if not args.offline else "rule-based",
            "universe": [{"symbol": s, "quote_volume_24h": q} for q, s, _ in universe],
            "decisions": decisions,
        }, indent=2, ensure_ascii=False), encoding="utf-8")
        print("\nwrote {}".format(args.json_out))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="live AI desk scan over the top-volume perps")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--intervals", default="15m,1h")
    ap.add_argument("--offline", action="store_true", help="rule-based, no model calls")
    ap.add_argument("--model", default=None)
    ap.add_argument("--llm-base", default=None)
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--equity", type=float, default=10_000.0)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args(argv)
    args.intervals = [x.strip() for x in args.intervals.split(",") if x.strip()]
    return run(args)


if __name__ == "__main__":
    sys.exit(main())