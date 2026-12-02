"""Run the research harness over cached bars and print the verdict for each strategy."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vn_qtrade.ai_trade.config import Config  # noqa: E402
from vn_qtrade.ai_trade.contracts import Bar  # noqa: E402
from vn_qtrade.ai_trade.research import strategies, study  # noqa: E402


def load(path):
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    return tuple(Bar(int(r["ts"]), float(r["o"]), float(r["h"]), float(r["l"]),
                     float(r["c"]), float(r["v"]), float(r.get("qv", 0.0))) for r in rows)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--bars", default="data/BTCUSDT_4h.json")
    ap.add_argument("--strategy", default=None, help="one name, or omit for all")
    ap.add_argument("--params", default=None, help="JSON object")
    ap.add_argument("--fee-bps", type=float, default=None)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args(argv)

    cfg = Config.from_env()
    bars = load(args.bars)
    bars = bars[:-1]          # the venue ships the still-forming candle; drop it
    params = json.loads(args.params) if args.params else None
    fee = cfg.fee_bps if args.fee_bps is None else args.fee_bps
    names = [args.strategy] if args.strategy else sorted(strategies.REGISTRY)

    print("{} bars, {} .. {}".format(
        len(bars),
        __import__("datetime").datetime.utcfromtimestamp(bars[0].ts / 1000).strftime("%Y-%m-%d"),
        __import__("datetime").datetime.utcfromtimestamp(bars[-1].ts / 1000).strftime("%Y-%m-%d")))
    print("costs: {:.1f} bps/side + {:.3f} ATR/side".format(fee, cfg.slippage_atr))
    print()
    print("{:<20s} {:>5s} {:>8s} {:>8s} {:>8s} {:>7s} {:>6s} {:>9s}".format(
        "strategy", "n", "exp_R", "oos_R", "cost_R", "folds", "win%", "verdict"))

    out = {}
    for name in names:
        bt, res, wf, dec, boot, vd, spec = study.run_study(
            bars, name, params, fee, cfg.slippage_atr)
        out[name] = {"backtest": bt, "validation": vd,
                     "folds": wf.get("folds"), "decay": dec, "bootstrap": boot}
        print("{:<20s} {:>5d} {:>+8.3f} {:>8s} {:>8.3f} {:>7s} {:>6s} {:>9s}".format(
            name, res["n"], res["expectancy_r"] or 0.0,
            "n/a" if wf["oos_expectancy_r"] is None else "{:+.3f}".format(wf["oos_expectancy_r"]),
            res["avg_cost_r"] or 0.0,
            "{}/{}".format(wf["positive_folds"], wf["n_folds_usable"]),
            "n/a" if res["win_rate"] is None else "{:.0f}".format(res["win_rate"] * 100),
            vd["status"]))
        for r in vd["reasons"]:
            print("      - {}".format(r))

    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
        print("\nwrote {}".format(args.json_out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
