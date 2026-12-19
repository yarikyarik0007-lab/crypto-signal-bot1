"""Research-only Binance USD-M open-interest/funding event study.

No production imports, signal publishing, account access, or order execution.
Features are timestamp-aligned aligned: an OI observation is usable only after its
published timestamp and only while <=20 minutes old at the M15 close.
"""
from __future__ import annotations
import argparse, asyncio, csv, datetime as dt, gzip, io, json, math, random, statistics, time, zipfile
from pathlib import Path
import aiohttp

BASE = "https://data.binance.vision/data/futures/um"
COINS = ("BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "AVAX", "LINK", "SUI", "ZEC")
M15_MS = 900_000
MAX_OI_AGE_MS = 20 * 60_000
MAX_FUNDING_AGE_MS = 12 * 60 * 60_000
HORIZONS = {"1h": 4, "4h": 16, "12h": 48}
ROUND_TRIP_COST = 0.0012
BOOTSTRAP_REPS = 2000
SEED = 20261219
ARCHIVE_PROVENANCE = {
    "observation_timestamp_available": True,
    "archive_publication_timestamp_available": False,
    "historical_availability_verified": False,
    "strict_point_in_time_claim_supported": False,
    "note": "create_time is an observation label; archive publication/availability time and historical backfill lineage are not established by this dataset."
}

def month_starts(start, end):
    cur = dt.datetime(start.year, start.month, 1, tzinfo=dt.timezone.utc)
    last = dt.datetime(end.year, end.month, 1, tzinfo=dt.timezone.utc)
    while cur <= last:
        yield cur
        cur = dt.datetime(cur.year + (cur.month == 12), 1 if cur.month == 12 else cur.month + 1, 1, tzinfo=dt.timezone.utc)

def parse_time(value):
    try:
        n = int(float(value))
        return n if n > 10_000_000_000 else n * 1000
    except (ValueError, TypeError, OverflowError):
        pass
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=dt.timezone.utc)
        return int(stamp.timestamp() * 1000)
    except (ValueError, TypeError, OverflowError):
        return None

def parse_metrics_rows(rows, start_ms, end_ms):
    out = {}
    for row in rows:
        if not row:
            continue
        if isinstance(row, dict):
            get = row.get
        else:
            if len(row) < 4:
                continue
            get = lambda key, r=row: r[{"create_time": 0, "sum_open_interest": 2, "sum_open_interest_value": 3}.get(key, -1)]
        stamp = parse_time(get("create_time"))
        try:
            oi, oi_value = float(get("sum_open_interest")), float(get("sum_open_interest_value"))
        except (ValueError, TypeError, IndexError, OverflowError):
            continue
        if stamp is None or stamp < start_ms or stamp > end_ms or not math.isfinite(oi) or not math.isfinite(oi_value) or oi <= 0 or oi_value <= 0:
            continue
        # Keep the latest observation per upcoming M15 close bucket.
        # Binance metrics are 5-minute rows; this cuts memory while preserving
        # the last timestamp-aligned observation available to each M15 candle.
        bucket = (stamp + M15_MS - 1) // M15_MS
        if bucket not in out or stamp > out[bucket]["t"]:
            out[bucket] = {"t": stamp, "oi": oi, "oi_value": oi_value}
    return sorted(out.values(), key=lambda item: item["t"])

async def download_zip(session, url, semaphore):
    async with semaphore:
        for attempt in range(3):
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as response:
                    if response.status == 404:
                        return None
                    response.raise_for_status()
                    payload = await response.read()
                with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                    names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
                    if not names:
                        return []
                    with archive.open(names[0]) as raw:
                        return [row for row in csv.reader(io.TextIOWrapper(raw, encoding="utf-8")) if row]
            except (aiohttp.ClientError, asyncio.TimeoutError, zipfile.BadZipFile):
                if attempt == 2:
                    raise
                await asyncio.sleep(1.0 * (attempt + 1))
    return []

