""""1H pullback entries with closed-4H coin trend and BTC regime; research only."""
from __future__ import annotations
import argparse, datetime as dt, gzip, json, math
from pathlib import Path
import numpy as np
import pandas as pd

COINS = ('BTC','ETH','SOL','XRP','BNB','DOGE','ADA','AVAX','LINK','SUI','ZEC')
COSTS = (0.0012, 0.0018, 0.0024)
VARIANTS = {
    'A_base': (True, 1.0, 1.5, 2.0),
    'B_no_btc_regime': (False, 1.0, 1.5, 2.0),
    'C_target_1_5R': (True, 1.0, 1.5, 1.5),
    'D_stop_1ATR': (True, 1.0, 1.0, 2.0),
    'E_no_volume': (True, 0.0, 1.5, 2.0),
    'F_target_3R': (True, 1.0, 1.5, 3.0),
}
MAX_HOLD_HOURS = 72
HOUR_MS = 3_600_000
FOUR_H_MS = 4 * HOUR_MS


def _aggregate(candles, interval_ms):
    src_ms = 900_000
    per = interval_ms // src_ms
    grouped = {}
    for row in candles:
        t = int(row['t']); bucket = (t // interval_ms) * interval_ms
        grouped.setdefault(bucket, []).append(row)
    out = []
    for bucket, rows in sorted(grouped.items()):
        rows.sort(key=lambda r: int(r['t']))
        expected = [bucket + j * src_ms for j in range(per)]
        if len(rows) != per or [int(r['t']) for r in rows] != expected: continue
        out.append({'t': bucket, 'o': float(rows[0]['o']), 'h': max(float(r['h']) for r in rows),
                    'l': min(float(r['l']) for r in rows), 'c': float(rows[-1]['c']),
                    'v': sum(float(r['v']) for r in rows)})
    return pd.DataFrame(out).set_index('t').sort_index() if out else pd.DataFrame(columns=['o','h','l','c','v'])


def _funding_r(events, coin, entry_ms, exit_ms, direction):
    return sum(-direction * float(e['rate']) for e in events.get(coin, [])
               if entry_ms < int(e['t']) <= exit_ms)


def _indicators(hourly):
    x = hourly.copy(); x['ema'] = x.c.ewm(span=20, adjust=False).mean()
    prev = x.c.shift(1)
    tr = pd.concat([x.h-x.l, (x.h-prev).abs(), (x.l-prev).abs()], axis=1).max(axis=1)
    x['atr'] = tr.rolling(14, min_periods=14).mean()
    x['atr_m'] = x.atr.rolling(100, min_periods=100).mean()
    x['vol_m'] = x.v.shift(1).rolling(20, min_periods=20).mean()
    return x


def _closed_h4_map(hourly_index, h4):
    if h4.empty: return pd.DataFrame(index=hourly_index, columns=['f','s','e200','c'])
    f=h4.c.ewm(span=20,adjust=False).mean(); s=h4.c.ewm(span=50,adjust=False).mean()
    e200=h4.c.ewm(span=200,adjust=False).mean(); e200.iloc[:200]=np.nan
    h=pd.DataFrame({'f':f,'s':s,'e200':e200,'c':h4.c})
    close_times=h.index.to_numpy(dtype=np.int64)+FOUR_H_MS
    signal_close=hourly_index.to_numpy(dtype=np.int64)+HOUR_MS
    pos=np.searchsorted(close_times,signal_close,side='right')-1
    result=pd.DataFrame(index=hourly_index,columns=['f','s','e200','c'],dtype=float)
    valid=pos>=0
    if valid.any(): result.iloc[np.flatnonzero(valid)]=h.iloc[pos[valid]].to_numpy()
    return result


def prepare(snapshot):
    raw=snapshot['candles']; hourly={c:_aggregate(raw[c],HOUR_MS) for c in COINS if c in raw}
    h4={c:_aggregate(raw[c],FOUR_H_MS) for c in hourly}; prepared={}
    for coin,bars in hourly.items():
        x=_indicators(bars); x=x.join(_closed_h4_map(x.index,h4[coin]).add_prefix('h4_'))
        prepared[coin]=x
    btc=prepared['BTC']; btc_up=btc.h4_c>btc.h4_e200
    return prepared,btc_up


def _candidate_signals(x,btc_up,regime,vmin):
    atr=x.atr.to_numpy(float); close=x.c.to_numpy(float); op=x.o.to_numpy(float)
    ema=x.ema.to_numpy(float); high=x.h.to_numpy(float); low=x.l.to_numpy(float)
    h4_up=(x.h4_f>x.h4_s).to_numpy(); h4_dn=(x.h4_f<x.h4_s).to_numpy()
    btc_series=btc_up.reindex(x.index); btc_known=btc_series.notna().to_numpy()
    btc=np.asarray(btc_series.fillna(False),dtype=bool)
    if regime: h4_up &= btc; h4_dn &= ~btc
    near_long=low<=ema+0.3*atr; near_short=high>=ema-0.3*atr
    volume_ok=(x.v.to_numpy(float)>=vmin*x.vol_m.to_numpy(float)) if vmin else np.ones(len(x),dtype=bool)
    vola=(atr/close>=0.004)&(atr/close<=0.03)&(atr>=0.5*x.atr_m.to_numpy(float))&(atr<=2*x.atr_m.to_numpy(float))
    valid=np.isfinite(atr)&np.isfinite(ema)&np.isfinite(x.atr_m.to_numpy(float))&np.isfinite(x.vol_m.to_numpy(float))
    if regime: valid &= btc_known
    long_=valid&h4_up&near_long&(close>ema)&(close>op)&volume_ok&vola
    short_=valid&h4_dn&near_short&(close<ema)&(close<op)&volume_ok&vola
    return np.where(long_|short_)[0],long_


def simulate_symbol(coin,x,btc_up,funding,params,start_ms,end_ms):
    regime,vmin,stop_atr,rr=params; signals,long_mask=_candidate_signals(x,btc_up,regime,vmin)
    idx=x.index.to_numpy(dtype=np.int64); start_i=int(np.searchsorted(idx,start_ms,'left')); end_i=int(np.searchsorted(idx,end_ms,'left'))
    op=x.o.to_numpy(float); high=x.h.to_numpy(float); low=x.l.to_numpy(float); close=x.c.to_numpy(float); atr=x.atr.to_numpy(float)
    out=[]; next_free=start_i
    for i in signals:
        if i<max(start_i,next_free) or i+1>=end_i: continue
        direction=1 if long_mask[i] else -1; entry=float(op[i+1]); a=float(atr[i])
        if not (math.isfinite(entry) and entry>0 and math.isfinite(a) and a>0): continue
        risk=stop_atr*a; risk_fraction=risk/entry
        if risk_fraction<=0 or risk_fraction>0.1: continue
        stop=entry-direction*risk; take=entry+direction*risk*rr
        exit_price=None; exit_i=None; exit_reason=None; last_i=min(i+MAX_HOLD_HOURS,end_i-1,len(x)-1)
        for j in range(i+1,last_i+1):
            o=float(op[j]); h=float(high[j]); l=float(low[j])
            stop_hit=(l<=stop) if direction==1 else (h>=stop)
            take_hit=(h>=take) if direction==1 else (l<=take)
            if stop_hit:
                exit_price=min(o,stop) if direction==1 else max(o,stop)
                exit_i=j; exit_reason='stop'; break
            if take_hit: exit_price=take; exit_i=j; exit_reason='take'; break
        if exit_price is None:
            if last_i<=i+1 or last_i>=end_i: continue
            exit_i=last_i; exit_price=float(close[last_i]); exit_reason='time'
        entry_ms=int(idx[i+1]); exit_ms=int(idx[exit_i])
        if exit_ms>=end_ms: continue
        funding_ret=_funding_r(funding,coin,entry_ms,exit_ms,direction)
        gross_ret=direction*(exit_price-entry)/entry; gross_r=(gross_ret+funding_ret)/risk_fraction
        out.append({'coin':coin,'signal_time':int(idx[i]),'entry_time':entry_ms,'exit_time':exit_ms,
                    'side':'LONG' if direction==1 else 'SHORT','gross_r':gross_r,'risk_fraction':risk_fraction,
                    'gross_return_pct':gross_ret*100,'funding_pct':funding_ret*100,'exit_reason':exit_reason})
        next_free=exit_i+1
    return out


def stats(trades,label,cost):
    r=np.asarray([float(t['gross_r'])-cost/float(t['risk_fraction']) for t in trades],dtype=float)
    wins=r[r>0]; losses=r[r<0]; pf=float(wins.sum()/abs(losses.sum())) if len(losses) else (float('inf') if len(wins) else 0.0)
    return {'period':label,'trades':int(len(r)),'win_rate_pct':round(float((r>0).mean()*100),2) if len(r) else 0.0,
            'mean_r':round(float(r.mean()),4) if len(r) else 0.0,'total_r':round(float(r.sum()),3),
            'profit_factor':round(pf,3) if math.isfinite(pf) else 'infinity',
            'long_trades':int(sum(t['side']=='LONG' for t in trades)),'short_trades':int(sum(t['side']=='SHORT' for t in trades)),
            'cost_round_trip_pct':round(cost*100,3)}


def run_snapshot(snapshot):
    prepared,btc_up=prepare(snapshot); common_start=max(int(x.index.min()) for x in prepared.values())
    common_end=min(int(x.index.max()) for x in prepared.values())+HOUR_MS
    cut1=common_start+int((common_end-common_start)*0.60); cut2=common_start+int((common_end-common_start)*0.80)
    windows={'train_early':(common_start,common_start+(cut1-common_start)//2),
             'train_late':(common_start+(cut1-common_start)//2,cut1),'validation':(cut1,cut2)}
    funding=snapshot.get('funding',{}); reports={}
    for name,params in VARIANTS.items():
        reports[name]={}
        for period,(a,b) in windows.items():
            trades=[]
            for coin,x in prepared.items(): trades.extend(simulate_symbol(coin,x,btc_up,funding,params,a,b))
            trades.sort(key=lambda t:(t['entry_time'],t['coin'])); cost_results=[]
            for cost in COSTS:
                cost_results.append({'stats':stats(trades,period,cost),
                    'by_coin':{c:stats([t for t in trades if t['coin']==c],period,cost) for c in sorted(prepared)},
                    'by_side':{side:stats([t for t in trades if t['side']==side],period,cost) for side in ('LONG','SHORT')}})
            reports[name][period]={'base_cost':cost_results[0],'cost_stress_018':cost_results[1],'cost_stress_024':cost_results[2]}
    return {'source':'Binance USD-M official three-year M15 klines aggregated to complete H1 and H4 bars; historical funding archive',
        'symbols':sorted(prepared),'common_start_utc':dt.datetime.fromtimestamp(common_start/1000,dt.timezone.utc).isoformat(),
        'common_end_utc':dt.datetime.fromtimestamp(common_end/1000,dt.timezone.utc).isoformat(),
        'strategy':'H1 EMA20 pullback/rejection entry; closed H4 EMA20/50 trend; optional BTC closed-H4 close vs EMA200 regime; ATR/volume/volatility filters; next-H1-open entry; stop-first intrabar exits; 72-hour time stop.',
        'variants':{k:{'btc_regime':v[0],'min_volume_multiple':v[1],'stop_atr':v[2],'target_r':v[3]} for k,v in VARIANTS.items()},
        'costs':'0.12%, 0.18%, 0.24% round-trip notional costs; historical funding cashflows included using prior closed M15 close as mark proxy.',
        'split':'Chronological 60/20/20; train split early/late; final 20% holdout untouched and not scored. Trades must enter and exit inside their assigned window.',
        'execution':'Signals on completed H1 candle; entry at next H1 open. Stops/targets use signal-candle ATR and actual entry price. If stop and target touch in same candle, stop wins. Adverse stop gaps fill at candle open; target gaps fill at target. Max holding 72 H1 bars.',
        'metric_basis':'Per-trade R, summed across coins without shared-equity sizing or concurrent-position limits; PF is sum positive R divided by absolute sum negative R.',
        'holdout_scored':False,'periods':reports,'limitations':['Only 11 large-cap USD-M contracts; no survivorship/universe expansion audit.',
        'Per-trade R is not a portfolio return; concurrent positions, shared equity, capital allocation and correlated exposure are not modeled.',
        'No spread/depth/market-impact/partial-fill model; costs are fixed 0.12%, 0.18%, 0.24% round trip.',
        'Funding settlement uses last fully closed M15 close as mark-price proxy, not exact exchange mark.',
        'No liquidation/margin simulation; no multiple-testing correction.','Research only; no production bot changes.']}


def main():
    p=argparse.ArgumentParser(); p.add_argument('--snapshot',default='binance-three-year-funding-snapshot.json.gz')
    p.add_argument('--output',default='binance-h1-h4-btc-regime.json'); a=p.parse_args()
    with gzip.open(a.snapshot,'rt',encoding='utf-8') as f: snapshot=json.load(f)
    result=run_snapshot(snapshot); Path(a.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    for variant,periods in result['periods'].items():
        print('\\n',variant)
        for period,data in periods.items(): print(period,data['base_cost']['stats'])

if __name__=='__main__': main()
