"""Fetch an independent, long-history Binance USD-M perpetual candle snapshot.

Research only: public market data, no API keys, no trading endpoints, no orders.
The snapshot is used to check whether the H1 candidates survive another venue
and a longer market history; it is not a substitute for BingX execution data.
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
import time

import aiohttp

M15_MS = 15 * 60 * 1000
DAY_MS = 86_400_000
BASE_URL = "https://fapi.binance.com"
PAGE_LIMIT = 1500
COINS = ("BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "AVAX", "LINK", "SUI", "ZEC")


async def request_json(session, path, params=None, *, attempts=5):
    """Retry public market-data throttling and transient server failures."""
    last_error = None
    for attempt in range(attempts):
        try:
            async with session.get(
                f"{BASE_URL}{path}",
                params=params or {},
                timeout=aiohttp.ClientTimeout(total=30),
            ) as response:
                if response.status in (418, 429, 500, 502, 503, 504):
                    retry_after = response.headers.get("Retry-After")
                    delay = float(retry_after) if retry_after else min(2 ** attempt, 16)
                    last_error = RuntimeError(f"HTTP {response.status}")
                    await asyncio.sleep(max(0.5, delay))
                    continue
                response.raise_for_status()
                payload = await response.json(content_type=None)
                if isinstance(payload, dict) and payload.get("code") not in (None, 0, "0"):
                    raise RuntimeError(f"Binance API error: {payload}")
                return payload
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                await asyncio.sleep(min(2 ** attempt, 16))
    raise RuntimeError(f"Binance request failed: {path} {params}: {last_error}")


async def active_perpetual_symbols(session):
    info = await request_json(session, "/fapi/v1/exchangeInfo")
    return {
        item["symbol"]
        for item in info.get("symbols", [])
        if item.get("status") == "TRADING"
        and item.get("contractType") == "PERPETUAL"
        and item.get("quoteAsset") == "USDT"
    }


def parse_kline(row, *, start_ms, now_ms):
    """Convert Binance's 12-field kline to the repository's canonical OHLCV row."""
    if not isinstance(row, (list, tuple)) or len(row) < 6:
        return None
    try:
        stamp = int(row[0])
        o, high, low, close, volume = map(float, row[1:6])
    except (TypeError, ValueError, OverflowError):
        return None
    values = (o, high, low, close, volume)
    if (
        stamp < start_ms
        or stamp + M15_MS > now_ms
        or stamp % M15_MS
        or not all(math.isfinite(value) for value in values)
        or min(o, high, low, close) <= 0
        or volume < 0
        or low > min(o, close)
        or high < max(o, close)
        or low > high
    ):
        return None
    return {"t": stamp, "o": o, "h": high, "l": low, "c": close, "v": volume}


async def fetch_symbol_history(session, symbol, *, start_ms, now_ms):
    """Forward-paginate a full interval with monotonic cursor and duplicate guards."""
    end_ms = (now_ms // M15_MS) * M15_MS - 1
    cursor = start_ms
    candles = {}
    pages = 0
    while cursor <= end_ms:
        rows = await request_json(
            session,
            "/fapi/v1/klines",
            {"symbol": symbol, "interval": "15m", "startTime": cursor,
             "endTime": end_ms, "limit": PAGE_LIMIT},
        )
        if not isinstance(rows, list) or not rows:
            break
        batch = []
        for raw in rows:
            candle = parse_kline(raw, start_ms=start_ms, now_ms=now_ms)
            if candle is not None:
                batch.append(candle)
        if not batch:
            break
        batch.sort(key=lambda item: item["t"])
        for candle in batch:
            candles[candle["t"]] = candle
        next_cursor = max(item["t"] for item in batch) + M15_MS
        pages += 1
        if next_cursor <= cursor:
            raise RuntimeError(f"Pagination did not advance for {symbol} at {cursor}")
        cursor = next_cursor
        if len(rows) < PAGE_LIMIT:
            break
        # Keep request weight comfortably below the public endpoint's IP limit.
        await asyncio.sleep(0.2)
    return [candles[key] for key in sorted(candles)], pages


async def build_snapshot(days=365, *, min_symbols=8):
    if not 100 <= days <= 730:
        raise ValueError("days must be between 100 and 730")
    now_ms = int(time.time() * 1000)
    end_open_ms = (now_ms // M15_MS) * M15_MS
    start_ms = end_open_ms - days * DAY_MS
    snapshot = {}
    manifest = {
        "source": "Binance USD-M USDT perpetual public klines",
        "endpoint": "/fapi/v1/klines",
        "interval": "15m",
        "requested_days": days,
        "start_utc": dt.datetime.fromtimestamp(start_ms / 1000, dt.timezone.utc).isoformat(),
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "symbols": {},
        "execution_caveat": (
            "Independent venue cross-check only. Price/volume differ from BingX; "
            "fees, funding, spread, slippage and exchange execution are not reproduced."
        ),
    }
    async with aiohttp.ClientSession() as session:
        active = await active_perpetual_symbols(session)
        supported = [coin for coin in COINS if f"{coin}USDT" in active]
        if len(supported) < min_symbols:
            raise RuntimeError(
                f"Only {len(supported)}/{len(COINS)} requested perpetual symbols are active: {supported}"
            )
        for index, coin in enumerate(supported, 1):
            symbol = f"{coin}USDT"
            logging.info("Fetching Binance %s (%s/%s)", symbol, index, len(supported))
            rows, pages = await fetch_symbol_history(
                session, symbol, start_ms=start_ms, now_ms=now_ms
            )
            if len(rows) < 9000:
                raise RuntimeError(f"{symbol} has insufficient history: {len(rows)} candles")
            snapshot[coin] = rows
            manifest["symbols"][coin] = {
                "symbol": symbol,
                "candles": len(rows),
                "pages": pages,
                "first_utc": dt.datetime.fromtimestamp(rows[0]["t"] / 1000, dt.timezone.utc).isoformat(),
                "last_utc": dt.datetime.fromtimestamp(rows[-1]["t"] / 1000, dt.timezone.utc).isoformat(),
                "sha256": hashlib.sha256(
                    json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest(),
            }
            logging.info("%s: %s closed candles across %s pages", coin, len(rows), pages)
            await asyncio.sleep(0.15)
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
    Path(args.manifest).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"SNAPSHOT_FILE={Path(args.snapshot).resolve()}")


if __name__ == "__main__":
    main()
