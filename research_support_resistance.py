"""Causal H1 support/resistance reaction research. Research-only; never imported by live bot."""
from __future__ import annotations
import argparse, gzip, json, math
from pathlib import Path
from research_strategy_1h import aggregate_closed_1h, H1_MS, _atr, metrics

FEE = 0.0012
PIVOT_LEFT = 3
PIVOT_RIGHT = 3
LOOKBACK = 120
MIN_TOUCHES = 2
ATR_ZONE = 0.35
FIB_LEVELS = (0.5, 0.618)
VARIANTS = (
    {"name":"zones_only","fib":False,"volume":False},
    {"name":"zones_fib","fib":True,"volume":False},
    {"name":"zones_volume","fib":False,"volume":True},
    {"name":"zones_fib_volume","fib":True,"volume":True},
)

def _pivot(candles, p, kind):
    row=candles[p]
    left=candles[p-PIVOT_LEFT:p]
    right=candles[p+1:p+PIVOT_RIGHT+1]
    if len(left)!=PIVOT_LEFT or len(right)!=PIVOT_RIGHT:return False
    value=float(row["l"] if kind=="support" else row["h"])
    vals=[float(x["l"] if kind=="support" else x["h"]) for x in left+right]
    return value < min(vals) if kind=="support" else value > max(vals)

def _confirmed_levels(candles, i, atr):
    # A pivot is usable only after all PIVOT_RIGHT candles have closed.
    end=i-PIVOT_RIGHT
    levels={"support":[],"resistance":[]}
    start=max(PIVOT_LEFT,end-LOOKBACK)
    for p in range(start,end):
        for kind in ("support","resistance"):
            if _pivot(candles,p,kind):
                price=float(candles[p]["l"] if kind=="support" else candles[p]["h"])
                levels[kind].append((price,p))
    width=max(atr*ATR_ZONE,1e-12)
    out={}
    for kind,items in levels.items():
        clusters=[]
        for price,p in sorted(items):
            match=next((z for z in clusters if abs(price-z["price"])<=width),None)
            if match is None:clusters.append({"price":price,"indices":[p]})
            else:
                match["indices"].append(p)
                match["price"]=sum(items_price for items_price in [price]+[match["price"]]) / 2
        out[kind]=[z for z in clusters if len(z["indices"])>=MIN_TOUCHES]
    return out,width

def _last_confirmed_swings(candles,i):
    end=i-PIVOT_RIGHT
    swings=[]
    for p in range(max(PIVOT_LEFT,end-LOOKBACK),end):
        if _pivot(candles,p,"support"):swings.append((p,"low",float(candles[p]["l"])))
        if _pivot(candles,p,"resistance"):swings.append((p,"high",float(candles[p]["h"])))
    swings.sort()
    # Latest two alternating confirmed pivots define the impulse.
    for a,b in zip(reversed(swings[:-1]),reversed(swings[1:])):
        pass
    if len(swings)<2:return None
    a,b=swings[-2],swings[-1]
    if a[1]== "low" and b[1]=="high" and b[2]>a[2]:
        return {"direction":"up","fib":{f:(b[2]-(b[2]-a[2])*f) for f in FIB_LEVELS}}
    if a[1]=="high" and b[1]=="low" and a[2]>b[2]:
        return {"direction":"down","fib":{f:(b[2]+(a[2]-b[2])*f) for f in FIB_LEVELS}}
    return None

def _volume_ok(candles,i):
    prior=[float(x["v"]) for x in candles[max(0,i-20):i]]
    if len(prior)<20:return False
    prior.sort()
    median=(prior[9]+prior[10])/2
    return median>0 and float(candles[i]["v"])>=1.2*median

def _near_fib(price, swing, width):
    if swing is None:return False
    return any(abs(price-level)<=width for level in swing["fib"].values())

def _closest(levels, price, kind):
    candidates=[z for z in levels[kind] if (z["price"]<price if kind=="support" else z["price"]>price)]
    if not candidates:return None
    return max(candidates,key=lambda z:z["price"]) if kind=="support" else min(candidates,key=lambda z:z["price"])

def _exit(candles, entry_i, end, direction, entry, stop, take):
    for j in range(entry_i,end):
        r=candles[j]; o,h,l=map(float,(r["o"],r["h"],r["l"]))
        risk=abs(entry-stop)
        if direction=="LONG":
            if o<=stop:return j,(o-entry)/risk,o
            if o>=take:return j,(take-entry)/risk,take
            if l<=stop:return j,-1.0,stop
            if h>=take:return j,(take-entry)/risk,take
        else:
            if o>=stop:return j,(entry-o)/risk,o
            if o<=take:return j,(entry-take)/risk,take
            if h>=stop:return j,-1.0,stop
            if l<=take:return j,(entry-take)/risk,take
    return None

