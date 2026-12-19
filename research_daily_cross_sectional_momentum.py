"""Daily cross-sectional momentum portfolio research; no production integration."""
from __future__ import annotations
import argparse, datetime as dt, gzip, json, math
from pathlib import Path
M15_MS=900000
DAY_MS=86400000
LOOKBACKS=(3,7,14)
TOP_N=2
VOL_LOOKBACK=7
COSTS=(0.0012,0.0018,0.0024)
MIN_ASSETS=8

def aggregate_daily(candles):
    grouped={}
    for c in candles: grouped.setdefault(int(c["t"])//DAY_MS,[]).append(c)
    out=[]
    for day,rows in sorted(grouped.items()):
        rows.sort(key=lambda x:int(x["t"]))
        expected=[day*DAY_MS+j*M15_MS for j in range(96)]
        if len(rows)!=96 or [int(x["t"]) for x in rows]!=expected: continue
        out.append({"t":day*DAY_MS,"o":float(rows[0]["o"]),"h":max(float(x["h"]) for x in rows),"l":min(float(x["l"]) for x in rows),"c":float(rows[-1]["c"])})
    return out

def funding_return(events,coin,entry_ms,exit_ms,side):
    total=0.0
    for event in events.get(coin,[]):
        stamp=int(event["t"])
        if entry_ms<stamp<=exit_ms: total-=side*float(event["rate"])
    return total

def bars_time(aligned,coin,i): return int(aligned[coin][i]["t"])

def short_price_return(entry_price, exit_price):
    if entry_price <= 0 or exit_price <= 0:
        raise ValueError('prices must be positive')
    return 1.0 - exit_price / entry_price

def portfolio_period(aligned,funding,start,end,lookback,cost):
    coins=sorted(aligned); rows=[]
    for i in range(max(start,max(LOOKBACKS)+VOL_LOOKBACK),min(end-2,min(len(v) for v in aligned.values())-2)):
        scores=[]
        for coin in coins:
            bars=aligned[coin]
            momentum=bars[i]["c"]/bars[i-lookback]["c"]-1.0
            daily_returns=[bars[j]["c"]/bars[j-1]["c"]-1.0 for j in range(i-VOL_LOOKBACK+1,i+1)]
            mean=sum(daily_returns)/len(daily_returns)
            variance=sum((x-mean)**2 for x in daily_returns)/len(daily_returns)
            vol=math.sqrt(max(variance,1e-12))
            score=momentum/vol
            if math.isfinite(score): scores.append((score,coin))
        if len(scores)<MIN_ASSETS: continue
        scores.sort()
        shorts=[coin for _,coin in scores[:TOP_N]]
        longs=[coin for _,coin in scores[-TOP_N:]]
        entry_i,exit_i=i+1,i+2
        long_returns=[]; short_returns=[]
        for coin in longs:
            bars=aligned[coin]
            raw=bars[exit_i]["o"]/bars[entry_i]["o"]-1.0
            long_returns.append(raw+funding_return(funding,coin,bars[entry_i]["t"],bars[exit_i]["t"],1))
        for coin in shorts:
            bars=aligned[coin]
            raw=short_price_return(bars[entry_i]["o"],bars[exit_i]["o"])
            short_returns.append(raw+funding_return(funding,coin,bars[entry_i]["t"],bars[exit_i]["t"],-1))
        gross=0.5*(sum(long_returns)/TOP_N+sum(short_returns)/TOP_N)
        rows.append({"signal_time":bars_time(aligned,coins[0],i),"entry_time":bars_time(aligned,coins[0],entry_i),"exit_time":bars_time(aligned,coins[0],exit_i),"longs":longs,"shorts":shorts,"gross_return_pct":round(gross*100,5),"cost_pct":round(cost*100,5),"net_return_pct":round((gross-cost)*100,5)})
    return rows

def summarize(rows,cost,label):
    values=[float(x["net_return_pct"])/100 for x in rows]
    gains=sum(x for x in values if x>0); losses=-sum(x for x in values if x<0)
    pf=gains/losses if losses>0 else (None if gains==0 else "infinity")
    equity=peak=1.0; max_dd=0.0
    for value in values:
        equity*=1+value; peak=max(peak,equity)
        max_dd=max(max_dd,(peak-equity)/peak if peak else 0.0)
    mean=sum(values)/len(values) if values else 0.0
    variance=sum((x-mean)**2 for x in values)/len(values) if values else 0.0
    std=math.sqrt(variance); sharpe=mean/std*math.sqrt(365) if std>0 else None
    return {"period":label,"rebalance_days":len(rows),"win_day_pct":round(sum(x>0 for x in values)/len(values)*100,2) if values else None,"profit_factor":round(pf,3) if isinstance(pf,(int,float)) else pf,"mean_daily_net_pct":round(mean*100,5),"annualized_sharpe_daily":round(sharpe,3) if sharpe is not None else None,"compounded_return_pct":round((equity-1)*100,3),"max_drawdown_pct":round(max_dd*100,3),"cost_per_rebalance_pct":round(cost*100,4),"positive_days":sum(x>0 for x in values),"robustness_gate":len(rows)>=60 and isinstance(pf,(int,float)) and pf>=1.05 and mean>0 and max_dd<0.25}

def align_daily(snapshot):
    daily={coin:aggregate_daily(rows) for coin,rows in snapshot["candles"].items()}
    common=set.intersection(*(set(x["t"] for x in rows) for rows in daily.values()))
    times=sorted(common); aligned={}
    for coin,rows in daily.items():
        by_time={x["t"]:x for x in rows}; aligned[coin]=[by_time[t] for t in times]
    return aligned,times

def run_snapshot(snapshot):
    aligned,times=align_daily(snapshot); n=len(times)
    train_end,validation_end=int(n*.6),int(n*.8)
    warm=max(LOOKBACKS)+VOL_LOOKBACK; mid=warm+(train_end-warm)//2
    periods={"train_early":(warm,mid),"train_late":(mid,train_end),"validation":(train_end,validation_end)}
    reports={}
    for lookback in LOOKBACKS:
        reports[str(lookback)]={}
        for name,(start,end) in periods.items():
            variants=[]
            for cost in COSTS:
                rows=portfolio_period(aligned,snapshot.get("funding",{}),start,end,lookback,cost)
                variants.append(summarize(rows,cost,name))
            reports[str(lookback)][name]={"base_cost":variants[0],"cost_stress_018":variants[1],"cost_stress_024":variants[2]}
    return {"source":"Binance USD-M official three-year M15 klines aggregated to complete UTC daily bars; historical funding archive","symbols":sorted(aligned),"common_start_utc":dt.datetime.fromtimestamp(times[0]/1000,dt.timezone.utc).isoformat(),"common_end_utc":dt.datetime.fromtimestamp(times[-1]/1000,dt.timezone.utc).isoformat(),"split":"Chronological 60/20/20; train split early/late; final 20% holdout untouched and not scored","strategy":"Daily market-neutral cross-sectional momentum: rank assets by lookback close-to-close return divided by trailing 7-day realized volatility; long top 2, short bottom 2; 50% long and 50% short gross exposure; signal at UTC daily close, enter next daily open, exit following daily open.","lookbacks_days":list(LOOKBACKS),"top_and_bottom_assets":TOP_N,"costs":"0.12%, 0.18%, 0.24% of total gross portfolio notional per round trip/rebalance; archived funding cashflows included with long/short signs.","holdout_scored":False,"metric_basis":"Portfolio-level daily returns; profit factor is sum of positive daily returns divided by absolute sum of negative daily returns.","periods":reports,"limitations":["Only 11 large-cap USD-M contracts; no survivorship/universe expansion audit.","Daily close-to-next-open execution is simulated from 15-minute bars; spread, depth, impact and partial fills are not modeled.","Portfolio rebalanced daily with equal weights; no leverage, liquidation, borrowing or margin simulation.","Funding archive settlement rates are timestamp-applied but not exact mark-price reconstruction.","No multiple-testing correction; three predeclared lookbacks; final 20% holdout is not scored.","Research only; no production bot changes."]}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--snapshot",default="binance-three-year-funding-snapshot.json.gz")
    parser.add_argument("--output",default="binance-daily-cross-sectional-momentum.json")
    args=parser.parse_args()
    with gzip.open(args.snapshot,"rt",encoding="utf-8") as f: snapshot=json.load(f)
    result=run_snapshot(snapshot)
    Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(result["periods"],ensure_ascii=False,indent=2))
if __name__=="__main__": main()
