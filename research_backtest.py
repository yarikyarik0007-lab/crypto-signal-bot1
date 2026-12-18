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
MIN_CANDLES = 9000
MAX_CANDLES = 25000
WARMUP = 400

# Small predeclared candidate set. Holdout is evaluated only for a candidate
# that passes the train + validation gate; it is never used for selection.
RESEARCH_CANDIDATES = [
    {"name": "ema_pullback_all", "strategy_variant": "ema_pullback",
     "allowed_directions": None, "min_score": None, "min_confirmations": 2, "volume_multiplier": 1.2},
    {"name": "ema_pullback_short", "strategy_variant": "ema_pullback",
     "allowed_directions": ["SHORT"], "min_score": None, "min_confirmations": 2, "volume_multiplier": 1.2},
    {"name": "ema_pullback_all_vol15", "strategy_variant": "ema_pullback",
     "allowed_directions": None, "min_score": None, "min_confirmations": 2, "volume_multiplier": 1.5},
    {"name": "ema_pullback_short_vol15", "strategy_variant": "ema_pullback",
     "allowed_directions": ["SHORT"], "min_score": None, "min_confirmations": 2, "volume_multiplier": 1.5},
]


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



async def fetch_research_history(symbol: str, target: int) -> list[dict]:
    """Research-only paginator: fetch the longest public BingX M15 history available without changing bot.py."""
    all_by_time: dict[int, dict] = {}
    end_time = None
    max_pages = (target + 499) // 500 + 2
    for _ in range(max_pages):
        params = {"symbol": symbol, "interval": "15m", "limit": 500}
        if end_time is not None:
            params["endTime"] = end_time
        payload = await resilient_get_json(
            f"{bot.BINGX_BASE}/openApi/swap/v2/quote/klines", params
        )
        raw = payload.get("data") if isinstance(payload, dict) else None
        if not raw:
            break

        batch_by_time = {}
        for item in raw:
            try:
                if isinstance(item, dict):
                    stamp = item.get("time", item.get("timestamp", item.get("t")))
                    t = int(float(stamp))
                    o, high, low, close = (
                        float(item.get("open")), float(item.get("high")),
                        float(item.get("low")), float(item.get("close"))
                    )
                    volume = float(item.get("volume", 0) or 0)
                elif isinstance(item, (list, tuple)) and len(item) >= 6:
                    t = int(float(item[0]))
                    o, high, low, close, volume = map(float, item[1:6])
                else:
                    continue
                values = (o, high, low, close, volume)
                if (t <= 0 or not all(math.isfinite(v) for v in values)
                        or min(o, high, low, close) <= 0 or volume < 0
                        or low > min(o, close) or high < max(o, close) or low > high):
                    continue
                batch_by_time[t] = {"t": t, "o": o, "h": high, "l": low, "c": close, "v": volume}
            except (TypeError, ValueError, OverflowError):
                continue

        if not batch_by_time:
            break
        batch = sorted(batch_by_time.values(), key=lambda c: c["t"])
        existing_min = min(all_by_time) if all_by_time else None
        if existing_min is not None:
            batch = [c for c in batch if c["t"] < existing_min]
        if not batch:
            break
        for candle in batch:
            all_by_time[candle["t"]] = candle

        next_end = batch[0]["t"] - 1
        if end_time is not None and next_end >= end_time:
            logging.warning("BingX history pagination stopped moving backwards for %s", symbol)
            break
        end_time = next_end
        if len(all_by_time) >= target:
            break
        await asyncio.sleep(0.08)

    ordered = [all_by_time[t] for t in sorted(all_by_time)]
    return ordered[-target:]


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


def trade_metrics(trades: list[dict], *, period_days: float | None = None) -> dict:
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
        side_gross_win = sum(r for r in side_r if r > 0)
        side_gross_loss = abs(sum(r for r in side_r if r < 0))
        directions[direction] = {
            "trades": len(side),
            "wins": side_wins,
            "win_rate_pct": round(side_wins / len(side) * 100, 2) if side else None,
            "total_r": round(sum(side_r), 2),
            "avg_r": round(sum(side_r) / len(side_r), 3) if side else None,
            "profit_factor": round(side_gross_win / side_gross_loss, 3) if side_gross_loss else (None if not side_gross_win else "infinity"),
            "trades_per_day": round(len(side) / period_days, 2) if period_days and period_days > 0 else None,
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
        "trades_per_day": round(len(rs) / period_days, 2) if period_days and period_days > 0 else None,
        "long_short": directions,
        "sample_flag": "small_sample" if len(rs) < 30 else "descriptive_only",
    }