async def fetch_symbol_metrics(session, coin, start_ms, end_ms, semaphore):
    """Metrics are published as daily archives (unlike monthly klines/funding)."""
    symbol = coin + "USDT"
    start_day = dt.datetime.fromtimestamp(start_ms / 1000, dt.timezone.utc).date()
    end_day = dt.datetime.fromtimestamp(end_ms / 1000, dt.timezone.utc).date()
    days = []
    day = start_day
    while day <= end_day:
        days.append(day)
        day += dt.timedelta(days=1)
    urls = [
        f"{BASE}/daily/metrics/{symbol}/{symbol}-metrics-{day:%Y-%m-%d}.zip"
        for day in days
    ]
    # Fetch daily partitions concurrently; missing early-history partitions are
    # expected for symbols listed later and are recorded as coverage gaps.
    merged = {}
    found = 0
    # Process bounded batches so a three-year, multi-coin download does not
    # retain thousands of expanded CSV partitions in memory at once.
    for offset in range(0, len(urls), 100):
        batch_urls = urls[offset:offset + 100]
        batches = await asyncio.gather(*(download_zip(session, url, semaphore) for url in batch_urls))
        for rows in batches:
            if not rows:
                continue
            found += 1
            for item in parse_metrics_rows(rows, start_ms, end_ms):
                # Merge by timestamp because daily files can occasionally overlap.
                merged[item["t"]] = item
    return [merged[t] for t in sorted(merged)], {
        "daily_archives_found": found,
        "daily_archives_requested": len(urls),
    }

def align_timestamped_oi(candles, metrics, funding):
    result, mi, fi = [], -1, -1
    for candle in candles:
        close_time = int(candle["t"]) + M15_MS
        while mi + 1 < len(metrics) and int(metrics[mi + 1]["t"]) <= close_time:
            mi += 1
        while fi + 1 < len(funding) and int(funding[fi + 1]["t"]) <= close_time:
            fi += 1
        oi = metrics[mi] if mi >= 0 else None
        fund = funding[fi] if fi >= 0 else None
        if oi is None or close_time - int(oi["t"]) > MAX_OI_AGE_MS:
            continue
        result.append({**candle, "oi": float(oi["oi"]), "oi_value": float(oi["oi_value"]),
                       "oi_age_ms": close_time-int(oi["t"]),
                       "funding_rate": float(fund["rate"]) if fund and close_time-int(fund["t"]) <= MAX_FUNDING_AGE_MS else None,
                       "funding_age_ms": close_time-int(fund["t"]) if fund and close_time-int(fund["t"]) <= MAX_FUNDING_AGE_MS else None})
    return result

def median(values):
    return statistics.median(values) if values else None

def percentile(values, q):
    if not values:
        return None
    s = sorted(values); pos = (len(s)-1)*q; lo = int(pos); hi = min(lo+1, len(s)-1)
    return s[lo] + (s[hi]-s[lo])*(pos-lo)

def has_contiguous_context(rows, index, lookback=48, forward=48):
    if index < lookback or index + forward >= len(rows):
        return False
    start, stop = index-lookback, index+forward
    return all(int(rows[j]["t"]) - int(rows[j-1]["t"]) == M15_MS
               for j in range(start+1, stop+1))

def build_events(rows, coin):
    events = []
    closes, highs, lows = ([float(x[k]) for x in rows] for k in ("c", "h", "l"))
    volumes, oi = [float(x["v"]) for x in rows], [float(x["oi_value"]) for x in rows]
    funding = [x["funding_rate"] for x in rows]
    for i in range(48, len(rows)-max(HORIZONS.values())):
        # Dropped stale OI rows create gaps; do not treat the next available
        # row as the next 15-minute candle when computing features or returns.
        if not has_contiguous_context(rows, i, 48, max(HORIZONS.values())):
            continue
        price_ret_4, oi_ret_4 = closes[i]/closes[i-4]-1, oi[i]/oi[i-4]-1
        vol_base = median(volumes[i-20:i])
        vol_ratio = volumes[i]/vol_base if vol_base and vol_base > 0 else 0
        funding_now = funding[i]
        funding_hist = [x for x in funding[max(0, i-96):i] if x is not None]
        funding_q75 = percentile(funding_hist, .75) if len(funding_hist) >= 48 else None
        if price_ret_4 <= -.012 and oi_ret_4 <= -.015 and vol_ratio >= 1.5 and closes[i] > highs[i-1]:
            events.append({"coin":coin,"index":i,"time":int(rows[i]["t"]),"event":"oi_flush_reclaim","direction":1,
                           "oi_change_1h":oi_ret_4,"price_change_1h":price_ret_4,"volume_ratio":vol_ratio,"funding":funding_now})
        if funding_now is not None and funding_q75 is not None and funding_now >= max(.0001,funding_q75) and price_ret_4 <= -.01 and oi_ret_4 <= -.01:
            events.append({"coin":coin,"index":i,"time":int(rows[i]["t"]),"event":"crowded_long_unwind","direction":-1,
                           "oi_change_1h":oi_ret_4,"price_change_1h":price_ret_4,"volume_ratio":vol_ratio,"funding":funding_now})
        oi_range = (max(oi[i-24:i])-min(oi[i-24:i]))/median(oi[i-24:i])
        oi_expansion = oi[i]/oi[i-4]-1
        range_high, range_low = max(highs[i-20:i]), min(lows[i-20:i])
        if oi_range <= .012 and oi_expansion >= .01 and vol_ratio >= 1.3:
            direction = 1 if closes[i] > range_high else (-1 if closes[i] < range_low else 0)
            if direction:
                events.append({"coin":coin,"index":i,"time":int(rows[i]["t"]),"event":"oi_compression_breakout","direction":direction,
                               "oi_change_1h":oi_expansion,"price_change_1h":price_ret_4,"volume_ratio":vol_ratio,"funding":funding_now})
    # Keep only the first event in each 12-hour window per coin and family.
    # This reduces duplicated overlapping forward-return observations.
    filtered, last_seen = [], {}
    for event in sorted(events, key=lambda item: item["index"]):
        key = event["event"]
        if event["index"] - last_seen.get(key, -10_000) < max(HORIZONS.values()):
            continue
        filtered.append(event)
        last_seen[key] = event["index"]
    return filtered

