#!/usr/bin/env python3
"""Read-only valuation of 2026-12-25 EXPIRED live signals from public BingX candles."""
import asyncio, csv, json, os
from datetime import datetime, timezone
import aiohttp

BASE = "https://open-api.bingx.com"
M15 = 900_000
FEE = 0.0012
SIGNALS = [
    (3025,"XRP","LONG",0.8105,0.8049516915978075,0.8215966168043847,"2026-12-25T00:45:02.683Z"),
    (3026,"AVAX","LONG",5.948,5.917023272573039,6.009953454853924,"2026-12-25T01:15:18.473Z"),
    (3027,"AVAX","LONG",5.942,5.9120854821889415,6.001829035622118,"2026-12-25T01:45:13.843Z"),
    (3028,"LINK","LONG",7.91,7.876847322811943,7.976305354376114,"2026-12-25T04:15:05.773Z"),
    (3029,"LINK","LONG",7.902,7.870436105169814,7.965127789660372,"2026-12-25T04:45:20.265Z"),
    (3030,"ETH","LONG",1568.41,1561.6609381225182,1581.908123754964,"2026-12-25T05:15:13.884Z"),
    (3031,"DOGE","LONG",0.05045,0.050223105874508706,0.050903788250982594,"2026-12-25T06:30:07.175Z"),
    (3033,"AVAX","LONG",5.974,5.929908934075746,6.062182131848509,"2026-12-25T07:45:21.779Z"),
    (3034,"LINK","LONG",7.946,7.88319723757061,8.071605524858779,"2026-12-25T08:00:12.273Z"),
    (3035,"DOGE","LONG",0.05058,0.05030013366150793,0.05113973267698415,"2026-12-25T14:15:14.394Z"),
    (3036,"ZEC","LONG",804.17,795.046469736583,822.4170605268337,"2026-12-25T17:00:13.374Z"),
]

def ms(dt):
    return int(datetime.fromisoformat(dt.replace("Z","+00:00")).timestamp()*1000)

def parse_rows(payload):
    raw = payload.get("data") if isinstance(payload,dict) else None
    if isinstance(raw,dict): raw = raw.get("data") or raw.get("list") or []
    out=[]
    for x in raw or []:
        try:
            if isinstance(x,dict):
                t=int(x.get("time",x.get("timestamp",x.get("t"))))
                o,h,l,c=map(float,(x["open"],x["high"],x["low"],x["close"]))
            else:
                t=int(x[0]); o,h,l,c=map(float,x[1:5])
            out.append({"t":t,"o":o,"h":h,"l":l,"c":c})
        except Exception:
            continue
    return sorted({x["t"]:x for x in out}.values(),key=lambda z:z["t"])

async def fetch(session, coin, interval, start, end):
    params={"symbol":f"{coin}-USDT","interval":interval,"startTime":str(start),"endTime":str(end),"limit":"30"}
    async with session.get(BASE+"/openApi/swap/v2/quote/klines",params=params,timeout=aiohttp.ClientTimeout(total=25)) as r:
        body=await r.json(content_type=None)
        if r.status != 200:
            raise RuntimeError(f"HTTP {r.status}: {str(body)[:300]}")
        code=str(body.get("code","0")) if isinstance(body,dict) else "?"
        if code not in ("0","None"):
            raise RuntimeError(f"BingX code={code}: {str(body.get('msg',''))[:300]}")
        return parse_rows(body)

def touch(c,d,sl,tp):
    if d=="LONG": return c["l"]<=sl, c["h"]>=tp
    return c["h"]>=sl, c["l"]<=tp

def valuation(entry,sl,exitp,d):
    risk=abs(entry-sl)
    gross=(exitp-entry)*(1 if d=="LONG" else -1)/risk
    fee=FEE*entry/risk
    return gross,fee,gross-fee

