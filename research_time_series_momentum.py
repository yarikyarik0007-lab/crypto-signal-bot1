"""Time-series trend-following portfolio research; research only."""
from __future__ import annotations
import argparse, datetime as dt, gzip, json, math
from pathlib import Path
from research_daily_cross_sectional_momentum import align_daily, funding_return

MOMENTUM_DAYS = 30
TREND_DAYS = 100
VOL_DAYS = 20
HOLD_DAYS = 3
COSTS = (0.0012, 0.0018, 0.0024)
MIN_ASSETS = 8
GROSS_CAP = 1.0

def portfolio_period(aligned, funding, start, end, cost):
    coins = sorted(aligned)
    rows = []
    n = min(len(v) for v in aligned.values())
    first = max(start, TREND_DAYS, MOMENTUM_DAYS, VOL_DAYS + 1)
    stop = min(end - HOLD_DAYS - 1, n - HOLD_DAYS - 1)
    for i in range(first, stop, HOLD_DAYS):
        signals = []
        for coin in coins:
            bars = aligned[coin]
            momentum = bars[i]["c"] / bars[i-MOMENTUM_DAYS]["c"] - 1.0
            sma = sum(bars[j]["c"] for j in range(i-TREND_DAYS+1, i+1)) / TREND_DAYS
            close = bars[i]["c"]
            if momentum > 0 and close > sma:
                side = 1
            elif momentum < 0 and close < sma:
                side = -1
            else:
                continue
            returns = [bars[j]["c"] / bars[j-1]["c"] - 1.0 for j in range(i-VOL_DAYS+1, i+1)]
            mean = sum(returns) / len(returns)
            variance = sum((x-mean)**2 for x in returns) / len(returns)
            vol = math.sqrt(max(variance, 1e-12))
            signals.append((coin, side, 1.0/vol))
        entry_i, exit_i = i+1, i+1+HOLD_DAYS
        gross_return = 0.0
        active = len(signals)
        if active:
            total_weight = sum(x[2] for x in signals)
            for coin, side, raw_weight in signals:
                weight = GROSS_CAP * raw_weight / total_weight
                bars = aligned[coin]
                if side == 1:
                    price_return = bars[exit_i]["o"] / bars[entry_i]["o"] - 1.0
                else:
                    price_return = bars[entry_i]["o"] / bars[exit_i]["o"] - 1.0
                net_leg = price_return + funding_return(funding, coin, bars[entry_i]["t"], bars[exit_i]["t"], side)
                gross_return += weight * net_leg
            net_return = gross_return - cost * GROSS_CAP
        else:
            net_return = 0.0
        rows.append({
            "signal_time": int(aligned[coins[0]][i]["t"]),
            "entry_time": int(aligned[coins[0]][entry_i]["t"]),
            "exit_time": int(aligned[coins[0]][exit_i]["t"]),
            "active_assets": active,
            "gross_return_pct": round(gross_return*100, 6),
            "cost_pct": round((cost*GROSS_CAP if active else 0.0)*100, 5),
            "net_return_pct": round(net_return*100, 6),
        })
    return rows

