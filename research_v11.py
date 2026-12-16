"""Research-only v1.1 validation harness. Does not publish or execute live signals."""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Callable

import aiohttp

WARMUP_CANDLES = 400
IS_RATIO = 0.70
FEE_RATE_PER_SIDE = 0.0005  # explicit research assumption: 0.05% per side
SLIPPAGE_RATE_PER_SIDE = 0.0001  # 1 bp adverse slippage per side
COOLDOWN_CANDLES = 16

VARIANTS = {
    "v1.0_baseline": {"confirmation_mode": "poc", "min_adx": None},
    "v1.1_adx20": {"confirmation_mode": "poc", "min_adx": 20.0},
    "v1.1_vwap": {"confirmation_mode": "vwap", "min_adx": None},
    "v1.1_adx20_vwap": {"confirmation_mode": "vwap", "min_adx": 20.0},
}

# Exploratory candidates based on earlier diagnostics; research only, not production filters.
DIRECTIONAL_CANDIDATES = {
    "candidate_zec_short_only": {"ZEC": "SHORT"},
    "candidate_zec_short_eth_long": {"ZEC": "SHORT", "ETH": "LONG"},
}

FILTERED_CANDIDATES = {
    "candidate_zec_xrp_adx20_vwap": {
        "ZEC": {"confirmation_mode": "vwap", "min_adx": 20.0},
        "XRP": {"confirmation_mode": "vwap", "min_adx": 20.0},
    },
    "candidate_zec_xrp_doge_mixed": {
        "ZEC": {"confirmation_mode": "vwap", "min_adx": 20.0},
        "XRP": {"confirmation_mode": "vwap", "min_adx": 20.0},
        "DOGE": {"confirmation_mode": "poc", "min_adx": 20.0},
    },
}


def _adverse_entry(open_price: float, direction: str) -> float:
    sign = 1 if direction == "LONG" else -1
    return open_price * (1 + sign * SLIPPAGE_RATE_PER_SIDE)


def _adverse_exit(raw_price: float, direction: str) -> float:
    sign = -1 if direction == "LONG" else 1
    return raw_price * (1 + sign * SLIPPAGE_RATE_PER_SIDE)


def simulate_trade(candles: list[dict], signal_index: int, signal: dict,
                   end_index: int | None = None) -> dict | None:
    """Enter at the next candle open; model gaps, adverse slippage and both-side fees."""
    end = min(end_index or len(candles), len(candles))
    entry_index = signal_index + 1
    if entry_index >= end:
        return None

    direction = str(signal["direction"]).upper()
    if direction not in ("LONG", "SHORT"):
        return None
    raw_entry = float(candles[entry_index]["o"])
    entry = _adverse_entry(raw_entry, direction)
    stop = float(signal["sl_price"])
    target = float(signal["tp_price"])
    if direction == "LONG" and not stop < entry < target:
        return None
    if direction == "SHORT" and not target < entry < stop:
        return None

    risk = abs(entry - stop)
    if not math.isfinite(risk) or risk <= 0:
        return None

    exit_raw = None
    exit_reason = None
    exit_index = None
    for index in range(entry_index, end):
        candle = candles[index]
        o, h, l = float(candle["o"]), float(candle["h"]), float(candle["l"])

        # Gaps are checked before intrabar touches. Stop gaps fill at the worse open;
        # target gaps are conservatively filled at the target, not at a better open.
        if direction == "LONG":
            if o <= stop:
                exit_raw, exit_reason = o, "STOP_GAP"
            elif o >= target:
                exit_raw, exit_reason = target, "TAKE_PROFIT"
            elif l <= stop and h >= target:
                exit_raw, exit_reason = stop, "STOP_LOSS_SAME_CANDLE"
            elif l <= stop:
                exit_raw, exit_reason = stop, "STOP_LOSS"
            elif h >= target:
                exit_raw, exit_reason = target, "TAKE_PROFIT"
        else:
            if o >= stop:
                exit_raw, exit_reason = o, "STOP_GAP"
            elif o <= target:
                exit_raw, exit_reason = target, "TAKE_PROFIT"
            elif h >= stop and l <= target:
                exit_raw, exit_reason = stop, "STOP_LOSS_SAME_CANDLE"
            elif h >= stop:
                exit_raw, exit_reason = stop, "STOP_LOSS"
            elif l <= target:
                exit_raw, exit_reason = target, "TAKE_PROFIT"

        if exit_reason:
            exit_index = index
            break

    if exit_raw is None:
        exit_index = end - 1
        exit_raw = float(candles[exit_index]["c"])
        exit_reason = "TIME_EXIT"

    exit_price = _adverse_exit(exit_raw, direction)
    direction_sign = 1 if direction == "LONG" else -1
    gross_r = direction_sign * (exit_price - entry) / risk
    fee_r = FEE_RATE_PER_SIDE * (entry + exit_price) / risk
    net_r = gross_r - fee_r

    return {
        "direction": direction,
        "entry_index": entry_index,
        "exit_index": exit_index,
        "entry_time": candles[entry_index].get("t"),
        "exit_time": candles[exit_index].get("t"),
        "entry_price": entry,
        "stop_loss": stop,
        "take_profit": target,
        "exit_price": exit_price,
        "exit_reason": exit_reason,
        "gross_r": gross_r,
        "fee_r": fee_r,
        "r": net_r,
    }


