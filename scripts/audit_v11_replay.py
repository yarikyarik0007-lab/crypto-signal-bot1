#!/usr/bin/env python3
"""Read-only, isolated CRYPTO DESK v1.1 measurement replay. No DB writes."""
from __future__ import annotations
import asyncio, csv, datetime as dt, json, math, sys
from pathlib import Path
from collections import Counter
import aiohttp

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"audit_artifacts"; OUT.mkdir(exist_ok=True)
sys.path.insert(0,str(ROOT))
import bot
import strategy

COINS=["BTC","ETH","SOL","XRP","BNB","DOGE","ADA","AVAX","LINK","SUI","ZEC"]
M15=900_000; FEE=0.0012; COOLDOWN=16; TARGET=5000
# Original raw candle snapshot was not persisted; reconstruct run cutoff from prior chat timestamp.
AS_OF=dt.datetime(2026,12,24,20,37,tzinfo=dt.timezone.utc)
AS_OF_MS=int(AS_OF.timestamp()*1000)
API="https://open-api.bingx.com/openApi/swap/v2/quote/klines"

def utc(ms): return dt.datetime.fromtimestamp(ms/1000,dt.timezone.utc).isoformat()

def parse_candle(x):
    if isinstance(x,dict):
        t=int(x.get("time",x.get("timestamp",x.get("t"))))
        o,h,l,c=(float(x["open"]),float(x["high"]),float(x["low"]),float(x["close"]))
        v=float(x.get("volume",0) or 0)
    else:
        t=int(x[0]); o,h,l,c,v=map(float,x[1:6])
    if not all(math.isfinite(z) for z in (o,h,l,c,v)): raise ValueError("nonfinite")
    if min(o,h,l,c)<=0 or v<0 or l>min(o,c) or h<max(o,c) or l>h: raise ValueError("bad OHLCV")
    return {"t":t,"o":o,"h":h,"l":l,"c":c,"v":v}

async def fetch_bingx(session,coin):
    by_time={}; raw_count=invalid=pages=0; cursor=AS_OF_MS
    for _ in range(10):
        params={"symbol":coin+"-USDT","interval":"15m","limit":500,"endTime":cursor}
        payload=None
        for attempt in range(3):
            try:
                async with session.get(API,params=params,timeout=aiohttp.ClientTimeout(total=30)) as r:
                    r.raise_for_status(); payload=await r.json(content_type=None)
                break
            except Exception:
                if attempt==2: raise
                await asyncio.sleep(attempt+1)
        data=(payload or {}).get("data") or []
        if not data: break
        pages+=1; raw_count+=len(data); batch=[]
        for item in data:
            try: batch.append(parse_candle(item))
            except Exception: invalid+=1
        if not batch: break
        before=len(by_time)
        for c in batch: by_time[c["t"]]=c
        earliest=min(c["t"] for c in batch)
        if earliest<=0 or len(by_time)==before: break
        cursor=earliest-1
        if len(by_time)>=TARGET: break
        await asyncio.sleep(0.08)
    candles=sorted(by_time.values(),key=lambda x:x["t"])[-TARGET:]
    return candles,{"coin":coin,"pages":pages,"raw_records":raw_count,
        "unique_valid":len(candles),"duplicates":max(0,raw_count-len(by_time)),"invalid":invalid}