def pf_value(metrics: dict) -> float:
    value = metrics.get("profit_factor")
    if value == "infinity":
        return float("inf")
    return float(value) if isinstance(value, (int, float)) else 0.0


def candidate_passes_gate(train_metrics: dict, validation_metrics: dict) -> bool:
    """Pre-registered model-selection gate; deliberately does not accept holdout metrics."""
    return (
        train_metrics.get("trades", 0) >= 60
        and validation_metrics.get("trades", 0) >= 30
        and train_metrics.get("total_r", 0) > 0
        and validation_metrics.get("total_r", 0) > 0
        and pf_value(train_metrics) >= 1.05
        and pf_value(validation_metrics) >= 1.05
        and 1.5 <= (train_metrics.get("trades_per_day") or 0) <= 3.5
        and 1.5 <= (validation_metrics.get("trades_per_day") or 0) <= 3.5
    )


def chronological_windows(candles: list[dict]):
    n = len(candles)
    train_end = int(n * 0.60)
    validation_end = int(n * 0.80)
    return [
        ("train", 0, train_end),
        ("validation", train_end, validation_end),
        ("holdout", validation_end, n),
    ]


def run_window(candles: list[dict], start: int, end: int, *, diagnostics=None, **filters) -> list[dict]:
    warmup_start = 0 if start == 0 else max(0, start - WARMUP)
    segment = candles[warmup_start:end]
    if len(segment) <= WARMUP:
        return []
    all_trades = bot.run_backtest(segment, diagnostics=diagnostics, **filters)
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
    parser.add_argument("--diagnostics-only", action="store_true")
    args = parser.parse_args()

    if args.candles < MIN_CANDLES or args.candles > MAX_CANDLES:
        raise SystemExit(f"--candles must be between {MIN_CANDLES} and {MAX_CANDLES}")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    snapshot: dict[str, list[dict]] = {}
    per_coin: dict[str, dict] = {}
    window_trades: dict[str, list[dict]] = {name: [] for name in ("train", "validation", "holdout")}
    candidate_trades = {
        candidate["name"]: {"train": [], "validation": []}
        for candidate in RESEARCH_CANDIDATES
    }
    candidate_per_coin = {
        candidate["name"]: {"train": {}, "validation": {}}
        for candidate in RESEARCH_CANDIDATES
    }
    window_days: dict[str, float] = {}
    per_coin_diagnostics: dict[str, dict] = {}
    period_diagnostics: dict[str, dict] = {
        name: {} for name in ("train", "validation", "holdout")
    }
    now_ms = int(time.time() * 1000)

    async with aiohttp.ClientSession() as session:
        bot._SESSION = session
        bot._get_json = resilient_get_json
        apply_strategy(vars(bot))

        for index, coin in enumerate(bot.COINS):
            logging.info("Fetching %s 15m candles (%s/%s)", coin, index + 1, len(bot.COINS))
            raw = await fetch_research_history(bot.BINGX_SYMBOL[coin], args.candles)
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
            per_coin_diagnostics[coin] = {}
            for name, start, end in chronological_windows(candles):
                period_days = (candles[end - 1]["t"] - candles[start]["t"] + M15_MS) / 86_400_000
                window_days.setdefault(name, period_days)
                diagnostics = {}
                trades = run_window(candles, start, end, diagnostics=diagnostics)
                per_coin_diagnostics[coin][name] = diagnostics
                for key, value in diagnostics.items():
                    period_diagnostics[name][key] = period_diagnostics[name].get(key, 0) + value
                for trade in trades:
                    trade_with_coin = dict(trade, coin=coin)
                    window_trades[name].append(trade_with_coin)
                periods[name] = trade_metrics(trades, period_days=period_days)

                # Candidate search is restricted to train + validation.
                # No candidate reads or scores against holdout before selection.
                if name in ("train", "validation") and not args.diagnostics_only:
                    for candidate in RESEARCH_CANDIDATES:
                        filters = {
                            key: value for key, value in candidate.items()
                            if key in ("allowed_directions", "min_score", "min_confirmations", "volume_multiplier", "confirmation_profile", "strategy_variant") and value is not None
                        }
                        candidate_coin_trades = run_window(candles, start, end, **filters)
                        candidate_per_coin[candidate["name"]][name][coin] = trade_metrics(
                            candidate_coin_trades, period_days=period_days
                        )
                        candidate_trades[candidate["name"]][name].extend(
                            dict(trade, coin=coin) for trade in candidate_coin_trades
                        )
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

    candidate_report = {}
    qualifying = []
    for candidate in (RESEARCH_CANDIDATES if not args.diagnostics_only else []):
        name = candidate["name"]
        train_metrics = trade_metrics(candidate_trades[name]["train"], period_days=window_days.get("train"))
        validation_metrics = trade_metrics(candidate_trades[name]["validation"], period_days=window_days.get("validation"))
        candidate_report[name] = {
            "filters": {
                "allowed_directions": candidate["allowed_directions"],
                "min_score": candidate["min_score"],
                "min_confirmations": candidate["min_confirmations"],
                "volume_multiplier": candidate["volume_multiplier"],
                "confirmation_profile": candidate.get("confirmation_profile"),
                "strategy_variant": candidate["strategy_variant"],
            },
            "train": train_metrics,
            "validation": validation_metrics,
            "validation_by_coin": candidate_per_coin[name]["validation"],
        }
        passes = candidate_passes_gate(train_metrics, validation_metrics)
        candidate_report[name]["passes_pre_registered_gate"] = passes
        if passes:
            qualifying.append((name, validation_metrics))

    selected_candidate = None
    if qualifying:
        selected_candidate, _ = max(
            qualifying,
            key=lambda item: (
                pf_value(item[1]),
                item[1]["total_r"],
                -abs((item[1]["trades_per_day"] or 0) - 2.5),
            ),
        )

    results = {
        "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "strategy_version": bot.STRATEGY_VERSION,
        "timeframe": "15m",
        "candle_count_requested": args.candles,
        "diagnostics_only": args.diagnostics_only,
        "approx_history_days": round((args.candles * 15) / (60 * 24), 1),
        "source_history_note": "BingX public endpoint returned about 9629 closed M15 candles (~100 days) per symbol in the preceding pagination check; this run requests 9500.",
        "split": {"train_pct": 60, "validation_pct": 20, "holdout_pct": 20, "warmup_candles": WARMUP},
        "execution_model": {
            "entry": "live-like trigger within 2 candles; cancel on opening gap or stale quote beyond the live deviation limit",
            "entry_candle": "take-only touches ignored; stop touch counted conservatively",
            "stop_gap": "adverse candle open",
            "same_candle_stop_and_take": "stop-first",
            "take_gap": "target price; no price improvement",
            "round_trip_fee_rate": 0.0012,
        },
        "note": "Cross-coin R sums are descriptive only, not a portfolio backtest; simultaneous positions and shared capital are not modeled. Candidate set was predeclared; selection uses train + validation only. Baseline holdout was already inspected during diagnosis, so no candidate is scored on that period; any selected candidate requires a future unseen holdout.",
        "candidate_selection_gate": {
            "train_and_validation_pf_min": 1.05,
            "train_and_validation_total_r_must_be_positive": True,
            "train_min_trades": 60,
            "validation_min_trades": 30,
            "train_and_validation_signals_per_day_range": [1.5, 3.5],
            "target_signals_per_day": [2, 3],
            "holdout_used_for_selection": False,
            "candidate_holdout_evaluated": False,
        },
        "candidate_search": candidate_report,
        "selected_candidate": selected_candidate,
        "filter_diagnostics": {
            "by_period": {
                name: {
                    "counts": counts,
                    "accepted_rate_pct": round(
                        counts.get("accepted_by_evaluator", 0) / counts.get("evaluated", 1) * 100, 2
                    ) if counts.get("evaluated") else None,
                    "rejection_rate_pct": {
                        key: round(value / counts["evaluated"] * 100, 2)
                        for key, value in counts.items()
                        if counts.get("evaluated")
                        and key not in {
                            "evaluated", "accepted_by_evaluator", "signal_candidates",
                            "entry_not_triggered_or_cancelled", "entries_triggered",
                            "unclosed_trade_censored", "closed_trades",
                            "research_direction_filtered", "research_score_filtered",
                            "filters_rsi_macd_poc",
                        }
                        and not key.startswith("filter_pass_")
                    },
                }
                for name, counts in period_diagnostics.items()
            },
            "per_coin": per_coin_diagnostics,
        },
        "candidate_holdout_policy": {
            "status": "reserved_for_future_unseen_data",
            "reason": "Baseline holdout was inspected before the candidate set was defined; do not reuse it for independent candidate confirmation.",
        },
        "per_coin": per_coin,
        "periods": {
            name: {
                "sum_r_non_portfolio": trade_metrics(
                    trades,
                    period_days=window_days.get(name)
                )["total_r"],
                "combined_descriptive_metrics": trade_metrics(
                    trades,
                    period_days=window_days.get(name)
                ),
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