def run_variant(candles: list[dict], evaluator: Callable, params: dict,
                start_index: int, end_index: int, score_fn: Callable | None = None) -> list[dict]:
    """Evaluate only prefixes ending at the signal candle (no future bars passed in)."""
    trades = []
    i = max(WARMUP_CANDLES, start_index)
    while i < min(end_index - 1, len(candles) - 1):
        prefix = candles[max(0, i - WARMUP_CANDLES + 1):i + 1]
        signal = evaluator(prefix, **params)
        if not signal:
            i += 1
            continue
        trade = simulate_trade(candles[:end_index], i, signal, end_index=end_index)
        if trade is None:
            i += 1
            continue
        trade["signal_time"] = candles[i].get("t")
        if score_fn is not None:
            trade["score"] = int(score_fn(prefix))
        trades.append(trade)
        i = trade["exit_index"] + COOLDOWN_CANDLES
    return trades


def summarize(trades: list[dict]) -> dict:
    if not trades:
        return {"trades": 0, "win_rate": None, "profit_factor": None,
                "avg_r": None, "total_r": 0.0, "max_drawdown_r": 0.0}
    wins = [float(t["r"]) for t in trades if t["r"] > 0]
    losses = [float(t["r"]) for t in trades if t["r"] <= 0]
    equity = peak = 0.0
    max_dd = 0.0
    for trade in sorted(trades, key=lambda x: x.get("entry_time") or 0):
        equity += float(trade["r"])
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    gross_loss = abs(sum(losses))
    return {
        "trades": len(trades),
        "win_rate": round(len(wins) / len(trades) * 100, 2),
        "profit_factor": round(sum(wins) / gross_loss, 3) if gross_loss else (None if not wins else "inf"),
        "avg_r": round(sum(float(t["r"]) for t in trades) / len(trades), 4),
        "total_r": round(sum(float(t["r"]) for t in trades), 4),
        "max_drawdown_r": round(max_dd, 4),
        "stop_exits": sum("STOP" in t["exit_reason"] for t in trades),
        "target_exits": sum(t["exit_reason"] == "TAKE_PROFIT" for t in trades),
        "time_exits": sum(t["exit_reason"] == "TIME_EXIT" for t in trades),
    }


