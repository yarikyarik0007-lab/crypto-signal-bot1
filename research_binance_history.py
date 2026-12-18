"""Fetch Binance USD-M public archive klines; avoids geo-restricted REST API."""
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

M15_MS = 15 * 60 * 1000
DAY_MS = 86_400_000
BASE_URL = "https://data.binance.vision/data/futures/um"
COINS = ("BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "AVAX", "LINK", "SUI", "ZEC")


def parse_kline(row, *, start_ms, now_ms):
    if not isinstance(row, (list, tuple)) or len(row) < 6:
        return None
    try:
        stamp = int(row[0])
        o, high, low, close, volume = map(float, row[1:6])
    except (TypeError, ValueError, OverflowError):
        return None
    values = (o, high, low, close, volume)
    if (stamp < start_ms or stamp + M15_MS > now_ms or stamp % M15_MS
            or not all(math.isfinite(value) for value in values)
            or min(o, high, low, close) <= 0 or volume < 0
            or low > min(o, close) or high < max(o, close) or low > high):
        return None
    return {"t": stamp, "o": o, "h": high, "l": low, "c": close, "v": volume}


def _month_starts(start, end):
    cursor = dt.datetime(start.year, start.month, 1, tzinfo=dt.timezone.utc)
    last = dt.datetime(end.year, end.month, 1, tzinfo=dt.timezone.utc)
    while cursor <= last:
        yield cursor
        cursor = dt.datetime(cursor.year + (cursor.month == 12),
                             1 if cursor.month == 12 else cursor.month + 1, 1,
                             tzinfo=dt.timezone.utc)


async def _download_csv(session, url):
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as response:
        if response.status == 404:
            return []
        response.raise_for_status()
        payload = await response.read()
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
        if not csv_names:
            raise RuntimeError(f"No CSV found in archive: {url}")
        with archive.open(csv_names[0]) as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8")
            reader = csv.reader(text)
            rows = []
            for row in reader:
                if not row:
                    continue
                try:
                    int(row[0])
                except (ValueError, TypeError):
                    continue  # futures archive may include a header row
                rows.append(row)
            return rows


async def fetch_symbol_history(session, symbol, *, start_ms, now_ms):
    start = dt.datetime.fromtimestamp(start_ms / 1000, dt.timezone.utc)
    end = dt.datetime.fromtimestamp((now_ms // M15_MS * M15_MS - 1) / 1000, dt.timezone.utc)
    candles = {}
    pages = 0
    for month in _month_starts(start, end):
        ym = month.strftime("%Y-%m")
        if month.year == end.year and month.month == end.month:
            day = max(start.date(), month.date())
            while day <= end.date():
                ds = day.strftime("%Y-%m-%d")
                name = f"{symbol}-15m-{ds}.zip"
                url = f"{BASE_URL}/daily/klines/{symbol}/15m/{name}"
                rows = await _download_csv(session, url)
                pages += 1
                for raw in rows:
                    candle = parse_kline(raw, start_ms=start_ms, now_ms=now_ms)
                    if candle:
                        candles[candle["t"]] = candle
                day += dt.timedelta(days=1)
        else:
            name = f"{symbol}-15m-{ym}.zip"
            url = f"{BASE_URL}/monthly/klines/{symbol}/15m/{name}"
            rows = await _download_csv(session, url)
            pages += 1
            for raw in rows:
                candle = parse_kline(raw, start_ms=start_ms, now_ms=now_ms)
                if candle:
                    candles[candle["t"]] = candle
        await asyncio.sleep(0.05)
    result = [candles[key] for key in sorted(candles)]
    return result, pages


async def build_snapshot(days=365, *, min_symbols=8):
    if not 100 <= days <= 730:
        raise ValueError("days must be between 100 and 730")
    now_ms = int(time.time() * 1000)
    end_open_ms = (now_ms // M15_MS) * M15_MS
    start_ms = end_open_ms - days * DAY_MS
    snapshot, manifest = {}, {
        "source": "Binance USD-M USDT perpetual public data archive",
        "base_url": BASE_URL, "interval": "15m", "requested_days": days,
        "start_utc": dt.datetime.fromtimestamp(start_ms / 1000, dt.timezone.utc).isoformat(),
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "symbols": {},
        "execution_caveat": "Independent venue cross-check only; fees, funding, spread, slippage and exchange execution are not reproduced.",
    }
    async with aiohttp.ClientSession() as session:
        for index, coin in enumerate(COINS, 1):
            symbol = f"{coin}USDT"
            logging.info("Fetching Binance archive %s (%s/%s)", symbol, index, len(COINS))
            rows, pages = await fetch_symbol_history(
                session, symbol, start_ms=start_ms, now_ms=now_ms
            )
            if len(rows) < 9000:
                logging.warning("%s: insufficient archive history (%s candles)", symbol, len(rows))
                continue
            snapshot[coin] = rows
            manifest["symbols"][coin] = {
                "symbol": symbol, "candles": len(rows), "archive_files": pages,
                "first_utc": dt.datetime.fromtimestamp(rows[0]["t"] / 1000, dt.timezone.utc).isoformat(),
                "last_utc": dt.datetime.fromtimestamp(rows[-1]["t"] / 1000, dt.timezone.utc).isoformat(),
                "sha256": hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            }
            await asyncio.sleep(0.1)
    if len(snapshot) < min_symbols:
        raise RuntimeError(f"Only {len(snapshot)}/{len(COINS)} symbols have >=9000 valid candles")
    manifest["symbols_tested"] = len(snapshot)
    return snapshot, manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--snapshot", default="binance-candles-15m.json.gz")
    parser.add_argument("--manifest", default="binance-history-manifest.json")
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
