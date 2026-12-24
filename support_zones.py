"""Causal multi-touch support/resistance zones shared by scoring, execution and charts."""
from __future__ import annotations
from statistics import median

def _atr_proxy(candles, period=14):
    ranges = []
    tail = candles[-period:]
    for i, candle in enumerate(tail):
        prev = tail[i-1]["c"] if i else candle["c"]
        ranges.append(max(candle["h"]-candle["l"], abs(candle["h"]-prev), abs(candle["l"]-prev)))
    return median(ranges) if ranges else 0.0

def analyze_support_resistance(candles, direction=None, lookback=240, pivot_window=2):
    """Confirmed pivots only; cluster repeated reactions into strength-ranked zones."""
    empty = {"supports": [], "resistances": [], "fib": [], "selected": None, "touched": False, "atr": None}
    if not isinstance(candles, (list, tuple)) or len(candles) < pivot_window*2+8:
        return empty
    data = list(candles[-lookback:])
    required = ("o","h","l","c","v")
    if any(not isinstance(c, dict) or any(k not in c for k in required) for c in data):
        return empty
    atr = _atr_proxy(data)
    last = len(data)-1
    pivots = {"support": [], "resistance": []}
    for i in range(pivot_window, len(data)-pivot_window):
        w = data[i-pivot_window:i+pivot_window+1]
        h, l = float(data[i]["h"]), float(data[i]["l"])
        if h >= max(float(x["h"]) for x in w) and (h > max(float(x["h"]) for x in w[:pivot_window]) or h > max(float(x["h"]) for x in w[pivot_window+1:])):
            pivots["resistance"].append((h,i,float(data[i]["v"])))
        if l <= min(float(x["l"]) for x in w) and (l < min(float(x["l"]) for x in w[:pivot_window]) or l < min(float(x["l"]) for x in w[pivot_window+1:])):
            pivots["support"].append((l,i,float(data[i]["v"])))
    price = float(data[-1]["c"])
    band = max(price*0.0015, atr*0.20)
    tolerance = max(price*0.0030, atr*0.40)
    out = {"supports": [], "resistances": [], "fib": [], "selected": None, "touched": False, "atr": atr}
    for side, values in pivots.items():
        values.sort(key=lambda x:x[0])
        groups = []
        for item in values:
            if groups and abs(item[0]-median(x[0] for x in groups[-1])) <= tolerance:
                groups[-1].append(item)
            else:
                groups.append([item])
        zones = []
        for group in groups:
            center = median(x[0] for x in group)
            touches = len(group)
            recency = max(x[1] for x in group)
            age_bonus = max(0, 10-int((last-recency)/max(1,len(data))*10))
            strength = min(100, 30+min(touches,5)*12+age_bonus)
            half = max(band, center*0.0015)
            zones.append({"side":side,"center":center,"lower":center-half,"upper":center+half,
                          "touches":touches,"strength":int(strength),"last_touch":recency,
                          "volume":sum(x[2] for x in group)})
        zones.sort(key=lambda z:(-z["strength"],abs(z["center"]-price)))
        out["supports" if side=="support" else "resistances"] = zones[:6]
    lows, highs = pivots["support"], pivots["resistance"]
    if lows and highs:
        low = max(lows,key=lambda x:x[1]); high = max(highs,key=lambda x:x[1])
        if high[0] > low[0]:
            for ratio in (0.5,0.618,0.786):
                price_level = (high[0]-(high[0]-low[0])*ratio) if low[1] < high[1] else (low[0]+(high[0]-low[0])*ratio)
                out["fib"].append({"ratio":ratio,"price":price_level})
    side = "support" if str(direction).upper()=="LONG" else "resistance"
    zones = out["supports" if side=="support" else "resistances"]
    candle = data[-1]; candidates=[]
    for z in zones:
        touched = (float(candle["l"])<=z["upper"] and float(candle["c"])>z["center"]) if side=="support" else (float(candle["h"])>=z["lower"] and float(candle["c"])<z["center"])
        distance = abs(float(candle["c"])-z["center"])/max(z["center"],1e-12)
        if distance <= 0.008:
            candidates.append((not touched,distance,-z["strength"],z))
    if candidates:
        selected=min(candidates,key=lambda x:(x[0],x[1],x[2]))[3]
        out["selected"]=selected
        out["touched"] = (float(candle["l"])<=selected["upper"] and float(candle["c"])>selected["center"]) if side=="support" else (float(candle["h"])>=selected["lower"] and float(candle["c"])<selected["center"])
    return out