def summarize_score_buckets(trades: list[dict]) -> dict:
    """Outcome statistics by the production score at the signal candle."""
    buckets = {
        "0-29": lambda score: 0 <= score < 30,
        "30-49": lambda score: 30 <= score < 50,
        "50-59": lambda score: 50 <= score < 60,
        "60-69": lambda score: 60 <= score < 70,
        "70-79": lambda score: 70 <= score < 80,
        "80-89": lambda score: 80 <= score < 90,
        "90-100": lambda score: 90 <= score <= 100,
    }
    result = {}
    for name, predicate in buckets.items():
        subset = [trade for trade in trades if isinstance(trade.get("score"), int)
                  and predicate(trade["score"])]
        result[name] = summarize(subset)
    return result


def split_indices(candle_count: int) -> tuple[int, int]:
    split = int(candle_count * IS_RATIO)
    return max(WARMUP_CANDLES + 1, split), candle_count


def _utc(ts_ms: int | None) -> str | None:
    if ts_ms is None:
        return None
    return dt.datetime.fromtimestamp(ts_ms / 1000, tz=dt.timezone.utc).isoformat()


async def collect_data(coins: list[str], target: int = 10000) -> dict[str, list[dict]]:
    import bot
    import strategy

    strategy.apply(vars(bot))
    semaphore = asyncio.Semaphore(3)
    result = {}

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        bot._SESSION = session

        async def fetch_one(coin: str):
            async with semaphore:
                candles = await bot.fetch_historical_klines(
                    bot.BINGX_SYMBOL[coin], interval="15m", target=target
                )
                closed = [c for c in candles if c["t"] + 900_000 <= int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)]
                return coin, closed

        rows = await asyncio.gather(*(fetch_one(coin) for coin in coins), return_exceptions=True)
        for row in rows:
            if isinstance(row, Exception):
                continue
            coin, candles = row
            result[coin] = candles
    return result


