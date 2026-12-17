"""Reproducible chronological research backtest against closed BingX 15m candles.

This script does not place orders or write to the production database. It fetches
one immutable market-data snapshot, runs the existing strategy unchanged across
chronological train/validation/holdout windows, and exports both metrics and
the raw candle snapshot as CI artifacts.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import gzip
import hashlib
import json
import logging
import math
from pathlib import Path
import sys
import time

import aiohttp

import bot
from strategy import apply as apply_strategy


M15_MS = 15 * 60 * 1000
MIN_CANDLES = 2500
WARMUP = 400


async def resilient_get_json(url: str, params: dict):
    """Retry transient public-market-data errors without touching production code."""
    last_error = None
    for attempt in range(4):
        try:
            timeout = aiohttp.ClientTimeout(total=20)
            async with bot._SESSION.get(url, params=params, timeout=timeout) as response:
                if response.status in (418, 429, 500, 502, 503, 504):
                    last_error = RuntimeError(f"HTTP {response.status}")
                    await asyncio.sleep(min(2 ** attempt, 8))
                    continue
                if response.status != 200:
                    logging.warning("BingX HTTP %s for %s", response.status, params)
                    return None
                payload = await response.json(content_type=None)
                code = payload.get("code", 0) if isinstance(payload, dict) else 0
                if code not in (0, "0", None):
                    last_error = RuntimeError(f"BingX API code {code}")
                    await asyncio.sleep(min(2 ** attempt, 8))
                    continue
                return payload
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            last_error = exc
            await asyncio.sleep(min(2 ** attempt, 8))
    logging.error("BingX request failed after retries: %s (%s)", params, last_error)
    return None


def clean_closed_candles(candles: list[dict], now_ms: int) -> list[dict]:
    clean = {}
    for c in candles:
        try:
            t = int(c["t"])
            o, h, low, close, volume = (float(c[k]) for k in ("o", "h", "l", "c", "v"))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        vals = (o, h, low, close, volume)
        if (t <= 0 or t + M15_MS > now_ms
                or not all(math.isfinite(x) for x in vals)
                or min(o, h, low, close) <= 0 or volume < 0
                or low > min(o, close) or h < max(o, close) or low > h):
            continue
        clean[t] = {"t": t, "o": o, "h": h, "l": low, "c": close, "v": volume}
    return [clean[t] for t in sorted(clean)]


def trade_metrics(trades: list[dict]) -> dict:
    ordered = sorted(trades, key=lambda x: (int(x["entry_time"]), int(x["exit_time"])))
    rs = [float(t["r"]) for t in ordered]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r < 0]
    equity = peak = max_dd = 0.0
    for r in rs:
        equity += r
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    directions = {}
    for direction in ("LONG", "SHORT"):
        side = [t for t in ordered if t["dir"] == direction]
        side_r = [float(t["r"]) for t in side]
        side_wins = sum(r > 0 for r in side_r)
        directions[direction] = {
            "trades": len(side),
            "wins": side_wins,
            "win_rate_pct": round(side_wins / len(side) * 100, 2) if side else None,
            "total_r": round(sum(side_r), 2),
            "avg_r": round(sum(side_r) / len(side_r), 3) if side else None,
        }
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    return {
        "trades": len(rs),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(rs) * 100, 2) if rs else None,
        "total_r": round(sum(rs), 2),
        "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss else (None if not gross_win else "infinity"),
        "max_drawdown_r": round(max_dd, 2),
        "long_short": directions,
        "sample_flag": "small_sample" if len(rs) < 30 else "descriptive_only",
    }


def chronological_windows(candles: list[dict]):
    n = len(candles)
    train_end = int(n * 0.60)
    validation_end = int(n * 0.80)
    return [
        ("train", 0, train_end),
        ("validation", train_end, validation_end),
        ("holdout", validation_end, n),
    ]


def run_window(candles: list[dict], start: int, end: int) -> list[dict]:
    warmup_start = 0 if start == 0 else max(0, start - WARMUP)
    segment = candles[warmup_start:end]
    if len(segment) <= WARMUP:
        return []
    all_trades = bot.run_backtest(segment)
    start_time = int(candles[start]["t"])
    end_time = int(candles[end]["t"]) if end < len(candles) else None
    return [
        trade for trade in all_trades
        if int(trade["entry_time"]) >= start_time
        and (end_time is None or int(trade["entry_time"]) < end_time)
    ]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candles", type=int, default=5000)
    parser.add_argument("--output", default="backtest-results.json")
    parser.add_argument("--snapshot", default="backtest-candles.json.gz")
    args = parser.parse_args()

    if args.candles < 2500 or args.candles > 5000:
        raise SystemExit("--candles must be between 2500 and 5000")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    snapshot: dict[str, list[dict]] = {}
    per_coin: dict[str, dict] = {}
    window_trades: dict[str, list[dict]] = {name: [] for name in ("train", "validation", "holdout")}
    now_ms = int(time.time() * 1000)

    async with aiohttp.ClientSession() as session:
        bot._SESSION = session
        bot._get_json = resilient_get_json
        apply_strategy(vars(bot))

        for index, coin in enumerate(bot.COINS):
            logging.info("Fetching %s 15m candles (%s/%s)", coin, index + 1, len(bot.COINS))
            raw = await bot.fetch_historical_klines(
                bot.BINGX_SYMBOL[coin], interval="15m", target=args.candles
            )
            candles = clean_closed_candles(raw, now_ms)
            snapshot[coin] = candles
            logging.info("%s: %s closed candles", coin, len(candles))

            if len(candles) < MIN_CANDLES:
                per_coin[coin] = {
                    "candles": len(candles),
                    "status": "insufficient_history",
                    "periods": {},
                }
                continue

            periods = {}
            for name, start, end in chronological_windows(candles):
                trades = run_window(candles, start, end)
                for trade in trades:
                    trade_with_coin = dict(trade, coin=coin)
                    window_trades[name].append(trade_with_coin)
                periods[name] = trade_metrics(trades)
            per_coin[coin] = {
                "candles": len(candles),
                "first_candle_utc": dt.datetime.fromtimestamp(candles[0]["t"] / 1000, dt.timezone.utc).isoformat(),
                "last_candle_utc": dt.datetime.fromtimestamp(candles[-1]["t"] / 1000, dt.timezone.utc).isoformat(),
                "periods": periods,
                "status": "tested",
            }
            await asyncio.sleep(0.25)

    tested = sum(1 for row in per_coin.values() if row["status"] == "tested")
    if tested < 8:
        raise RuntimeError(f"Only {tested}/11 coins had enough history; refusing to present an incomplete cross-market test.")

    results = {
        "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "strategy_version": bot.STRATEGY_VERSION,
        "timeframe": "15m",
        "candle_count_requested": args.candles,
        "split": {"train_pct": 60, "validation_pct": 20, "holdout_pct": 20, "warmup_candles": WARMUP},
        "execution_model": {
            "entry": "live-like trigger within 2 candles; cancel if opening gap crosses entry",
            "entry_candle": "take-only touches ignored; stop touch counted conservatively",
            "stop_gap": "adverse candle open",
            "same_candle_stop_and_take": "stop-first",
            "take_gap": "target price; no price improvement",
            "round_trip_fee_rate": 0.0012,
        },
        "note": "Cross-coin R sums are descriptive only, not a portfolio backtest; simultaneous positions and shared capital are not modeled. No parameter tuning was performed.",
        "per_coin": per_coin,
        "periods": {
            name: {
                "sum_r_non_portfolio": trade_metrics(trades)["total_r"],
                "combined_descriptive_metrics": trade_metrics(trades),
                "per_coin_trade_count": {
                    coin: sum(1 for t in trades if t["coin"] == coin)
                    for coin in bot.COINS
                },
            }
            for name, trades in window_trades.items()
        },
        "candle_hashes_sha256": {
            coin: hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            for coin, rows in snapshot.items()
        },
    }

    output_path = Path(args.output)
    output_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    snapshot_path = Path(args.snapshot)
    with gzip.open(snapshot_path, "wt", encoding="utf-8") as handle:
        json.dump(snapshot, handle, separators=(",", ":"))

    print(json.dumps(results["periods"], ensure_ascii=False, indent=2))
    print(f"RESULTS_FILE={output_path.resolve()}")
    print(f"SNAPSHOT_FILE={snapshot_path.resolve()}")


if __name__ == "__main__":
    asyncio.run(main())
