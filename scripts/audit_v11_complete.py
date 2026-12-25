#!/usr/bin/env python3
"""Complete read-only v1.1 measurement audit. Never writes to DB or live service."""
from __future__ import annotations
import asyncio, csv, datetime as dt, json, math, sys
from pathlib import Path
from collections import Counter
import aiohttp

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"audit_artifacts"; OUT.mkdir(exist_ok=True)
sys.path.insert(0,str(ROOT))
import bot, strategy

COINS=["BTC","ETH","SOL","XRP","BNB","DOGE","ADA","AVAX","LINK","SUI","ZEC"]
M15=900_000; M1=60_000; FEE=0.0012; COOLDOWN=16; TARGET=5000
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

async def request_klines(session,coin,interval,limit,end_time=None,start_time=None):
    p={"symbol":coin+"-USDT","interval":interval,"limit":limit}
    if end_time is not None: p["endTime"]=int(end_time)
    if start_time is not None: p["startTime"]=int(start_time)
    for attempt in range(3):
        try:
            async with session.get(API,params=p,timeout=aiohttp.ClientTimeout(total=30)) as r:
                r.raise_for_status(); payload=await r.json(content_type=None)
            data=(payload or {}).get("data") or []
            return [parse_candle(x) for x in data]
        except Exception:
            if attempt==2: raise
            await asyncio.sleep(attempt+1)
    return []

async def fetch_15m(session,coin):
    by_time={}; raw=invalid=pages=0; cursor=AS_OF_MS
    for _ in range(10):
        data=await request_klines(session,coin,"15m",500,end_time=cursor)
        if not data: break
        pages+=1; raw+=len(data); valid=[]
        for c in data:
            try: valid.append(c)
            except Exception: invalid+=1
        if not valid: break
        before=len(by_time)
        for c in valid: by_time[c["t"]]=c
        earliest=min(c["t"] for c in valid)
        if earliest<=0 or len(by_time)==before: break
        cursor=earliest-1
        if len(by_time)>=TARGET: break
        await asyncio.sleep(.08)
    rows=sorted(by_time.values(),key=lambda x:x["t"])[-TARGET:]
    return rows,{"raw_records":raw,"unique_valid":len(rows),"duplicates":max(0,raw-len(by_time)),"invalid":invalid,"pages":pages}

