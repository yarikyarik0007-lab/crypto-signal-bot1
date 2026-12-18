"""Download a three-year Binance USD-M M15 + funding archive snapshot.

Research-only. Trade prices come from official public klines; funding is read
from Binance's monthly public fundingRate archive. No live account/API keys.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import logging
import math
from pathlib import Path
import time
import zipfile

import aiohttp

BASE = "https://data.binance.vision/data/futures/um"
COINS = ("BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "AVAX", "LINK", "SUI", "ZEC")
M15_MS = 900_000
DAY_MS = 86_400_000
MIN_SYMBOLS = 8
MIN_SPAN_RATIO = 0.90
MIN_BAR_DENSITY = 0.985
MIN_FUNDING_COVERAGE = 0.90


def month_starts(start: dt.datetime, end: dt.datetime):
    cursor = dt.datetime(start.year, start.month, 1, tzinfo=dt.timezone.utc)
    last = dt.datetime(end.year, end.month, 1, tzinfo=dt.timezone.utc)
    while cursor <= last:
        yield cursor
        cursor = dt.datetime(cursor.year + (cursor.month == 12),
                             1 if cursor.month == 12 else cursor.month + 1, 1,
                             tzinfo=dt.timezone.utc)


def parse_kline(row, start_ms, end_ms):
    if len(row) < 6:
        return None
    try:
        stamp = int(row[0])
        o, high, low, close, volume = map(float, row[1:6])
    except (TypeError, ValueError, OverflowError):
        return None
    values = (o, high, low, close, volume)
    if (stamp < start_ms or stamp + M15_MS > end_ms or stamp % M15_MS
            or not all(math.isfinite(x) for x in values)
            or min(o, high, low, close) <= 0 or volume < 0
            or low > min(o, close) or high < max(o, close) or low > high):
        return None
    return {"t": stamp, "o": o, "h": high, "l": low, "c": close, "v": volume}


async def download_rows(session, url, semaphore):
    async with semaphore:
        for attempt in range(3):
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=90)) as response:
                    if response.status == 404:
                        return []
                    response.raise_for_status()
                    payload = await response.read()
                with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                    names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
                    if not names:
                        raise RuntimeError(f"No CSV in {url}")
                    with archive.open(names[0]) as raw:
                        reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8"))
                        return [row for row in reader if row]
            except (aiohttp.ClientError, asyncio.TimeoutError, zipfile.BadZipFile):
                if attempt == 2:
                    raise
                await asyncio.sleep(1.5 * (attempt + 1))
    return []


def parse_funding(rows, start_ms, end_ms):
    result = {}
    for row in rows:
        if not row:
            continue
        try:
            # Binance monthly fundingRate archive columns:
            # calc_time, funding_interval_hours, last_funding_rate.
            stamp = int(row[0])
            interval = float(row[1])
            rate = float(row[2])
        except (ValueError, TypeError, IndexError, OverflowError):
            continue  # header or malformed row
        if (stamp < start_ms or stamp > end_ms or interval <= 0
                or not math.isfinite(rate) or not math.isfinite(interval)):
            continue
        result[stamp] = {
            "t": stamp, "rate": rate, "interval_hours": interval,
        }
    return [result[t] for t in sorted(result)]


async def fetch_symbol(session, coin, start_ms, end_ms, semaphore):
    symbol = coin + "USDT"
    start = dt.datetime.fromtimestamp(start_ms / 1000, dt.timezone.utc)
    end = dt.datetime.fromtimestamp(end_ms / 1000, dt.timezone.utc)
    candles, funding = {}, {}
    files = {"klines": 0, "funding": 0}

    for month in month_starts(start, end):
        ym = month.strftime("%Y-%m")
        if month.year == end.year and month.month == end.month:
            day = max(start.date(), month.date())
            while day <= end.date():
                ds = day.strftime("%Y-%m-%d")
                name = f"{symbol}-15m-{ds}.zip"
                url = f"{BASE}/daily/klines/{symbol}/15m/{name}"
                rows = await download_rows(session, url, semaphore)
                files["klines"] += 1
                for row in rows:
                    item = parse_kline(row, start_ms, end_ms)
                    if item:
                        candles[item["t"]] = item
                day += dt.timedelta(days=1)
        else:
            name = f"{symbol}-15m-{ym}.zip"
            url = f"{BASE}/monthly/klines/{symbol}/15m/{name}"
            rows = await download_rows(session, url, semaphore)
            files["klines"] += 1
            for row in rows:
                item = parse_kline(row, start_ms, end_ms)
                if item:
                    candles[item["t"]] = item

        # Funding archives are monthly; current-month partial archive may not exist yet.
        fname = f"{symbol}-fundingRate-{ym}.zip"
        furl = f"{BASE}/monthly/fundingRate/{symbol}/{fname}"
        frows = await download_rows(session, furl, semaphore)
        files["funding"] += 1
        for item in parse_funding(frows, start_ms, end_ms):
            funding[item["t"]] = item
        await asyncio.sleep(0.02)

    return [candles[t] for t in sorted(candles)], [funding[t] for t in sorted(funding)], files


async def build_snapshot(days=1095):
    if days < 1000 or days > 1100:
        raise ValueError("days must be between 1000 and 1100 for this three-year audit")
    now_ms = int(time.time() * 1000)
    end_ms = (now_ms // M15_MS) * M15_MS
    start_ms = end_ms - days * DAY_MS
    snapshot = {"candles": {}, "funding": {}}
    manifest = {
        "source": "Binance USD-M public data archive",
        "requested_days": days,
        "start_utc": dt.datetime.fromtimestamp(start_ms / 1000, dt.timezone.utc).isoformat(),
        "end_utc_exclusive": dt.datetime.fromtimestamp(end_ms / 1000, dt.timezone.utc).isoformat(),
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "symbols": {},
        "quality_gates": {
            "minimum_symbols": MIN_SYMBOLS,
            "minimum_price_history_span_ratio": MIN_SPAN_RATIO,
            "minimum_m15_bar_density": MIN_BAR_DENSITY,
            "minimum_funding_coverage": MIN_FUNDING_COVERAGE,
        },
        "funding_model": "Funding archive calc_time is treated as settlement time; funding cash flow uses the last fully closed M15 close before settlement as a mark-price proxy. This is an approximation, not the exchange's exact settlement mark.",
    }
    timeout = aiohttp.ClientTimeout(total=100)
    semaphore = asyncio.Semaphore(8)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": "research-audit/1.0"}) as session:
        tasks = [fetch_symbol(session, coin, start_ms, end_ms, semaphore) for coin in COINS]
        results = await asyncio.gather(*tasks)
    for coin, (candles, funding, files) in zip(COINS, results):
        if len(candles) < 50_000:
            logging.warning("%s insufficient price candles: %d", coin, len(candles))
            continue
        span = candles[-1]["t"] + M15_MS - candles[0]["t"]
        expected = max(1, span // M15_MS)
        density = len(candles) / expected
        span_ratio = span / (days * DAY_MS)
        if span_ratio < MIN_SPAN_RATIO or density < MIN_BAR_DENSITY:
            logging.warning("%s fails candle coverage span=%.3f density=%.3f", coin, span_ratio, density)
            continue
        intervals = [x["interval_hours"] for x in funding]
        median_interval = sorted(intervals)[len(intervals)//2] if intervals else None
        expected_funding = span / (max(1.0, median_interval or 8.0) * 3_600_000)
        funding_coverage = len(funding) / expected_funding if expected_funding else 0.0
        if funding_coverage < MIN_FUNDING_COVERAGE:
            logging.warning("%s fails funding coverage %.3f (%d records)", coin, funding_coverage, len(funding))
            continue
        snapshot["candles"][coin] = candles
        snapshot["funding"][coin] = funding
        manifest["symbols"][coin] = {
            "symbol": coin + "USDT",
            "m15_candles": len(candles),
            "funding_events": len(funding),
            "first_candle_utc": dt.datetime.fromtimestamp(candles[0]["t"]/1000, dt.timezone.utc).isoformat(),
            "last_candle_utc": dt.datetime.fromtimestamp(candles[-1]["t"]/1000, dt.timezone.utc).isoformat(),
            "first_funding_utc": dt.datetime.fromtimestamp(funding[0]["t"]/1000, dt.timezone.utc).isoformat(),
            "last_funding_utc": dt.datetime.fromtimestamp(funding[-1]["t"]/1000, dt.timezone.utc).isoformat(),
            "price_span_ratio": round(span_ratio, 4),
            "m15_bar_density": round(density, 5),
            "funding_coverage_ratio": round(funding_coverage, 4),
            "median_funding_interval_hours": median_interval,
            "archive_files": files,
            "candles_sha256": hashlib.sha256(json.dumps(candles, separators=(",", ":"), sort_keys=True).encode()).hexdigest(),
            "funding_sha256": hashlib.sha256(json.dumps(funding, separators=(",", ":"), sort_keys=True).encode()).hexdigest(),
        }
    if len(snapshot["candles"]) < MIN_SYMBOLS:
        raise RuntimeError(f"Only {len(snapshot['candles'])}/{len(COINS)} symbols pass price AND funding coverage gates")
    manifest["symbols_tested"] = len(snapshot["candles"])
    manifest["actual_common_start_utc"] = max(v["first_candle_utc"] for v in manifest["symbols"].values())
    manifest["actual_common_end_utc"] = min(v["last_candle_utc"] for v in manifest["symbols"].values())
    return snapshot, manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=1095)
    parser.add_argument("--snapshot", default="binance-three-year-funding-snapshot.json.gz")
    parser.add_argument("--manifest", default="binance-three-year-manifest.json")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    snapshot, manifest = asyncio.run(build_snapshot(args.days))
    with gzip.open(args.snapshot, "wt", encoding="utf-8") as handle:
        json.dump(snapshot, handle, separators=(",", ":"))
    Path(args.manifest).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"SNAPSHOT_FILE={Path(args.snapshot).resolve()}")


if __name__ == "__main__":
    main()
