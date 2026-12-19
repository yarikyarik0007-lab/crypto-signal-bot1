"""Daily Donchian breakout research, fixed parameters; research only."""
from __future__ import annotations
import argparse, datetime as dt, gzip, json, math
from pathlib import Path
from research_daily_cross_sectional_momentum import align_daily, funding_return

ENTRY_CHANNEL=20
TREND_SMA=100
VOL_LOOKBACK=20
HOLD_DAYS=5
REBALANCE_DAYS=5
TOP_N=2
COSTS=(0.0012,0.0018,0.0024)
GROSS_CAP=1.0

def portfolio_period(aligned,funding,start,end,cost):
    coins=sorted(aligned); n=min(len(v) for v in aligned.values()); rows=[]
    first=max(start,ENTRY_CHANNEL,TREND_SMA,VOL_LOOKBACK+1)
    stop=min(end-HOLD_DAYS-1,n-HOLD_DAYS-1)
    for i in range(first,stop,REBALANCE_DAYS):
        signals=[]
        for coin in coins:
            bars=aligned[coin]
            prior=bars[i-ENTRY_CHANNEL:i]
            upper=max(x["h"] for x in prior); lower=min(x["l"] for x in prior)
            close=bars[i]["c"]
            sma=sum(bars[j]["c"] for j in range(i-TREND_SMA+1,i+1))/TREND_SMA
            if close>upper and close>sma: side=1
            elif close<lower and close<sma: side=-1
            else: continue
            returns=[bars[j]["c"]/bars[j-1]["c"]-1 for j in range(i-VOL_LOOKBACK+1,i+1)]
            mean=sum(returns)/len(returns)
            variance=sum((x-mean)**2 for x in returns)/len(returns)
            vol=math.sqrt(max(variance,1e-12))
            signals.append((coin,side,1.0/vol))
        entry_i,exit_i=i+1,i+1+HOLD_DAYS
        gross=0.0
        if signals:
            weight_sum=sum(x[2] for x in signals)
            for coin,side,raw_weight in signals:
                weight=GROSS_CAP*raw_weight/weight_sum
                bars=aligned[coin]
                price=bars[exit_i]["o"]/bars[entry_i]["o"]-1
                if side<0: price=-price/(1+price)
                leg=price+funding_return(funding,coin,bars[entry_i]["t"],bars[exit_i]["t"],side)
                gross+=weight*leg
            net=gross-cost*GROSS_CAP
        else: net=0.0
        rows.append({"signal_time":int(aligned[coins[0]][i]["t"]),"entry_time":int(aligned[coins[0]][entry_i]["t"]),"exit_time":int(aligned[coins[0]][exit_i]["t"]),"active_assets":len(signals),"gross_return_pct":round(gross*100,6),"cost_pct":round((cost*GROSS_CAP if signals else 0)*100,5),"net_return_pct":round(net*100,6)})
    return rows

def summarize(rows,cost,label):
    values=[float(x["net_return_pct"])/100 for x in rows]
    active=[x for x in rows if x["active_assets"]]
    gains=sum(x for x in values if x>0); losses=-sum(x for x in values if x<0)
    pf=gains/losses if losses else (None if gains==0 else "infinity")
    equity=peak=1.; dd=0.
    for x in values:
        equity*=1+x; peak=max(peak,equity); dd=max(dd,(peak-equity)/peak if peak else 0.)
    mean=sum(values)/len(values) if values else 0.
    var=sum((x-mean)**2 for x in values)/len(values) if values else 0.
    sharpe=mean/math.sqrt(var)*math.sqrt(365/HOLD_DAYS) if var>0 else None
    gate=len(active)>=20 and isinstance(pf,(int,float)) and pf>=1.05 and mean>0 and dd<.25
    return {"period":label,"holding_periods":len(rows),"active_periods":len(active),"participation_pct":round(100*len(active)/len(rows),2) if rows else 0,"mean_active_assets":round(sum(x["active_assets"] for x in active)/len(active),2) if active else 0,"win_period_pct":round(100*sum(x>0 for x in values)/len(values),2) if values else None,"profit_factor":round(pf,3) if isinstance(pf,(int,float)) else pf,"mean_5day_net_pct":round(mean*100,5),"annualized_sharpe_5day":round(sharpe,3) if sharpe is not None else None,"compounded_return_pct":round((equity-1)*100,3),"max_drawdown_pct":round(dd*100,3),"cost_per_round_trip_pct":round(cost*100,4),"robustness_gate":gate}

def run_snapshot(snapshot):
    aligned,times=align_daily(snapshot); n=len(times)
    train_end,validation_end=int(n*.6),int(n*.8)
    warm=max(ENTRY_CHANNEL,TREND_SMA,VOL_LOOKBACK+1); mid=warm+(train_end-warm)//2
    periods={"train_early":(warm,mid),"train_late":(mid,train_end),"validation":(train_end,validation_end)}
    reports={}
    for name,(start,end) in periods.items():
        reports[name]={}
        for cost in COSTS:
            rows=portfolio_period(aligned,snapshot.get("funding",{}),start,end,cost)
            reports[name][f"cost_{cost*100:.2f}%"]=summarize(rows,cost,name)
    return {"source":"Binance USD-M official three-year M15 klines aggregated to complete UTC daily bars; historical funding archive","symbols":sorted(aligned),"common_start_utc":dt.datetime.fromtimestamp(times[0]/1000,dt.timezone.utc).isoformat(),"common_end_utc":dt.datetime.fromtimestamp(times[-1]/1000,dt.timezone.utc).isoformat(),"strategy":"Daily 20-day Donchian breakout: close above prior 20-day high and above 100-day SMA => long; close below prior 20-day low and below SMA => short; inverse-20-day-volatility weights; 1.0x gross cap; rebalance every five days; enter next daily open, hold five days.","entry_channel_days":ENTRY_CHANNEL,"trend_sma_days":TREND_SMA,"volatility_lookback_days":VOL_LOOKBACK,"holding_days":HOLD_DAYS,"rebalance_days":REBALANCE_DAYS,"gross_exposure_cap":GROSS_CAP,"costs":"0.12%, 0.18%, 0.24% of gross notional per round trip; funding cashflows included.","split":"Chronological 60/20/20; train split early/late; final 20% holdout untouched and not scored.","metric_basis":"Non-overlapping 5-day portfolio returns including flat periods; PF is sum positive period returns divided by absolute sum negative period returns; Sharpe annualized using 365/5 periods.","holdout_scored":False,"periods":reports,"limitations":["Only 11 large-cap USD-M contracts; no survivorship/universe expansion audit.","Execution from daily OHLC derived from M15; no spread, depth, impact or partial fills.","No margin, liquidation or intraperiod mark-to-market model; gross exposure capped at 1.0x.","Funding uses archive settlement rates, not exact settlement mark-price reconstruction.","Fixed parameters, no multiple-testing correction; final 20% holdout not scored.","Research only; no production bot changes."]}

def main():
    p=argparse.ArgumentParser(); p.add_argument("--snapshot",default="binance-three-year-funding-snapshot.json.gz"); p.add_argument("--output",default="binance-donchian-breakout-20d.json"); a=p.parse_args()
    with gzip.open(a.snapshot,"rt",encoding="utf-8") as f: snapshot=json.load(f)
    result=run_snapshot(snapshot); Path(a.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8"); print(json.dumps(result["periods"],ensure_ascii=False,indent=2))
if __name__=="__main__": main()