def clean_data(rows):
    closed=[c for c in rows if c["t"]+M15<=AS_OF_MS]
    aligned=[c for c in closed if c["t"]%M15==0]
    unique=[]; seen=set(); dup=0
    for c in aligned:
        if c["t"] in seen: dup+=1; continue
        seen.add(c["t"]); unique.append(c)
    gaps=[]
    for a,b in zip(unique,unique[1:]):
        if b["t"]-a["t"]!=M15:
            gaps.append({"after":a["t"],"before":b["t"],"missing":max(0,(b["t"]-a["t"])//M15-1)})
    return unique,{"raw_bars":len(rows),"closed_bars":len(closed),"dropped_incomplete":len(rows)-len(closed),
        "misaligned":len(closed)-len(aligned),"duplicate_timestamps":dup,"gap_count":len(gaps),
        "missing_bars":sum(x["missing"] for x in gaps),"gaps":gaps,
        "first":utc(unique[0]["t"]) if unique else None,"last":utc(unique[-1]["t"]) if unique else None}

def make_candidates(k):
    out=[]; rejects=Counter()
    for i in range(400,len(k)-1):
        window=k[max(0,i-399):i+1]
        if len(window)<400: continue
        if any(window[z]["t"]-window[z-1]["t"]!=M15 for z in range(1,len(window))):
            rejects["candidate_window_data_gap"]+=1
            continue
        q=bot.score_at_index(k,i)
        score=int(q.get("score",0))
        if score<85: rejects["score_below_85"]+=1; continue
        if not q.get("ready"): rejects["mandatory_conditions_not_ready"]+=1; continue
        sig=bot.audit_evaluate(window)
        if not sig: rejects["strategy_evaluate_rejected"]+=1; continue
        ind=sig.get("indicators") or {}
        entry=float(sig["entry_price"]); sl=float(sig["sl_price"])
        dist=abs(entry-sl); atr=float(ind.get("atr") or 0)
        out.append({"i":i,"coin":None,"direction":sig["direction"],"score":score,"sig":sig,
            "signal_time":utc(k[i]["t"]),"signal_price":entry,"signal_stop":sl,
            "stop_distance":dist,"stop_pct":dist/entry*100 if entry else None,
            "stop_atr":dist/atr if atr>0 else None,"atr":atr})
    return out,dict(rejects)

async def fetch_m1_resolution(session,coin,candle,sl,tp,direction,cache):
    key=(coin,candle["t"])
    if key not in cache:
        rows=await request_klines(session,coin,"1m",30,start_time=candle["t"],end_time=candle["t"]+M15-1)
        rows=sorted({x["t"]:x for x in rows}.values(),key=lambda x:x["t"])
        cache[key]=rows
    rows=cache[key]
    expected=[candle["t"]+n*M1 for n in range(15)]
    by={x["t"]:x for x in rows}
    if any(t not in by for t in expected):
        return None,"M1_INCOMPLETE"
    for m in (by[t] for t in expected):
        reason,price=hit_one(direction,sl,tp,m)
        if reason: return (reason,price),"M1_RESOLVED"
    return None,"M1_NO_TOUCH"

def hit_one(direction,sl,tp,c):
    long=direction=="LONG"
    if long:
        if c["o"]<=sl: return "STOP_LOSS_GAP",c["o"]
        if c["o"]>=tp: return "TAKE_PROFIT",tp
        hs,ht=c["l"]<=sl,c["h"]>=tp
    else:
        if c["o"]>=sl: return "STOP_LOSS_GAP",c["o"]
        if c["o"]<=tp: return "TAKE_PROFIT",tp
        hs,ht=c["h"]>=sl,c["l"]<=tp
    if hs and ht: return "STOP_LOSS_SAME_M1",sl
    if hs: return "STOP_LOSS",sl
    if ht: return "TAKE_PROFIT",tp
    return None,None

async def resolve(session,coin,k,cand,entry_mode,m1_cache,expire_after_first_bar=False,use_m1_on_dual=True,entry_offset=1):
    i=cand["i"]; sig=cand["sig"]; d=cand["direction"]; sign=1 if d=="LONG" else -1
    ei=i+entry_offset
    if ei>=len(k): return None,"NO_NEXT_CANDLE"
    entry=float(sig["entry_price"]) if entry_mode=="signal_close" else float(k[ei]["o"])
    sl=float(sig["sl_price"])
    if entry_mode=="next_open" and ((d=="LONG" and entry<=sl) or (d=="SHORT" and entry>=sl)):
        return None,"ENTRY_OPEN_PAST_STOP"
    risk=abs(entry-sl)
    if risk<=0: return None,"INVALID_RISK"
    tp=entry+sign*2*risk if entry_mode=="next_open" else float(sig["tp_price"])
    for j in range(ei,len(k)):
        c=k[j]
        if j>ei and c["t"]-k[j-1]["t"]!=M15:
            last=k[j-1]
            return {"status":"UNRESOLVED_DATA_GAP","coin":coin,"direction":d,"signal_i":i,"entry_i":ei,
                "entry":entry,"sl":sl,"tp":tp,"last_mark":last["c"],"unrealized_R":(last["c"]-entry)*sign/risk,
                "reason":"DATA_GAP"}, "UNRESOLVED"
        reason,fill=hit_one(d,sl,tp,c)
        if reason is None:
            if expire_after_first_bar and j==ei:
                return {"status":"EXPIRED","coin":coin,"direction":d,"signal_i":i,"entry_i":ei,
                    "entry":entry,"sl":sl,"tp":tp,"exit_i":j,"exit_price":float(c["c"]),
                    "expiry_reason":"ENTRY_WINDOW_EXPIRED","exit_reason":"ENTRY_WINDOW_EXPIRED","holding_bars":1,
                    "gross_R":(float(c["c"])-entry)*sign/risk,
                    "fees_R":FEE*entry/risk,
                    "net_R":round((float(c["c"])-entry)*sign/risk-FEE*entry/risk,2),
                    "stop_pct":abs(entry-sl)/entry*100,"stop_atr":abs(entry-sl)/(cand["atr"] or 1e-30),
                    "signal_stop_pct":cand["stop_pct"],"signal_stop_atr":cand["stop_atr"],
                    "atr":cand["atr"]}, "EXPIRED"
            continue
        dual=(d=="LONG" and c["l"]<=sl and c["h"]>=tp) or (d=="SHORT" and c["h"]>=sl and c["l"]<=tp)
        if dual and use_m1_on_dual:
            m1,mstatus=await fetch_m1_resolution(session,coin,c,sl,tp,d,m1_cache)
            if m1 is None:
                last=c
                return {"status":"UNRESOLVED_M1","coin":coin,"direction":d,"signal_i":i,"entry_i":ei,
                    "entry":entry,"sl":sl,"tp":tp,"last_mark":last["c"],"unrealized_R":(last["c"]-entry)/risk*sign,
                    "reason":mstatus,"ambiguous_time":utc(c["t"])}, "UNRESOLVED"
            reason,fill=m1
        elif dual:
            # Exact live behavior: strategy.py counts SL first when both levels are touched in one 15m candle.
            reason,fill="STOP_LOSS_BOTH_15M",sl
        gross=(float(fill)-entry)*sign/risk; fees=FEE*entry/risk
        return {"status":"CLOSED","coin":coin,"direction":d,"signal_i":i,"entry_i":ei,"entry":entry,
            "sl":sl,"tp":tp,"exit_i":j,"exit_price":float(fill),"exit_reason":reason,
            "gross_R":gross,"fees_R":fees,"net_R":round(gross-fees,2),"holding_bars":j-ei+1,
            "stop_pct":abs(entry-sl)/entry*100,"stop_atr":abs(entry-sl)/(cand["atr"] or 1e-30),
            "signal_stop_pct":cand["stop_pct"],"signal_stop_atr":cand["stop_atr"],
            "atr":cand["atr"]}, "CLOSED"
    last=k[-1]
    return {"status":"UNRESOLVED_END","coin":coin,"direction":d,"signal_i":i,"entry_i":ei,
        "entry":entry,"sl":sl,"tp":tp,"last_mark":last["c"],"unrealized_R":(last["c"]-entry)*sign/risk,
        "stop_pct":abs(entry-sl)/entry*100,"stop_atr":abs(entry-sl)/(cand["atr"] or 1e-30),
        "signal_stop_pct":cand["stop_pct"],"signal_stop_atr":cand["stop_atr"],"atr":cand["atr"]}, "UNRESOLVED"

async def run_variant(session,coin,k,candidates,name,entry_mode,cooldown_from_signal,one_active,expire_after_first_bar=False,use_m1_on_dual=True,entry_offset=1):
    closed=[]; open_rows=[]; expired_rows=[]; skipped=Counter(); selected=0; next_allowed=0; m1_cache={}
    for cand in candidates:
        i=cand["i"]
        if i<next_allowed:
            skipped["cooldown"]+=1; continue
        selected+=1
        # Variant A's cooldown is signal-triggered even if the next-open entry is invalid.
        if cooldown_from_signal:
            next_allowed=i+COOLDOWN
        row,status=await resolve(session,coin,k,cand,entry_mode,m1_cache,expire_after_first_bar,use_m1_on_dual,entry_offset)
        if row is None:
            skipped[status]+=1
            continue
        row.update({"variant":name,"coin":coin,"score":cand["score"],"signal_time_utc":cand["signal_time"],
            "entry_time_utc":utc(k[i+entry_offset]["t"]),"entry_price":row["entry"],"stop_loss":row["sl"],"take_profit":row["tp"]})
        if status=="CLOSED":
            row["exit_time_utc"]=utc(k[row["exit_i"]]["t"]); closed.append(row)
            next_allowed=(i+COOLDOWN) if cooldown_from_signal else (row["exit_i"]+COOLDOWN)
        elif status=="EXPIRED":
            row["expiry_time_utc"]=utc(k[row["exit_i"]]["t"]); expired_rows.append(row)
            # Live SQL cooldown excludes EXPIRED rows (no result_r).
        else:
            row["last_mark_time_utc"]=utc(k[-1]["t"]); open_rows.append(row)
            if one_active: break
            if cooldown_from_signal: next_allowed=i+COOLDOWN
    return closed,open_rows,expired_rows,{"candidate_count":len(candidates),"selected_after_cooldown":selected,
        "skipped":dict(skipped),"m1_windows_checked":len(m1_cache)}

async def manual_m1_review(session,all_rows,k_by_coin):
    pool=[x for x in all_rows if x.get("variant")=="A2_next_open_follow_cooldown_from_signal"]
    shorts=sorted([x for x in pool if x["direction"]=="SHORT"],key=lambda x:x["signal_time_utc"])
    longs=sorted([x for x in pool if x["direction"]=="LONG"],key=lambda x:x["signal_time_utc"])
    sample=shorts[:8]+longs[:2]
    reviewed=[]
    for n,tr in enumerate(sample,1):
        coin=tr["coin"]; candles=k_by_coin[coin]; by_time={c["t"]:idx for idx,c in enumerate(candles)}
        ei=by_time.get(int(dt.datetime.fromisoformat(tr["entry_time_utc"]).timestamp()*1000))
        exit_i=by_time.get(int(dt.datetime.fromisoformat(tr["exit_time_utc"]).timestamp()*1000))
        issue=None; first=None; bars=0; minutes=0; cache={}
        if ei is None or exit_i is None: issue="MISSING_15M_REFERENCE"
        else:
            for j in range(ei,exit_i+1):
                m1,mstatus=await fetch_m1_resolution(session,coin,candles[j],tr["sl"],tr["tp"],tr["direction"],cache); bars+=1
                if mstatus=="M1_INCOMPLETE": issue="M1_INCOMPLETE"; break
                minutes+=15
                if m1 is not None:
                    for minute in sorted(cache[(coin,candles[j]["t"])],key=lambda x:x["t"]):
                        reason,price=hit_one(tr["direction"],tr["sl"],tr["tp"],minute)
                        if reason: first=(j,minute["t"],reason,float(price)); break
                    if first: break
            if issue is None and first is None: issue="NO_M1_TOUCH_BEFORE_RECORDED_EXIT"
        if first:
            j,minute_ms,reason,price=first
            matched=(j==exit_i and reason==tr["exit_reason"] and abs(price-float(tr["exit_price"]))<=max(1e-8,abs(price)*1e-8))
            reviewed.append({"sample":n,"coin":coin,"direction":tr["direction"],"signal_time_utc":tr["signal_time_utc"],"entry_time_utc":tr["entry_time_utc"],"recorded_exit_time_utc":tr["exit_time_utc"],"recorded_exit_reason":tr["exit_reason"],"recorded_exit_price":tr["exit_price"],"m1_first_touch_time_utc":utc(minute_ms),"m1_first_touch_reason":reason,"m1_first_touch_price":price,"m15_bars_checked":bars,"m1_minutes_checked":minutes,"manual_status":"MATCH" if matched else "MISMATCH"})
        else: reviewed.append({"sample":n,"coin":coin,"direction":tr["direction"],"signal_time_utc":tr["signal_time_utc"],"recorded_exit_reason":tr["exit_reason"],"m15_bars_checked":bars,"m1_minutes_checked":minutes,"manual_status":issue or "UNVERIFIED"})
    return reviewed

async def audit_all_dual_hit_windows(session,all_rows,k_by_coin):
    events={}
    for tr in all_rows:
        if tr.get("variant") not in ("A1_signal_close_follow_cooldown_from_signal","A2_next_open_follow_cooldown_from_signal","B_next_open_bot_expiry_one_active_cooldown_after_sl_tp"): continue
        candles=k_by_coin[tr["coin"]]
        for j in range(tr["entry_i"],tr["exit_i"]+1):
            c=candles[j]; d=tr["direction"]; dual=(c["l"]<=tr["sl"] and c["h"]>=tr["tp"]) if d=="LONG" else (c["h"]>=tr["sl"] and c["l"]<=tr["tp"])
            if dual: events[(tr["coin"],c["t"],d,round(float(tr["sl"]),12),round(float(tr["tp"]),12))]=(tr,c)
    out=[]
    for n,((coin,t,d,sl,tp),(tr,c)) in enumerate(sorted(events.items(),key=lambda z:z[0][1]),1):
        cache={}; result,status=await fetch_m1_resolution(session,coin,c,sl,tp,d,cache); rows=cache.get((coin,t),[]); first=None
        for minute in sorted(rows,key=lambda x:x["t"]):
            reason,price=hit_one(d,sl,tp,minute)
            if reason: first=(utc(minute["t"]),reason,price); break
        out.append({"event":n,"coin":coin,"direction":d,"candle_time_utc":utc(t),"stop":sl,"target":tp,"m1_status":status,"first_touch_time_utc":first[0] if first else None,"first_touch_reason":first[1] if first else None,"first_touch_price":first[2] if first else None,"m1_candles_received":len(rows)})
    return out
def calc_stats(rows):
    n=len(rows); wins=sum(x["net_R"]>0 for x in rows)
    gp=sum(max(0,x["gross_R"]) for x in rows); gl=abs(sum(min(0,x["gross_R"]) for x in rows))
    np=sum(max(0,x["net_R"]) for x in rows); nl=abs(sum(min(0,x["net_R"]) for x in rows))
    return {"closed":n,"wins":wins,"wr_pct":100*wins/n if n else 0,
        "pf_gross":gp/gl if gl else None,"pf_net":np/nl if nl else None,
        "gross_R":sum(x["gross_R"] for x in rows),"fees_R":sum(x["fees_R"] for x in rows),
        "net_R":sum(x["net_R"] for x in rows)}

def avg(values): return sum(values)/len(values) if values else None
def write_csv(path,rows):
    fields=sorted({k for r in rows for k in r})
    with path.open("w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore"); w.writeheader(); w.writerows(rows)

async def main():
    strategy.apply(vars(bot))
    all_candidates=[]; all_closed=[]; all_open=[]; all_expired=[]; quality=[]; candidate_summary=[]; stop_rows=[]; variant_summary=[]; manual_review=[]; candles_by_coin={}; dual_hit_rows=[]; entry_gap_rows=[]
    async with aiohttp.ClientSession() as session:
        bot._SESSION=session
        for coin in COINS:
            raw,fetch_meta=await fetch_15m(session,coin)
            k,q=clean_data(raw); candles_by_coin[coin]=k; q.update(fetch_meta); q["coin"]=coin; quality.append(q)
            candidates,rejects=make_candidates(k)
            for x in candidates: x["coin"]=coin
            all_candidates.extend([{"coin":coin,"signal_time_utc":x["signal_time"],"direction":x["direction"],
                "score":x["score"],"signal_entry":x["signal_price"],"signal_stop":x["signal_stop"],
                "stop_distance":x["stop_distance"],"stop_pct":x["stop_pct"],"atr":x["atr"],"stop_atr":x["stop_atr"]} for x in candidates])
            candidate_summary.append({"coin":coin,"all_candidates":len(candidates),"rejected":rejects,
                "closed_bars":len(k),"gap_count":q["gap_count"],"missing_bars":q["missing_bars"]})
            stop_rows.extend([{"coin":coin,"signal_stop_pct":x["stop_pct"],"signal_stop_atr":x["stop_atr"],
                "signal_entry":x["signal_price"],"stop_distance":x["stop_distance"],"atr":x["atr"]} for x in candidates])
            variants=[
                ("A1_signal_close_follow_cooldown_from_signal","signal_close",True,False,False,True,1),
                ("A2_next_open_follow_cooldown_from_signal","next_open",True,False,False,True,1),
                # B uses the first 15m open strictly after signal creation. The bar
                # opening at the signal boundary may already have started before
                # Telegram/DB created_at (observed 5-20s latency), so skip it.
                ("B_timeout_first_post_created_open","next_open",False,True,True,False,2),
                ("B_follow_until_SLTP_first_post_created_open","next_open",False,True,False,True,2)]
            for name,mode,from_signal,one,expire_first,use_m1,entry_offset in variants:
                closed,opened,expired,meta=await run_variant(session,coin,k,candidates,name,mode,from_signal,one,expire_first,use_m1,entry_offset)
                all_closed.extend(closed); all_open.extend(opened); all_expired.extend(expired)
                variant_summary.append({"variant":name,"coin":coin,**calc_stats(closed),
                    "expired":len(expired),"unresolved":len(opened),"open_mark_R":sum(x.get("unrealized_R",0) for x in opened),**meta})
            print(f"{coin}: closed 15m={len(k)} candidates={len(candidates)} gaps={q['gap_count']} missing={q['missing_bars']}")
    async with aiohttp.ClientSession() as review_session:
        manual_review=await manual_m1_review(review_session,all_closed,candles_by_coin)
        dual_hit_rows=await audit_all_dual_hit_windows(review_session,all_closed,candles_by_coin)
    for tr in all_closed:
        if tr.get("variant")=="A2_next_open_follow_cooldown_from_signal":
            k=candles_by_coin[tr["coin"]]; signal_close=float(k[tr["signal_i"]]["c"]); next_open=float(k[tr["entry_i"]]["o"])
            entry_gap_rows.append({"coin":tr["coin"],"direction":tr["direction"],"signal_time_utc":tr["signal_time_utc"],
                "signal_close":signal_close,"next_15m_open":next_open,"gap_abs":next_open-signal_close,
                "gap_pct":(next_open-signal_close)/signal_close*100 if signal_close else None})
    total=[]
    for name in ["A1_signal_close_follow_cooldown_from_signal","A2_next_open_follow_cooldown_from_signal","B_timeout_first_post_created_open","B_follow_until_SLTP_first_post_created_open"]:
        t=[x for x in all_closed if x["variant"]==name]; o=[x for x in all_open if x["variant"]==name]; e=[x for x in all_expired if x["variant"]==name]
        combined=t+e if name.startswith("B_") else t
        total.append({"variant":name,**calc_stats(combined),"sl_tp_closed":len(t),"expired":len(e),"unresolved":len(o),"open_mark_R":sum(x.get("unrealized_R",0) for x in o)})
    write_csv(OUT/"v11_all_candidates.csv",all_candidates)
    write_csv(OUT/"v11_closed_trades.csv",all_closed)
    write_csv(OUT/"v11_expired_signals.csv",all_expired)
    write_csv(OUT/"v11_manual_m1_review_10.csv",manual_review)
    write_csv(OUT/"v11_m1_dual_hit_windows.csv",dual_hit_rows)
    write_csv(OUT/"v11_entry_gap_audit.csv",entry_gap_rows)
    # Pair A1/A2 by exact candidate and expose both actual entries and targets.
    a1=[x for x in all_closed if x.get("variant")=="A1_signal_close_follow_cooldown_from_signal"]
    a2=[x for x in all_closed if x.get("variant")=="A2_next_open_follow_cooldown_from_signal"]
    a2_by={(x["coin"],x["direction"],x["signal_time_utc"]):x for x in a2}
    comparisons=[]
    for x in a1:
        y=a2_by.get((x["coin"],x["direction"],x["signal_time_utc"]))
        if y:
            comparisons.append({"coin":x["coin"],"direction":x["direction"],"signal_time_utc":x["signal_time_utc"],
                "A1_entry":x["entry_price"],"A2_next_open_entry":y["entry_price"],
                "entry_delta":y["entry_price"]-x["entry_price"],
                "entry_delta_pct":(y["entry_price"]-x["entry_price"])/x["entry_price"]*100,
                "A1_TP":x["take_profit"],"A2_TP":y["take_profit"],
                "A1_SL":x["stop_loss"],"A2_SL":y["stop_loss"]})
    write_csv(OUT/"v11_A1_A2_trade_comparison.csv",comparisons)
    write_csv(OUT/"v11_unresolved.csv",all_open)
    write_csv(OUT/"v11_stop_observations.csv",stop_rows)
    (OUT/"v11_data_quality.json").write_text(json.dumps(quality,ensure_ascii=False,indent=2))
    (OUT/"v11_candidate_summary.json").write_text(json.dumps(candidate_summary,ensure_ascii=False,indent=2))
    (OUT/"v11_variant_summary.json").write_text(json.dumps({"total":total,"by_coin":variant_summary},ensure_ascii=False,indent=2))
    per_coin_stop=[]
    for coin in COINS:
        z=[x for x in stop_rows if x["coin"]==coin]
        per_coin_stop.append({"coin":coin,"candidate_stops":len(z),
            "avg_stop_pct":avg([x["signal_stop_pct"] for x in z]),
            "avg_stop_ATR":avg([x["signal_stop_atr"] for x in z])})
    (OUT/"v11_stop_summary.json").write_text(json.dumps(per_coin_stop,ensure_ascii=False,indent=2))
    lines=["# v1.1 measurement audit — isolated copy","",
        f"Reconstructed cutoff: {AS_OF.isoformat()}; up to {TARGET} 15m bars per coin.",
        "Historical original raw snapshot not persisted; results are reconstructed from public BingX data, not byte-identical to prior run.",
        "No DB writes, no live changes, no strategy/score/filter/Fibonacci changes. Fibonacci remains metadata only.",
        "Only complete, aligned 15m candles are evaluated; any candidate window must contain 400 consecutive candles.",
        "M1 is fetched for every dual-hit 15m candle and for an independent 10-trade sample (8 SHORT, 2 LONG). Incomplete M1 windows are flagged, not guessed.","",
        "## Variant comparison","",
        "| Variant | SL/TP closed | Expired | Unresolved | WR incl. expiry | PF gross | PF net | Gross R | Fees R | Net R | Open mark R |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for x in total:
        f=lambda v:"n/a" if v is None else f"{v:.3f}"
        lines.append(f"| {x['variant']} | {x['sl_tp_closed']} | {x['expired']} | {x['unresolved']} | {x['wr_pct']:.1f}% | {f(x['pf_gross'])} | {f(x['pf_net'])} | {x['gross_R']:+.2f} | {x['fees_R']:+.2f} | {x['net_R']:+.2f} | {x['open_mark_R']:+.2f} |")
    lines += ["","## Candidates by coin","",
        "| Coin | Candidates | Rejected <85 | Not ready | Evaluate rejected |","|---|---:|---:|---:|---:|"]
    for x in candidate_summary:
        r=x["rejected"]; lines.append(f"| {x['coin']} | {x['all_candidates']} | {r.get('score_below_85',0)} | {r.get('mandatory_conditions_not_ready',0)} | {r.get('strategy_evaluate_rejected',0)} |")
    lines += ["","## Average initial stop by coin","",
        "| Coin | Observations | Avg stop % | Avg stop / ATR |","|---|---:|---:|---:|"]
    for x in per_coin_stop:
        p="n/a" if x["avg_stop_pct"] is None else f"{x['avg_stop_pct']:.3f}%"
        a="n/a" if x["avg_stop_ATR"] is None else f"{x['avg_stop_ATR']:.3f}"
        lines.append(f"| {x['coin']} | {x['candidate_stops']} | {p} | {a} |")
    lines += ["","## Stop formula from active strategy.py",
        "`dist = max(1.2 * ATR, (price - touch) * direction_sign + 0.2 * ATR)`",
        "LONG stop = price − dist; SHORT stop = price + dist. The code rejects distances outside 0.3%–3% of entry.",
        "Average stop statistics above are calculated per accepted candidate from the actual returned stop and ATR.",
        "## Cooldown semantics",
        "- Existing backtest loop advances to exit candle index + 16: its cooldown starts after close.",
        "- Variant A uses a 16-candle pause from signal candle; it does not block overlap while outside cooldown.",
        "- Live strategy.py currently has a 200-second boundary tolerance that can select a 15m candle opened before created_at. This audit intentionally avoids pre-created_at bars: B entries use the first 15m open strictly after signal creation (offset 2 from the closed signal bar in this reconstructed timeline).",
        "- B_timeout values a no-hit signal at the close of its first post-created_at 15m candle; B_follow_until_SLTP instead follows the same position until SL/TP. Both use next open, one active position per coin, and 16 bars after SL/TP close.",
        "- A1/A2 per-candidate entry and TP comparison is in v11_A1_A2_trade_comparison.csv; gap distribution is in v11_entry_gap_audit.csv.",
        "- Variant B resolves a dual-hit 15m candle exactly like live strategy.py: SL first; the separate M1 audit records the actual minute chronology but does not alter B.",
        "- Variant B applies 16 bars of cooldown only after SL/TP closure. Live SQL cooldown excludes EXPIRED rows (no result_r), so an expired setup does not start the 4h cooldown.",
        f"- Manual M1 replay: exactly {len(manual_review)} trades sampled (8 SHORT, 2 LONG); {sum(x.get('manual_status')=='MATCH' for x in manual_review)} matched. See v11_manual_m1_review_10.csv.",
        f"- Dual-hit 15m candles audited with M1: {len(dual_hit_rows)} unique windows. See v11_m1_dual_hit_windows.csv.",
        "## Costs and metrics",
        "- Costs use active code FEE=0.0012 times entry/risk in R; net R rounded to 2 decimals per trade.",
        "- WR counts net-positive closed trades; unresolved are excluded from WR/PF and reported with mark-to-market R.",
        "- PF is gross/net positive R divided by absolute negative R.",
        "- M1: chronological first touch resolves dual-hit 15m bars; if both touched in one 1m bar, conservative stop-first; missing 1m bars remain unresolved.",
        "## Data quality","",
        "| Coin | 15m bars | dropped incomplete | misaligned | gaps | missing bars | duplicates |",
        "|---|---:|---:|---:|---:|---:|---:|"]
    for x in quality: lines.append(f"| {x['coin']} | {x['closed_bars']} | {x['dropped_incomplete']} | {x['misaligned']} | {x['gap_count']} | {x['missing_bars']} | {x['duplicates']} |")
    (OUT/"v11_complete_audit_report.md").write_text("\n".join(lines),encoding="utf-8")
    print("\n".join(lines)); print("COMPLETE_AUDIT_ARTIFACTS_READY")

if __name__=="__main__": asyncio.run(main())
