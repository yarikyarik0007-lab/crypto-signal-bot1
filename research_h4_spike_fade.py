"""Research-only H4 pump rejection / spike-fade study. Never imported by production."""
from __future__ import annotations
import argparse, gzip, json, math
from collections import defaultdict
from pathlib import Path
from research_strategy_1h import aggregate_closed_1h, _atr, _rsi, H1_MS, WARMUP_BARS, metrics, chronological_split

H4_MS=4*H1_MS
FEE=0.0012
CONFIGS=[
 {"name":f"pump{p}_vol{v}_rr{rr}","pump_atr":p,"volume_ratio":v,"take_r":rr,
  "impulse_bars":3,"volume_lookback":20,"stop_buffer_atr":0.2,"max_hold_bars":6,
  "cooldown_bars":3,"fee_rate_round_trip":FEE}
 for p in (2.0,2.5) for v in (1.25,1.5) for rr in (1.5,2.0)
]

def aggregate_closed_4h(hourly):
    groups=defaultdict(list)
    for row in hourly:
        t=int(row["t"])
        if t>=0 and t%H1_MS==0: groups[(t//H4_MS)*H4_MS].append(row)
    out=[]
    for start,rows in sorted(groups.items()):
        rows=sorted(rows,key=lambda x:x["t"])
        if [int(x["t"]) for x in rows] != [start+i*H1_MS for i in range(4)]: continue
        out.append({"t":start,"o":rows[0]["o"],"h":max(x["h"] for x in rows),
          "l":min(x["l"] for x in rows),"c":rows[-1]["c"],"v":sum(x["v"] for x in rows)})
    return out

def _median(values):
    xs=sorted(float(x) for x in values if math.isfinite(float(x)) and float(x)>=0)
    if not xs: return None
    n=len(xs); return xs[n//2] if n%2 else (xs[n//2-1]+xs[n//2])/2

def _signal(candles, atr, rsi, i, cfg):
    n=cfg["impulse_bars"]
    if i<n or i<cfg["volume_lookback"]: return None
    row=candles[i]; a=atr[i]; mom=float(row["c"])-float(candles[i-n]["c"])
    base=_median([x["v"] for x in candles[i-cfg["volume_lookback"]:i]])
    if a is None or a<=0 or rsi[i] is None or base is None or base<=0: return None
    rng=float(row["h"])-float(row["l"])
    if rng<=0: return None
    close_loc=(float(row["c"])-float(row["l"]))/rng
    upper_wick=float(row["h"])-max(float(row["o"]),float(row["c"]))
    if (mom/a < cfg["pump_atr"] or float(row["v"])/base < cfg["volume_ratio"]
        or float(rsi[i])<65 or close_loc>0.65 or upper_wick/rng<0.2):
        return None
    return {"signal_index":i,"signal_time":int(row["t"]),"high":float(row["h"]),
      "atr":float(a),"entry":None}

def backtest_symbol(coin,candles,cfg,start,end):
    atr=_atr(candles,14); rsi=_rsi([float(x["c"]) for x in candles],14)
    trades=[]; i=max(start,40); last_exit=i-cfg["cooldown_bars"]-1
    while i<end-1:
        if i-last_exit<cfg["cooldown_bars"]: i+=1; continue
        sig=_signal(candles,atr,rsi,i,cfg)
        if sig is None: i+=1; continue
        ei=i+1
        entry=float(candles[ei]["o"])
        stop=sig["high"]+cfg["stop_buffer_atr"]*sig["atr"]
        risk=stop-entry
        if risk<=0 or not math.isfinite(risk) or entry<=0: i+=1; continue
        take=entry-cfg["take_r"]*risk
        result=None
        last=min(end-1,ei+cfg["max_hold_bars"]-1)
        for xi in range(ei,last+1):
            bar=candles[xi]; o,h,l,c=map(float,(bar["o"],bar["h"],bar["l"],bar["c"]))
            if o>=stop: result=(xi,"LOSS",(stop-o)/risk,o); break
            if o<=take: result=(xi,"WIN",cfg["take_r"],take); break
            # Conservative stop-first when both levels are crossed in one bar.
            if h>=stop: result=(xi,"LOSS",-1.0,stop); break
            if l<=take: result=(xi,"WIN",cfg["take_r"],take); break
        if result is None:
            xi=last; exit_price=float(candles[xi]["c"])
            gross=(entry-exit_price)/risk
            result=(xi,"TIME",gross,exit_price)
        xi,status,gross,exit_price=result
        net=gross-cfg["fee_rate_round_trip"]*entry/risk
        trades.append({"coin":coin,"direction":"SHORT","signal_time":sig["signal_time"],
          "entry_time":int(candles[ei]["t"]),"exit_time":int(candles[xi]["t"]),
          "entry":entry,"stop":stop,"take":take,"exit":exit_price,"status":status,
          "r":round(net,4),"pump_atr":round((float(candles[i]["c"])-float(candles[i-3]["c"]))/sig["atr"],3)})
        last_exit=xi; i=xi+cfg["cooldown_bars"]
    return trades

def build_report(snapshot):
    reports=[]
    for cfg in CONFIGS:
        all_trades={k:[] for k in ("train_early","train_late","validation")}
        coin_metrics={k:{} for k in all_trades}; days={k:None for k in all_trades}
        for coin,raw in snapshot.items():
            h1=aggregate_closed_1h(raw); h4=aggregate_closed_4h(h1)
            if len(h4)<150: continue
            train_end,val_end=chronological_split(h4)
            warm=min(50,max(30,len(h4)//10))
            mid=warm+(train_end-warm)//2
            bounds={"train_early":(warm,mid),"train_late":(mid,train_end),"validation":(train_end,val_end)}
            for name,(a,b) in bounds.items():
                ts=backtest_symbol(coin,h4,cfg,a,b); all_trades[name].extend(ts)
                span=max(1/24,(h4[b-1]["t"]-h4[a]["t"]+H4_MS)/86400000)
                days[name]=span if days[name] is None else min(days[name],span)
                coin_metrics[name][coin]=metrics(ts,span)
        agg={k:metrics(v,days[k] or 1) for k,v in all_trades.items()}
        breadth={k:sum(v["total_r_non_portfolio"]>0 for v in coin_metrics[k].values()) for k in coin_metrics}
        gates={k:(agg[k]["trades"]>=(15 if k=="validation" else 20)
          and agg[k]["total_r_non_portfolio"]>0
          and isinstance(agg[k]["profit_factor"],(int,float)) and agg[k]["profit_factor"]>=1.05
          and breadth[k]>=5) for k in agg}
        reports.append({"config":cfg,"periods":agg,"positive_coins":breadth,
          "gates":gates,"passes_robustness_gate":all(gates.values()),"per_coin":coin_metrics})
    return {"source":"Binance USD-M public archive snapshot","symbols_tested":len(snapshot),
      "method":"H4 short spike-fade after abnormal 3-bar upward impulse, volume expansion and upper-wick rejection; 8 predeclared configurations",
      "split":"Per symbol chronological 60/20/20; train split into early/late; validation 20%; final 20% holdout not loaded or scored",
      "execution":"Complete UTC H4 bars only; signal at closed H4; entry next H4 open; stop above signal high + 0.2 ATR; target 1.5R/2R; max hold 6 H4 bars; stop-first ambiguity; 0.12% round-trip costs",
      "selection_gate":"Each train-early/train-late/validation period requires >=20 trades (validation >=15), positive net R, PF>=1.05 and >=5 coins positive.",
      "holdout_scored":False,"configurations":reports,
      "limitations":["Research only; no production changes.","M15 OHLCV snapshot does not contain funding, open interest, liquidation or order-book data; none are inferred.",
      "Trade-sequence metrics, not shared-equity portfolio simulation; no intrabar mark-to-market DD.",
      "Passing candidates require portfolio/funding stress and an untouched holdout plus forward demo."]}

def main():
    p=argparse.ArgumentParser(); p.add_argument("--snapshot",default="data/binance-candles-15m.json.gz")
    p.add_argument("--output",default="binance-h4-spike-fade-results.json"); a=p.parse_args()
    with gzip.open(a.snapshot,"rt",encoding="utf-8") as f: snapshot=json.load(f)
    report=build_report(snapshot); Path(a.output).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"configs":len(report["configurations"]),
      "passed":sum(x["passes_robustness_gate"] for x in report["configurations"])},indent=2))
if __name__=="__main__": main()
