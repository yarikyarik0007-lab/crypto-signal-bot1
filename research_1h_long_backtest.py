"""Run the isolated H1 LONG candidate on an immutable M15 candle snapshot."""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path

from research_strategy_1h_long import candidate_report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="backtest-candles.json.gz")
    parser.add_argument("--output", default="backtest-1h-long-results.json")
    parser.add_argument("--source-label", default="BingX USD-M")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    report = candidate_report(snapshot, source_label=args.source_label)
    Path(args.output).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({
        "candidate": report["candidate"]["name"],
        "train": report["train"],
        "validation": report["validation"],
        "holdout": report["holdout"],
    }, ensure_ascii=False, indent=2))
    print(f"RESULTS_FILE={Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