async def main():
    os.makedirs("expired_daily_artifacts",exist_ok=True)
    timeout=aiohttp.ClientTimeout(total=35)
    connector=aiohttp.TCPConnector(limit=5)
    results=[]
    async with aiohttp.ClientSession(timeout=timeout,connector=connector) as session:
        for sid,coin,direction,entry,sl,tp,created in SIGNALS:
            made=ms(created)
            # Never inspect a 15m candle that opened before created_at.
            first=((made+M15-1)//M15)*M15
            end=first+M15
            row={"signal_id":sid,"coin":coin,"direction":direction,"created_at":created,
                 "entry":entry,"stop":sl,"target":tp,"expiry_candle_open_utc":datetime.fromtimestamp(first/1000,timezone.utc).isoformat(),
                 "data_status":"UNKNOWN"}
            try:
                bars=await fetch(session,coin,"15m",first,end)
                bar=next((x for x in bars if x["t"]==first),None)
                if bar is None:
                    row["data_status"]="MISSING_15M_CANDLE"
                    results.append(row); continue
                row.update({"open":bar["o"],"high":bar["h"],"low":bar["l"],"close":bar["c"]})
                hit_sl,hit_tp=touch(bar,direction,sl,tp)
                if hit_sl or hit_tp:
                    exitp=None; reason=None; resolution="15M_TOUCH"
                    if hit_sl and hit_tp:
                        mins=await fetch(session,coin,"1m",first,end)
                        if len(mins)<12:
                            row["data_status"]="INCOMPLETE_M1_FOR_DUAL_HIT"
                            row["m1_count"]=len(mins); results.append(row); continue
                        for m in mins:
                            a,b=touch(m,direction,sl,tp)
                            if a or b:
                                if a and b: reason="STOP_LOSS_SAME_M1_CONSERVATIVE"; exitp=sl
                                else: reason="STOP_LOSS" if a else "TAKE_PROFIT"; exitp=sl if a else tp
                                break
                        if exitp is None:
                            row["data_status"]="M1_DID_NOT_RESOLVE_DUAL_HIT"
                            results.append(row); continue
                        row["m1_count"]=len(mins); resolution="M1_FIRST_TOUCH"
                    else:
                        reason="STOP_LOSS" if hit_sl else "TAKE_PROFIT"
                        exitp=sl if hit_sl else tp
                    gross,fee,net=valuation(entry,sl,exitp,direction)
                    row.update({"classification":reason,"exit_price":exitp,"gross_r":round(gross,6),
                                "fee_r":round(fee,6),"net_r":round(net,6),"resolution":resolution,
                                "data_status":"RESOLVED_TOUCH"})
                else:
                    gross,fee,net=valuation(entry,sl,bar["c"],direction)
                    row.update({"classification":"EXPIRED_MARK_TO_CLOSE","exit_price":bar["c"],
                                "gross_r":round(gross,6),"fee_r":round(fee,6),"net_r":round(net,6),
                                "data_status":"OK"})
            except Exception as e:
                row["data_status"]="API_ERROR"; row["error"]=str(e)[:500]
            results.append(row)
            await asyncio.sleep(0.08)
    # Separate minute-by-minute audit of live signal 3032. Its recorded 15m
    # STOP_LOSS candle opened 8 seconds before created_at; only post-created
    # minute bars are eligible to validate that loss.
    sid,coin,direction,entry,sl,tp,created=(3032,"DOGE","LONG",0.05048,0.05027172331865098,0.050896553362698035,"2026-12-25T07:15:08.064Z")
    made=ms(created)
    first_minute=((made+60_000-1)//60_000)*60_000
    end_15m=((made+M15-1)//M15)*M15
    check={"signal_id":sid,"coin":coin,"direction":direction,"created_at":created,
           "eligible_m1_from_utc":datetime.fromtimestamp(first_minute/1000,timezone.utc).isoformat(),
           "recorded_exit":"STOP_LOSS","recorded_exit_price":sl,"data_status":"UNKNOWN"}
    try:
        async with aiohttp.ClientSession(timeout=timeout) as m1session:
            mins=await fetch(m1session,coin,"1m",first_minute,end_15m-1)
        check["m1_count"]=len(mins)
        first_hit=None
        for m in mins:
            if direction=="LONG":
                if m["o"]<=sl: first_hit=("STOP_LOSS_GAP",m["o"],m["t"])
                elif m["o"]>=tp: first_hit=("TAKE_PROFIT",tp,m["t"])
                elif m["l"]<=sl and m["h"]>=tp: first_hit=("STOP_LOSS_SAME_M1_CONSERVATIVE",sl,m["t"])
                elif m["l"]<=sl: first_hit=("STOP_LOSS",sl,m["t"])
                elif m["h"]>=tp: first_hit=("TAKE_PROFIT",tp,m["t"])
            if first_hit: break
        check["first_post_signal_hit"]=first_hit[0] if first_hit else "NO_POST_SIGNAL_HIT"
        check["first_hit_price"]=first_hit[1] if first_hit else None
        check["first_hit_time_utc"]=datetime.fromtimestamp(first_hit[2]/1000,timezone.utc).isoformat() if first_hit else None
        check["data_status"]="OK" if len(mins)>=12 else "INCOMPLETE_M1"
    except Exception as e:
        check["data_status"]="API_ERROR"; check["error"]=str(e)[:300]
    with open("expired_daily_artifacts/signal_3032_m1_check.json","w",encoding="utf-8") as f:
        json.dump(check,f,ensure_ascii=False,indent=2)

    fields=sorted({k for r in results for k in r})
    with open("expired_daily_artifacts/expired_signals.csv","w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(results)
    resolved=[r for r in results if r.get("net_r") is not None]
    summary={"signals":len(results),"resolved":len(resolved),
             "data_errors":sum(r.get("data_status") not in ("OK","RESOLVED_TOUCH") for r in results),
             "classifications":{},"gross_r":round(sum(r["gross_r"] for r in resolved),6),
             "fees_r":round(sum(r["fee_r"] for r in resolved),6),
             "net_r":round(sum(r["net_r"] for r in resolved),6),
             "average_net_r":round(sum(r["net_r"] for r in resolved)/len(resolved),6) if resolved else None,
             "signals_detail":results,
             "fee_assumption":"0.0012 * entry / abs(entry-stop), same one-sided R cost formula as strategy.py"}
    for r in results:
        k=r.get("classification","UNRESOLVED")
        summary["classifications"][k]=summary["classifications"].get(k,0)+1
    with open("expired_daily_artifacts/summary.json","w",encoding="utf-8") as f: json.dump(summary,f,ensure_ascii=False,indent=2)
    print(json.dumps({k:v for k,v in summary.items() if k!="signals_detail"},ensure_ascii=False,indent=2))
    for r in results:
        print(f'{r["signal_id"]} {r["coin"]} {r.get("classification",r["data_status"])} close={r.get("close")} exit={r.get("exit_price")} netR={r.get("net_r")} status={r["data_status"]}')

if __name__=="__main__":
    asyncio.run(main())