def bootstrap_mean_ci(values, reps=BOOTSTRAP_REPS, seed=SEED):
    if not values:
        return None, None
    rng, n = random.Random(seed), len(values)
    means = [sum(values[rng.randrange(n)] for _ in range(n))/n for _ in range(reps)]
    return percentile(means,.025), percentile(means,.975)

def assign_chronological_split(event, rows, train_end, validation_end, last_time):
    start_time = int(rows[event["index"]]["t"])
    end_time = int(rows[event["index"] + max(HORIZONS.values())]["t"])
    if start_time < train_end and end_time < train_end:
        return "train"
    if start_time >= train_end and end_time < validation_end:
        return "validation"
    if start_time >= validation_end and end_time <= last_time:
        return "holdout"
    # Drop events whose forward horizon crosses a split boundary.
    return None

def summarize(events, rows_by_coin):
    report = {}
    split_bounds = {}
    for coin, rows in rows_by_coin.items():
        if len(rows) < 2:
            continue
        first, last = int(rows[0]["t"]), int(rows[-1]["t"])
        span = last-first
        split_bounds[coin] = (first + int(span*.60), first + int(span*.80), last)
    def split_for(event):
        a,b,last = split_bounds[event["coin"]]
        return assign_chronological_split(event, rows_by_coin[event["coin"]], a, b, last)
    def returns_for(subset, bars):
        values=[]
        for event in subset:
            rows=rows_by_coin[event["coin"]]
            entry=float(rows[event["index"]]["c"])
            exit_price=float(rows[event["index"]+bars]["c"])
            values.append(event["direction"]*(exit_price/entry-1)-ROUND_TRIP_COST)
        return values
    for name in ("oi_flush_reclaim","crowded_long_unwind","oi_compression_breakout"):
        subset = [e for e in events if e["event"] == name]
        item = {"events":len(subset),"coins":len({e["coin"] for e in subset}),"horizons":{},"chronological_splits":{}}
        for label,bars in HORIZONS.items():
            values=returns_for(subset,bars)
            lo,hi=bootstrap_mean_ci(values,seed=SEED+bars)
            item["horizons"][label]={"n":len(values),
                "mean_net_return_pct":round(statistics.mean(values)*100,4) if values else None,
                "median_net_return_pct":round(median(values)*100,4) if values else None,
                "win_rate_pct":round(sum(x>0 for x in values)/len(values)*100,2) if values else None,
                "bootstrap_95pct_ci_mean_return_pct":[round(lo*100,4),round(hi*100,4)] if lo is not None else None,
                "positive_ci_lower_bound":bool(lo is not None and lo>0)}
        for split in ("train","validation","holdout"):
            split_events=[e for e in subset if split_for(e)==split]
            split_report={"events":len(split_events),"coins":len({e["coin"] for e in split_events}),"horizons":{}}
            for label,bars in HORIZONS.items():
                values=returns_for(split_events,bars)
                lo,hi=bootstrap_mean_ci(values,seed=SEED+bars+{"train":1,"validation":2,"holdout":3}[split])
                split_report["horizons"][label]={"n":len(values),
                    "mean_net_return_pct":round(statistics.mean(values)*100,4) if values else None,
                    "median_net_return_pct":round(median(values)*100,4) if values else None,
                    "win_rate_pct":round(sum(x>0 for x in values)/len(values)*100,2) if values else None,
                    "bootstrap_95pct_ci_mean_return_pct":[round(lo*100,4),round(hi*100,4)] if lo is not None else None,
                    "positive_ci_lower_bound":bool(lo is not None and lo>0)}
            item["chronological_splits"][split]=split_report
        item["promotion_decision"]="hold"
        report[name]=item
    return report

