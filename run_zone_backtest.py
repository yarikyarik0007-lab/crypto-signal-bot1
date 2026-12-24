"""Download Binance USD-M 1m candles and run a no-lookahead zone v1.2 research backtest.

Research only. No order execution. Uses only fully closed M15/H1/H4 bars for signals
and subsequent M1 bars for exits. Default lookback is 30 days.
"""
from __future__ import annotations
import bisect, csv, json, os, sys, time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from zone_strategy_v12 import analyze_setup, resolve_on_minutes

SYMBOLS = os.getenv("SYMBOLS", "BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,BNBUSDT,DOGEUSDT,ADAUSDT,AVAXUSDT,LINKUSDT,SUIUSDT,ZECUSDT").split(",")
DAYS = int(os.getenv("BACKTEST_DAYS") or "30")
FEE_RATE = float(os.getenv("FEE_RATE", "0.0012"))
SLIPPAGE_RATE = float(os.getenv("SLIPPAGE_RATE", "0.0002"))
INTERVAL_MS = 60_000
LIMIT = 1000


def fetch_1m(symbol, start_ms, end_ms):
    """Fetch Bybit linear USDT perpetual 1m candles, newest-first pagination."""
    rows, cursor_end = [], end_ms - 1
    while cursor_end >= start_ms:
        params = urlencode({"category": "linear", "symbol": symbol, "interval": "1",
                            "start": start_ms, "end": cursor_end, "limit": 1000})
        req = Request("https://api.bybit.com/v5/market/kline?" + params,
                      headers={"User-Agent": "zone-research/1.2"})
        payload = None
        for attempt in range(6):
            try:
                with urlopen(req, timeout=30) as response:
                    payload = json.loads(response.read().decode())
                if payload.get("retCode") != 0:
                    raise RuntimeError(f"Bybit retCode={payload.get('retCode')}: {payload.get('retMsg')}")
                break
            except (HTTPError, URLError, TimeoutError, RuntimeError) as exc:
                if attempt == 5:
                    raise RuntimeError(f"Bybit download failed for {symbol}: {exc}") from exc
                time.sleep(min(2 ** attempt, 20))
        batch = payload.get("result", {}).get("list", []) if payload else []
        if not batch:
            break
        for x in batch:
            t = int(x[0])
            if start_ms <= t and t + INTERVAL_MS <= end_ms:
                rows.append({"t": t, "o": float(x[1]), "h": float(x[2]),
                             "l": float(x[3]), "c": float(x[4]), "v": float(x[5])})
        oldest = min(int(x[0]) for x in batch)
        if oldest >= cursor_end:
            raise RuntimeError(f"Bybit pagination did not advance for {symbol}")
        cursor_end = oldest - 1
        if len(batch) < LIMIT:
            break
        time.sleep(0.12)
    by_time = {x["t"]: x for x in rows}
    return [by_time[k] for k in sorted(by_time)]


