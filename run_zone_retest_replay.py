"""No-lookahead historical replay for the isolated zone/retest assistant.

Downloads public Binance USD-M 1m archives, builds complete M15/H1/H4 bars,
and resolves exits on M1. Research only: no exchange trading or production DB.
"""
from __future__ import annotations

import bisect
import csv
import io
import json
import os
import time
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from zone_retest_assistant import (
    M15_MS, H1_MS, H4_MS, analyze_zone_retest,
)

SYMBOLS = os.getenv(
    "SYMBOLS",
    "BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,BNBUSDT,DOGEUSDT,ADAUSDT,AVAXUSDT,LINKUSDT,SUIUSDT,ZECUSDT",
).split(",")
DAYS = int(os.getenv("BACKTEST_DAYS", "90"))
WARMUP_DAYS = 25
OOS_DAYS = int(os.getenv("OOS_DAYS", "60"))
FEE_RATE = float(os.getenv("FEE_RATE", "0.0012"))  # round-trip
SLIPPAGE_RATE = float(os.getenv("SLIPPAGE_RATE", "0.0002"))  # each side
MAX_HOLD_MINUTES = 240
M1_MS = 60_000
DAY_MS = 24 * 60 * M1_MS
BINANCE_ARCHIVE = "https://data.binance.vision/data/futures/um"


def _read_archive(url: str):
    request = Request(url, headers={"User-Agent": "crypto-desk-zone-research/1.0"})
    try:
        with urlopen(request, timeout=90) as response:
            payload = response.read()
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        csv_name = next((name for name in archive.namelist() if name.lower().endswith(".csv")), None)
        if not csv_name:
            raise RuntimeError(f"CSV not found in Binance archive: {url}")
        with archive.open(csv_name) as stream:
            return list(csv.reader(io.TextIOWrapper(stream, encoding="utf-8")))


def fetch_1m(symbol: str, start_ms: int, end_ms: int) -> list[dict]:
    """Fetch complete M1 candles from monthly archives, daily fallback for current month."""
    start_date = datetime.fromtimestamp(start_ms / 1000, timezone.utc).date()
    end_date = datetime.fromtimestamp((end_ms - 1) / 1000, timezone.utc).date()
    month_cursor = start_date.replace(day=1)
    by_time: dict[int, dict] = {}

    while month_cursor <= end_date:
        year, month = month_cursor.year, month_cursor.month
        month_tag = f"{year:04d}-{month:02d}"
        monthly_url = (
            f"{BINANCE_ARCHIVE}/monthly/klines/{symbol}/1m/"
            f"{symbol}-1m-{month_tag}.zip"
        )
        rows = _read_archive(monthly_url)
        if rows is None:
            next_month = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
            day_cursor = max(start_date, month_cursor)
            month_end = min(end_date, next_month - timedelta(days=1))
            while day_cursor <= month_end:
                day_tag = day_cursor.isoformat()
                daily_url = (
                    f"{BINANCE_ARCHIVE}/daily/klines/{symbol}/1m/"
                    f"{symbol}-1m-{day_tag}.zip"
                )
                daily_rows = _read_archive(daily_url)
                if daily_rows is None:
                    raise RuntimeError(f"Binance M1 archive not published: {symbol} {day_tag}")
                _add_rows(by_time, daily_rows, start_ms, end_ms)
                day_cursor += timedelta(days=1)
        else:
            _add_rows(by_time, rows, start_ms, end_ms)
        month_cursor = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
        time.sleep(0.03)

    return [by_time[t] for t in sorted(by_time)]


def _add_rows(by_time: dict, rows: list, start_ms: int, end_ms: int) -> None:
    for row in rows:
        try:
            if len(row) < 6 or not row[0].strip().isdigit():
                continue
            t = int(row[0])
            o, h, low, close, volume = map(float, row[1:6])
            if not (start_ms <= t and t + M1_MS <= end_ms):
                continue
            if (min(o, h, low, close) <= 0 or volume < 0
                    or h < max(o, close) or low > min(o, close) or low > h):
                continue
            by_time[t] = {"t": t, "o": o, "h": h, "l": low, "c": close, "v": volume}
        except (ValueError, TypeError, OverflowError):
            continue


