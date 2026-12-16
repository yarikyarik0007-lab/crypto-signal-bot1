"""Слой оценки качества сетапа. Не меняет торговые правила и не является вероятностью прибыли."""
from __future__ import annotations

import math

# Веса можно менять после проверки статистики, но сумма должна оставаться 100.
SCORE_WEIGHTS = {
    "trend": 25,
    "level": 20,
    "volume": 15,
    "rsi": 10,
    "macd": 10,
    "poc": 10,
    "atr": 10,
}
SCORE_THRESHOLDS = {
    "watch": 30,
    "interest": 50,
    "wait": 70,
}
VOLUME_MULTIPLIER = 1.2
LEVEL_NEAR_PCT = 0.008       # расстояние до зоны для статуса INTEREST_ZONE
LEVEL_TOUCH_PCT = 0.004      # совпадает с фильтром evaluate()
FEE_RATE_ROUND_TRIP = 0.0012 # соответствует FEE в strategy.py


def _finite(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _ema(values, period):
    if len(values) < period:
        return None
    result = sum(values[:period]) / period
    alpha = 2.0 / (period + 1)
    for value in values[period:]:
        result += (value - result) * alpha
    return result


def _empty_items():
    labels = [
        ("trend", "Тренд 1ч"),
        ("level", "Цена у уровня"),
        ("volume", "Объём ≥ 1,2× среднего"),
        ("rsi", "RSI в рабочей зоне"),
        ("macd", "MACD-гистограмма движется в сторону"),
        ("poc", "Уровень рядом с POC"),
        ("atr", "Стоп в допустимом диапазоне"),
    ]
    return [
        {"key": key, "title": title, "points": SCORE_WEIGHTS[key],
         "passed": False, "detail": "нет данных"}
        for key, title in labels
    ]


def score_coin(k15, *, ema_last=None, rsi_fn=None, macd_fn=None, atr_fn=None):
    """Оценивает только переданные закрытые свечи; будущие данные не запрашивает."""
    items = _empty_items()
    result = {
        "score": 0, "direction": None, "status": "NONE",
        "items": items, "near_level": False, "level": None,
        "trend": None, "ready": False,
    }
    if not isinstance(k15, (list, tuple)) or len(k15) < 400:
        result["reason"] = "нужно не менее 400 закрытых свечей"
        return result
    if not all(isinstance(c, dict) and all(_finite(c.get(x)) for x in ("t", "o", "h", "l", "c", "v"))
               for c in k15[-400:]):
        result["reason"] = "некорректные свечи"
        return result

    # Используем тот же способ сборки завершённых часовых свечей, что и evaluate().
    grouped = {}
    for candle in k15[-400:]:
        grouped.setdefault(int(candle["t"]) // 3_600_000, []).append(candle)
    h1 = [part[-1]["c"] for part in grouped.values() if len(part) == 4]
    if len(h1) < 50:
        result["reason"] = "недостаточно часовой истории"
        return result

    ema_fn = ema_last or _ema
    fast = ema_fn(h1, 20)
    slow = ema_fn(h1, 50)
    last_h1 = h1[-1]
    if not (_finite(fast) and _finite(slow)):
        result["reason"] = "не удалось рассчитать EMA"
        return result
    if fast > slow and last_h1 > slow:
        direction, sign, trend = "LONG", 1, "TREND_UP"
    elif fast < slow and last_h1 < slow:
        direction, sign, trend = "SHORT", -1, "TREND_DOWN"
    else:
        result.update(reason="часовой тренд не определён", trend="RANGE")
        return result

    result.update(direction=direction, trend=trend)
    passed = {}

    def mark(key, ok, detail):
        passed[key] = bool(ok)
        for item in items:
            if item["key"] == key:
                item.update(passed=bool(ok), detail=str(detail))
                break

    mark("trend", True, trend)

    s = k15[-1]
    prev = k15[-61:-3]
    if len(prev) != 58:
        result["reason"] = "недостаточно свечей для уровней"
        return result

    avg_volume = sum(float(c["v"]) for c in k15[-21:-1]) / 20
    volume_ok = avg_volume > 0 and float(s["v"]) >= avg_volume * VOLUME_MULTIPLIER
    mark("volume", volume_ok, f"{float(s['v']) / avg_volume:.2f}×" if avg_volume > 0 else "средний объём недоступен")

    high_idx = max(range(len(prev)), key=lambda i: prev[i]["h"])
    low_idx = min(range(len(prev)), key=lambda i: prev[i]["l"])
    top, bottom = float(prev[high_idx]["h"]), float(prev[low_idx]["l"])
    levels = []
    for i in range(2, len(prev) - 2):
        segment = prev[i-2:i+3]
        if prev[i]["h"] == max(c["h"] for c in segment):
            levels.append(float(prev[i]["h"]))
        if prev[i]["l"] == min(c["l"] for c in segment):
            levels.append(float(prev[i]["l"]))
    if (sign == 1 and low_idx < high_idx) or (sign == -1 and high_idx < low_idx):
        base = top if sign == 1 else bottom
        levels.extend(base - sign * (top - bottom) * ratio for ratio in (0.5, 0.618))

    touch = float(s["l"] if sign == 1 else s["h"])
    close = float(s["c"])
    near = []
    hit = []
    for level in levels:
        if level <= 0:
            continue
        distance = abs(touch - level) / level
        if distance <= LEVEL_NEAR_PCT:
            near.append((distance, level))
        if ((touch - level) * sign <= level * 0.002
                and (close - level) * sign > 0
                and abs(touch - level) <= level * LEVEL_TOUCH_PCT):
            hit.append(level)
    result["near_level"] = bool(near)
    selected = min(hit, key=lambda x: abs(touch - x)) if hit else (
        min(near, key=lambda x: x[0])[1] if near else None
    )
    result["level"] = selected
    mark("level", bool(hit), f"уровень {selected:.8g}" if selected else ("рядом нет" if not near else "рядом, но касание не подтверждено"))

    closes = [float(c["c"]) for c in k15[-200:]]
    rsi_value = rsi_fn(closes) if rsi_fn else None
    rsi_ok = (_finite(rsi_value) and (45 <= float(rsi_value) <= 68 if sign == 1 else 32 <= float(rsi_value) <= 55))
    mark("rsi", rsi_ok, f"RSI {rsi_value}" if _finite(rsi_value) else "нет данных")

    macd_now = macd_fn(closes) if macd_fn else None
    macd_prev = macd_fn(closes[:-1]) if macd_fn else None
    macd_ok = bool(macd_now and macd_prev and _finite(macd_now.get("hist"))
                   and _finite(macd_prev.get("hist"))
                   and (float(macd_now["hist"]) - float(macd_prev["hist"])) * sign > 0)
    mark("macd", macd_ok, "импульс в сторону сделки" if macd_ok else "нет подтверждения")

    poc_ok = False
    poc = None
    window = k15[-100:]
    lows = min(float(c["l"]) for c in window)
    highs = max(float(c["h"]) for c in window)
    step = (highs - lows) / 40 if highs > lows else 1.0
    volume_profile = {}
    for candle in window:
        bucket = int((float(candle["c"]) - lows) / step)
        volume_profile[bucket] = volume_profile.get(bucket, 0.0) + float(candle["v"])
    if volume_profile:
        poc = lows + (max(volume_profile, key=volume_profile.get) + 0.5) * step
    if hit and selected is not None and poc is not None:
        poc_ok = abs(poc - selected) <= selected * 0.005
    mark("poc", poc_ok, f"POC {poc:.8g}" if poc is not None else "нет данных")

    atr_value = atr_fn(k15[-100:]) if atr_fn else None
    price = float(s["c"])
    stop_distance = None
    if _finite(atr_value) and float(atr_value) > 0 and hit and selected is not None:
        stop_distance = max(
            1.2 * float(atr_value),
            (price - touch) * sign + 0.2 * float(atr_value),
        )
    min_stop_pct = max(0.003, 3.0 * FEE_RATE_ROUND_TRIP)
    atr_ok = bool(stop_distance is not None and price > 0
                  and min_stop_pct <= stop_distance / price <= 0.03)
    mark("atr", atr_ok, f"стоп {stop_distance / price * 100:.2f}%" if stop_distance and price > 0 else "нет данных")

    score = sum(SCORE_WEIGHTS[key] for key, ok in passed.items() if ok)
    result["score"] = max(0, min(100, int(score)))
    result["ready"] = bool(hit and volume_ok and trend and atr_ok)
    if not trend or result["score"] < SCORE_THRESHOLDS["watch"]:
        status = "NONE"
    elif result["score"] < SCORE_THRESHOLDS["interest"]:
        status = "WATCH"
    elif result["score"] < SCORE_THRESHOLDS["wait"]:
        status = "INTEREST_ZONE" if result["near_level"] else "WATCH"
    else:
        status = "WAIT"
    result["status"] = status
    return result


def apply(g):
    """Подключает оценку и безопасные представления, не меняя evaluator."""
    ema = g.get("_ema_last")
    rsi = g.get("compute_rsi")
    macd = g.get("compute_macd")
    atr = g.get("compute_atr")

    def scorer(k15):
        return score_coin(k15, ema_last=ema, rsi_fn=rsi, macd_fn=macd, atr_fn=atr)

    g["score_coin"] = scorer
    g["SCORE_WEIGHTS"] = dict(SCORE_WEIGHTS)
    g["SCORE_THRESHOLDS"] = dict(SCORE_THRESHOLDS)

    original_fetch_coin = g.get("fetch_coin_data")
    if original_fetch_coin:
        async def fetch_coin_with_score(coin):
            fresh = await original_fetch_coin(coin)
            previous = g.get("_MARKET_CACHE", {}).get(coin, {})
            for key in ("score", "direction", "score_items", "near_level", "level",
                        "trend_15m", "active_signal", "signal_entry", "signal_sl", "signal_tp"):
                if key in previous:
                    fresh[key] = previous[key]
            fresh["status"] = previous.get("status", fresh.get("status", "NONE"))
            return fresh
        g["fetch_coin_data"] = fetch_coin_with_score

    original_refresh = g.get("refresh_all_market_data")
    if original_refresh:
        async def refresh_preserving_score():
            old = {coin: dict(state) for coin, state in g.get("_MARKET_CACHE", {}).items()}
            await original_refresh()
            for coin, state in g.get("_MARKET_CACHE", {}).items():
                previous = old.get(coin, {})
                for key in ("score", "direction", "score_items", "near_level", "level",
                            "trend_15m", "active_signal", "signal_entry", "signal_sl", "signal_tp"):
                    if key in previous:
                        state[key] = previous[key]
                if previous.get("status") in ("LONG", "SHORT"):
                    state["status"] = previous["status"]
        g["refresh_all_market_data"] = refresh_preserving_score

    original_menu = g.get("render_main_menu")
    if original_menu:
        def render_menu(states):
            groups = [
                ("🔥 Активные", ("LONG", "SHORT")),
                ("🟡 Ожидание", ("WAIT",)),
                ("🔵 Зона интереса", ("INTEREST_ZONE",)),
                ("👀 Наблюдение", ("WATCH",)),
                ("⚪ Нет условий", ("NONE",)),
            ]
            lines = ["🤖 <b>Crypto Signals</b>",
                     "📊 Балл — совпадение условий, не вероятность прибыли.", ""]
            for title, statuses in groups:
                lines.append(f"<b>{title}</b>")
                coins = []
                for coin in g["COINS"]:
                    state = states.get(coin, {})
                    if state.get("status", "NONE") not in statuses:
                        continue
                    emoji = g["STATUS_EMOJI"].get(state.get("status"), "⚪")
                    score_value = int(state.get("score") or 0)
                    coins.append(f"{emoji} {coin} {score_value}")
                lines.append(" · ".join(coins) if coins else "—")
                lines.append("")
            lines.extend(["Выберите монету 👇", "Расшифровка цветов — в «Памятке»."])
            return "\n".join(lines)[:3900]
        g["render_main_menu"] = render_menu

    original_keyboard = g.get("main_menu_keyboard")
    if original_keyboard:
        def scored_keyboard(states):
            builder = g["InlineKeyboardBuilder"]()
            for coin in g["COINS"]:
                state = states.get(coin, {})
                status = state.get("status", "NONE")
                emoji = g["STATUS_EMOJI"].get(status, "⚪")
                score_value = int(state.get("score") or 0)
                style = g.get("STATUS_BUTTON_STYLE", {}).get(status)
                builder.button(text=f"{emoji} {coin} {score_value}", callback_data=f"coin:{coin}", style=style)
            builder.adjust(3)
            builder.row(
                g["InlineKeyboardButton"](text="🔄 Обновить", callback_data="refresh", style="primary"),
                g["InlineKeyboardButton"](text="ℹ️ Памятка", callback_data="legend", style="primary"),
            )
            builder.row(
                g["InlineKeyboardButton"](text="📰 Новости", callback_data="news", style="primary"),
                g["InlineKeyboardButton"](text="📊 Статистика", callback_data="stats", style="primary"),
            )
            builder.row(g["InlineKeyboardButton"](text="🧪 Бэктест по всем монетам", callback_data="backtest_all", style="primary"))
            return builder.as_markup()
        g["main_menu_keyboard"] = scored_keyboard

    original_card = g.get("render_coin_card")
    if original_card:
        def render_card(state):
            status = state.get("status", "NONE")
            emoji = g["STATUS_EMOJI"].get(status, "⚪")
            score_value = int(state.get("score") or 0)
            direction = state.get("direction") or "не определено"
            lines = [
                f"🪙 <b>{state.get('coin', '?')}</b> · {emoji} <b>{status}</b>",
                f"Оценка условий: <b>{score_value}/100</b>",
                f"Направление: <b>{direction}</b>",
                "",
            ]
            for item in state.get("score_items", []):
                mark_icon = "✅" if item.get("passed") else "❌"
                lines.append(f"{mark_icon} {item.get('title')}: {item.get('points')} б. — {item.get('detail', '')}")
            active = state.get("active_signal")
            if active:
                lines.extend([
                    "",
                    "📍 <b>Активный сигнал сохранён в базе</b>",
                    f"Вход: <code>{float(state['signal_entry']):.8g}</code>",
                    f"Стоп: <code>{float(state['signal_sl']):.8g}</code>",
                    f"Тейк: <code>{float(state['signal_tp']):.8g}</code>",
                ])
            price = state.get("price")
            if price is not None:
                lines.extend(["", f"Цена: <code>{float(price):.8g}</code>"])
            lines.append("")
            lines.append("Балл отражает совпадение технических условий и не является вероятностью прибыли.")
            return "\n".join(lines)[:3900]
        g["render_coin_card"] = render_card

    original_legend = g.get("render_legend")
    if original_legend:
        def render_legend():
            return "\n".join([
                "ℹ️ <b>Памятка по баллам и статусам</b>",
                "",
                "🟢 <b>LONG</b> — сигнал сохранён в базе.",
                "🔴 <b>SHORT</b> — сигнал сохранён в базе.",
                "🟡 <b>WAIT</b> — 70–100 баллов, ждём полного сигнала.",
                "🔵 <b>INTEREST_ZONE</b> — 50–69 баллов и цена рядом с уровнем.",
                "👀 <b>WATCH</b> — 30–49 баллов, тренд есть, сетап не у уровня.",
                "⚪ <b>NONE</b> — меньше 30 баллов или нет часового тренда.",
                "",
                "<b>Из чего складывается оценка (100 баллов)</b>",
                "Тренд 1ч — 25 · цена у уровня — 20 · объём — 15.",
                "RSI — 10 · MACD — 10 · POC — 10 · ATR/стоп — 10.",
                "",
                "Балл — это сумма совпавших условий, а не вероятность выигрыша.",
                "Статус LONG/SHORT появляется только после сохранения сигнала в PostgreSQL.",
            ])
        g["render_legend"] = render_legend

    # PostgreSQL migration and score persistence are lazy and non-blocking for bot startup.
    original_save = g.get("save_live_signal")
    if original_save:
        async def save_with_score(sig, source="live"):
            signal_id = await original_save(sig, source=source)
            if signal_id > 0 and source == "live" and g.get("_DB_POOL") is not None:
                try:
                    score_value = max(0, min(100, int(sig.get("score", 0))))
                    async with g["_DB_POOL"].acquire() as conn:
                        async with conn.transaction():
                            await conn.execute("UPDATE signals SET score = $1 WHERE id = $2", score_value, signal_id)
                            await conn.execute(
                                """UPDATE outbox
                                   SET payload = payload || jsonb_build_object('score', $1::int)
                                   WHERE signal_id = $2 AND kind = 'telegram_channel' AND status = 'PENDING'""",
                                score_value, signal_id,
                            )
                except Exception:
                    g["logging"].exception("Could not persist signal score: id=%s", signal_id)
            return signal_id
        g["save_live_signal"] = save_with_score

    if g.get("Bot") and g.get("SIGNAL_CHANNEL_ID"):
        async def notify_with_score(sig):
            if not g.get("BOT_TOKEN"):
                g["logging"].error("notify_with_score skipped: BOT_TOKEN is empty")
                return False
            try:
                coin = str(sig.get("coin", "UNKNOWN"))
                direction = str(sig.get("direction", "")).upper()
                entry = float(sig.get("entry_price"))
                stop = float(sig.get("sl_price", sig.get("stop_loss")))
                take = float(sig.get("tp_price", sig.get("take_profit")))
                rr = float(sig.get("rr", 0))
                score_value = max(0, min(100, int(sig.get("score", 0))))
                regime = str(sig.get("regime", "UNKNOWN"))
                test_prefix = "🧪 <b>ТЕСТОВЫЙ СИГНАЛ (не торговать)</b>\\n\\n" if sig.get("reason") == "TESTSIGNAL" else ""
                text = test_prefix + (
                    f"📣 <b>CRYPTO SIGNAL · {coin}</b>\\n\\n"
                    f"Направление: <b>{direction}</b>\\n"
                    f"Балл условий: <b>{score_value}/100</b>\\n"
                    f"Entry: <code>{entry:.8g}</code>\\n"
                    f"SL: <code>{stop:.8g}</code>\\n"
                    f"TP: <code>{take:.8g}</code>\\n"
                    f"RR: <b>1:{rr:.2f}</b>\\n"
                    f"Режим: <b>{regime}</b>\\n"
                    "<i>Балл — совпадение условий, не вероятность прибыли.</i>"
                )
                bot = g["Bot"](token=g["BOT_TOKEN"],
                    default=g["DefaultBotProperties"](parse_mode=g["ParseMode"].HTML))
                try:
                    await bot.send_message(chat_id=g["SIGNAL_CHANNEL_ID"], text=text[:4000])
                finally:
                    await bot.session.close()
                return True
            except Exception:
                g["logging"].exception("notify_with_score failed")
                return False
        g["notify_channel"] = notify_with_score

    original_stats = g.get("render_stats")
    if original_stats:
        async def stats_with_score():
            base = await original_stats()
            if g.get("_DB_POOL") is None:
                return base
            try:
                async with g["_DB_POOL"].acquire() as conn:
                    rows = await conn.fetch("""
                        SELECT CASE
                            WHEN score BETWEEN 70 AND 79 THEN '70–79'
                            WHEN score BETWEEN 80 AND 89 THEN '80–89'
                            WHEN score BETWEEN 90 AND 100 THEN '90–100'
                        END AS bucket,
                        COUNT(*) AS trades,
                        COUNT(*) FILTER (WHERE result_r > 0) AS wins,
                        AVG(result_r) AS avg_r,
                        COALESCE(SUM(result_r) FILTER (WHERE result_r > 0), 0) AS gross_win,
                        ABS(COALESCE(SUM(result_r) FILTER (WHERE result_r < 0), 0)) AS gross_loss
                        FROM signals
                        WHERE source = 'live' AND status IN ('WIN', 'LOSS')
                          AND result_r IS NOT NULL AND score BETWEEN 70 AND 100
                        GROUP BY 1 ORDER BY 1
                    """)
                lines = ["", "📊 <b>Результаты по баллам (live)</b>"]
                found = {row["bucket"]: row for row in rows}
                for bucket in ("70–79", "80–89", "90–100"):
                    row = found.get(bucket)
                    if not row:
                        lines.append(f"{bucket}: пока нет сделок")
                        continue
                    count = int(row["trades"] or 0)
                    wins = int(row["wins"] or 0)
                    pf = float(row["gross_win"] or 0) / float(row["gross_loss"]) if float(row["gross_loss"] or 0) > 0 else None
                    lines.append(
                        f"{bucket}: {count} сделок · WR {wins / count * 100:.1f}% · "
                        f"avg {float(row['avg_r'] or 0):+.2f}R · PF {pf:.2f}" if pf is not None
                        else f"{bucket}: {count} сделок · WR {wins / count * 100:.1f}% · avg {float(row['avg_r'] or 0):+.2f}R · PF н/д"
                    )
                return (base + "\n" + "\n".join(lines))[:4000]
            except Exception:
                g["logging"].exception("Score statistics query failed")
                return base
        g["render_stats"] = stats_with_score