def aggregate(minutes, interval_ms):
    buckets = defaultdict(list)
    for c in minutes:
        buckets[(c["t"] // interval_ms) * interval_ms].append(c)
    out = []
    for t, group in sorted(buckets.items()):
        group.sort(key=lambda x: x["t"])
        # Ignore incomplete aggregate bars.
        if group[-1]["t"] + INTERVAL_MS != t + interval_ms:
            continue
        out.append({"t": t, "o": group[0]["o"], "h": max(x["h"] for x in group),
                    "l": min(x["l"] for x in group), "c": group[-1]["c"],
                    "v": sum(x["v"] for x in group)})
    return out


def run_symbol(symbol, minutes):
    m15, h1, h4 = aggregate(minutes, 15*INTERVAL_MS), aggregate(minutes, 60*INTERVAL_MS), aggregate(minutes, 240*INTERVAL_MS)
    trades, last_exit_t, unresolved = [], -1, 0
    h1_i = h4_i = 0
    minute_times = [c['t'] for c in minutes]
    for i in range(400, len(m15)):
        signal = m15[i]
        signal_close_t = signal["t"] + 15*INTERVAL_MS
        while h1_i < len(h1) and h1[h1_i]["t"] + 60*INTERVAL_MS <= signal_close_t:
            h1_i += 1
        while h4_i < len(h4) and h4[h4_i]["t"] + 240*INTERVAL_MS <= signal_close_t:
            h4_i += 1
        hist_h1, hist_h4 = h1[:h1_i], h4[:h4_i]
        if len(hist_h1) < 60 or len(hist_h4) < 60:
            continue
        # The signal is known only after this M15 bar closes.
        setup = analyze_setup(m15[:i+1], hist_h1, hist_h4)
        if not setup:
            continue
        lo = bisect.bisect_left(minute_times, signal_close_t)
        hi = bisect.bisect_left(minute_times, signal_close_t + 240*INTERVAL_MS, lo)
        future = minutes[lo:hi]
        if not future:
            continue
        # Do not overlap positions for the same symbol in this baseline.
        if signal_close_t < last_exit_t:
            continue
        # Entry is the first tradable M1 open after the M15 signal closes, not the
        # already-known M15 close. Re-anchor the 2R target to that executable price.
        setup = dict(setup)
        setup["entry_price"] = float(future[0]["o"])
        risk = abs(setup["entry_price"] - setup["sl_price"])
        if risk <= 0 or (setup["direction"] == "LONG" and setup["entry_price"] <= setup["sl_price"]) or (setup["direction"] == "SHORT" and setup["entry_price"] >= setup["sl_price"]):
            continue
        setup["tp_price"] = setup["entry_price"] + 2*risk if setup["direction"] == "LONG" else setup["entry_price"] - 2*risk
        outcome = resolve_on_minutes(setup, future, fee_rate=FEE_RATE, max_minutes=240)
        if outcome is None:
            continue
        # Timeouts are closed at the final available M1 close; they are not discarded.
        if outcome["result"] == "OPEN":
            exit_price = float(future[min(outcome["bars_held"]-1, len(future)-1)]["c"])
            gross_r = ((exit_price - setup["entry_price"]) if setup["direction"] == "LONG" else (setup["entry_price"] - exit_price)) / risk
            fee_r = FEE_RATE * setup["entry_price"] / risk
            outcome = {"result": "TIMEOUT", "r": gross_r - fee_r, "exit_price": exit_price,
                       "bars_held": outcome["bars_held"], "exit_reason": "TIME_LIMIT"}
        # Conservative additional slippage on entry and exit, expressed in R.
        slip_r = (2 * SLIPPAGE_RATE * setup["entry_price"]) / risk
        net_r = outcome["r"] - slip_r
        trades.append({
            "symbol": symbol, "time_utc": datetime.fromtimestamp(signal["t"]/1000, timezone.utc).isoformat(),
            "direction": setup["direction"], "entry": setup["entry_price"], "sl": setup["sl_price"],
            "tp": setup["tp_price"], "rr": setup["rr"], "volume_ratio": setup["volume_ratio"],
            "zone_strength": setup["zone"]["strength"], "zone_touches": setup["zone"]["touches"],
            "fib_ratio": setup["fib"]["ratio"], "fib_distance_pct": setup["fib_distance_pct"],
            "result": outcome["result"], "exit_reason": outcome["exit_reason"],
            "bars_held_m1": outcome["bars_held"], "net_r": round(net_r, 4)
        })
        last_exit_t = future[min(outcome["bars_held"]-1, len(future)-1)]["t"] + INTERVAL_MS
    return trades, unresolved


def summarize(trades):
    if not trades:
        return {"trades": 0, "wins": 0, "losses": 0, "win_rate_pct": 0,
                "profit_factor": 0, "total_r": 0, "avg_r": 0}
    wins = [x["net_r"] for x in trades if x["net_r"] > 0]
    losses = [x["net_r"] for x in trades if x["net_r"] <= 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    return {"trades": len(trades), "wins": len(wins), "losses": len(losses),
            "win_rate_pct": round(100*len(wins)/len(trades), 2),
            "profit_factor": round(gross_win/gross_loss, 3) if gross_loss else None,
            "total_r": round(sum(x["net_r"] for x in trades), 3),
            "avg_r": round(sum(x["net_r"] for x in trades)/len(trades), 4)}


def main():
    end_ms = int(datetime.now(timezone.utc).replace(second=0, microsecond=0).timestamp()*1000)
    start_ms = end_ms - (DAYS*24*60 + 300)*INTERVAL_MS
    all_trades = []
    for symbol in SYMBOLS:
        print(f"Downloading {symbol} {DAYS}d 1m data from Bybit linear...", flush=True)
        minutes = fetch_1m(symbol, start_ms, end_ms)
        print(f"{symbol}: {len(minutes)} minute candles", flush=True)
        trades, unresolved = run_symbol(symbol, minutes)
        print(f"{symbol}: {json.dumps(summarize(trades))}; unresolved={unresolved}", flush=True)
        all_trades.extend(trades)
    os.makedirs("artifacts", exist_ok=True)
    with open("artifacts/zone_v12_trades.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(all_trades[0]) if all_trades else ["symbol"])
        writer.writeheader()
        writer.writerows(all_trades)
    report = {"strategy": "zone-v1.2-combined", "period_days": DAYS,
              "symbols": SYMBOLS, "fees_round_trip_rate": FEE_RATE,
              "slippage_per_side_rate": SLIPPAGE_RATE,
              "overall": summarize(all_trades),
              "by_direction": {d: summarize([x for x in all_trades if x["direction"] == d]) for d in ("LONG", "SHORT")},
              "by_symbol": {s: summarize([x for x in all_trades if x["symbol"] == s]) for s in SYMBOLS}}
    with open("artifacts/zone_v12_report.json", "w") as f:
        json.dump(report, f, indent=2)
    print("FINAL_REPORT=" + json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
