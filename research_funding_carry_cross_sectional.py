#!/usr/bin/env python3
"""Cross-sectional funding carry event study. Research only; not an execution model."""
import argparse, gzip, json
from pathlib import Path
import numpy as np
SYMBOLS=["BTC","ETH","SOL","XRP","BNB","DOGE","ADA","AVAX","LINK","SUI","ZEC"]
COSTS=[0.0012,0.0018,0.0024]
def load(path):
    with gzip.open(path,"rt",encoding="utf-8") as f: return json.load(f)
def build_events(data):
    rows={}
    for s in SYMBOLS:
        cs=data["candles"][s]; fs=data["funding"][s]
        rows[s]=(np.array([int(x["t"]) for x in cs],dtype=np.int64),np.array([float(x["c"]) for x in cs]),np.array([int(x["t"]) for x in fs],dtype=np.int64),np.array([float(x["rate"]) for x in fs]))
    shared=set(rows[SYMBOLS[0]][2].tolist())
    for s in SYMBOLS[1:]: shared.intersection_update(rows[s][2].tolist())
    times=np.array(sorted(shared),dtype=np.int64); events=[]
    for i in range(len(times)-1):
        t0,t1=int(times[i]),int(times[i+1])
        if not 7*3600000 <= t1-t0 <= 9*3600000: continue
        assets={}; ok=True
        for s,(ct,cc,ft,fr) in rows.items():
            j0=int(np.searchsorted(ft,t0)); j1=int(np.searchsorted(ft,t1))
            p0i=int(np.searchsorted(ct,t0,side="left"))-1; p1i=int(np.searchsorted(ct,t1,side="left"))-1
            if j0>=len(ft) or j1>=len(ft) or ft[j0]!=t0 or ft[j1]!=t1 or p0i<0 or p1i<0 or ct[p0i]>=t0 or ct[p1i]>=t1 or cc[p0i]<=0:
                ok=False; break
            assets[s]={"signal_rate":float(fr[j0]),"settle_rate":float(fr[j1]),"price_return":float(cc[p1i]/cc[p0i]-1)}
        if ok and len(assets)==len(SYMBOLS): events.append({"t":t0,"assets":assets})
    return events
def calc(events,cost):
    out=[]
    for e in events:
        a=e["assets"]; rank=sorted(SYMBOLS,key=lambda s:a[s]["signal_rate"])
        longs,shorts=rank[:2],rank[-2:]
        lp=np.mean([a[s]["price_return"] for s in longs]); sp=np.mean([a[s]["price_return"] for s in shorts])
        lr=np.mean([a[s]["settle_rate"] for s in longs]); sr=np.mean([a[s]["settle_rate"] for s in shorts])
        pp=.5*lp-.5*sp; fp=.5*sr-.5*lr
        out.append({"price_pnl":pp,"funding_pnl":fp,"net":pp+fp-cost})
    return out
def stats(x):
    r=np.array([z["net"] for z in x],dtype=float)
    if not len(r): return {"periods":0}
    eq=np.cumprod(1+r); peak=np.maximum.accumulate(np.r_[1.,eq])[1:]
    pos=float(r[r>0].sum()); neg=float(-r[r<0].sum())
    return {"periods":len(r),"total_return_pct":round((eq[-1]-1)*100,3),"mean_period_pct":round(float(r.mean())*100,4),"win_rate_pct":round(float((r>0).mean()*100),2),"profit_factor":round(pos/neg,3) if neg else None,"max_drawdown_pct":round(float(np.max(1-eq/peak))*100,3),"avg_funding_contribution_pct":round(float(np.mean([z["funding_pnl"] for z in x]))*100,4),"avg_price_contribution_pct":round(float(np.mean([z["price_pnl"] for z in x]))*100,4)}
def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--snapshot",required=True); ap.add_argument("--output",required=True); args=ap.parse_args()
    events=build_events(load(args.snapshot)); n=len(events); a=int(n*.6); b=int(n*.8)
    splits={"train_early":events[:a//2],"train_late":events[a//2:a],"validation":events[a:b]}
    result={"source":"Binance USD-M official klines and funding archive","strategy":"At each shared funding settlement, rank 11 contracts by the just-observed funding rate; long two lowest-rate contracts and short two highest-rate contracts, 0.5x gross per side, equal weights; hold to next shared settlement.","timing":"Signal uses funding rate at interval start; price proxy uses last fully closed M15 close before each settlement; funding cashflow uses realized next-settlement rate.","shared_intervals":n,"split":{k:len(v) for k,v in splits.items()}|{"holdout_periods":n-b},"holdout_scored":False,"costs":{},"limitations":["Funding rate is assumed observable immediately after settlement; publication latency and exact mark-price cashflow are not modeled.","Price fills use last closed M15 close, not executable bid/ask; no spread, depth, impact, partial fills, margin, liquidation, or shared-account capital constraints.","Only 11 large-cap contracts; this is an event study, not a production-ready strategy."]}
    for c in COSTS:
        result["costs"][f"round_trip_cost_{c*100:.2f}pct"]={k:stats(calc(v,c)) for k,v in splits.items()}
    Path(args.output).write_text(json.dumps(result,indent=2),encoding="utf-8"); print(json.dumps(result,indent=2))
if __name__=="__main__": main()
