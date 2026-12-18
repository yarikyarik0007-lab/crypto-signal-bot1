"""Research-only H1 Donchian breakout experiment. Never imported by production."""
from __future__ import annotations
import argparse, gzip, json, math
from pathlib import Path
from research_strategy_1h import (
    WARMUP_BARS, H1_MS, aggregate_closed_1h, prepare_indicators,
    chronological_split, metrics,
)

FEE = 0.0012
DIRECTIONS = ("LONG", "SHORT")
CHANNELS = (20, 40)
ADX_FLOORS = (18.0, 22.0)
ATR_STOPS = (2.0, 2.5)
CONFIGS = [
    {"name": f"{d.lower()}_donchian{n}_adx{a}_atr{s}",
     "direction": d, "channel": n, "adx_min": a, "stop_atr": s,
     "take_r": 3.0, "entry_ttl_bars": 1, "cooldown_bars": 12,
     "fee_rate_round_trip": FEE}
    for d in DIRECTIONS for n in CHANNELS for a in ADX_FLOORS for s in ATR_STOPS
]

def _finite(x):
    try: return math.isfinite(float(x))
    except (TypeError, ValueError, OverflowError): return False

def _donchian(candles, index, length):
    # Exclude the current signal candle: no look-ahead.
    rows = candles[index-length:index]
    if len(rows) != length: return None, None
    return max(float(x["h"]) for x in rows), min(float(x["l"]) for x in rows)

def _find_entry(candles, i, entry, direction):
    row = candles[i]
    if direction == "LONG":
        if row["o"] > entry: return None
        return i if row["o"] <= entry <= row["h"] else None
    if row["o"] < entry: return None
    return i if row["l"] <= entry <= row["o"] else None

def _exit(row, direction, stop, take, risk, entry_bar=False):
    o,h,l = map(float,(row["o"],row["h"],row["l"]))
    if direction == "LONG":
        if o <= stop: return "LOSS",(o-(stop+risk))/risk,o
        if entry_bar:
            if l <= stop: return "LOSS",-1.0,stop
            return None
        if o >= take: return "WIN",3.0,take
        if l <= stop: return "LOSS",-1.0,stop
        if h >= take: return "WIN",3.0,take
    else:
        if o >= stop: return "LOSS",((stop-risk)-o)/risk,o
        if entry_bar:
            if h >= stop: return "LOSS",-1.0,stop
            return None
        if o <= take: return "WIN",3.0,take
        if h >= stop: return "LOSS",-1.0,stop
        if l <= take: return "WIN",3.0,take
    return None

def backtest_symbol(coin,candles,config,start_index,end_index):
    ind=prepare_indicators(candles)
    direction=config["direction"]; trades=[]
    i=max(start_index,WARMUP_BARS,config["channel"]+1)
    last_exit=i-config["cooldown_bars"]-1
    while i < end_index-1:
        if i-last_exit < config["cooldown_bars"]:
            i+=1; continue
        vals=[ind[k][i] for k in ("ema50","ema200","atr","adx")]
        if any(v is None or not _finite(v) for v in vals):
            i+=1; continue
        ema50,ema200,atr,adx=map(float,vals)
        upper,lower=_donchian(candles,i,config["channel"])
        row=candles[i]
        if direction=="LONG":
            valid=ema50>ema200 and adx>=config["adx_min"] and row["c"]>upper
        else:
            valid=ema50<ema200 and adx>=config["adx_min"] and row["c"]<lower
        if not valid or atr<=0:
            i+=1; continue
        entry=float(row["c"]); risk=config["stop_atr"]*atr
        stop=entry-risk if direction=="LONG" else entry+risk
        take=entry+3*risk if direction=="LONG" else entry-3*risk
        ei=_find_entry(candles,i+1,entry,direction)
        if ei is None or ei>=end_index:
            i+=1; continue
        result=None
        for xi in range(ei,end_index):
            outcome=_exit(candles[xi],direction,stop,take,risk,entry_bar=(xi==ei))
            if outcome is not None:
                result=(xi,outcome); break
        if result is None: break
        xi,(status,gross,price)=result
        net=gross-config["fee_rate_round_trip"]*entry/risk
        trades.append({"coin":coin,"direction":direction,"signal_time":row["t"],
          "entry_time":candles[ei]["t"],"exit_time":candles[xi]["t"],
          "entry":entry,"stop":stop,"take":take,"exit":price,"status":status,
          "r":round(net,4),"adx":round(adx,2),"channel":config["channel"]})
        last_exit=xi; i=xi+config["cooldown_bars"]
    return trades