async def build_report(coins: list[str], target: int = 10000) -> dict:
    import bot
    import scoring

    data = await collect_data(coins, target)
    score_fn = lambda prefix: scoring.score_coin(
        prefix, ema_last=bot._ema_last, rsi_fn=bot.compute_rsi,
        macd_fn=bot.compute_macd, atr_fn=bot.compute_atr
    )["score"]
    report = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "strategy_baseline": "v1.0-scalp15m",
        "research_only": True,
        "assumptions": {
            "timeframe": "15m", "warmup_candles": WARMUP_CANDLES,
            "in_sample": "first 70% of candle history",
            "out_of_sample": "last 30% of candle history, with prior candles used only for warmup",
            "entry": "next candle open plus adverse 1 bp slippage",
            "exit": "OHLC gap-aware; stop first if stop and target touch in same candle",
            "fees": "0.05% per side, explicitly an assumption to verify against account tier",
            "slippage": "1 bp adverse per side",
            "concurrency": "trade R values are aggregated per trade; simultaneous portfolio exposure is not simulated",
        },
        "coins": {},
        "variants": {},
        "directional_candidates": {},
        "filtered_candidates": {},
    }

    all_trades = {name: {"IS": [], "OOS": []} for name in VARIANTS}
    candidate_trades = {name: {"IS": [], "OOS": []} for name in DIRECTIONAL_CANDIDATES}
    filtered_trades = {name: {"IS": [], "OOS": []} for name in FILTERED_CANDIDATES}
    for coin, candles in data.items():
        if len(candles) < WARMUP_CANDLES + 100:
            report["coins"][coin] = {"candles": len(candles), "status": "insufficient_history"}
            continue
        split, end = split_indices(len(candles))
        report["coins"][coin] = {
            "candles": len(candles), "from": _utc(candles[0]["t"]),
            "to": _utc(candles[-1]["t"]), "split_at": _utc(candles[split]["t"]),
            "variants": {},
        }
        for name, params in VARIANTS.items():
            is_trades = run_variant(
                candles, bot.evaluate_signal, params, WARMUP_CANDLES, split, score_fn=score_fn
            )
            oos_trades = run_variant(
                candles, bot.evaluate_signal, params, split, end, score_fn=score_fn
            )
            report["coins"][coin]["variants"][name] = {
                "IS": summarize(is_trades), "OOS": summarize(oos_trades),
            }
            all_trades[name]["IS"].extend(is_trades)
            all_trades[name]["OOS"].extend(oos_trades)

        # Directional/coin-specific hypotheses are isolated from the baseline variants.
        for candidate_name, allowed in DIRECTIONAL_CANDIDATES.items():
            allowed_direction = allowed.get(coin)
            if allowed_direction is None:
                continue

            def candidate_evaluator(prefix, **params):
                signal = bot.evaluate_signal(prefix, **params)
                if signal and signal.get("direction") != allowed_direction:
                    return None
                return signal

            candidate_params = {"confirmation_mode": "poc", "min_adx": None}
            candidate_is = run_variant(
                candles, candidate_evaluator, candidate_params, WARMUP_CANDLES, split,
                score_fn=score_fn
            )
            candidate_oos = run_variant(
                candles, candidate_evaluator, candidate_params, split, end, score_fn=score_fn
            )
            report["coins"][coin].setdefault("directional_candidates", {})[candidate_name] = {
                "allowed_direction": allowed_direction,
                "IS": summarize(candidate_is),
                "OOS": summarize(candidate_oos),
            }
            candidate_trades[candidate_name]["IS"].extend(candidate_is)
            candidate_trades[candidate_name]["OOS"].extend(candidate_oos)

        # Per-coin filters are exploratory hypotheses, not live configuration.
        for candidate_name, coin_rules in FILTERED_CANDIDATES.items():
            candidate_params = coin_rules.get(coin)
            if candidate_params is None:
                continue
            filtered_is = run_variant(
                candles, bot.evaluate_signal, candidate_params, WARMUP_CANDLES, split,
                score_fn=score_fn
            )
            filtered_oos = run_variant(
                candles, bot.evaluate_signal, candidate_params, split, end,
                score_fn=score_fn
            )
            report["coins"][coin].setdefault("filtered_candidates", {})[candidate_name] = {
                "params": candidate_params,
                "IS": summarize(filtered_is),
                "OOS": summarize(filtered_oos),
            }
            filtered_trades[candidate_name]["IS"].extend(filtered_is)
            filtered_trades[candidate_name]["OOS"].extend(filtered_oos)

    for name, periods in all_trades.items():
        report["variants"][name] = {
            "IS": summarize(periods["IS"]),
            "OOS": summarize(periods["OOS"]),
            "score_buckets_IS": summarize_score_buckets(periods["IS"]),
            "score_buckets_OOS": summarize_score_buckets(periods["OOS"]),
        }
    for name, periods in candidate_trades.items():
        report["directional_candidates"][name] = {
            "allowed": DIRECTIONAL_CANDIDATES[name],
            "IS": summarize(periods["IS"]),
            "OOS": summarize(periods["OOS"]),
            "score_buckets_IS": summarize_score_buckets(periods["IS"]),
            "score_buckets_OOS": summarize_score_buckets(periods["OOS"]),
        }
    for name, periods in filtered_trades.items():
        report["filtered_candidates"][name] = {
            "coin_rules": FILTERED_CANDIDATES[name],
            "IS": summarize(periods["IS"]),
            "OOS": summarize(periods["OOS"]),
            "score_buckets_IS": summarize_score_buckets(periods["IS"]),
            "score_buckets_OOS": summarize_score_buckets(periods["OOS"]),
        }
    return report


