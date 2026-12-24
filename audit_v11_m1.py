#!/usr/bin/env python3
"""Read-only M1 execution audit for CRYPTO DESK v1.1.

Input: CSV exported from public.signals for source=backtest and
strategy_version=v1.1-scalp15m-sr. Required columns:
id,coin,direction,entry_time,entry_price,sl,tp,exit_reason,R_net

This script does not connect to PostgreSQL, modify repository strategy code,
or place orders. It fetches public BingX 1m candles for the first 15m window
and writes an enriched CSV plus a JSON summary.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

API = "https://open-api.bingx.com/openApi/swap/v2/quote/klines"
WINDOW_MS = 15 * 60 * 1000
FEE_ALL_IN = 0.0012


def to_ms(value: str) -> int:
    text = value.strip().replace("Z", "+00:00")
    parsed = dt.datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return int(parsed.timestamp() * 1000)


def get_m1(symbol: str, start_ms: int) -> list[dict]:
    params = urllib.parse.urlencode({
        "symbol": symbol,
        "interval": "1m",
        "startTime": start_ms,
        "endTime": start_ms + WINDOW_MS - 1,
        "limit": 30,
    })
    request = urllib.request.Request(
        f"{API}?{params}",
        headers={"User-Agent": "CRYPTO-DESK-readonly-audit/1.0"},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    raw = payload.get("data") or []
    candles = []
    for item in raw:
        try:
            if isinstance(item, dict):
                stamp = int(item.get("time", item.get("timestamp")))
                o, h, l, c = (float(item["open"]), float(item["high"]),
                              float(item["low"]), float(item["close"]))
            else:
                stamp = int(item[0])
                o, h, l, c = map(float, item[1:5])
            candles.append({"t": stamp, "o": o, "h": h, "l": l, "c": c})
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return sorted({c["t"]: c for c in candles}.values(), key=lambda x: x["t"])


def audit_one(row: dict) -> dict:
    start = to_ms(row["entry_time"])
    coin = row["coin"].strip().upper()
    direction = row["direction"].strip().upper()
    entry_signal = float(row["entry_price"])
    stop = float(row["sl"])
    take = float(row["tp"])
    sign = 1 if direction == "LONG" else -1
    risk = abs(entry_signal - stop)
    result = dict(row)
    result.update({
        "entry_open_next_15m": "",
        "m1_data_count": 0,
        "m1_data_complete": False,
        "m1_first_hit": "NO_HIT_OR_NO_DATA",
        "m1_hit_time": "",
        "m1_exit_price": "",
        "m1_both_hit_same_minute": False,
        "m1_R_gross": "",
        "m1_cost_R_all_in": "",
        "m1_R_net": "",
        "m1_note": "",
    })
    candles = get_m1(f"{coin}-USDT", start)
    result["m1_data_count"] = len(candles)
    expected = [start + n * 60_000 for n in range(15)]
    result["m1_data_complete"] = [c["t"] for c in candles] == expected
    if not candles:
        result["m1_note"] = "BingX did not return 1m candles for this window"
        return result

    entry = candles[0]["o"]
    result["entry_open_next_15m"] = entry
    if risk <= 0:
        result["m1_note"] = "Invalid original risk distance"
        return result

    for candle in candles:
        if direction == "LONG":
            gap_sl = candle["o"] <= stop
            gap_tp = candle["o"] >= take
            hit_sl = candle["l"] <= stop
            hit_tp = candle["h"] >= take
        else:
            gap_sl = candle["o"] >= stop
            gap_tp = candle["o"] <= take
            hit_sl = candle["h"] >= stop
            hit_tp = candle["l"] <= take

        if gap_sl:
            reason, fill = "GAP_STOP", candle["o"]
        elif gap_tp:
            reason, fill = "GAP_TAKE_PROFIT", candle["o"]
        elif hit_sl and hit_tp:
            reason, fill = "BOTH_SAME_1M_STOP_FIRST", stop
            result["m1_both_hit_same_minute"] = True
        elif hit_sl:
            reason, fill = "STOP_LOSS", stop
        elif hit_tp:
            reason, fill = "TAKE_PROFIT", take
        else:
            continue

        gross_r = ((fill - entry) * sign) / risk
        cost_r = FEE_ALL_IN * entry / risk
        result.update({
            "m1_first_hit": reason,
            "m1_hit_time": dt.datetime.fromtimestamp(
                candle["t"] / 1000, tz=dt.timezone.utc
            ).isoformat(),
            "m1_exit_price": fill,
            "m1_R_gross": round(gross_r, 6),
            "m1_cost_R_all_in": round(cost_r, 6),
            "m1_R_net": round(gross_r - cost_r, 6),
        })
        break

    if result["m1_first_hit"] == "NO_HIT_OR_NO_DATA":
        result["m1_note"] = "Neither SL nor TP touched in first 15m window"
    elif not result["m1_data_complete"]:
        result["m1_note"] = "Incomplete M1 window; first-hit result is provisional"
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input_csv", type=Path)
    parser.add_argument("--output", type=Path, default=Path("v11_m1_audit.csv"))
    parser.add_argument("--summary", type=Path, default=Path("v11_m1_summary.json"))
    args = parser.parse_args()

    with args.input_csv.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        rows = list(reader)
        required = {"id", "coin", "direction", "entry_time", "entry_price",
                    "sl", "tp", "exit_reason", "R_net"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise SystemExit(f"Missing input columns: {', '.join(sorted(missing))}")

    audited = []
    for index, row in enumerate(rows, start=1):
        try:
            audited.append(audit_one(row))
        except Exception as exc:
            failed = dict(row)
            failed.update({
                "m1_data_count": 0, "m1_data_complete": False,
                "m1_first_hit": "FETCH_ERROR", "m1_note": str(exc)[:240],
            })
            audited.append(failed)
        print(f"{index}/{len(rows)} · {row['coin']} #{row['id']}")
        time.sleep(0.12)

    fields = list(dict.fromkeys(key for row in audited for key in row))
    with args.output.open("w", newline="", encoding="utf-8-sig") as target:
        writer = csv.DictWriter(target, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(audited)

    groups = defaultdict(list)
    for row in audited:
        groups[(row.get("coin", ""), row.get("direction", ""))].append(row)
    summary = {
        "rows": len(audited),
        "m1_complete_windows": sum(bool(r.get("m1_data_complete")) for r in audited),
        "m1_incomplete_windows": sum(not bool(r.get("m1_data_complete")) for r in audited),
        "first_hit_counts": {},
        "coin_direction_groups": {},
        "important": [
            "The script preserves original SL/TP levels; it does not silently re-anchor them.",
            "Entry is the open of the first 1m candle in the next 15m window.",
            "If SL and TP are touched in one 1m candle, SL is assumed first.",
            "The 0.12% all-in cost is retained as one combined term; fee and slippage cannot be separated from v1.1 source data.",
        ],
    }
    for row in audited:
        key = row.get("m1_first_hit", "UNKNOWN")
        summary["first_hit_counts"][key] = summary["first_hit_counts"].get(key, 0) + 1
    for (coin, direction), group in sorted(groups.items()):
        valid = [float(r["m1_R_net"]) for r in group if r.get("m1_R_net") not in ("", None)]
        summary["coin_direction_groups"][f"{coin}_{direction}"] = {
            "n": len(group),
            "m1_scored_n": len(valid),
            "avg_m1_net_R": round(sum(valid) / len(valid), 6) if valid else None,
            "sum_m1_net_R": round(sum(valid), 6) if valid else None,
        }
    args.summary.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {args.output} and {args.summary}")


if __name__ == "__main__":
    main()
