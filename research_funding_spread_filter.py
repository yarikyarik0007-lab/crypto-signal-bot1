#!/usr/bin/env python3
"""Funding spread hurdle study; fixed ex-ante hurdle, research only."""
import argparse,gzip,json
from pathlib import Path
import numpy as np
S=["BTC","ETH","SOL","XRP","BNB","DOGE","ADA","AVAX","LINK","SUI","ZEC"]
C=[.0012,.0018,.0024]
# At 0.5x long + 0.5x short, 24bp cross-sectional rate spread implies
# 12bp expected one-period funding advantage before price moves.
SPREAD_HURDLE=.0024
def load(p):
 with gzip.open(p,"rt",encoding="utf-8") as f:return json.load(f)
def events(d):
 rows={}
 for s in S:
  c=d["candles"][s];f=d["funding"][s]
  rows[s]=(np.array([int(x["t"]) for x in c]),np.array([float(x["c"]) for x in c]),np.array([int(x["t"]) for x in f]),np.array([float(x["rate"]) for x in f]))
 ts=set(rows[S[0]][2].tolist())
 for s in S[1:]:ts.intersection_update(rows[s][2].tolist())
 out=[];ts=sorted(ts)
 for t,u in zip(ts,ts[1:]):
  if not 7*3600000<=u-t<=9*3600000:continue
  a={};ok=True
  for s,(ct,cc,ft,fr) in rows.items():
   j=int(np.searchsorted(ft,t));k=int(np.searchsorted(ft,u));p=int(np.searchsorted(ct,t))-1;q=int(np.searchsorted(ct,u))-1
   if j>=len(ft) or k>=len(ft) or p<0 or q<0 or ft[j]!=t or ft[k]!=u or ct[p]>=t or ct[q]>=u or cc[p]<=0:ok=False;break
   a[s]={"rate":float(fr[j]),"next_rate":float(fr[k]),"ret":float(cc[q]/cc[p]-1)}
  if ok and len(a)==len(S):
   rank=sorted(S,key=lambda x:a[x]["rate"]);lo=rank[:2];hi=rank[-2:]
   spread=float(np.mean([a[x]["rate"] for x in hi])-np.mean([a[x]["rate"] for x in lo]))
   lp=float(np.mean([a[x]["ret"] for x in lo]));hp=float(np.mean([a[x]["ret"] for x in hi]))
   lf=float(np.mean([a[x]["next_rate"] for x in lo]));hf=float(np.mean([a[x]["next_rate"] for x in hi]))
   out.append({"spread":spread,"price":.5*lp-.5*hp,"funding":.5*hf-.5*lf})
 return out
def metrics(rows,cost):
 active=[x for x in rows if x["spread"]>=SPREAD_HURDLE]
 net=np.array([x["price"]+x["funding"]-cost if x["spread"]>=SPREAD_HURDLE else 0. for x in rows])
 eq=np.cumprod(1+net);peak=np.maximum.accumulate(np.r_[1.,eq])[1:]
 pos=float(net[net>0].sum());neg=float(-net[net<0].sum())
 return {"settlement_periods":len(rows),"traded_periods":len(active),"participation_pct":round(100*len(active)/len(rows),2) if rows else 0,"total_return_pct":round((eq[-1]-1)*100,3) if len(eq) else 0,"mean_calendar_period_pct":round(float(net.mean())*100,4) if len(net) else 0,"profit_factor":round(pos/neg,3) if neg else None,"max_drawdown_pct":round(float(np.max(1-eq/peak))*100,3) if len(eq) else 0,"mean_funding_per_trade_pct":round(float(np.mean([x["funding"] for x in active]))*100,4) if active else None,"mean_price_per_trade_pct":round(float(np.mean([x["price"] for x in active]))*100,4) if active else None}
def main():
 ap=argparse.ArgumentParser();ap.add_argument("--snapshot",required=True);ap.add_argument("--output",required=True);z=ap.parse_args()
 e=events(load(z.snapshot));n=len(e);a=int(n*.6);b=int(n*.8)
 splits={"train_early":e[:a//2],"train_late":e[a//2:a],"validation":e[a:b]}
 r={"strategy":"Same funding cross-sectional long-low/short-high as PR54, but only enter if the start-settlement average funding spread between the two short and two long legs is >=24bp. This fixed hurdle implies 12bp expected funding edge at 0.5x per side before price movement.","spread_hurdle_pct":SPREAD_HURDLE*100,"holdout_scored":False,"split_periods":{k:len(v) for k,v in splits.items()}|{"holdout":n-b},"costs":{},"limitations":["Start funding spread is only a filter, not a guarantee of next-settlement funding cashflow.","Last closed M15 close is a price proxy, not executable bid/ask. Excludes spread, depth, impact, partial fills, exact mark-price cashflow, margin, liquidation and portfolio concurrency.","Only 11 large-cap contracts; research only."]}
 for c in C:r["costs"][f"{c*100:.2f}%"]={k:metrics(v,c) for k,v in splits.items()}
 Path(z.output).write_text(json.dumps(r,indent=2));print(json.dumps(r,indent=2))
if __name__=="__main__":main()