def summarize(rows, cost, label):
    values = [float(x["net_return_pct"])/100 for x in rows]
    active = [x for x in rows if x["active_assets"] > 0]
    gains = sum(x for x in values if x > 0)
    losses = -sum(x for x in values if x < 0)
    pf = gains/losses if losses > 0 else (None if gains == 0 else "infinity")
    equity = peak = 1.0
    max_dd = 0.0
    for value in values:
        equity *= 1+value
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak-equity)/peak if peak else 0.0)
    mean = sum(values)/len(values) if values else 0.0
    variance = sum((x-mean)**2 for x in values)/len(values) if values else 0.0
    std = math.sqrt(variance)
    sharpe = mean/std*math.sqrt(365/HOLD_DAYS) if std > 0 else None
    gate = len(active) >= 20 and isinstance(pf, (int,float)) and pf >= 1.05 and mean > 0 and max_dd < 0.25
    return {
        "period": label, "holding_periods": len(rows), "active_periods": len(active),
        "participation_pct": round(100*len(active)/len(rows), 2) if rows else 0.0,
        "mean_active_assets": round(sum(x["active_assets"] for x in active)/len(active), 2) if active else 0.0,
        "win_period_pct": round(100*sum(x>0 for x in values)/len(values), 2) if values else None,
        "profit_factor": round(pf, 3) if isinstance(pf, (int,float)) else pf,
        "mean_3day_net_pct": round(mean*100, 5),
        "annualized_sharpe_3day": round(sharpe, 3) if sharpe is not None else None,
        "compounded_return_pct": round((equity-1)*100, 3),
        "max_drawdown_pct": round(max_dd*100, 3),
        "cost_per_round_trip_pct": round(cost*100, 4),
        "robustness_gate": gate,
    }

def run_snapshot(snapshot):
    aligned, times = align_daily(snapshot)
    n = len(times)
    train_end, validation_end = int(n*0.6), int(n*0.8)
    warm = max(TREND_DAYS, MOMENTUM_DAYS, VOL_DAYS+1)
    mid = warm + (train_end-warm)//2
    periods = {"train_early": (warm, mid), "train_late": (mid, train_end), "validation": (train_end, validation_end)}
    reports = {}
    for name, (start, end) in periods.items():
        reports[name] = {}
        for cost in COSTS:
            rows = portfolio_period(aligned, snapshot.get("funding", {}), start, end, cost)
            reports[name][f"cost_{cost*100:.2f}%"] = summarize(rows, cost, name)
    return {
        "source": "Binance USD-M official three-year M15 klines aggregated to complete UTC daily bars; historical funding archive",
        "symbols": sorted(aligned),
        "common_start_utc": dt.datetime.fromtimestamp(times[0]/1000, dt.timezone.utc).isoformat(),
        "common_end_utc": dt.datetime.fromtimestamp(times[-1]/1000, dt.timezone.utc).isoformat(),
        "strategy": "Time-series trend following: each coin is long only when 30-day close momentum is positive and close is above 100-day SMA; short only when momentum is negative and close is below 100-day SMA; inverse-20-day-volatility weights, 1.0x total gross cap; rebalance every 3 days; enter next UTC daily open and hold 3 days.",
        "momentum_days": MOMENTUM_DAYS, "trend_sma_days": TREND_DAYS, "volatility_lookback_days": VOL_DAYS,
        "holding_days": HOLD_DAYS, "gross_exposure_cap": GROSS_CAP,
        "costs": "0.12%, 0.18%, 0.24% of gross notional per round trip; historical funding cashflows included.",
        "split": "Chronological 60/20/20; train split early/late; final 20% holdout untouched and not scored.",
        "metric_basis": "Portfolio-level non-overlapping 3-day returns including zero-return periods with no signals; PF is sum positive period returns divided by absolute sum negative period returns; Sharpe annualized using 365/3 periods.",
        "holdout_scored": False, "periods": reports,
        "limitations": [
            "Only 11 large-cap USD-M contracts; no survivorship/universe expansion audit.",
            "Daily close-to-next-open execution is simulated from M15 bars; no spread, depth, impact or partial fills.",
            "Volatility weights are normalized to 1.0x gross exposure; no margin, leverage, liquidation or intraperiod MTM model.",
            "Funding archive settlement rates are timestamp-applied but not exact mark-price reconstruction.",
            "One fixed parameter set; no multiple-testing correction; final 20% holdout not scored.",
            "Research only; no production bot changes."
        ]
    }

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-three-year-funding-snapshot.json.gz")
    parser.add_argument("--output", default="binance-time-series-momentum.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    result = run_snapshot(snapshot)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["periods"], ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
