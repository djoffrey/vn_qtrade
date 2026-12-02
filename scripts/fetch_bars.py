"""Fetch and cache OHLCV bars from Binance USDT-M futures.

  python scripts/fetch_bars.py --symbol BTCUSDT --interval 4h --bars 6000 --out data/BTCUSDT_4h.json

Public REST only, stdlib only. Pagination is explicit because Binance caps a single klines
call at 1500 rows and returns a SHORT page when it reaches the present: a loop that stops on
"fewer rows than asked" silently truncates history at the start, which is exactly the bug
that makes a backtest look better than it is (the truncated part is usually the bear market).
So the loop paginates backwards by endTime until it has enough rows or the venue returns empty.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

FAPI = "https://fapi.binance.com"
INTERVAL_MS = {
    "1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
    "8h": 28_800_000, "12h": 43_200_000, "1d": 86_400_000,
}


def _get(path, **params):
    url = FAPI + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": "vn_qtrade-fetch/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def fetch(symbol="BTCUSDT", interval="4h", bars=6000, page=1500):
    """Newest-first pagination, then reversed into chronological order."""
    step = INTERVAL_MS[interval]
    out, end_time = {}, None
    while len(out) < bars:
        want = min(page, bars - len(out))
        kw = {"symbol": symbol, "interval": interval, "limit": page}
        if end_time is not None:
            kw["endTime"] = end_time
        raw = _get("/fapi/v1/klines", **kw)
        if not raw:
            break
        for k in raw:
            out[int(k[0])] = k
        oldest = min(int(k[0]) for k in raw)
        if end_time is not None and oldest >= end_time:
            break                       # no progress: stop instead of spinning
        end_time = oldest - 1
        if len(raw) < page:
            # A short page means we reached the START of history, not that we are done
            # with the recent end. Keep going only if we still need rows.
            if len(out) >= bars:
                break
        time.sleep(0.12)               # stay under the 2400 weight/min budget
    rows = [out[ts] for ts in sorted(out)][-bars:]
    return [{"ts": int(k[0]), "o": float(k[1]), "h": float(k[2]), "l": float(k[3]),
             "c": float(k[4]), "v": float(k[5]), "qv": float(k[7])} for k in rows]


def main(argv=None):
    ap = argparse.ArgumentParser(description="cache Binance USDT-M futures bars as JSON")
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--interval", default="4h", choices=sorted(INTERVAL_MS))
    ap.add_argument("--bars", type=int, default=6000)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    rows = fetch(args.symbol, args.interval, args.bars)
    out = Path(args.out or "data/{}_{}.json".format(args.symbol, args.interval))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows), encoding="utf-8")
    span_d = (rows[-1]["ts"] - rows[0]["ts"]) / 86_400_000 if len(rows) > 1 else 0
    print("{} {} -> {} rows, {:.1f} days, {} .. {}".format(
        args.symbol, args.interval, len(rows), span_d,
        time.strftime("%Y-%m-%d", time.gmtime(rows[0]["ts"] / 1000)),
        time.strftime("%Y-%m-%d", time.gmtime(rows[-1]["ts"] / 1000))))
    print("wrote {}".format(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
