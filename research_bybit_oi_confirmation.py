"""Research-only cross-venue confirmation of Binance OI event candidates with Bybit OI.

Uses public Bybit linear OI history and the frozen Binance three-year M15
price/funding snapshot. This is retrospective timestamp alignment, not proof
of historical publication-time availability or an executable portfolio.
"""
from __future__ import annotations
import argparse, asyncio, datetime as dt, gzip, json, math, random, statistics
from bisect import bisect_right
from pathlib import Path
import aiohttp

from research_derivatives_event_study import (
    M15_MS, MAX_OI_AGE_MS, ROUND_TRIP_COST, HORIZONS, SEED,
    align_timestamped_oi, build_events, assign_chronological_split, bootstrap_mean_ci,
)

# Both documented global mainnet REST endpoints; no regional restriction bypass.
BYBIT_BASES = ("https://api.bybit.com", "https://api.bytick.com")
PAGE_LIMIT = 200
REQUEST_PAUSE = 0.35
MAX_RETRIES = 5


def parse_bybit_rows(payload, start_ms, end_ms):
    rows = []
    for item in payload or []:
        try:
            stamp = int(item["timestamp"])
            oi = float(item["openInterest"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if start_ms <= stamp <= end_ms and math.isfinite(oi) and oi > 0:
            rows.append({"t": stamp, "oi": oi})
    return rows


async def fetch_symbol_oi(session, symbol, start_ms, end_ms, semaphore):
    """Fetch complete Bybit linear OI history using the documented cursor."""
    merged, cursor, seen_cursors = {}, None, set()
    pages = 0
    while True:
        params = {
            "category": "linear", "symbol": symbol, "intervalTime": "15min",
            "startTime": start_ms, "endTime": end_ms, "limit": PAGE_LIMIT,
        }
        if cursor:
            params["cursor"] = cursor
        async with semaphore:
            last_error = None
            payload = None
            for base_url in BYBIT_BASES:
                denied = False
                for attempt in range(MAX_RETRIES):
                    try:
                        async with session.get(
                            f"{base_url}/v5/market/open-interest",
                            params=params,
                            timeout=aiohttp.ClientTimeout(total=45),
                        ) as response:
                            if response.status == 403:
                                last_error = RuntimeError(f"HTTP 403 from {base_url}")
                                denied = True
                                break
                            if response.status == 429 or response.status >= 500:
                                if attempt == MAX_RETRIES - 1:
                                    response.raise_for_status()
                                await asyncio.sleep(min(2 ** attempt, 12))
                                continue
                            response.raise_for_status()
                            payload = await response.json()
                        if payload.get("retCode") != 0:
                            raise RuntimeError(
                                f"Bybit {symbol} retCode={payload.get('retCode')}: {payload.get('retMsg')}"
                            )
                        last_error = None
                        break
                    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                        last_error = exc
                        if attempt == MAX_RETRIES - 1:
                            break
                        await asyncio.sleep(min(2 ** attempt, 12))
                if payload is not None:
                    break
                if not denied and attempt < MAX_RETRIES - 1:
                    break
            if payload is None:
                raise RuntimeError(
                    f"Bybit public OI history unavailable for {symbol}; tried documented global endpoints "
                    f"{', '.join(BYBIT_BASES)}. Last error: {last_error}"
                )
            result = payload.get("result") or {}
            for row in parse_bybit_rows(result.get("list"), start_ms, end_ms):
                merged[row["t"]] = row
            next_cursor = result.get("nextPageCursor") or ""
            pages += 1
            if not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
            await asyncio.sleep(REQUEST_PAUSE)
    return [merged[t] for t in sorted(merged)], {"pages": pages, "observations": len(merged)}


def convert_to_notional(candles, oi_rows):
    """Convert linear OI base units to USDT using the last completed price at OI time."""
    closes = sorted((int(c["t"]) + M15_MS, float(c["c"])) for c in candles)
    close_times = [x[0] for x in closes]
    out = []
    for row in oi_rows:
        pos = bisect_right(close_times, int(row["t"])) - 1
        if pos < 0:
            continue
        price = closes[pos][1]
        out.append({**row, "oi_value": float(row["oi"]) * price})
    return out


def align_bybit_oi(candles, oi_rows):
    """Join Bybit observations to M15 closes, rejecting future/stale observations."""
    result, index = [], -1
    for candle in candles:
        close_time = int(candle["t"]) + M15_MS
        while index + 1 < len(oi_rows) and int(oi_rows[index + 1]["t"]) <= close_time:
            index += 1
        row = oi_rows[index] if index >= 0 else None
        if row is None or close_time - int(row["t"]) > MAX_OI_AGE_MS:
            continue
        result.append({**candle, "oi": float(row["oi"]), "oi_value": float(row["oi_value"]),
                       "oi_age_ms": close_time - int(row["t"]),
                       "funding_rate": None, "funding_age_ms": None})
    return result


def event_confirmation(event, bybit_by_time):
    """Require the same OI-value impulse on Bybit at the Binance event timestamp."""
    t = int(event["time"])
    now = bybit_by_time.get(t)
    prior = bybit_by_time.get(t - 4 * M15_MS)
    if now is None or prior is None:
        return None, None
    change = float(now["oi_value"]) / float(prior["oi_value"]) - 1
    family = event["event"]
    if family in ("oi_flush_reclaim", "crowded_long_unwind"):
        threshold = -0.015 if family == "oi_flush_reclaim" else -0.01
        confirmed = change <= threshold
    else:
        confirmed = change >= 0.01
    return confirmed, change


def summarize_groups(groups, rows_by_coin):
    report = {}
    split_bounds = {}
    for coin, rows in rows_by_coin.items():
        if len(rows) < 2:
            continue
        first, last = int(rows[0]["t"]), int(rows[-1]["t"])
        span = last - first
        split_bounds[coin] = (first + int(span * .60), first + int(span * .80), last)

    def split_for(event):
        if event["coin"] not in split_bounds:
            return None
        a, b, last = split_bounds[event["coin"]]
        return assign_chronological_split(event, rows_by_coin[event["coin"]], a, b, last)

    def metrics(events, seed_offset):
        item = {"events": len(events), "coins": len({e["coin"] for e in events}), "horizons": {}}
        for label, bars in HORIZONS.items():
            values = []
            for event in events:
                rows = rows_by_coin[event["coin"]]
                entry = float(rows[event["index"]]["c"])
                exit_price = float(rows[event["index"] + bars]["c"])
                values.append(event["direction"] * (exit_price / entry - 1) - ROUND_TRIP_COST)
            lo, hi = bootstrap_mean_ci(values, seed=SEED + bars + seed_offset)
            item["horizons"][label] = {
                "n": len(values),
                "mean_net_return_pct": round(statistics.mean(values) * 100, 4) if values else None,
                "median_net_return_pct": round(statistics.median(values) * 100, 4) if values else None,
                "win_rate_pct": round(sum(x > 0 for x in values) / len(values) * 100, 2) if values else None,
                "bootstrap_95pct_ci_mean_return_pct": [round(lo * 100, 4), round(hi * 100, 4)] if lo is not None else None,
                "positive_ci_lower_bound": bool(lo is not None and lo > 0),
            }
        return item

    for family, categories in groups.items():
        report[family] = {}
        for category_index, (category, events) in enumerate(categories.items()):
            item = metrics(events, category_index * 100)
            item["chronological_splits"] = {}
            for split_index, split in enumerate(("train", "validation", "holdout"), start=1):
                subset = [event for event in events if split_for(event) == split]
                item["chronological_splits"][split] = metrics(subset, category_index * 100 + split_index)
            report[family][category] = item
    return report

async def run(snapshot_path, binance_metrics_path, output_path, bybit_cache_path):
    with gzip.open(snapshot_path, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    with gzip.open(binance_metrics_path, "rt", encoding="utf-8") as handle:
        binance_metrics = json.load(handle)
    candles_by_coin, funding_by_coin = snapshot["candles"], snapshot.get("funding", {})
    start_ms = min(int(rows[0]["t"]) for rows in candles_by_coin.values())
    end_ms = max(int(rows[-1]["t"]) + M15_MS for rows in candles_by_coin.values())

    semaphore = asyncio.Semaphore(3)
    timeout = aiohttp.ClientTimeout(total=60)
    async with aiohttp.ClientSession(headers={"User-Agent": "naedine-crypto-research/1.0"}, timeout=timeout) as session:
        fetched = await asyncio.gather(*(
            fetch_symbol_oi(session, coin + "USDT", start_ms, end_ms, semaphore)
            for coin in candles_by_coin
        ))

    bybit_cache, bybit_rows_by_coin, binance_rows_by_coin = {}, {}, {}
    events, manifest = [], {}
    for coin, (raw, page_info) in zip(candles_by_coin, fetched):
        candles = candles_by_coin[coin]
        notional = convert_to_notional(candles, raw)
        bybit_cache[coin] = raw
        bybit_rows = align_bybit_oi(candles, notional)
        bybit_rows_by_coin[coin] = bybit_rows
        binance_rows = align_timestamped_oi(candles, binance_metrics.get(coin, []), funding_by_coin.get(coin, []))
        binance_rows_by_coin[coin] = binance_rows
        symbol_events = build_events(binance_rows, coin)
        events.extend(symbol_events)
        bybit_by_time = {int(row["t"]): row for row in bybit_rows}
        confirmed, unconfirmed, unavailable = [], [], 0
        changes = []
        for event in symbol_events:
            ok, change = event_confirmation(event, bybit_by_time)
            if ok is None:
                unavailable += 1
                continue
            event = {**event, "bybit_oi_change_1h": change}
            changes.append(change)
            (confirmed if ok else unconfirmed).append(event)
        manifest[coin] = {
            **page_info,
            "first_oi_timestamp": raw[0]["t"] if raw else None,
            "last_oi_timestamp": raw[-1]["t"] if raw else None,
            "aligned_m15_bars": len(bybit_rows),
            "coverage_vs_binance_price": round(len(bybit_rows) / max(1, len(candles)), 4),
            "binance_events": len(symbol_events),
            "bybit_confirmation_available": len(confirmed) + len(unconfirmed),
            "bybit_confirmation_missing": unavailable,
        }
    # Rebuild the grouped events from the full Binance candidate list and classify by venue.
    groups = {}
    for family in ("oi_flush_reclaim", "crowded_long_unwind", "oi_compression_breakout"):
        family_events = [e for e in events if e["event"] == family]
        groups[family] = {"all_binance_candidates": [], "bybit_confirmed": [], "bybit_not_confirmed": []}
        for event in family_events:
            groups[family]["all_binance_candidates"].append(event)
            rows = bybit_rows_by_coin[event["coin"]]
            bybit_by_time = {int(row["t"]): row for row in rows}
            ok, change = event_confirmation(event, bybit_by_time)
            if ok is True:
                groups[family]["bybit_confirmed"].append(event)
            elif ok is False:
                groups[family]["bybit_not_confirmed"].append(event)
    report = {
        "study": "Bybit 15m OI cross-venue confirmation of Binance event candidates",
        "status": "research_only",
        "production_eligible": False,
        "promotion_decision": "hold",
        "source": "Bybit V5 public linear open-interest history + frozen Binance USD-M M15 price/funding snapshot",
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "method": {
            "bybit_interval": "15min",
            "pagination_limit": PAGE_LIMIT,
            "bybit_linear_open_interest_unit": "base asset quantity (sum of both sides, per Bybit docs)",
            "notional_conversion": "Bybit OI base quantity multiplied by last completed Binance M15 close at or before the Bybit OI timestamp",
            "alignment": "latest Bybit OI observation at or before Binance M15 close, maximum age 20 minutes",
            "confirmation": "OI-value change over previous four M15 bars; flush/unwind require <= -1.5%/-1.0%; compression breakout requires >= +1.0%",
            "cost_assumption_round_trip_pct": ROUND_TRIP_COST * 100,
            "forward_horizons": HORIZONS,
            "splits": "same frozen per-coin chronological 60/20/20 boundaries as Binance event study; forward windows crossing boundaries dropped",
        },
        "archive_provenance": {
            "bybit_historical_publication_time_verified": False,
            "binance_metrics_archive_publication_time_verified": False,
            "strict_point_in_time_validity": False,
            "note": "Historical observation timestamps are aligned, but archive/API publication-time availability and retrospective revisions are not independently established.",
        },
        "symbols": manifest,
        "event_results": summarize_groups(groups, binance_rows_by_coin),
        "limitations": [
            "This is cross-venue confirmation, not an independent strategy backtest: Binance prices and Binance-defined candidate events are held fixed.",
            "Bybit linear OI is converted from base quantity to notional with Binance M15 closes; venue basis and contract specifications may differ.",
            "Historical API observation timestamps do not prove the data was available in real time; no strict point-in-time claim is made.",
            "No order-book depth, partial fills, market impact, funding costs, portfolio concurrency, or liquidation simulation.",
            "Bootstrap intervals do not correct for serial dependence or multiple hypothesis testing.",
            "All results remain research-only; confirmation filters must not be tuned against this same holdout.",
        ],
    }
    with gzip.open(bybit_cache_path, "wt", encoding="utf-8") as handle:
        json.dump(bybit_cache, handle, separators=(",", ":"))
    Path(output_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--binance-metrics", required=True)
    parser.add_argument("--output", default="bybit-oi-confirmation.json")
    parser.add_argument("--bybit-cache", default="bybit-oi-15m-cache.json.gz")
    args = parser.parse_args()
    asyncio.run(run(args.snapshot, args.binance_metrics, args.output, args.bybit_cache))


if __name__ == "__main__":
    main()