def build_report(snapshot):
    configs_out=[]
    for cfg in CONFIGS:
        periods={k:[] for k in ("train_early","train_late","validation")}
        coin_results={k:{} for k in periods}
        days={k:None for k in periods}
        for coin,raw in snapshot.items():
            hourly=aggregate_closed_1h(raw)
            if len(hourly)<WARMUP_BARS+200: continue
            t_end,v_end=chronological_split(hourly)
            mid=WARMUP_BARS+(t_end-WARMUP_BARS)//2
            bounds={"train_early":(WARMUP_BARS,mid),
                    "train_late":(mid,t_end),"validation":(t_end,v_end)}
            for name,(a,b) in bounds.items():
                trades=backtest_symbol(coin,hourly,cfg,a,b)
                periods[name].extend(trades)
                span=max(1/24,(hourly[b-1]["t"]-hourly[a]["t"]+H1_MS)/86400000)
                days[name]=span if days[name] is None else min(days[name],span)
                coin_results[name][coin]=metrics(trades,span)
        aggregate={k:metrics(v,days[k] or 1) for k,v in periods.items()}
        positive={k:sum(m["total_r_non_portfolio"]>0 for m in coin_results[k].values()) for k in periods}
        gates={k:(aggregate[k]["trades"]>= (20 if k=="validation" else 30)
                    and aggregate[k]["total_r_non_portfolio"]>0
                    and isinstance(aggregate[k]["profit_factor"],(int,float))
                    and aggregate[k]["profit_factor"]>=1.05 and positive[k]>=5)
               for k in periods}
        configs_out.append({"config":cfg,"periods":aggregate,"positive_coins":positive,
          "gates":gates,"passes_robustness_gate":all(gates.values()),
          "per_coin":coin_results})
    return {"source":"Binance USD-M public archive snapshot",
      "method":"16 predeclared H1 Donchian breakout configs: LONG/SHORT x channel 20/40 x ADX 18/22 x ATR stop 2/2.5",
      "split":"Per symbol chronological 60/20/20; train split into early/late halves; validation 20%; final 20% holdout not loaded or scored",
      "execution":"Prior-bar Donchian channel excludes current candle; next H1 bar limit entry, no gap chasing; stop-first ambiguity; 0.12% round-trip costs; 3R target; 12-bar cooldown",
      "selection_gate":"Each train-early/train-late/validation period requires >=30 trades (validation >=20), positive net R, PF>=1.05 and >=5/11 coins positive.",
      "symbols_tested":len(snapshot),"holdout_scored":False,"configurations":configs_out,
      "limitations":["Research only; no production changes.","Trade-sequence R diagnostics, not shared-equity portfolio simulation.",
      "No funding, depth, partial fills, liquidation tiers, correlated exposure or intrabar mark-to-market drawdown.",
      "Any passing configuration still requires a separate untouched holdout and forward/demo testing."]}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--snapshot",default="data/binance-candles-15m.json.gz")
    p.add_argument("--output",default="binance-h1-donchian-results.json")
    a=p.parse_args()
    with gzip.open(a.snapshot,"rt",encoding="utf-8") as f: snapshot=json.load(f)
    report=build_report(snapshot)
    Path(a.output).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"configs":len(report["configurations"]),
      "passed":sum(x["passes_robustness_gate"] for x in report["configurations"])},indent=2))

if __name__=="__main__": main()
