"""Frozen H1 failed-breakout reversal hypothesis. Final 20% is never scored."""
from __future__ import annotations
import argparse, gzip, json, math, statistics
from pathlib import Path
M15=900_000; H1=3_600_000; WARMUP=220; HOLD=8
FEES=(.0012,.0018,.0024)

def aggregate(rows):
    groups={}
    for x in rows: groups.setdefault(int(x["t"])//H1,[]).append(x)
    out=[]
    for k,g in sorted(groups.items()):
        g.sort(key=lambda x:x["t"])
        if len(g)!=4 or [int(x["t"]) for x in g]!=[k*H1+j*M15 for j in range(4)]: continue
        out.append({"t":k*H1,"o":float(g[0]["o"]),"h":max(float(x["h"]) for x in g),
                    "l":min(float(x["l"]) for x in g),"c":float(g[-1]["c"]),
                    "v":sum(float(x["v"]) for x in g)})
    return out

def atr(rows,p=14):
    tr=[None]
    for i in range(1,len(rows)):
        x,pr=rows[i],rows[i-1]
        tr.append(max(x["h"]-x["l"],abs(x["h"]-pr["c"]),abs(x["l"]-pr["c"])))
    out=[None]*len(rows)
    if len(rows)<=p:return out
    a=sum(tr[1:p+1])/p;out[p]=a
    for i in range(p+1,len(rows)):
        a=(a*(p-1)+tr[i])/p;out[i]=a
    return out

def ema(values,p):
    out=[None]*len(values)
    if len(values)<p:return out
    v=sum(values[:p])/p;out[p-1]=v;alpha=2/(p+1)
    for i in range(p,len(values)):
        v+=(values[i]-v)*alpha;out[i]=v
    return out

def prepare(rows):
    return {"atr":atr(rows),"ema20":ema([x["c"] for x in rows],20)}

def make_signal(rows,ind,i):
    if i<WARMUP or i>=len(rows)-HOLD-1:return None
    x=rows[i];a=ind["atr"][i]
    if not a or a<=0:return None
    prior=rows[i-20:i]
    hi=max(z["h"] for z in prior);lo=min(z["l"] for z in prior)
    med=statistics.median(z["v"] for z in prior)
    if med<=0 or x["v"]<1.3*med:return None
    span=x["h"]-x["l"]
    if span<=0:return None
    upper=(x["h"]-max(x["o"],x["c"]))/span
    lower=(min(x["o"],x["c"])-x["l"])/span
    # Failed upside breakout: sweep prior high, close back below it, bearish rejection.
    if x["h"]>hi and x["c"]<hi and x["c"]<x["o"] and upper>=.45:
        d=-1;stop=x["h"]+.15*a
    # Failed downside breakout: sweep prior low, close back above it, bullish rejection.
    elif x["l"]<lo and x["c"]>lo and x["c"]>x["o"] and lower>=.45:
        d=1;stop=x["l"]-.15*a
    else:return None
    dist=abs(stop-x["c"])
    if dist<=0 or not .0025<=dist/x["c"]<=.04 or dist>2.5*a:return None
    return {"d":d,"atr":a,"stop":stop,"dist":dist,"signal_close":x["c"]}

def backtest(rows):
    ind=prepare(rows);trades=[];i=WARMUP
    while i<len(rows)-HOLD-1:
        s=make_signal(rows,ind,i)
        if not s:i+=1;continue
        entry=rows[i+1]["o"]
        # Reject adverse opening gaps; no chasing after the signal.
        if (s["d"]==1 and entry<s["signal_close"]-.25*s["atr"]) or (s["d"]==-1 and entry>s["signal_close"]+.25*s["atr"]):
            i+=1;continue
        stop=s["stop"]
        if (s["d"]==1 and stop>=entry) or (s["d"]==-1 and stop<=entry):
            i+=1;continue
        risk=abs(entry-stop);target=entry+s["d"]*risk*2.0
        exit_price=None;gross=None;reason=None;exit_i=None
        for j in range(i+1,min(len(rows),i+1+HOLD)):
            c=rows[j]
            hit_stop=(c["l"]<=stop if s["d"]==1 else c["h"]>=stop)
            hit_target=(c["h"]>=target if s["d"]==1 else c["l"]<=target)
            if hit_stop:
                exit_price=stop;gross=-1.;reason="stop";exit_i=j;break
            if hit_target:
                exit_price=target;gross=2.;reason="target";exit_i=j;break
            if j==min(len(rows)-1,i+HOLD):
                exit_price=c["c"];gross=s["d"]*(exit_price-entry)/risk;reason="time";exit_i=j
        if gross is None:break
        trades.append({"direction":"LONG" if s["d"]==1 else "SHORT","gross_r":gross,
                       "entry":entry,"exit":exit_price,"risk":risk,"reason":reason,
                       "entry_time":rows[i+1]["t"],"exit_time":rows[exit_i]["t"]})
        i=exit_i+1
    return trades

def metrics(trades,fee):
    rs=[t["gross_r"]-fee*t["entry"]/t["risk"] for t in trades]
    wins=sum(r>0 for r in rs);gp=sum(r for r in rs if r>0);gl=-sum(r for r in rs if r<0)
    eq=peak=dd=0.
    for r in rs:
        eq+=r;peak=max(peak,eq);dd=max(dd,peak-eq)
    return {"trades":len(rs),"win_rate_pct":round(100*wins/len(rs),2) if rs else 0,
            "profit_factor":round(gp/gl,3) if gl else ("infinity" if gp else 0),
            "net_r":round(sum(rs),2),"avg_r":round(sum(rs)/len(rs),4) if rs else 0,
            "drawdown_trade_sequence_r":round(dd,2),
            "positive_coins":0,"signals_per_day":0,
            "stop_exits":sum(t["reason"]=="stop" for t in trades),
            "target_exits":sum(t["reason"]=="target" for t in trades),
            "time_exits":sum(t["reason"]=="time" for t in trades)}

def run(snapshot):
    all_trades={};periods={"train_early":{},"train_late":{},"validation":{}}
    for coin,raw in snapshot["candles"].items():
        rows=aggregate(raw)
        if len(rows)<1000:continue
        cut1=int(len(rows)*.6);cut2=int(len(rows)*.8)
        # Recompute indicators within each full history, but only signals in each chronological split.
        full=backtest(rows)
        t1=rows[cut1]["t"];t2=rows[cut2]["t"]
        early_end=rows[int(cut1*.5)]["t"]
        late_end=rows[cut1]["t"]
        val_end=rows[cut2]["t"]
        early=[t for t in full if rows[WARMUP]["t"]<=t["entry_time"]<early_end and t["exit_time"]<early_end]
        late=[t for t in full if early_end<=t["entry_time"]<t1 and t["exit_time"]<t1]
        val=[t for t in full if t1<=t["entry_time"]<t2 and t["exit_time"]<t2]
        all_trades[coin]={"train_early":early,"train_late":late,"validation":val}
    combined={}
    for period in periods:
        combined[period]={}
        for fee in FEES:
            trades=[t for coin in all_trades.values() for t in coin[period]]
            m=metrics(trades,fee)
            per={}
            for coin,data in all_trades.items():
                per[coin]=metrics(data[period],fee)
            m["positive_coins"]=sum(v["net_r"]>0 for v in per.values())
            m["coins_with_trades"]=sum(v["trades"]>0 for v in per.values())
            combined[period][str(fee)] = m
    return {"source":"Binance USD-M official public archive; H1 aggregated from M15",
            "rules":"H1 false breakout of prior 20-bar high/low; close back inside; rejection wick >=45% of range; volume >=1.3x prior-20 median; next H1 open; adverse gap <=0.25 ATR; stop beyond wick +0.15 ATR; 2R target; 8-bar time stop; stop-first.",
            "split":"Per-symbol chronological 60/20/20; train split early/late; final 20% never scored",
            "fees":"Round-trip 0.12%, 0.18%, 0.24%; funding excluded",
            "holdout_scored":False,"limitations":["No funding settlement model, depth, spread, partial fills or impact.",
            "No shared-equity portfolio, correlation cap, liquidation tiers or intrabar MTM drawdown.",
            "R totals are trade diagnostics, not portfolio returns."],
            "combined_results":combined,"coin_results":{c:{p:{str(f):metrics(ts,f) for f in FEES} for p,ts in d.items()} for c,d in all_trades.items()}}

def main():
    ap=argparse.ArgumentParser();ap.add_argument("--snapshot",required=True);ap.add_argument("--output",required=True);a=ap.parse_args()
    with gzip.open(a.snapshot,"rt") as f:s=json.load(f)
    Path(a.output).write_text(json.dumps(run(s),indent=2))
if __name__=="__main__":main()
