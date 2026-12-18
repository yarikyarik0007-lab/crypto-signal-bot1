"""Research-only cross-sectional residual-momentum + volume-shock portfolio."""
from __future__ import annotations
import argparse,gzip,json,math,statistics
from pathlib import Path
from research_strategy_1h import aggregate_closed_1h,H1_MS

DAY_MS=24*H1_MS
FEE_STRESSES=(1.0,1.5,2.0)
VOLUME_WEIGHTS=(0.0,0.25,0.5)
TOP_BOTTOM=2
GROSS_EXPOSURE=1.0
BASE_FEE=0.0012

def _zscore_map(values):
    xs=[float(v) for v in values.values()]
    mean=statistics.fmean(xs)
    sd=statistics.pstdev(xs)
    if sd<=1e-12: return {k:0.0 for k in values}
    return {k:(float(v)-mean)/sd for k,v in values.items()}

def _median(xs):
    vals=sorted(float(x) for x in xs if math.isfinite(float(x)) and float(x)>0)
    if not vals:return None
    n=len(vals)
    return vals[n//2] if n%2 else (vals[n//2-1]+vals[n//2])/2

def prepare_hourly(snapshot):
    result={}
    for coin,raw in snapshot.items():
        rows=aggregate_closed_1h(raw)
        result[coin]={int(x["t"]):x for x in rows}
    return result

def _features_at(hourly,coin,t):
    bars=hourly[coin]
    current=bars.get(t); prior=bars.get(t-24*H1_MS)
    if current is None or prior is None:return None
    current_turn=[]
    for h in range(23,-1,-1):
        row=bars.get(t-h*H1_MS)
        if row is None:return None
        current_turn.append(float(row["v"])*float(row["c"]))
    current_quote=sum(current_turn)
    prior_daily=[]
    for d in range(1,21):
        end=t-d*DAY_MS
        vals=[]
        for h in range(23,-1,-1):
            row=bars.get(end-h*H1_MS)
            if row is None:return None
            vals.append(float(row["v"])*float(row["c"]))
        prior_daily.append(sum(vals))
    med=_median(prior_daily)
    if med is None or med<=0:return None
    return {"momentum":float(current["c"])/float(prior["c"])-1.0,
      "volume_shock":math.log(max(1e-12,current_quote/med))}

def build_daily_candidates(snapshot):
    hourly=prepare_hourly(snapshot)
    symbols=sorted(hourly)
    if "BTC" not in hourly: raise RuntimeError("BTC benchmark is required")
    common=set(hourly["BTC"])
    for coin in symbols: common.intersection_update(hourly[coin])
    days=sorted(t for t in common if t%DAY_MS==23*H1_MS
      and (t+H1_MS) in common and (t+25*H1_MS) in common)
    rows=[]
    for t in days:
        feats={coin:_features_at(hourly,coin,t) for coin in symbols}
        if any(v is None for v in feats.values()):continue
        momentum={k:v["momentum"]-feats["BTC"]["momentum"] for k,v in feats.items()}
        volume={k:v["volume_shock"] for k,v in feats.items()}
        mz=_zscore_map(momentum); vz=_zscore_map(volume)
        forward={}
        for coin in symbols:
            entry=hourly[coin][t+H1_MS]["o"]
            exit_=hourly[coin][t+25*H1_MS]["o"]
            if entry<=0:break
            forward[coin]=exit_/entry-1.0
        if len(forward)!=len(symbols):continue
        rows.append({"signal_time":t,"momentum":mz,"volume":vz,"forward":forward,
          "btc_forward":forward["BTC"]})
    return symbols,rows

def _portfolio_period(rows,volume_weight,fee_rate):
    results=[]
    for row in rows:
        composite={s:(1-volume_weight)*row["momentum"][s]+volume_weight*row["volume"][s]
          for s in row["momentum"]}
        ranked=sorted(composite,key=lambda s:(composite[s],s))
        shorts=ranked[:TOP_BOTTOM]; longs=ranked[-TOP_BOTTOM:]
        weights={s:GROSS_EXPOSURE/(2*TOP_BOTTOM) for s in longs}
        for s in shorts:weights[s]=-GROSS_EXPOSURE/(2*TOP_BOTTOM)
        gross=sum(w*row["forward"][s] for s,w in weights.items())
        net=gross-fee_rate*sum(abs(w) for w in weights.values())
        results.append({"time":row["signal_time"],"net":net,"gross":gross,
          "btc":row["btc_forward"],"longs":longs,"shorts":shorts})
    return results

def _metrics(rows):
    rs=[x["net"] for x in rows]; gross=[x["gross"] for x in rows]
    if not rs:return {"days":0,"total_return_pct":None,"annualized_return_pct":None,
      "sharpe":None,"max_drawdown_pct":None,"win_days_pct":None,"profit_factor":None}
    eq=peak=1.0; maxdd=0.0
    for r in rs:
        eq*=1+r; peak=max(peak,eq); maxdd=max(maxdd,(peak-eq)/peak)
    mean=statistics.fmean(rs); sd=statistics.pstdev(rs)
    wins=sum(x for x in rs if x>0); losses=-sum(x for x in rs if x<0)
    ann=(eq**(365/len(rs))-1)*100 if eq>0 else -100.0
    return {"days":len(rs),"total_return_pct":round((eq-1)*100,2),
      "annualized_return_pct":round(ann,2),
      "sharpe":round(mean/sd*math.sqrt(365),3) if sd>0 else None,
      "max_drawdown_pct":round(maxdd*100,2),
      "win_days_pct":round(sum(x>0 for x in rs)/len(rs)*100,2),
      "profit_factor":round(wins/losses,3) if losses>0 else ("infinity" if wins else None),
      "avg_gross_daily_pct":round(statistics.fmean(gross)*100,4),
      "avg_net_daily_pct":round(mean*100,4)}

def run_research(snapshot):
    symbols,rows=build_daily_candidates(snapshot)
    if len(symbols)<8:raise RuntimeError("Need at least 8 synchronized symbols")
    if len(rows)<150:raise RuntimeError(f"Only {len(rows)} synchronized daily decisions")
    n=len(rows); a=int(n*.6); b=int(n*.8)
    splits={"train_early":rows[:a//2],"train_late":rows[a//2:a],
      "validation":rows[a:b]}
    reports=[]
    for vw in VOLUME_WEIGHTS:
      for stress in FEE_STRESSES:
        fee=BASE_FEE*stress
        period={}
        for name,part in splits.items():
          sim=_portfolio_period(part,vw,fee)
          metric=_metrics(sim)
          btc_eq=math.prod(1+x["btc_forward"] for x in part)
          metric["btc_buy_hold_return_pct"]=round((btc_eq-1)*100,2)
          metric["excess_vs_btc_pp"]=round(metric["total_return_pct"]-metric["btc_buy_hold_return_pct"],2)
          period[name]=metric
        gates={k:(v["days"]>=40 and v["total_return_pct"]>0
          and isinstance(v["profit_factor"],(int,float)) and v["profit_factor"]>=1.05
          and v["excess_vs_btc_pp"]>0) for k,v in period.items()}
        reports.append({"volume_weight":vw,"fee_stress":stress,"fee_round_trip_pct":round(fee*100,3),
          "periods":period,"gates":gates,"passes_robustness_gate":all(gates.values())})
    return {"source":"Binance USD-M public archive; 11 synchronized symbols",
      "symbols":symbols,"decision_count":len(rows),
      "method":"Daily UTC rebalance, top 2/bottom 2 cross-sectional long-short; score combines BTC-relative 24h momentum and trailing 24h quote-volume shock vs prior 20-day median",
      "execution":"Signal after closed 23:00 UTC H1 candle; enter next 00:00 open; exit 24h later at next 00:00 open; equal 0.25 weights on two longs and two shorts; 1.0x total gross exposure; fees charged on total gross exposure",
      "split":"Chronological daily decisions 60/20/20; train split into early/late; final 20% holdout not scored",
      "gate":"Each early train, late train and validation period requires >=40 daily periods, positive return, PF>=1.05 and positive excess vs BTC buy-and-hold",
      "configurations":reports,"holdout_scored":False,
      "limitations":["Research only; no production changes.","Volume uses OHLCV base-volume x close as quote-turnover proxy.",
      "No funding, borrow, spread, partial fills or order-book impact in this candle archive; fee stress is explicit but not a full execution model.",
      "Daily rebalance results require a later shared-capital, funding-aware paper simulation before any promotion."]}

def main():
    p=argparse.ArgumentParser();p.add_argument("--snapshot",default="data/binance-candles-15m.json.gz")
    p.add_argument("--output",default="binance-cross-sectional-results.json");a=p.parse_args()
    with gzip.open(a.snapshot,"rt",encoding="utf-8") as f:snapshot=json.load(f)
    report=run_research(snapshot);Path(a.output).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"daily_decisions":report["decision_count"],
      "configurations":len(report["configurations"]),
      "passed":sum(x["passes_robustness_gate"] for x in report["configurations"])},indent=2))
if __name__=="__main__":main()