async def run(snapshot_path, metrics_path):
    with gzip.open(snapshot_path,"rt",encoding="utf-8") as handle:
        snapshot=json.load(handle)
    all_candles,all_funding=snapshot["candles"],snapshot.get("funding",{})
    start_ms=min(int(rows[0]["t"]) for rows in all_candles.values())
    end_ms=max(int(rows[-1]["t"])+M15_MS for rows in all_candles.values())
    metrics_snapshot,manifest,rows_by_coin,events={},{},{},[]
    semaphore=asyncio.Semaphore(24)
    async with aiohttp.ClientSession(headers={"User-Agent":"derivatives-event-study/1.0"}) as session:
        fetched=await asyncio.gather(*(fetch_symbol_metrics(session,c,start_ms,end_ms,semaphore) for c in all_candles))
    for coin,(metrics,archive_info) in zip(all_candles,fetched):
        metrics_snapshot[coin]=metrics
        aligned=align_timestamped_oi(all_candles[coin],metrics,all_funding.get(coin,[]))
        rows_by_coin[coin]=aligned
        symbol_events=build_events(aligned,coin); events.extend(symbol_events)
        ages=[r["oi_age_ms"] for r in aligned]
        manifest[coin]={"raw_oi_observations":len(metrics),"aligned_m15_bars":len(aligned),
            "oi_coverage_vs_price_bars":round(len(aligned)/max(1,len(all_candles[coin])),4),
            "max_aligned_oi_age_minutes":round(max(ages)/60000,2) if ages else None,
            "events":len(symbol_events),**archive_info}
    with gzip.open(metrics_path,"wt",encoding="utf-8") as handle:
        json.dump(metrics_snapshot,handle,separators=(",",":"))
    return {"study":"Binance USD-M OI + funding market-structure event study","status":"research_only",
        "production_eligible":False,"promotion_decision":"hold",
        "source":"Binance USD-M public data archive (M15 klines, fundingRate, metrics)",
        "generated_utc":dt.datetime.now(dt.timezone.utc).isoformat(),
        "timestamp_alignment_rules":{"oi_observation_timestamp_must_be_at_or_before_m15_close":True,
            "maximum_oi_observation_age_minutes":MAX_OI_AGE_MS/60000,"stale_or_missing_oi_rows_dropped":True,
            "funding_observation_used_only_after_calc_time":True,"maximum_funding_observation_age_hours":MAX_FUNDING_AGE_MS/3_600_000},
        "archive_provenance":ARCHIVE_PROVENANCE,
        "frozen_definitions":{
            "oi_flush_reclaim":"4-bar price return <= -1.2%, 4-bar OI-value change <= -1.5%, volume >=1.5x prior-20 median, close above prior candle high; LONG event study.",
            "crowded_long_unwind":"positive funding >= trailing 96-bar 75th percentile and >=0.01%, 4-bar price return <=-1%, OI-value change <=-1%; SHORT event study.",
            "oi_compression_breakout":"prior-24-bar OI-value range <=1.2% of median, 4-bar OI expansion >=1%, volume >=1.3x prior-20 median, close outside prior-20 price range; breakout direction."},
        "cost_assumption_round_trip_pct":ROUND_TRIP_COST*100,"forward_horizons":HORIZONS,
        "bootstrap":{"repetitions":BOOTSTRAP_REPS,"seed":SEED,"ci":"percentile 95% CI for mean net return"},
        "symbols":manifest,"event_results":summarize(events,rows_by_coin),
        "limitations":["Single-venue study; not multi-venue confirmation.",
            "Event-study forward returns overlap and are not an executable portfolio backtest.",
            "No slippage beyond fixed 0.12% round-trip cost, order-book depth, liquidation tiers, partial fills, or portfolio concurrency.",
            "Bootstrap intervals do not correct for multiple hypothesis testing or serial dependence.",
            "No parameter tuning on these results; follow-up requires a fresh untouched holdout and independent venue validation.",
            "Historical metrics archive publication/availability timestamps and backfill lineage are not verified; timestamp alignment is not proof the observation was tradable in real time."]}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--snapshot",required=True)
    parser.add_argument("--metrics-snapshot",default="binance-oi-metrics-snapshot.json.gz")
    parser.add_argument("--output",default="binance-derivatives-event-study.json")
    args=parser.parse_args()
    report=asyncio.run(run(args.snapshot,args.metrics_snapshot))
    Path(args.output).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=False,indent=2))

if __name__=="__main__":
    main()