def quality_check(candles):
    closed=[c for c in candles if c["t"]+M15<=AS_OF_MS]
    aligned=[c for c in closed if c["t"]%M15==0]
    seen=set(); unique=[]; dup=0
    for c in aligned:
        if c["t"] in seen: dup+=1; continue
        seen.add(c["t"]); unique.append(c)
    gaps=[]
    for a,b in zip(unique,unique[1:]):
        delta=b["t"]-a["t"]
        if delta!=M15:
            gaps.append({"after":a["t"],"before":b["t"],"missing_bars":max(0,delta//M15-1),"delta_ms":delta})
    return unique,{"raw_bars":len(candles),"closed_bars":len(closed),
        "dropped_incomplete":len(candles)-len(closed),"misaligned_closed":len(closed)-len(aligned),
        "duplicate_timestamps":dup,"gap_count":len(gaps),
        "missing_bars":sum(x["missing_bars"] for x in gaps),"gaps":gaps,
        "first_closed_utc":utc(unique[0]["t"]) if unique else None,
        "last_closed_utc":utc(unique[-1]["t"]) if unique else None}

def hit_fill(direction,sl,tp,c):
    long=direction=="LONG"
    if long:
        if c["o"]<=sl: return "STOP_LOSS_GAP",c["o"]
        if c["o"]>=tp: return "TAKE_PROFIT",tp
        hs,ht=c["l"]<=sl,c["h"]>=tp
    else:
        if c["o"]>=sl: return "STOP_LOSS_GAP",c["o"]
        if c["o"]<=tp: return "TAKE_PROFIT",tp
        hs,ht=c["h"]>=sl,c["l"]<=tp
    if hs: return "STOP_LOSS",sl
    if ht: return "TAKE_PROFIT",tp
    return None,None

def resolve(candles,i,sig,mode,gap_check=False):
    d=sig["direction"]; sign=1 if d=="LONG" else -1; ei=i+1
    if ei>=len(candles): return None,"NO_NEXT_CANDLE"
    if gap_check and candles[ei]["t"]-candles[i]["t"]!=M15: return None,"ENTRY_WINDOW_DATA_GAP"
    if mode=="signal_close":
        entry=float(sig["entry_price"]); sl=float(sig["sl_price"]); tp=float(sig["tp_price"])
    else:
        entry=float(candles[ei]["o"]); sl=float(sig["sl_price"])
        if (d=="LONG" and entry<=sl) or (d=="SHORT" and entry>=sl):
            return None,"ENTRY_GAP_ALREADY_PAST_STOP"
        risk0=abs(entry-sl)
        if risk0<=0: return None,"INVALID_RISK"
        tp=entry+sign*2*risk0
    risk=abs(entry-sl)
    if risk<=0: return None,"INVALID_RISK"
    for j in range(ei,len(candles)):
        c=candles[j]
        if gap_check and j>ei and c["t"]-candles[j-1]["t"]!=M15:
            last=candles[j-1]
            return {"direction":d,"signal_i":i,"entry_i":ei,"entry":entry,"sl":sl,"tp":tp,
                "last_mark":last["c"],"last_mark_i":j-1,
                "unrealized_r":(last["c"]-entry)*sign/risk,"reason":"DATA_GAP"},"UNRESOLVED_DATA_GAP"
        reason,fill=hit_fill(d,sl,tp,c)
        if reason:
            gross=(float(fill)-entry)*sign/risk; fees=FEE*entry/risk
            return {"direction":d,"signal_i":i,"entry_i":ei,"entry":entry,"sl":sl,"tp":tp,
                "exit_i":j,"exit_price":float(fill),"exit_reason":reason,
                "gross_R":gross,"fees_R":fees,"net_R":round(gross-fees,2),
                "holding_bars":j-ei+1},"CLOSED"
    last_i=len(candles)-1; last=candles[last_i]
    return {"direction":d,"signal_i":i,"entry_i":ei,"entry":entry,"sl":sl,"tp":tp,
        "last_mark":last["c"],"last_mark_i":last_i,
        "unrealized_r":(last["c"]-entry)*sign/risk,"reason":"OPEN_AT_SAMPLE_END"},"UNRESOLVED"

def candidate(k,i):
    q=bot.score_at_index(k,i)
    if int(q.get("score",0))<85 or not q.get("ready"): return None
    sig=bot.audit_evaluate(k[i-399:i+1])
    return (sig,int(q["score"])) if sig else None

def replay(k,coin,stage,mode,single=False,gap_check=False):
    trades=[]; opens=[]; skipped=Counter()
    if len(k)<402: return trades,opens,{"too_short":1}
    next_allowed=400
    for i in range(400,len(k)-1):
        if single and i<next_allowed: continue
        if gap_check:
            w=k[i-399:i+1]
            if any(w[z]["t"]-w[z-1]["t"]!=M15 for z in range(1,len(w))): continue
        found=candidate(k,i)
        if not found: continue
        sig,score=found
        result,status=resolve(k,i,sig,mode,gap_check)
        if result is None: skipped[status]+=1; continue
        result.update({"stage":stage,"coin":coin,"score":score,
            "signal_time_utc":utc(k[i]["t"]),"entry_time_utc":utc(k[i+1]["t"]),
            "entry_price":result.get("entry"),"stop_loss":result.get("sl"),"take_profit":result.get("tp")})
        if status=="CLOSED":
            result["exit_time_utc"]=utc(k[result["exit_i"]]["t"]); trades.append(result)
            if single: next_allowed=result["exit_i"]+COOLDOWN
        else:
            result["last_mark_time_utc"]=utc(k[result["last_mark_i"]]["t"]); opens.append(result)
            if single: break
    return trades,opens,dict(skipped)

def baseline(k,coin):
    out=[]
    for t in bot.audit_run_backtest(k):
        reason=t.get("exit_reason","")
        gross=2.0 if reason=="TAKE_PROFIT" else -1.0
        entry=float(t["entry_price"]); risk=abs(entry-float(t["stop_loss"]))
        fees=FEE*entry/risk if risk else 0
        out.append({"stage":"0_original_one_candle","coin":coin,"direction":t["dir"],
            "score":t["score"],"signal_time_utc":utc(t["entry_time"]-M15),
            "entry_time_utc":utc(t["entry_time"]),"entry_price":entry,
            "stop_loss":t["stop_loss"],"take_profit":t["take_profit"],
            "exit_time_utc":utc(t["exit_time"]),"exit_price":t["exit_price"],
            "exit_reason":reason,"gross_R":gross,"fees_R":fees,"net_R":t["r"],"holding_bars":1})
    return out

def stats(rows):
    n=len(rows); wins=sum(x["net_R"]>0 for x in rows)
    gw=sum(max(0,float(x["gross_R"])) for x in rows); gl=abs(sum(min(0,float(x["gross_R"])) for x in rows))
    nw=sum(max(0,float(x["net_R"])) for x in rows); nl=abs(sum(min(0,float(x["net_R"])) for x in rows))
    return {"closed":n,"wins":wins,"wr":100*wins/n if n else 0,
        "pf_gross":gw/gl if gl else None,"pf_net":nw/nl if nl else None,
        "gross_R":sum(float(x["gross_R"]) for x in rows),
        "fees_R":sum(float(x["fees_R"]) for x in rows),
        "net_R":sum(float(x["net_R"]) for x in rows)}

def write_csv(path,rows):
    fields=["stage","coin","direction","score","signal_time_utc","entry_time_utc","entry_price",
        "stop_loss","take_profit","exit_time_utc","exit_price","exit_reason","gross_R","fees_R","net_R","holding_bars"]
    with path.open("w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore"); w.writeheader(); w.writerows(rows)

async def main():
    strategy.apply(vars(bot))
    all_closed=[]; all_open=[]; qrows=[]; per_coin=[]
    async with aiohttp.ClientSession() as session:
        bot._SESSION=session
        for coin in COINS:
            raw,meta=await fetch_bingx(session,coin)
            clean,q=quality_check(raw); meta.update(q); qrows.append(meta)
            b=baseline(raw,coin); all_closed.extend(b)
            per_coin.append({"stage":"0_original_one_candle","coin":coin,**stats(b),"unresolved":0})
            specs=[
                ("1_follow_to_sl_tp",raw,"signal_close",False,False),
                ("2_next_open_fixed_sl_tp_2r",raw,"next_open",False,False),
                ("3_single_position_per_coin",raw,"next_open",True,False),
                ("4_closed_bars_gap_checked",clean,"next_open",True,True)]
            for name,data,mode,single,gap in specs:
                trades,opens,skipped=replay(data,coin,name,mode,single,gap)
                all_closed.extend(trades); all_open.extend([{**x,"stage":name} for x in opens])
                per_coin.append({"stage":name,"coin":coin,**stats(trades),
                    "unresolved":len(opens),"unrealized_R":sum(float(x.get("unrealized_r",0)) for x in opens),
                    "skipped":skipped})
            print(f"FETCH {coin}: {len(raw)} bars; closed={len(clean)}; gaps={q['gap_count']}; missing={q['missing_bars']}")
    stages=["0_original_one_candle","1_follow_to_sl_tp","2_next_open_fixed_sl_tp_2r",
        "3_single_position_per_coin","4_closed_bars_gap_checked"]
    summary=[]
    for stage in stages:
        t=[x for x in all_closed if x["stage"]==stage]; o=[x for x in all_open if x["stage"]==stage]
        summary.append({"stage":stage,**stats(t),"unresolved":len(o),
            "unrealized_R":sum(float(x.get("unrealized_r",0)) for x in o)})
    write_csv(OUT/"v11_audit_closed_trades.csv",all_closed)
    write_csv(OUT/"v11_audit_unresolved.csv",all_open)
    (OUT/"v11_audit_data_quality.json").write_text(json.dumps(qrows,ensure_ascii=False,indent=2))
    (OUT/"v11_audit_coin_summary.json").write_text(json.dumps(per_coin,ensure_ascii=False,indent=2))
    lines=["# CRYPTO DESK v1.1 — cumulative measurement replay","",
        "Source: BingX USDT-SWAP public 15m klines.",
        f"Reconstructed as-of: {AS_OF.isoformat()}; target up to {TARGET} bars per coin.",
        "The original candle snapshot/run timestamp was not persisted; this is a close replay, not a byte-identical archived snapshot.",
        "No database writes. No live code changes. Entry rules, score weights and threshold 85 unchanged.","",
        "| Stage | Closed | Unresolved | WR | PF gross | PF net | Gross R | Net R | Open mark R |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for x in summary:
        fmt=lambda v:"n/a" if v is None else f"{v:.3f}"
        lines.append(f"| {x['stage']} | {x['closed']} | {x['unresolved']} | {x['wr']:.1f}% | {fmt(x['pf_gross'])} | {fmt(x['pf_net'])} | {x['gross_R']:+.2f} | {x['net_R']:+.2f} | {x['unrealized_R']:+.2f} |")
    lines += ["","## Original database reference",
        "78 closed records: 14 TP, 64 SL; WR 17.9%; PF net 0.327; gross −36.00R; net −51.88R.",
        "Raw candles were not persisted, so the exact original API snapshot cannot be proven identical.","",
        "## Data quality","",
        "| Coin | Unique bars | Closed | Dropped incomplete | Gaps | Missing bars | Duplicates |",
        "|---|---:|---:|---:|---:|---:|---:|"]
    for x in qrows:
        lines.append(f"| {x['coin']} | {x['unique_valid']} | {x['closed_bars']} | {x['dropped_incomplete']} | {x['gap_count']} | {x['missing_bars']} | {x['duplicates']} |")
    lines += ["","## Method",
        "- WR counts positive net-R closed trades only.",
        "- PF gross/net use positive divided by absolute negative R before/after modeled 0.12% round-trip costs.",
        "- Unresolved positions are excluded from closed-trade WR/PF and reported separately with end-mark R.",
        "- Stages 1–2 permit overlapping hypothetical entries to isolate each measurement change.",
        "- Stage 3 enforces one position per coin and retains the existing 16-bar post-exit cooldown.",
        "- Stage 4 removes incomplete bars, requires 400 consecutive closed bars to evaluate, and marks a trade unresolved at a data gap.",
        "- Stop is checked before target when both occur in one candle; no 1m data used in this replay."]
    (OUT/"v11_audit_report.md").write_text("\n".join(lines),encoding="utf-8")
    print("\n".join(lines)); print("AUDIT_ARTIFACTS_READY")

if __name__=="__main__": asyncio.run(main())
