"""BTC volatility-targeted overlay for fixed 3-day cross-sectional momentum; research only."""
from __future__ import annotations
import argparse, datetime as dt, gzip, json, math
from pathlib import Path
from research_daily_cross_sectional_momentum import align_daily, funding_return, LOOKBACKS, VOL_LOOKBACK

LOOKBACK=7
HOLD_DAYS=3
REBALANCE_EVERY=3
TARGET_BTC_VOL=0.40
MAX_GROSS=1.0
TOP_N=2
MIN_ASSETS=8
COSTS=(0.0012,0.0018,0.0024)

def short_price_return(entry_price, exit_price):
    if entry_price <= 0 or exit_price <= 0:
        raise ValueError('prices must be positive')
    return 1.0 - exit_price / entry_price

def btc_vol_and_exposure(bars, i):
    returns=[bars[j]["c"]/bars[j-1]["c"]-1.0 for j in range(i-19,i+1)]
    mean=sum(returns)/len(returns)
    variance=sum((x-mean)**2 for x in returns)/len(returns)
    annualized=math.sqrt(max(variance,1e-12))*math.sqrt(365)
    return annualized, min(MAX_GROSS,TARGET_BTC_VOL/annualized)

def portfolio_period(aligned,funding,start,end,cost):
    coins=sorted(aligned); rows=[]
    n=min(len(v) for v in aligned.values())
    first=max(start,max(LOOKBACKS)+VOL_LOOKBACK,20)
    stop=min(end-HOLD_DAYS-1,n-HOLD_DAYS-1)
    btc=aligned["BTC"]
    for i in range(first,stop,REBALANCE_EVERY):
        scores=[]
        for coin in coins:
            bars=aligned[coin]
            momentum=bars[i]["c"]/bars[i-LOOKBACK]["c"]-1.0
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
        entry_i,exit_i=i+1,i+1+HOLD_DAYS
        long_returns=[]; short_returns=[]
        for coin in longs:
            bars=aligned[coin]
            raw=bars[exit_i]["o"]/bars[entry_i]["o"]-1.0
            long_returns.append(raw+funding_return(funding,coin,bars[entry_i]["t"],bars[exit_i]["t"],1))
        for coin in shorts:
            bars=aligned[coin]
            raw=short_price_return(bars[entry_i]["o"],bars[exit_i]["o"])
            short_returns.append(raw+funding_return(funding,coin,bars[entry_i]["t"],bars[exit_i]["t"],-1))
        btc_vol, exposure=btc_vol_and_exposure(btc,i)
        gross=exposure*0.5*(sum(long_returns)/TOP_N+sum(short_returns)/TOP_N)
        net=gross-cost*exposure
        rows.append({"signal_time":int(btc[i]["t"]),"entry_time":int(btc[entry_i]["t"]),"exit_time":int(btc[exit_i]["t"]),"longs":longs,"shorts":shorts,"btc_vol_annualized_pct":round(btc_vol*100,4),"gross_exposure":round(exposure,6),"gross_return_pct":round(gross*100,6),"cost_pct":round(cost*exposure*100,6),"net_return_pct":round(net*100,6)})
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
    std=math.sqrt(variance)
    sharpe=mean/std*math.sqrt(365/HOLD_DAYS) if std>0 else None
    avg_exposure=sum(x["gross_exposure"] for x in rows)/len(rows) if rows else 0.0
    gate=len(rows)>=20 and isinstance(pf,(int,float)) and pf>=1.05 and mean>0 and max_dd<0.25
    return {"period":label,"rebalance_periods":len(rows),"holding_days":HOLD_DAYS,"rebalance_every_days":REBALANCE_EVERY,"average_gross_exposure":round(avg_exposure,4),"win_period_pct":round(sum(x>0 for x in values)/len(values)*100,2) if values else None,"profit_factor":round(pf,3) if isinstance(pf,(int,float)) else pf,"mean_3day_net_pct":round(mean*100,5),"annualized_sharpe_3day":round(sharpe,3) if sharpe is not None else None,"compounded_return_pct":round((equity-1)*100,3),"max_drawdown_pct":round(max_dd*100,3),"cost_per_round_trip_pct":round(cost*100,4),"robustness_gate":gate}

def run_snapshot(snapshot):
    aligned,times=align_daily(snapshot); n=len(times)
    train_end,validation_end=int(n*.6),int(n*.8)
    warm=max(LOOKBACKS)+VOL_LOOKBACK
    mid=warm+(train_end-warm)//2
    periods={"train_early":(warm,mid),"train_late":(mid,train_end),"validation":(train_end,validation_end)}
    reports={}
    for name,(start,end) in periods.items():
        reports[name]={}
        for cost in COSTS:
            rows=portfolio_period(aligned,snapshot.get("funding",{}),start,end,cost)
            reports[name][f"cost_{cost*100:.2f}%"]=summarize(rows,cost,name)
    return {"source":"Binance USD-M official three-year M15 klines aggregated to complete UTC daily bars; historical funding archive","symbols":sorted(aligned),"common_start_utc":dt.datetime.fromtimestamp(times[0]/1000,dt.timezone.utc).isoformat(),"common_end_utc":dt.datetime.fromtimestamp(times[-1]/1000,dt.timezone.utc).isoformat(),"strategy":"Fixed 7-day volatility-normalized cross-sectional momentum; long top 2, short bottom 2; 50/50 long/short; rebalance and hold 3 days; BTC trailing 20-day realized volatility scales total gross exposure to a 40% annualized target, capped at 1.0x; next UTC daily open execution.","lookback_days":LOOKBACK,"holding_days":HOLD_DAYS,"rebalance_every_days":REBALANCE_EVERY,"btc_volatility_lookback_days":20,"target_annualized_btc_volatility_pct":40,"gross_exposure_cap":MAX_GROSS,"costs":"0.12%, 0.18%, 0.24% of gross notional, scaled by deployed exposure; historical funding cashflows included.","split":"Chronological 60/20/20; train split early/late; final 20% holdout untouched and not scored.","metric_basis":"Non-overlapping 3-day portfolio return periods including flat periods; PF is sum positive period returns divided by absolute sum negative period returns; Sharpe annualized using 365/3 periods.","holdout_scored":False,"periods":reports,"limitations":["Only 11 large-cap USD-M contracts; no survivorship/universe expansion audit.","Execution simulated from daily OHLC derived from M15; no spread, depth, impact or partial fills.","No margin, liquidation or intraperiod mark-to-market model.","Funding settlement rates are timestamp-applied, not exact mark-price reconstruction.","One fixed volatility target, no parameter sweep; final 20% holdout not scored.","Research only; no production bot changes."]}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--snapshot",default="binance-three-year-funding-snapshot.json.gz")
    parser.add_argument("--output",default="binance-xsec-momentum-vol-target.json")
    args=parser.parse_args()
    with gzip.open(args.snapshot,"rt",encoding="utf-8") as f: snapshot=json.load(f)
    result=run_snapshot(snapshot)
    Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(result["periods"],ensure_ascii=False,indent=2))
if __name__=="__main__": main()