def backtest_symbol(coin, raw, variant, start, end):
    candles=aggregate_closed_1h(raw)
    atrs=_atr(candles,14)
    trades=[]
    i=max(start,250)
    last_exit=i-13
    while i<min(end,len(candles))-2:
        if i-last_exit<12:i+=1;continue
        atr=atrs[i]
        if atr is None or atr<=0:i+=1;continue
        levels,width=_confirmed_levels(candles,i,float(atr))
        row=candles[i]; close=float(row["c"]); op=float(row["o"])
        swing=_last_confirmed_swings(candles,i)
        vol_ok=_volume_ok(candles,i)
        setup=None
        sup=_closest(levels,close,"support")
        res=_closest(levels,close,"resistance")
        # Rejection is confirmed only by the closed signal candle.
        if sup and close>op and float(row["l"])<=sup["price"]+width and close>sup["price"]:
            if (not variant["fib"] or (swing and swing["direction"]=="up" and _near_fib(close,swing,width))) and (not variant["volume"] or vol_ok):
                setup=("LONG",sup,res)
        if res and close<op and float(row["h"])>=res["price"]-width and close<res["price"]:
            if (not variant["fib"] or (swing and swing["direction"]=="down" and _near_fib(close,swing,width))) and (not variant["volume"] or vol_ok):
                setup=("SHORT",res,sup)
        if setup is None:i+=1;continue
        direction,zone,opposite=setup
        # Enter at next bar open; skip a gap away from the planned close by >0.25 ATR.
        entry_i=i+1; entry=float(candles[entry_i]["o"])
        if abs(entry-close)>0.25*float(atr):i+=1;continue
        buffer=0.5*float(atr)
        stop=zone["price"]-buffer if direction=="LONG" else zone["price"]+buffer
        risk=entry-stop if direction=="LONG" else stop-entry
        if risk<=0:i+=1;continue
        if opposite is None:i+=1;continue
        take=opposite["price"]-width if direction=="LONG" else opposite["price"]+width
        reward=take-entry if direction=="LONG" else entry-take
        if reward/risk<2.5:i+=1;continue
        result=_exit(candles,entry_i,min(end,len(candles)),direction,entry,stop,take)
        if result is None:break
        exit_i,gross,exit_price=result
        net=gross-FEE*entry/risk
        trades.append({"coin":coin,"direction":direction,"signal_time":candles[i]["t"],
          "entry_time":candles[entry_i]["t"],"exit_time":candles[exit_i]["t"],
          "entry":entry,"stop":stop,"take":take,"exit":exit_price,"r":round(net,4),
          "zone_touches":len(zone["indices"]),"fib":bool(variant["fib"]),"volume":bool(variant["volume"])})
        last_exit=exit_i;i=exit_i+12
    return trades

def build_report(snapshot):
    configs=[]
    for variant in VARIANTS:
        periods={k:[] for k in ("train_early","train_late","validation")}
        coin_positive={k:0 for k in periods}
        period_days={k:None for k in periods}
        for coin,raw in snapshot.items():
            candles=aggregate_closed_1h(raw)
            if len(candles)<900:continue
            n=len(candles); train_end=int(n*.6); val_end=int(n*.8)
            warm=250; mid=warm+(train_end-warm)//2
            bounds={"train_early":(warm,mid),"train_late":(mid,train_end),"validation":(train_end,val_end)}
            for name,(a,b) in bounds.items():
                ts=backtest_symbol(coin,raw,variant,a,b);periods[name].extend(ts)
                span=max(1/24,(candles[b-1]["t"]-candles[a]["t"]+H1_MS)/86400000)
                period_days[name]=span if period_days[name] is None else min(period_days[name],span)
                if sum(t["r"] for t in ts)>0:coin_positive[name]+=1
        metrics_by_period={k:metrics(v,period_days[k] or 1) for k,v in periods.items()}
        gates={k:(metrics_by_period[k]["trades"]>=20 and isinstance(metrics_by_period[k]["profit_factor"],(int,float))
          and metrics_by_period[k]["profit_factor"]>=1.05 and metrics_by_period[k]["total_r_non_portfolio"]>0
          and coin_positive[k]>=5) for k in periods}
        configs.append({"variant":variant,"periods":metrics_by_period,"positive_coins":coin_positive,
          "gates":gates,"passes_robustness_gate":all(gates.values())})
    return {"source":"Binance USD-M public archive snapshot","symbols":sorted(snapshot),
      "method":"H1 confirmed swing-pivot support/resistance zones; minimum 2 pivot reactions; closed-candle rejection; next-open entry; stop beyond zone by 0.5 ATR; next opposite zone target, minimum 2.5R; 0.12% round-trip costs.",
      "variants":configs,"split":"Per-symbol chronological 60/20/20; train split early/late; validation 20%; final 20% holdout not scored.",
      "holdout_scored":False,"limitations":["One-year snapshot only; this is a first screen, not a full market-cycle validation.",
      "Pivot zones are causal: a pivot is used only after three right-side bars close.",
      "Fibonacci uses only the last two confirmed alternating pivots; no Elliott-wave labels.",
      "No funding, order-book spread, market impact, partial fills or liquidation model; fees charged in R.",
      "Aggregated trade-sequence results are not a shared-equity portfolio simulation."]}

def main():
    p=argparse.ArgumentParser();p.add_argument("--snapshot",default="data/binance-candles-15m.json.gz")
    p.add_argument("--output",default="binance-support-resistance-results.json");a=p.parse_args()
    with gzip.open(a.snapshot,"rt",encoding="utf-8") as f:snapshot=json.load(f)
    report=build_report(snapshot);Path(a.output).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"variants":len(report["variants"]),"passed":sum(x["passes_robustness_gate"] for x in report["variants"]),
      "summary":{x["variant"]["name"]:x["periods"]["validation"] for x in report["variants"]}},indent=2))
if __name__=="__main__":main()