def aggregate(minutes: list[dict], interval_ms: int) -> list[dict]:
    """Aggregate only complete, gap-free bars; never forward-fill missing minutes."""
    buckets: dict[int, list[dict]] = defaultdict(list)
    for candle in minutes:
        bucket = (candle["t"] // interval_ms) * interval_ms
        buckets[bucket].append(candle)
    expected = interval_ms // M1_MS
    result = []
    for t, group in sorted(buckets.items()):
        group.sort(key=lambda candle: candle["t"])
        if len(group) != expected:
            continue
        if any(b["t"] - a["t"] != M1_MS for a, b in zip(group, group[1:])):
            continue
        if group[0]["t"] != t or group[-1]["t"] + M1_MS != t + interval_ms:
            continue
        result.append({
            "t": t, "o": group[0]["o"],
            "h": max(c["h"] for c in group),
            "l": min(c["l"] for c in group),
            "c": group[-1]["c"], "v": sum(c["v"] for c in group),
        })
    return result


def resolve_trade(direction: str, entry: float, stop: float, take: float,
                  future_minutes: list[dict], fee_rate: float = FEE_RATE,
                  slippage_rate: float = SLIPPAGE_RATE) -> dict | None:
    """Resolve on M1; SL wins if SL and TP occur in the same M1 candle."""
    risk = abs(entry - stop)
    if risk <= 0 or not future_minutes:
        return None
    window = future_minutes[:MAX_HOLD_MINUTES]
    for idx, candle in enumerate(window):
        if idx and candle["t"] - window[idx - 1]["t"] != M1_MS:
            return None  # missing minute: do not infer an exit across a data gap
        if direction == "LONG":
            hit_sl, hit_tp = candle["l"] <= stop, candle["h"] >= take
        else:
            hit_sl, hit_tp = candle["h"] >= stop, candle["l"] <= take
        if hit_sl or hit_tp:
            win = hit_tp and not hit_sl
            gross_r = 2.0 if win else -1.0
            fee_r = fee_rate * entry / risk
            slip_r = 2 * slippage_rate * entry / risk
            return {
                "result": "WIN" if win else "LOSS",
                "exit_reason": "TAKE_PROFIT" if win else "STOP_LOSS",
                "exit_price": take if win else stop,
                "exit_t": candle["t"] + M1_MS,
                "bars_held_m1": idx + 1,
                "dual_hit_m1": bool(hit_sl and hit_tp),
                "gross_r": gross_r, "fee_r": fee_r, "slippage_r": slip_r,
                "net_r": gross_r - fee_r - slip_r,
            }

    if len(window) < MAX_HOLD_MINUTES:
        return None  # insufficient future data: unresolved, not a fabricated timeout
    exit_price = float(window[-1]["c"])
    gross_r = ((exit_price - entry) if direction == "LONG" else (entry - exit_price)) / risk
    fee_r = fee_rate * entry / risk
    slip_r = 2 * slippage_rate * entry / risk
    return {
        "result": "TIMEOUT", "exit_reason": "TIME_LIMIT",
        "exit_price": exit_price, "exit_t": window[-1]["t"] + M1_MS,
        "bars_held_m1": len(window), "dual_hit_m1": False,
        "gross_r": gross_r, "fee_r": fee_r, "slippage_r": slip_r,
        "net_r": gross_r - fee_r - slip_r,
    }


def summarize(trades: list[dict]) -> dict:
    if not trades:
        return {"trades": 0, "wins": 0, "losses": 0, "win_rate_pct": None,
                "profit_factor": None, "gross_r": 0.0, "fees_r": 0.0,
                "slippage_r": 0.0, "net_r": 0.0, "avg_net_r": None,
                "max_drawdown_r": 0.0, "dual_hit_m1": 0}
    wins = [t["net_r"] for t in trades if t["net_r"] > 0]
    losses = [t["net_r"] for t in trades if t["net_r"] <= 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    equity = peak = max_dd = 0.0
    for trade in trades:
        equity += trade["net_r"]
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return {
        "trades": len(trades), "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(100 * len(wins) / len(trades), 2),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss else None,
        "gross_r": round(sum(t["gross_r"] for t in trades), 3),
        "fees_r": round(sum(t["fees_r"] for t in trades), 3),
        "slippage_r": round(sum(t["slippage_r"] for t in trades), 3),
        "net_r": round(sum(t["net_r"] for t in trades), 3),
        "avg_net_r": round(sum(t["net_r"] for t in trades) / len(trades), 4),
        "max_drawdown_r": round(max_dd, 3),
        "dual_hit_m1": sum(bool(t["dual_hit_m1"]) for t in trades),
    }


def run_symbol(symbol: str, minutes: list[dict], eval_start_ms: int, split_ms: int) -> tuple[list[dict], dict]:
    m15 = aggregate(minutes, M15_MS)
    h1 = aggregate(minutes, H1_MS)
    h4 = aggregate(minutes, H4_MS)
    minute_times = [c["t"] for c in minutes]
    h1_i = h4_i = 0
    trades: list[dict] = []
    states, reasons = Counter(), Counter()
    unresolved = skipped_gap = skipped_overlap = 0
    last_exit_t = -1

    # 25d warmup gives 150 complete H4 bars; the first signal is evaluated
    # only after the full 120-bar H4 trend window and 240-bar H1 zone window exist.
    for i in range(2000, len(m15) - 1):
        signal = m15[i]
        signal_close_t = signal["t"] + M15_MS
        if signal_close_t < eval_start_ms:
            continue
        if signal_close_t < last_exit_t:
            skipped_overlap += 1
            continue

        while h1_i < len(h1) and h1[h1_i]["t"] + H1_MS <= signal_close_t:
            h1_i += 1
        while h4_i < len(h4) and h4[h4_i]["t"] + H4_MS <= signal_close_t:
            h4_i += 1

        hist15 = m15[max(0, i - 31):i + 1]
        hist1 = h1[max(0, h1_i - 240):h1_i]
        hist4 = h4[max(0, h4_i - 120):h4_i]
        setup = analyze_zone_retest(hist15, hist1, hist4)
        states[setup["state"]] += 1
        for reason in setup.get("reasons", []):
            reasons[reason] += 1
        if setup["state"] not in ("LONG", "SHORT"):
            continue

        # The executable entry is the next M15 open (same timestamp as first M1).
        next_bar = m15[i + 1]
        entry = float(next_bar["o"])
        reference = float(setup["entry_reference"])
        max_deviation = float(setup["max_entry_deviation"])
        if abs(entry - reference) > max_deviation:
            skipped_gap += 1
            continue
        direction = setup["direction"]
        stop = float(setup["stop"])
        risk = abs(entry - stop)
        if risk <= 0 or (direction == "LONG" and entry <= stop) or (direction == "SHORT" and entry >= stop):
            skipped_gap += 1
            continue
        if setup.get("opposing_zone_edge") is not None:
            edge = float(setup["opposing_zone_edge"])
            clear_room = edge - entry if direction == "LONG" else entry - edge
            if clear_room < 2 * risk:
                skipped_gap += 1
                continue
        take = entry + 2 * risk if direction == "LONG" else entry - 2 * risk

        m1_start = bisect.bisect_left(minute_times, signal_close_t)
        future = minutes[m1_start:m1_start + MAX_HOLD_MINUTES]
        if not future or future[0]["t"] != signal_close_t:
            unresolved += 1
            continue
        outcome = resolve_trade(direction, entry, stop, take, future)
        if outcome is None:
            unresolved += 1
            continue

        entry_t = signal_close_t
        trades.append({
            "symbol": symbol, "signal_time_utc": datetime.fromtimestamp(signal["t"] / 1000, timezone.utc).isoformat(),
            "direction": direction, "entry_time_utc": datetime.fromtimestamp(entry_t / 1000, timezone.utc).isoformat(),
            "entry": entry, "stop": stop, "take_profit": take,
            "risk_pct": round(risk / entry * 100, 4),
            "zone_strength": setup["zone"]["strength"], "zone_touches": setup["zone"]["touches"],
            "volume_ratio": setup["volume_ratio"], "result": outcome["result"],
            "exit_reason": outcome["exit_reason"], "bars_held_m1": outcome["bars_held_m1"],
            "gross_r": round(outcome["gross_r"], 4), "fees_r": round(outcome["fee_r"], 4),
            "slippage_r": round(outcome["slippage_r"], 4), "net_r": round(outcome["net_r"], 4),
            "dual_hit_m1": outcome["dual_hit_m1"],
            "sample": "OOS" if signal_close_t >= split_ms else "IS",
            "exit_time_utc": datetime.fromtimestamp(outcome["exit_t"] / 1000, timezone.utc).isoformat(),
        })
        last_exit_t = outcome["exit_t"]

    diagnostics = {
        "states": dict(states), "top_reasons": reasons.most_common(12),
        "unresolved": unresolved, "skipped_entry_gap": skipped_gap,
        "skipped_overlap": skipped_overlap,
        "candles": {"m1": len(minutes), "m15": len(m15), "h1": len(h1), "h4": len(h4)},
    }
    return trades, diagnostics


def main() -> None:
    if DAYS < 60:
        raise SystemExit("BACKTEST_DAYS must be >=60 to preserve a 30-day OOS window.")
    now = datetime.now(timezone.utc)
    end_ms = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    eval_start_ms = end_ms - DAYS * DAY_MS
    warmup_start_ms = eval_start_ms - WARMUP_DAYS * DAY_MS
    split_ms = end_ms - OOS_DAYS * DAY_MS

    all_trades: list[dict] = []
    diagnostics: dict[str, dict] = {}
    for symbol in SYMBOLS:
        print(f"Downloading {symbol}: {DAYS}d test + {WARMUP_DAYS}d warmup M1 archives", flush=True)
        minutes = fetch_1m(symbol, warmup_start_ms, end_ms)
        print(f"{symbol}: downloaded {len(minutes):,} M1 candles", flush=True)
        trades, diag = run_symbol(symbol, minutes, eval_start_ms, split_ms)
        all_trades.extend(trades)
        diagnostics[symbol] = diag
        print(f"{symbol}: {json.dumps(summarize(trades), ensure_ascii=False)}", flush=True)
        del minutes

    all_trades.sort(key=lambda trade: (trade["entry_time_utc"], trade["symbol"]))
    report = {
        "strategy": "CRYPTO DESK zone/retest prototype",
        "test_period_utc": {
            "start": datetime.fromtimestamp(eval_start_ms / 1000, timezone.utc).isoformat(),
            "end_exclusive": datetime.fromtimestamp(end_ms / 1000, timezone.utc).isoformat(),
            "in_sample_until": datetime.fromtimestamp(split_ms / 1000, timezone.utc).isoformat(),
            "out_of_sample_days": OOS_DAYS,
        },
        "symbols": SYMBOLS, "warmup_days": WARMUP_DAYS,
        "execution": {
            "entry": "next M15 open; skip if gap >0.25 ATR(15m)",
            "exit": "M1 chronology; stop-first if both levels touch in one M1 bar; 4h time limit",
            "fee_rate_round_trip": FEE_RATE, "slippage_rate_per_side": SLIPPAGE_RATE,
            "max_hold_minutes": MAX_HOLD_MINUTES,
        },
        "results": {
            "all": summarize(all_trades),
            "in_sample": summarize([t for t in all_trades if t["sample"] == "IS"]),
            "out_of_sample": summarize([t for t in all_trades if t["sample"] == "OOS"]),
            "by_symbol": {
                symbol: summarize([t for t in all_trades if t["symbol"] == symbol])
                for symbol in SYMBOLS
            },
            "by_sample_by_symbol": {
                sample: {
                    symbol: summarize([t for t in all_trades
                                       if t["sample"] == sample and t["symbol"] == symbol])
                    for symbol in SYMBOLS
                }
                for sample in ("IS", "OOS")
            },
            "by_direction": {
                direction: summarize([t for t in all_trades if t["direction"] == direction])
                for direction in ("LONG", "SHORT")
            },
        },
        "diagnostics_by_symbol": diagnostics,
        "gate": {
            "minimum_oos_closed_trades": 200,
            "positive_oos_net_r_required": True,
            "oos_profit_factor_above_1_required": True,
            "passed": (
                summarize([t for t in all_trades if t["sample"] == "OOS"])["trades"] >= 200
                and summarize([t for t in all_trades if t["sample"] == "OOS"])["net_r"] > 0
                and (summarize([t for t in all_trades if t["sample"] == "OOS"])["profit_factor"] or 0) > 1
            ),
        },
    }

    os.makedirs("artifacts", exist_ok=True)
    with open("artifacts/zone_retest_trades.csv", "w", newline="", encoding="utf-8") as file:
        fields = list(all_trades[0]) if all_trades else ["symbol", "sample", "direction", "result", "net_r"]
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(all_trades)
    with open("artifacts/zone_retest_report.json", "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
    print("FINAL_REPORT=" + json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
