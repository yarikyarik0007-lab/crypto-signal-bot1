"""H1 BTC/alt rolling-beta spread mean-reversion study, research only."""
from __future__ import annotations

import argparse
import bisect
import gzip
import json
import math
from pathlib import Path

M15_MS = 900_000
H1_MS = 3_600_000
DAY_MS = 86_400_000
BETA_LOOKBACK = 720
Z_LOOKBACK = 168
ENTRY_Z = 2.0
ENTRY_Z_OPEN = 1.8
MAX_ENTRY_Z = 2.75
MIN_RISK_PCT = 0.005  # 0.50% of gross notional; avoid near-stop entries and explosive R scaling.
EXIT_Z = 0.5
STOP_Z = 3.5
MAX_HOLD = 72
COOLDOWN = 4
FEE_RATE = 0.0012
MIN_TRADES = 20


def aggregate_h1(candles):
    groups = {}
    for c in candles:
        groups.setdefault(int(c["t"]) // H1_MS, []).append(c)
    out = []
    for key, rows in sorted(groups.items()):
        if len(rows) != 4:
            continue
        rows.sort(key=lambda x: x["t"])
        expected = [key * H1_MS + i * M15_MS for i in range(4)]
        if [int(x["t"]) for x in rows] != expected:
            continue
        out.append({
            "t": key * H1_MS, "o": rows[0]["o"],
            "h": max(x["h"] for x in rows), "l": min(x["l"] for x in rows),
            "c": rows[-1]["c"], "v": sum(x["v"] for x in rows),
        })
    return out


def prefix(values):
    out = [0.0]
    total = 0.0
    for value in values:
        total += value
        out.append(total)
    return out


def rolling_beta_and_z_inputs(alt_rows, btc_rows):
    n = min(len(alt_rows), len(btc_rows))
    alt_log = [math.log(float(x["c"])) for x in alt_rows[:n]]
    btc_log = [math.log(float(x["c"])) for x in btc_rows[:n]]
    alt_ret = [0.0] + [alt_log[i] - alt_log[i - 1] for i in range(1, n)]
    btc_ret = [0.0] + [btc_log[i] - btc_log[i - 1] for i in range(1, n)]
    p_alt_ret, p_btc_ret = prefix(alt_ret), prefix(btc_ret)
    p_alt2, p_btc2, p_cross = prefix([x*x for x in alt_ret]), prefix([x*x for x in btc_ret]), prefix([x*y for x,y in zip(alt_ret,btc_ret)])
    p_alt_log, p_btc_log = prefix(alt_log), prefix(btc_log)
    p_alt_log2, p_btc_log2 = prefix([x*x for x in alt_log]), prefix([x*x for x in btc_log])
    p_cross_log = prefix([x*y for x,y in zip(alt_log,btc_log)])
    return {
        "n": n, "alt_log": alt_log, "btc_log": btc_log,
        "p_alt_ret": p_alt_ret, "p_btc_ret": p_btc_ret,
        "p_alt2": p_alt2, "p_btc2": p_btc2, "p_cross": p_cross,
        "p_alt_log": p_alt_log, "p_btc_log": p_btc_log,
        "p_alt_log2": p_alt_log2, "p_btc_log2": p_btc_log2, "p_cross_log": p_cross_log,
    }


def beta_at(data, i):
    start = i - BETA_LOOKBACK + 1
    end = i + 1
    n = BETA_LOOKBACK
    sx = data["p_btc_ret"][end] - data["p_btc_ret"][start]
    sy = data["p_alt_ret"][end] - data["p_alt_ret"][start]
    sxx = data["p_btc2"][end] - data["p_btc2"][start]
    sxy = data["p_cross"][end] - data["p_cross"][start]
    denom = sxx - sx * sx / n
    if denom <= 1e-10:
        return None
    beta = (sxy - sx * sy / n) / denom
    return beta if math.isfinite(beta) and 0.2 <= beta <= 3.0 else None


def spread_stats(data, beta, i):
    start, end = i - Z_LOOKBACK, i
    n = Z_LOOKBACK
    sa = data["p_alt_log"][end] - data["p_alt_log"][start]
    sb = data["p_btc_log"][end] - data["p_btc_log"][start]
    saa = data["p_alt_log2"][end] - data["p_alt_log2"][start]
    sbb = data["p_btc_log2"][end] - data["p_btc_log2"][start]
    sab = data["p_cross_log"][end] - data["p_cross_log"][start]
    total = sa - beta * sb
    total2 = saa - 2.0 * beta * sab + beta * beta * sbb
    mean = total / n
    variance = max(0.0, total2 / n - mean * mean)
    std = math.sqrt(variance)
    if std <= 1e-8:
        return None
    return mean, std


def funding_cashflow_pct(entry_time, exit_time, side, beta, alt_events, btc_events, alt_times, btc_times):
    weight_alt = 1.0 / (1.0 + beta)
    weight_btc = beta / (1.0 + beta)
    a0, a1 = bisect.bisect_right(alt_times, entry_time), bisect.bisect_left(alt_times, exit_time)
    b0, b1 = bisect.bisect_right(btc_times, entry_time), bisect.bisect_left(btc_times, exit_time)
    # side=+1: long alt / short beta BTC; side=-1: short alt / long beta BTC.
    total = 0.0
    for ev in alt_events[a0:a1]:
        total += -weight_alt * side * float(ev["rate"])
    for ev in btc_events[b0:b1]:
        total += weight_btc * side * float(ev["rate"])
    return total


def estimated_stop_risk_pct(z_entry, stop_level, std, beta):
    """Estimated loss to the z-stop as a fraction of total gross notional."""
    return abs(stop_level - z_entry) * std / (1.0 + beta)


def simulate_pair(alt, btc, coin, snapshot, start, end):
    data = rolling_beta_and_z_inputs(alt, btc)
    n = min(len(alt), len(btc), data["n"])
    alt_events = snapshot.get("funding", {}).get(coin, [])
    btc_events = snapshot.get("funding", {}).get("BTC", [])
    alt_times = [int(x["t"]) for x in alt_events]
    btc_times = [int(x["t"]) for x in btc_events]
    trades, unresolved, skipped = [], 0, 0
    i = max(start, BETA_LOOKBACK + Z_LOOKBACK)
    while i < min(end - 2, n - 2):
        beta = beta_at(data, i)
        if beta is None:
            i += 1
            continue
        stats = spread_stats(data, beta, i)
        if stats is None:
            i += 1
            continue
        mean, std = stats
        spread_signal = data["alt_log"][i] - beta * data["btc_log"][i]
        z_signal = (spread_signal - mean) / std
        if z_signal >= ENTRY_Z:
            side = -1
        elif z_signal <= -ENTRY_Z:
            side = 1
        else:
            i += 1
            continue

        entry_idx = i + 1
        spread_entry = math.log(float(alt[entry_idx]["o"])) - beta * math.log(float(btc[entry_idx]["o"]))
        z_entry = (spread_entry - mean) / std
        if side == -1 and not (ENTRY_Z_OPEN <= z_entry <= MAX_ENTRY_Z):
            skipped += 1
            i += 1
            continue
        if side == 1 and not (-MAX_ENTRY_Z <= z_entry <= -ENTRY_Z_OPEN):
            skipped += 1
            i += 1
            continue
        stop_level = STOP_Z if side == -1 else -STOP_Z
        target_level = EXIT_Z if side == -1 else -EXIT_Z
        risk_pct = estimated_stop_risk_pct(z_entry, stop_level, std, beta)
        if not math.isfinite(risk_pct) or risk_pct < MIN_RISK_PCT:
            skipped += 1
            i += 1
            continue
        exit_idx = None
        exit_reason = None
        last_j = min(end - 2, entry_idx + MAX_HOLD - 1)
        for j in range(entry_idx, last_j + 1):
            spread_close = math.log(float(alt[j]["c"])) - beta * math.log(float(btc[j]["c"]))
            z_close = (spread_close - mean) / std
            stopped = z_close >= stop_level if side == -1 else z_close <= stop_level
            target_hit = z_close <= target_level if side == -1 else z_close >= target_level
            if stopped:
                exit_idx, exit_reason = j + 1, "STOP"
                break
            if target_hit:
                exit_idx, exit_reason = j + 1, "MEAN_REVERSION"
                break
            if j - entry_idx + 1 >= MAX_HOLD:
                exit_idx, exit_reason = j + 1, "TIME"
                break
        if exit_idx is None or exit_idx >= end:
            unresolved += 1
            break

        spread_exit = math.log(float(alt[exit_idx]["o"])) - beta * math.log(float(btc[exit_idx]["o"]))
        weight_scale = 1.0 + beta
        gross_pct = side * (spread_exit - spread_entry) / weight_scale
        funding_pct = funding_cashflow_pct(
            int(alt[entry_idx]["t"]), int(alt[exit_idx]["t"]), side, beta,
            alt_events, btc_events, alt_times, btc_times,
        )
        fee_pct = FEE_RATE
        net_pct = gross_pct - fee_pct + funding_pct
        r_value = net_pct / risk_pct
        trades.append({
            "pair": f"{coin}/BTC", "side": "LONG_ALT_SHORT_BTC" if side == 1 else "SHORT_ALT_LONG_BTC",
            "entry_time": int(alt[entry_idx]["t"]), "exit_time": int(alt[exit_idx]["t"]),
            "beta": round(beta, 5), "entry_z": round(z_entry, 4), "exit_z": round((spread_exit-mean)/std, 4),
            "gross_pct": round(gross_pct * 100, 5), "fee_pct": round(fee_pct * 100, 5),
            "funding_pct": round(funding_pct * 100, 5), "net_pct": round(net_pct * 100, 5),
            "risk_pct": round(risk_pct * 100, 5), "r": round(r_value, 5), "exit_reason": exit_reason,
        })
        i = exit_idx + COOLDOWN
    return trades, unresolved, skipped


def summarize(trades, days, unresolved, skipped):
    rows = sorted(trades, key=lambda x: (x["entry_time"], x["pair"]))
    vals = [float(x["r"]) for x in rows]
    gains, losses = sum(x for x in vals if x > 0), -sum(x for x in vals if x < 0)
    pf = gains / losses if losses else (None if not gains else "infinity")
    equity = peak = dd = 0.0
    by_pair = {}
    for trade in rows:
        value = float(trade["r"])
        equity += value
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
        by_pair[trade["pair"]] = by_pair.get(trade["pair"], 0.0) + value
    return {
        "trades": len(rows),
        "win_rate_pct": round(sum(x > 0 for x in vals) / len(vals) * 100, 2) if vals else None,
        "profit_factor": round(pf, 3) if isinstance(pf, (int, float)) else pf,
        "total_r": round(sum(vals), 2), "avg_r": round(sum(vals) / len(vals), 4) if vals else None,
        "max_drawdown_trade_sequence_r": round(dd, 2),
        "median_stop_risk_pct": round(sorted(float(x["risk_pct"]) for x in rows)[len(rows)//2], 5) if rows else None,
        "min_stop_risk_pct": round(min(float(x["risk_pct"]) for x in rows), 5) if rows else None,
        "max_abs_trade_r": round(max((abs(x) for x in vals), default=0.0), 3),
        "total_net_pct_non_compounded": round(sum(float(x["net_pct"]) for x in rows), 4),
        "signals_per_day": round(len(rows) / days, 3) if days else None,
        "positive_pairs": sum(x > 0 for x in by_pair.values()), "pairs_with_trades": len(by_pair),
        "mean_reversion_exits": sum(x["exit_reason"] == "MEAN_REVERSION" for x in rows),
        "stop_exits": sum(x["exit_reason"] == "STOP" for x in rows),
        "time_exits": sum(x["exit_reason"] == "TIME" for x in rows),
        "unresolved": unresolved, "skipped_entry": skipped,
        "robustness_gate": len(rows) >= MIN_TRADES and isinstance(pf, (int, float)) and pf >= 1.05
            and sum(vals) > 0 and sum(x > 0 for x in by_pair.values()) >= 4,
    }


def run_snapshot(snapshot):
    h1 = {coin: aggregate_h1(rows) for coin, rows in snapshot["candles"].items()}
    common = set.intersection(*(set(x["t"] for x in rows) for rows in h1.values()))
    times = sorted(common)
    aligned = {}
    for coin, rows in h1.items():
        by_time = {x["t"]: x for x in rows}
        aligned[coin] = [by_time[t] for t in times]
    btc = aligned["BTC"]
    n = len(times)
    train_end, validation_end = int(n * 0.6), int(n * 0.8)
    train_mid = BETA_LOOKBACK + Z_LOOKBACK + (train_end - BETA_LOOKBACK - Z_LOOKBACK) // 2
    cuts = {
        "train_early": (BETA_LOOKBACK + Z_LOOKBACK, train_mid),
        "train_late": (train_mid, train_end),
        "validation": (train_end, validation_end),
    }
    periods = {name: {"trades": [], "unresolved": 0, "skipped": 0, "days": None} for name in cuts}
    pair_reports = {}
    for coin in sorted(x for x in aligned if x != "BTC"):
        pair_reports[coin] = {}
        for name, (start, end) in cuts.items():
            days = max(1/24, (times[end-1] - times[start] + H1_MS) / DAY_MS)
            trades, unresolved, skipped = simulate_pair(aligned[coin], btc, coin, snapshot, start, end)
            periods[name]["trades"].extend(trades)
            periods[name]["unresolved"] += unresolved
            periods[name]["skipped"] += skipped
            periods[name]["days"] = days if periods[name]["days"] is None else min(periods[name]["days"], days)
            pair_reports[coin][name] = summarize(trades, days, unresolved, skipped)
    result = {}
    for name, bucket in periods.items():
        result[name] = summarize(bucket["trades"], bucket["days"] or 1.0, bucket["unresolved"], bucket["skipped"])
    promotion_gate = all(result[name]["robustness_gate"] for name in ("train_early", "train_late", "validation"))
    return {
        "candidate_decision": "hold_for_independent_review" if promotion_gate else "reject",
        "promotion_gate": promotion_gate,
        "promotion_gate_rule": "All train_early, train_late, and validation windows must independently pass the PF/trade-count/positive-R/four-profitable-pairs gate.",
        "source": "Binance USD-M official three-year M15 klines and funding archive; complete aligned H1 bars",
        "symbols": sorted(aligned), "pairs": [f"{x}/BTC" for x in sorted(aligned) if x != "BTC"],
        "common_start_utc": __import__("datetime").datetime.fromtimestamp(times[0]/1000, __import__("datetime").timezone.utc).isoformat(),
        "common_end_utc": __import__("datetime").datetime.fromtimestamp(times[-1]/1000, __import__("datetime").timezone.utc).isoformat(),
        "split": "Common timestamp-aligned bars; chronological 60/20/20; train split early/late; final 20% untouched and not scored",
        "rules": {
            "beta": "Rolling 720 H1 log returns OLS beta of altcoin on BTC; beta accepted only in [0.2, 3.0].",
            "spread": "log(alt close) - beta * log(BTC close); rolling prior 168 H1 bars mean and population standard deviation, excluding current bar.",
            "entry": "At signal close |z| >= 2.0; enter next H1 open only if |z| is in [1.8, 2.75]. Reject entries with estimated gross-notional stop risk below 0.50%.",
            "position": "Dollar-neutral gross notional weights 1/(1+beta) alt and beta/(1+beta) BTC; long spread when z <= -2, short spread when z >= +2.",
            "exit": "Close-based z target +/-0.5, stop +/-3.5, or 72 H1 bars; fill both legs at next H1 open; 4 H1-bar cooldown.",
            "costs": "0.12% round-trip cost on total gross notional plus both legs' historical funding cashflows.",
        },
        "execution": "H1 close signals, next H1 open entries/exits, close-based stop/target, no intrabar stop execution. PnL is log-spread approximation, normalized by entry z-to-stop risk with a 0.50% gross-notional minimum; entries closer than that minimum are skipped.",
        "limitations": [
            "Rolling beta and z-score spread are statistical proxies; no formal cointegration/stationarity test is included.",
            "Funding cashflow uses archived rates and fixed entry hedge weights; exact mark-price and intra-interval hedge rebalancing are not modeled.",
            "No shared-equity portfolio, concurrent BTC leg aggregation, correlation cap, depth, partial fills, market impact, or intrabar MTM drawdown.",
            "Trade-sequence drawdown is not portfolio equity drawdown; R is normalized by estimated spread stop distance.",
            "No multiple-testing correction; final 20% holdout not scored.",
        ],
        "holdout_scored": False,
        "periods": result,
        "pairs": pair_reports,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-three-year-funding-snapshot.json.gz")
    parser.add_argument("--output", default="binance-h1-btc-alt-pair-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    result = run_snapshot(snapshot)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["periods"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
