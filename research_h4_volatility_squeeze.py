"""Frozen H4 volatility-squeeze breakout research; final 20% is never scored."""
from __future__ import annotations
import argparse,gzip,json,math,statistics
from pathlib import Path
M15=900_000; H4=14_400_000; WARMUP=260; HOLD=12
FEES=(.0012,.0018,.0024)

def aggregate(rows):
    groups={}
    for x in rows: groups.setdefault(int(x["t"])//H4,[]).append(x)
    out=[]
    for k,g in sorted(groups.items()):
        if len(g)!=16: continue
        g.sort(key=lambda x:x["t"])
        if [int(x["t"]) for x in g]!=[k*H4+j*M15 for j in range(16)]: continue
        out.append({"t":k*H4,"o":float(g[0]["o"]),"h":max(float(x["h"]) for x in g),
          "l":min(float(x["l"]) for x in g),"c":float(g[-1]["c"]),"v":sum(float(x["v"]) for x in g)})
    return out

def ema(values,p):
    z=[None]*len(values)
    if len(values)<p:return z
    v=sum(values[:p])/p;z[p-1]=v;a=2/(p+1)
    for i in range(p,len(values)):v+=a*(values[i]-v);z[i]=v
    return z

def atr(rows,p=14):
    z=[None]*len(rows);tr=[None]*len(rows)
    for i in range(1,len(rows)):
        c,q=rows[i],rows[i-1]
        tr[i]=max(c["h"]-c["l"],abs(c["h"]-q["c"]),abs(c["l"]-q["c"]))
    if len(rows)<=p:return z
    v=sum(tr[1:p+1])/p;z[p]=v
    for i in range(p+1,len(rows)):v=(v*(p-1)+tr[i])/p;z[i]=v
    return z

def bbw(closes,p=20):
    z=[None]*len(closes)
    for i in range(p-1,len(closes)):
        w=closes[i-p+1:i+1];m=sum(w)/p
        if m>0:z[i]=4*statistics.pstdev(w)/m
    return z

def p20(xs):
    a=sorted(x for x in xs if x is not None)
    return a[math.ceil(.2*len(a))-1] if len(a)>=80 else None

def prepare(rows):
    c=[x["c"] for x in rows]
    return {"e50":ema(c,50),"e200":ema(c,200),"atr":atr(rows),"bbw":bbw(c)}

def signal(rows,ind,btc_dir,i):
    if i<WARMUP or i>=len(rows)-HOLD-1:return None
    x=rows[i];e50=ind["e50"][i];e200=ind["e200"][i];a=ind["atr"][i]
    if e50 is None or e200 is None or a is None or a<=0:return None
    threshold=p20(ind["bbw"][i-106:i-6])
    if threshold is None or not any(v is not None and v<=threshold for v in ind["bbw"][i-6:i]):return None
    prior=rows[i-20:i];hi=max(v["h"] for v in prior);lo=min(v["l"] for v in prior)
    vm=statistics.median(v["v"] for v in prior)
    if vm<=0 or x["v"]<1.5*vm:return None
    d=1 if x["c"]>hi and e50>e200 and btc_dir==1 else -1 if x["c"]<lo and e50<e200 and btc_dir==-1 else 0
    dist=1.5*a
    if not d or not .003<=dist/x["c"]<=.04:return None
    return {"d":d,"atr":a,"dist":dist,"close":x["c"]}

def simulate(rows,ind,btc,start,end,fee,coin):
    out=[];i=max(start,WARMUP)
    while i<end-HOLD-1:
        bd=btc.get(rows[i]["t"])
        s=signal(rows,ind,bd,i) if bd is not None else None
        if s is None:i+=1;continue
        d=s["d"];entrybar=rows[i+1]
        if (entrybar["o"]-s["close"])*d>.25*s["atr"]:i+=1;continue
        en=entrybar["o"];dist=s["dist"];stop=en-d*dist;target=en+d*dist*2.5
        last=min(end-1,i+HOLD);exi=None;gross=None;price=None;reason="time"
        for j in range(i+1,last+1):
            b=rows[j];hs=b["l"]<=stop if d==1 else b["h"]>=stop
            ht=b["h"]>=target if d==1 else b["l"]<=target
            if hs or ht:
                if hs:gross=-1.;price=stop;reason="stop"
                else:gross=2.5;price=target;reason="target"
                exi=j;break
        if exi is None:exi=last;price=rows[last]["c"];gross=d*(price-en)/dist
        fee_r=fee*(en+price)/dist
        out.append({"coin":coin,"time":entrybar["t"]+H4,"r":gross-fee_r,"reason":reason,
          "entry_time":entrybar["t"]+H4,"exit_time":rows[exi]["t"]+H4})
        i=exi+1
    return out

def metrics(ts,days):
    r=[x["r"] for x in ts];win=sum(x for x in r if x>0);loss=-sum(x for x in r if x<0)
    pf=win/loss if loss else (float("inf") if win else 0.)
    coins={}
    for x in ts:coins[x["coin"]]=coins.get(x["coin"],0)+x["r"]
    eq=peak=dd=0.
    for x in sorted(ts,key=lambda t:t["entry_time"]):eq+=x["r"];peak=max(peak,eq);dd=max(dd,peak-eq)
    return {"trades":len(r),"win_rate_pct":round(100*sum(x>0 for x in r)/len(r),2) if r else 0,
      "profit_factor":round(pf,3) if math.isfinite(pf) else "infinity","net_r":round(sum(r),2),
      "avg_r":round(sum(r)/len(r),4) if r else 0,"drawdown_trade_sequence_r":round(dd,2),
      "positive_coins":sum(x>0 for x in coins.values()),"coins_with_trades":len(coins),
      "signals_per_day":round(len(r)/days,3) if days else 0,
      "target_exits":sum(x["reason"]=="target" for x in ts),"stop_exits":sum(x["reason"]=="stop" for x in ts),
      "time_exits":sum(x["reason"]=="time" for x in ts)}

def run(snap):
    h4={c:aggregate(rows) for c,rows in snap["candles"].items()}
    if "BTC" not in h4:raise ValueError("BTC candles required")
    bi=prepare(h4["BTC"]);btc={}
    for i,x in enumerate(h4["BTC"]):
        a,b=bi["e50"][i],bi["e200"][i]
        if a is not None and b is not None:btc[x["t"]]=1 if a>b else -1 if a<b else 0
    results={};combined={}
    for coin,rows in h4.items():
        if len(rows)<1200:continue
        ind=prepare(rows);n=len(rows);te=int(n*.6);ve=int(n*.8);mid=WARMUP+(te-WARMUP)//2
        cuts={"train_early":(WARMUP,mid),"train_late":(mid,te),"validation":(te,ve)}
        results[coin]={}
        for period,(a,b) in cuts.items():
            days=max(1/6,(rows[b-1]["t"]-rows[a]["t"]+H4)/86_400_000)
            results[coin][period]={}
            for fee in FEES:results[coin][period][str(fee)]=metrics(simulate(rows,ind,btc,a,b,fee,coin),days)
    for period in ("train_early","train_late","validation"):
        combined[period]={}
        for fee in FEES:
            alltr=[];dayvals=[]
            for coin,rows in h4.items():
                if len(rows)<1200:continue
                n=len(rows);te=int(n*.6);ve=int(n*.8);mid=WARMUP+(te-WARMUP)//2
                a,b={"train_early":(WARMUP,mid),"train_late":(mid,te),"validation":(te,ve)}[period]
                dayvals.append(max(1/6,(rows[b-1]["t"]-rows[a]["t"]+H4)/86_400_000))
                alltr.extend(simulate(rows,prepare(rows),btc,a,b,fee,coin))
            combined[period][str(fee)]=metrics(alltr,min(dayvals) if dayvals else 1)
    return {"source":"Binance USD-M official public archive; complete H4 bars aggregated from M15",
      "split":"Per-symbol chronological 60/20/20; train split early/late; final 20% never scored",
      "rules":"Bollinger width(20) <= prior-100-bar 20th percentile during previous six bars; close breakout of prior 20-bar high/low; volume >=1.5x prior-20 median; coin EMA50/200 and BTC EMA50/200 aligned; next H4 open; skip adverse gap >0.25 ATR; stop 1.5 ATR; target 2.5R; time stop 12 H4 bars; stop-first.",
      "fees":"Round-trip 0.12%, 0.18%, 0.24% stress. Funding excluded rather than using an inaccurate mark-price proxy.",
      "limitations":["No order-book spread/depth, market impact or partial fills.","No shared-equity portfolio, correlation cap, liquidation tiers or intrabar MTM drawdown.","R totals are trade diagnostics, not portfolio returns."],
      "holdout_scored":False,"coin_results":results,"combined_results":combined}

def main():
    p=argparse.ArgumentParser();p.add_argument("--snapshot",default="binance-three-year-funding-snapshot.json.gz")
    p.add_argument("--output",default="binance-h4-squeeze-results.json");a=p.parse_args()
    with gzip.open(a.snapshot,"rt",encoding="utf-8") as f:s= json.load(f)
    r=run(s);Path(a.output).write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(r["combined_results"],ensure_ascii=False,indent=2))
if __name__=="__main__":main()