def render_markdown(report: dict) -> str:
    lines = [
        "# Crypto Signals — v1.1 research report",
        "",
        f"Generated: {report['generated_at']}",
        "",
        "**Research-only. No live strategy rules were changed.**",
        "",
        "## Execution and validation assumptions",
    ]
    for key, value in report["assumptions"].items():
        lines.append(f"- **{key}:** {value}")
    lines += ["", "## Aggregate results", "",
              "| Variant | IS trades | IS avg R | IS PF | OOS trades | OOS avg R | OOS PF |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for name, periods in report["variants"].items():
        a, b = periods["IS"], periods["OOS"]
        lines.append(
            f"| {name} | {a['trades']} | {a['avg_r']} | {a['profit_factor']} | "
            f"{b['trades']} | {b['avg_r']} | {b['profit_factor']} |"
        )
    lines += [
        "", "## Directional research candidates", "",
        "| Candidate | Allowed directions | IS trades | IS avg R | OOS trades | OOS avg R | OOS PF |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for name, candidate in report.get("directional_candidates", {}).items():
        lines.append(
            f"| {name} | {candidate['allowed']} | {candidate['IS']['trades']} | "
            f"{candidate['IS']['avg_r']} | {candidate['OOS']['trades']} | "
            f"{candidate['OOS']['avg_r']} | {candidate['OOS']['profit_factor']} |"
        )
    lines += [
        "", "## Production score buckets — out of sample", "",
        "| Variant | Score | Trades | WR | Avg R | PF | Total R |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, periods in report["variants"].items():
        for bucket, stats in periods["score_buckets_OOS"].items():
            lines.append(
                f"| {name} | {bucket} | {stats['trades']} | {stats['win_rate']} | "
                f"{stats['avg_r']} | {stats['profit_factor']} | {stats['total_r']} |"
            )
    for name, periods in report["directional_candidates"].items():
        for bucket, stats in periods["score_buckets_OOS"].items():
            lines.append(
                f"| {name} | {bucket} | {stats['trades']} | {stats['win_rate']} | "
                f"{stats['avg_r']} | {stats['profit_factor']} | {stats['total_r']} |"
            )
    lines += [
        "", "## Per-coin filtered research candidates", "",
        "| Candidate | IS trades | IS avg R | IS PF | OOS trades | OOS avg R | OOS PF |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, candidate in report.get("filtered_candidates", {}).items():
        lines.append(
            f"| {name} | {candidate['IS']['trades']} | {candidate['IS']['avg_r']} | "
            f"{candidate['IS']['profit_factor']} | {candidate['OOS']['trades']} | "
            f"{candidate['OOS']['avg_r']} | {candidate['OOS']['profit_factor']} |"
        )
    lines += ["", "## Per-coin results", ""]
    for coin, data in report["coins"].items():
        lines.append(f"### {coin} ({data['candles']} candles)")
        if "variants" not in data:
            lines.append(f"- {data['status']}")
            continue
        for name, periods in data["variants"].items():
            lines.append(
                f"- **{name}:** IS {periods['IS']['trades']} trades, "
                f"{periods['IS']['avg_r']}R/trade; OOS {periods['OOS']['trades']} trades, "
                f"{periods['OOS']['avg_r']}R/trade, PF {periods['OOS']['profit_factor']}"
            )
    lines += [
        "", "## Interpretation rules",
        "- Prefer a variant only if OOS expectancy is positive after fees and slippage, with a meaningful trade count.",
        "- A small or empty OOS sample is inconclusive, not a pass.",
        "- Do not select the best variant by IS performance alone.",
        "- Directional and per-coin filtered candidates were proposed after reviewing prior results; their OOS segment is exploratory and not a fully independent holdout.",
        "- Scores are calculated from the same closed-candle prefix available at signal time; they are alignment points, not win probabilities.",
        "- This report does not simulate portfolio-level concurrent positions or funding payments.",
        "- Verify the actual BingX fee tier before treating these cost assumptions as final.",
    ]
    return "\n".join(lines) + "\n"


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--coins", nargs="*", default=["BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "AVAX", "LINK", "SUI", "ZEC"])
    parser.add_argument("--candles", type=int, default=10000)
    parser.add_argument("--output", default="research-results")
    args = parser.parse_args()

    report = await build_report(args.coins, args.candles)
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "report.md").write_text(render_markdown(report), encoding="utf-8")
    print(render_markdown(report))


if __name__ == "__main__":
    asyncio.run(main())
