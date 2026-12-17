"""Скальп 15м (лонг и шорт), тренд 1ч. Запуск: python strategy.py"""
import asyncio, datetime, html, logging, time
from urllib.parse import quote

from aiogram.types import BufferedInputFile, InlineKeyboardMarkup, InlineKeyboardButton

M15, H1 = 900_000, 3_600_000
FEE = 0.0012         # комиссия вход + выход 0.1% и проскальзывание 0.02%
DAY_STOP_R = -3.0
COOLDOWN = 16        # свечей после закрытия (4 часа, как в базе)


def apply(g):
    ema, rsi_, macd_, atr_ = g["_ema_last"], g["compute_rsi"], g["compute_macd"], g["compute_atr"]
    fetch_orig = g["fetch_historical_klines"]
    from scoring import apply as apply_scoring, daily_risk_snapshot
    apply_scoring(g)

    score_schema_ready = False

    async def ensure_score_schema():
        nonlocal score_schema_ready
        if score_schema_ready or g.get("_DB_POOL") is None:
            return score_schema_ready
        try:
            async with g["_DB_POOL"].acquire() as conn:
                await conn.execute("ALTER TABLE signals ADD COLUMN IF NOT EXISTS score SMALLINT")
                await conn.execute("CREATE INDEX IF NOT EXISTS idx_signals_live_score ON signals (score) WHERE source = 'live'")
            score_schema_ready = True
            logging.info("Signal score schema is ready")
        except Exception:
            logging.exception("Could not prepare signal score schema; scoring remains display-only")
        return score_schema_ready


    def hours(k):
        out = {}
        for c in k:
            out.setdefault(c["t"] // H1, []).append(c)
        return [v[-1]["c"] for v in out.values() if len(v) == 4]

    def evaluate(k, diagnostics=None, *, min_confirmations=2, volume_multiplier=1.2,
                 confirmation_profile=None):
        """k: закрытые 15м свечи, последние 400. Research parameters default to live rules."""
        if diagnostics is not None:
            diagnostics["evaluated"] = diagnostics.get("evaluated", 0) + 1
        try:
            min_confirmations = int(min_confirmations)
            volume_multiplier = float(volume_multiplier)
            if min_confirmations not in (1, 2, 3) or not 0 < volume_multiplier <= 5:
                return None
        except (TypeError, ValueError, OverflowError):
            return None

        def reject(reason):
            if diagnostics is not None:
                diagnostics[reason] = diagnostics.get(reason, 0) + 1
            return None

        s, prev = k[-1], k[-61:-3]
        avg = sum(c["v"] for c in k[-21:-1]) / 20
        if not avg or s["v"] < avg * volume_multiplier:
            return reject(f"volume_below_{volume_multiplier:g}x")
        h1 = hours(k)
        if len(h1) < 50:
            return reject("not_enough_h1_candles")
        f, sl_ = ema(h1, 20), ema(h1, 50)
        if f > sl_ and h1[-1] > sl_ and s["c"] > s["o"]:
            d = 1
        elif f < sl_ and h1[-1] < sl_ and s["c"] < s["o"]:
            d = -1
        else:
            return reject("h1_trend_or_candle_direction")
        hi = max(range(len(prev)), key=lambda i: prev[i]["h"])
        lo = min(range(len(prev)), key=lambda i: prev[i]["l"])
        top, bot = prev[hi]["h"], prev[lo]["l"]
        levels = []
        for i in range(2, len(prev) - 2):          # заметные максимумы и минимумы
            seg = prev[i-2:i+3]
            if prev[i]["h"] == max(c["h"] for c in seg): levels.append(prev[i]["h"])
            if prev[i]["l"] == min(c["l"] for c in seg): levels.append(prev[i]["l"])
        if (d == 1 and lo < hi) or (d == -1 and hi < lo):   # Фибоначчи 0.5 и 0.618
            base = top if d == 1 else bot
            levels += [base - d * (top - bot) * x for x in (0.5, 0.618)]
        touch = s["l"] if d == 1 else s["h"]
        hit = [x for x in levels if (touch - x) * d <= x * 0.002 and (s["c"] - x) * d > 0
               and abs(touch - x) <= x * 0.004]
        if not hit:
            return reject("no_level_retest")
        level = min(hit, key=lambda x: abs(touch - x))
        closes = [c["c"] for c in k[-200:]]
        r = rsi_(closes)
        m, mp = macd_(closes), macd_(closes[:-1])
        vp = {}                                    # горизонтальный объём
        lows, highs = min(c["l"] for c in k[-100:]), max(c["h"] for c in k[-100:])
        step = (highs - lows) / 40 or 1
        for c in k[-100:]:
            b = int((c["c"] - lows) / step)
            vp[b] = vp.get(b, 0) + c["v"]
        poc = lows + (max(vp, key=vp.get) + 0.5) * step
        ok = [(45 <= r <= 68) if d == 1 else (32 <= r <= 55),
              (m["hist"] - mp["hist"]) * d > 0,
              abs(poc - level) <= level * 0.005]
        if diagnostics is not None:
            diagnostics["filter_pass_rsi"] = diagnostics.get("filter_pass_rsi", 0) + int(ok[0])
            diagnostics["filter_pass_macd"] = diagnostics.get("filter_pass_macd", 0) + int(ok[1])
            diagnostics["filter_pass_poc"] = diagnostics.get("filter_pass_poc", 0) + int(ok[2])
        confirmation_checks = {"RSI": ok[0], "MACD": ok[1], "POC": ok[2]}
        confirmation_pairs = {
            "RSI_MACD": ("RSI", "MACD"),
            "RSI_POC": ("RSI", "POC"),
            "MACD_POC": ("MACD", "POC"),
        }
        if confirmation_profile is not None:
            profile = str(confirmation_profile).upper()
            if profile not in confirmation_pairs:
                return reject("invalid_confirmation_profile")
            if not all(confirmation_checks[name] for name in confirmation_pairs[profile]):
                if diagnostics is not None:
                    diagnostics["filters_confirmation_profile"] = diagnostics.get("filters_confirmation_profile", 0) + 1
                return reject(f"confirmation_profile_{profile.lower()}_failed")
        elif sum(ok) < min_confirmations:
            if diagnostics is not None:
                diagnostics["filters_rsi_macd_poc"] = diagnostics.get("filters_rsi_macd_poc", 0) + 1
            return reject(f"fewer_than_{min_confirmations}_of_3_confirmations")
        price, atr = s["c"], atr_(k[-100:])
        dist = max(1.2 * atr, (price - touch) * d + 0.2 * atr)
        if not 0.003 <= dist / price <= 0.03:
            return reject("stop_distance_outside_0.3_3pct")
        names = [n for n, v in zip(("RSI", "MACD", "POC рядом с уровнем"), ok) if v]
        signal = {"direction": "LONG" if d == 1 else "SHORT", "entry_price": price,
                  "sl_price": price - d * dist, "tp_price": price + d * dist * 2, "rr": 2.0,
                  "regime": "TREND_UP" if d == 1 else "TREND_DOWN",
                  "reason": "15м отскок от уровня, объём, " + ", ".join(names)}
        if diagnostics is not None:
            diagnostics["accepted_by_evaluator"] = diagnostics.get("accepted_by_evaluator", 0) + 1
        return signal

    from backtest_execution import resolve_exit

    def outcome(direction, entry, stop, take, c, *, entry_candle=False):
        return resolve_exit(direction, entry, stop, take, c, fee_rate=FEE, entry_candle=entry_candle)

    from backtest_execution import find_entry_trigger

    def evaluate_ema_pullback(k, diagnostics=None, *, volume_multiplier=1.2):
        """Research-only 1h trend + 15m EMA20 reclaim setup."""
        if diagnostics is not None:
            diagnostics["evaluated"] = diagnostics.get("evaluated", 0) + 1

        def reject(reason):
            if diagnostics is not None:
                diagnostics[reason] = diagnostics.get(reason, 0) + 1
            return None

        if len(k) < 400:
            return reject("not_enough_15m_candles")
        try:
            volume_multiplier = float(volume_multiplier)
            if not 0 < volume_multiplier <= 5:
                return reject("invalid_volume_multiplier")
        except (TypeError, ValueError, OverflowError):
            return reject("invalid_volume_multiplier")

        h1 = hours(k)
        if len(h1) < 50:
            return reject("not_enough_h1_candles")
        h1_closes = [x["c"] for x in h1]
        h1_fast = ema(h1_closes, 20)
        h1_slow = ema(h1_closes, 50)
        h1_fast_prev = ema(h1_closes[:-1], 20)
        if h1_fast > h1_slow and h1_fast > h1_fast_prev:
            direction = "LONG"
            d = 1
        elif h1_fast < h1_slow and h1_fast < h1_fast_prev:
            direction = "SHORT"
            d = -1
        else:
            return reject("h1_trend_not_strengthening")

        closes = [x["c"] for x in k[-100:]]
        ema20 = ema(closes, 20)
        ema20_prev = ema(closes[:-1], 20)
        rsi_now = rsi_(closes)
        rsi_prev = rsi_(closes[:-1])
        s, prev = k[-1], k[-2]

        if direction == "LONG":
            touched = s["l"] <= ema20 * 1.002 and s["l"] >= ema20 * 0.996
            reclaimed = prev["c"] <= ema20_prev and s["c"] > ema20 and s["c"] > s["o"]
            momentum_ok = 45 <= rsi_now <= 65 and rsi_now > rsi_prev
        else:
            touched = s["h"] >= ema20 * 0.998 and s["h"] <= ema20 * 1.004
            reclaimed = prev["c"] >= ema20_prev and s["c"] < ema20 and s["c"] < s["o"]
            momentum_ok = 35 <= rsi_now <= 55 and rsi_now < rsi_prev

        if not touched or not reclaimed:
            return reject("no_ema20_pullback_reclaim")
        if not momentum_ok:
            return reject("rsi_momentum_not_confirmed")

        avg_volume = sum(x["v"] for x in k[-21:-1]) / 20
        if not avg_volume or s["v"] < avg_volume * volume_multiplier:
            return reject(f"volume_below_{volume_multiplier:g}x")

        atr_value = atr_(k[-100:])
        if not atr_value or atr_value <= 0:
            return reject("invalid_atr")
        if direction == "LONG":
            stop = min(x["l"] for x in k[-8:]) - 0.2 * atr_value
            distance = s["c"] - stop
        else:
            stop = max(x["h"] for x in k[-8:]) + 0.2 * atr_value
            distance = stop - s["c"]
        if distance <= 0 or not 0.003 <= distance / s["c"] <= 0.03:
            return reject("stop_distance_outside_0.3_3pct")

        signal = {
            "direction": direction,
            "entry_price": s["c"],
            "sl_price": stop,
            "tp_price": s["c"] + d * distance * 2,
            "rr": 2.0,
            "regime": "TREND_UP" if d == 1 else "TREND_DOWN",
            "reason": "1ч тренд + возврат за EMA20 на 15м + RSI + объём",
        }
        if diagnostics is not None:
            diagnostics["accepted_by_evaluator"] = diagnostics.get("accepted_by_evaluator", 0) + 1
        return signal


    def run_backtest(k, *, allowed_directions=None, min_score=None,
                     min_confirmations=2, volume_multiplier=1.2,
                     confirmation_profile=None, strategy_variant='baseline', diagnostics=None, **_):
        """Historical evaluator; optional research filters do not affect live signal rules."""
        if min_score is not None:
            min_score = int(min_score)
            if not 0 <= min_score <= 100:
                raise ValueError("min_score must be between 0 and 100")
        if isinstance(allowed_directions, str):
            allowed = {allowed_directions.upper()}
        else:
            allowed = None if allowed_directions is None else {str(x).upper() for x in allowed_directions}
        trades, i = [], 400
        while i < len(k) - 2:
            if strategy_variant == "baseline":
                sig = evaluate(
                    k[i-399:i+1], diagnostics=diagnostics,
                    min_confirmations=min_confirmations,
                    volume_multiplier=volume_multiplier,
                    confirmation_profile=confirmation_profile,
                )
            elif strategy_variant == "ema_pullback":
                sig = evaluate_ema_pullback(
                    k[i-399:i+1], diagnostics=diagnostics,
                    volume_multiplier=volume_multiplier,
                )
            else:
                raise ValueError(f"Unknown strategy_variant: {strategy_variant}")
            if not sig:
                i += 1
                continue
            if diagnostics is not None:
                diagnostics["signal_candidates"] = diagnostics.get("signal_candidates", 0) + 1
            if allowed is not None and sig["direction"] not in allowed:
                if diagnostics is not None:
                    diagnostics["research_direction_filtered"] = diagnostics.get("research_direction_filtered", 0) + 1
                i += 1
                continue
            score_value = g["score_at_index"](k, i)["score"]
            if min_score is not None and score_value < min_score:
                if diagnostics is not None:
                    diagnostics["research_score_filtered"] = diagnostics.get("research_score_filtered", 0) + 1
                i += 1
                continue
            entry_idx = find_entry_trigger(
                sig["direction"], sig["entry_price"], k, i + 1,
                max_wait_candles=2, stop=sig["sl_price"],
                max_deviation_pct=g.get("MAX_ENTRY_DEVIATION_PCT", 0.6),  # live TTL + stale-price guard
            )
            if entry_idx is None:
                if diagnostics is not None:
                    diagnostics["entry_not_triggered_or_cancelled"] = diagnostics.get("entry_not_triggered_or_cancelled", 0) + 1
                i += 1
                continue
            if diagnostics is not None:
                diagnostics["entries_triggered"] = diagnostics.get("entries_triggered", 0) + 1
            for j in range(entry_idx, len(k)):
                res = outcome(sig["direction"], sig["entry_price"], sig["sl_price"], sig["tp_price"],
                              k[j], entry_candle=(j == entry_idx))
                if res:
                    break
            else:
                if diagnostics is not None:
                    diagnostics["unclosed_trade_censored"] = diagnostics.get("unclosed_trade_censored", 0) + 1
                break                              # незакрытую сделку не считаем
            trades.append({
                "dir": sig["direction"],
                "score": score_value,
                "r": res[1],
                "regime": sig["regime"],
                "entry_price": sig["entry_price"],
                "stop_loss": sig["sl_price"],
                "take_profit": sig["tp_price"],
                "entry_reason": sig["reason"],
                "exit_reason": "STOP_LOSS" if res[0] == "LOSS" else "TAKE_PROFIT",
                "exit_price": res[2],
                "entry_time": k[entry_idx]["t"],
                "exit_time": k[j]["t"],
            })
            if diagnostics is not None:
                diagnostics["closed_trades"] = diagnostics.get("closed_trades", 0) + 1
            i = j + COOLDOWN
        return trades

    async def fetch(symbol, interval="4h", target=1000):
        if target == 4000:                         # кнопки бэктеста
            interval, target = "15m", 5000
        return await fetch_orig(symbol, interval=interval, target=target)

    async def closed(coin, target):
        k = await fetch_orig(g["BINGX_SYMBOL"][coin], interval="15m", target=target)
        return [c for c in k if c["t"] + M15 <= time.time() * 1000]

    seen = {}

    async def check_live_signals():
        pool = g["_DB_POOL"]
        if pool is None:
            return
        await ensure_score_schema()
        active_by_coin = {}
        try:
            async with pool.acquire() as conn:
                active_rows = await conn.fetch("""SELECT coin, direction, entry_price, stop_loss, take_profit, status
                    FROM signals WHERE source = 'live' AND status IN ('PENDING', 'ACTIVE')""")
            active_by_coin = {str(row["coin"]).upper(): dict(row) for row in active_rows}
        except Exception:
            logging.exception("Could not load active signals for market statuses")

        # Один запрос дневного лимита на закрытую M15-свечу, а не по два запроса на каждую монету.
        last_open = int(time.time() * 1000) // M15 * M15 - M15
        risk_state = g.get("_DAILY_RISK_GUARD_STATE", {})
        if risk_state.get("candle") != last_open:
            try:
                async with pool.acquire() as conn:
                    risk_row = await conn.fetchrow("""SELECT
                        COALESCE(SUM(result_r) FILTER (
                            WHERE status IN ('WIN', 'LOSS')
                              AND closed_at >= date_trunc('day', NOW())
                        ), 0) AS day_r,
                        COUNT(*) FILTER (
                            WHERE status IN ('PENDING', 'ACTIVE') AND strategy_version = $1
                        ) AS opened
                        FROM signals WHERE source = 'live'""", g["STRATEGY_VERSION"])
                risk_state = daily_risk_snapshot(risk_row["day_r"], risk_row["opened"])
                risk_state["candle"] = last_open
            except Exception:
                logging.exception("Could not verify daily risk guard; entries paused fail-closed")
                risk_state = daily_risk_snapshot(None, None)
                risk_state.update(candle=last_open, reason="risk_query_failed")
            g["_DAILY_RISK_GUARD_STATE"] = risk_state

        for coin in g["COINS"]:
            try:
                if seen.get(coin) == last_open or time.time() * 1000 - last_open - M15 > 180_000:
                    continue                       # уже проверено или поздно входить
                k = await closed(coin, 450)
                if len(k) < 400:
                    if seen.get(coin) != last_open:
                        logging.info("Scalp diagnostic: coin=%s candle=%s result=insufficient_closed_candles count=%s", coin, last_open, len(k))
                        seen[coin] = last_open
                    continue
                if k[-1]["t"] != last_open:
                    if seen.get(coin) != last_open:
                        logging.info("Scalp diagnostic: coin=%s candle=%s result=latest_closed_candle_mismatch latest=%s", coin, last_open, k[-1]["t"])
                        seen[coin] = last_open
                    continue
                seen[coin] = last_open

                score_data = g["score_coin"](k[-400:])
                cache = g["_MARKET_CACHE"].setdefault(coin, {"coin": coin, "ok": False})
                cache.update({
                    "score": score_data["score"],
                    "direction": score_data.get("direction"),
                    "status": score_data["status"],
                    "score_items": score_data["items"],
                    "near_level": score_data.get("near_level", False),
                    "level": score_data.get("level"),
                    "trend_15m": score_data.get("trend"),
                })
                active = active_by_coin.get(coin)
                if active:
                    pending = active.get("status") == "PENDING"
                    cache.update({
                        "status": "WAIT" if pending else active["direction"],
                        "active_signal": True,
                        "pending_signal": pending,
                        "signal_entry": active["entry_price"],
                        "signal_sl": active["stop_loss"],
                        "signal_tp": active["take_profit"],
                    })
                    continue
                cache["active_signal"] = False
                cache["pending_signal"] = False

                if risk_state.get("locked"):
                    logging.info(
                        "Scalp diagnostic: coin=%s candle=%s result=daily_risk_guard day_r=%s adjusted_r=%s active=%s",
                        coin, last_open, risk_state.get("day_r"),
                        risk_state.get("risk_adjusted_r"), risk_state.get("active_count")
                    )
                    continue
                diagnostics = {}
                sig = await asyncio.to_thread(evaluate, k[-400:], diagnostics)
                logging.info("Scalp diagnostic: coin=%s candle=%s result=%s details=%s",
                             coin, last_open, "SIGNAL_FOUND" if sig else "FILTERED", diagnostics)
                if diagnostics:
                    try:
                        diagnostic_rows = [
                            (last_open, coin, str(metric), int(value))
                            for metric, value in diagnostics.items()
                            if isinstance(value, (int, float))
                            and metric != "filters_rsi_macd_poc"
                        ]
                        if diagnostic_rows:
                            async with pool.acquire() as conn:
                                await conn.executemany("""
                                    INSERT INTO signal_filter_diagnostics
                                        (candle_time, coin, metric, value)
                                    VALUES ($1, $2, $3, $4)
                                    ON CONFLICT (candle_time, coin, metric)
                                    DO UPDATE SET value=EXCLUDED.value, created_at=NOW()
                                """, diagnostic_rows)
                    except Exception:
                        logging.exception("Could not persist filter diagnostics for %s", coin)
                if sig:
                    sig["coin"] = coin
                    sig["score"] = score_data["score"]
                    sig["analysis"] = score_data.get("items", [])
                    # Keep a compact, immutable snapshot so retries render the same chart.
                    sig["chart_candles"] = k[-80:]
                    sig["signal_candle_time"] = k[-1]["t"]
                    signal_id = await g["save_live_signal"](sig)
                    if signal_id > 0:
                        cache.update({
                            "status": "WAIT",
                            "active_signal": True,
                            "pending_signal": True,
                            "signal_entry": sig["entry_price"],
                            "signal_sl": sig["sl_price"],
                            "signal_tp": sig["tp_price"],
                        })
                        active_by_coin[coin] = {
                            "direction": sig["direction"],
                            "entry_price": sig["entry_price"],
                            "stop_loss": sig["sl_price"],
                            "take_profit": sig["tp_price"],
                            "status": "PENDING",
                        }
            except Exception:
                logging.exception("scalp check failed: %s", coin)

    async def notify_signal_status(row, text):
        """Отвечает на исходное сообщение о сигнале при смене его статуса."""
        message_id = row["telegram_message_id"]
        if not message_id or not g.get("SIGNAL_CHANNEL_ID"):
            return
        client = None
        try:
            client = g["Bot"](
                token=g["BOT_TOKEN"],
                default=g["DefaultBotProperties"](parse_mode=g["ParseMode"].HTML),
            )
            await client.send_message(
                chat_id=g["SIGNAL_CHANNEL_ID"],
                text=text,
                reply_to_message_id=int(message_id),
            )
        except Exception:
            logging.exception("Could not publish lifecycle update for signal=%s", row["id"])
        finally:
            if client is not None:
                await client.session.close()

    async def check_outcomes():
        """Активирует вход только после касания триггера; затем отслеживает SL/TP."""
        pool = g["_DB_POOL"]
        if pool is None:
            return
        from signal_lifecycle import (
            candle_gapped_through_entry, candle_touched_trigger,
            candle_triggers_entry, quote_is_waiting_for_trigger,
        )
        async with pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT id, coin, direction, entry_price, stop_loss, take_profit,
                       status, created_at, signal_candle_time, expires_at, activated_at,
                       telegram_message_id
                FROM signals
                WHERE source = 'live' AND status IN ('PENDING', 'ACTIVE')
                ORDER BY created_at
            """)
        now = datetime.datetime.now(datetime.timezone.utc)
        for row in rows:
            try:
                candles = await closed(row["coin"], 1000)
                if not candles:
                    continue
                signal_time_ms = (
                    int(row["signal_candle_time"])
                    if row["signal_candle_time"] is not None
                    else int(row["created_at"].timestamp() * 1000) // M15 * M15
                )
                if row["status"] == "PENDING":
                    expiry = row["expires_at"] or (
                        row["created_at"] + datetime.timedelta(minutes=30)
                    )
                    triggered = False
                    for candle in candles:
                        candle_close_ms = int(candle["t"]) + M15
                        if int(candle["t"]) <= signal_time_ms:
                            continue
                        if candle_close_ms > int(expiry.timestamp() * 1000):
                            continue
                        if candle_gapped_through_entry(row["direction"], float(row["entry_price"]), candle):
                            triggered = True
                            async with pool.acquire() as conn:
                                updated = await conn.execute("""
                                    UPDATE signals SET status='CANCELLED', closed_at=$1,
                                        exit_reason='ENTRY_GAP_THROUGH', exit_price=$2
                                    WHERE id=$3 AND status='PENDING'
                                """, datetime.datetime.fromtimestamp(candle_close_ms / 1000, datetime.timezone.utc),
                                    float(candle["o"]), row["id"])
                            if updated == "UPDATE 1":
                                await notify_signal_status(
                                    row, "🚫 <b>СИГНАЛ ОТМЕНЁН</b> · цена открылась за уровнем входа. Не догоняй рынок."
                                )
                            break
                        if not candle_triggers_entry(row["direction"], float(row["entry_price"]), candle):
                            continue
                        triggered = True
                        result = outcome(
                            row["direction"], row["entry_price"], row["stop_loss"],
                            row["take_profit"], candle, entry_candle=True
                        )
                        when = datetime.datetime.fromtimestamp(candle_close_ms / 1000, datetime.timezone.utc)
                        async with pool.acquire() as conn:
                            if result:
                                updated = await conn.execute("""
                                    UPDATE signals SET status=$1, result_r=$2, closed_at=$3,
                                        exit_reason=$4, exit_price=$5, activated_at=$3
                                    WHERE id=$6 AND status='PENDING'
                                """, result[0], result[1], when,
                                    "STOP_LOSS" if result[0] == "LOSS" else "TAKE_PROFIT",
                                    result[2], row["id"])
                                if updated == "UPDATE 1":
                                    label = "🎯 ТЕЙК достигнут" if result[0] == "WIN" else "🛑 СТОП сработал"
                                    await notify_signal_status(row, f"{label} · <b>{result[1]:+.2f}R</b>")
                                logging.info("Pending signal entered and closed in same candle: id=%s status=%s R=%+.2f",
                                             row["id"], result[0], result[1])
                            else:
                                updated = await conn.execute("""
                                    UPDATE signals SET status='ACTIVE', activated_at=$1
                                    WHERE id=$2 AND status='PENDING'
                                """, when, row["id"])
                                if updated == "UPDATE 1":
                                    await notify_signal_status(
                                        row, "🟢 <b>УРОВЕНЬ ВХОДА ДОСТИГНУТ</b> · отметка по закрытой свече 15м. Проверь фактическое исполнение ордера на бирже."
                                    )
                                logging.info("Signal entry triggered: id=%s coin=%s direction=%s",
                                             row["id"], row["coin"], row["direction"])
                        break
                    if not triggered:
                        # Проверяем текущую незакрытую 15м свечу: если она уже касалась входа,
                        # ждём закрытия свечи, чтобы применить stop-first к её диапазону.
                        now_ms = int(now.timestamp() * 1000)
                        try:
                            recent_payload = await g["_get_json"](
                                f"{g['BINGX_BASE']}/openApi/swap/v2/quote/klines",
                                {"symbol": g["BINGX_SYMBOL"][str(row["coin"]).upper()],
                                 "interval": "15m", "limit": 4},
                            )
                            recent_candles = g["_parse_klines"](recent_payload) if recent_payload else []
                        except Exception:
                            logging.warning("Could not check current candle for pending signal id=%s", row["id"])
                            recent_candles = []
                        open_candle_touched = False
                        gap_candle = None
                        expiry_ms = int(expiry.timestamp() * 1000)
                        for recent_candle in recent_candles:
                            if int(recent_candle["t"]) <= signal_time_ms:
                                continue
                            if int(recent_candle["t"]) + M15 <= now_ms:
                                continue
                            if int(recent_candle["t"]) >= expiry_ms:
                                continue
                            if candle_gapped_through_entry(row["direction"], float(row["entry_price"]), recent_candle):
                                gap_candle = recent_candle
                                break
                            if candle_touched_trigger(row["direction"], float(row["entry_price"]), recent_candle):
                                open_candle_touched = True

                        if gap_candle is not None:
                            async with pool.acquire() as conn:
                                updated = await conn.execute("""
                                    UPDATE signals SET status='CANCELLED', closed_at=NOW(),
                                        exit_reason='ENTRY_GAP_THROUGH', exit_price=$2
                                    WHERE id=$1 AND status='PENDING'
                                """, row["id"], float(gap_candle["o"]))
                            if updated == "UPDATE 1":
                                await notify_signal_status(
                                    row, "🚫 <b>СИГНАЛ ОТМЕНЁН</b> · цена открылась за уровнем входа. Не догоняй рынок."
                                )
                            continue

                        if not open_candle_touched:
                            try:
                                quote_payload = await g["_get_json"](
                                    f"{g['BINGX_BASE']}/openApi/swap/v2/quote/price",
                                    {"symbol": g["BINGX_SYMBOL"][str(row["coin"]).upper()]},
                                )
                                current_price = float(quote_payload["data"]["price"])
                                risk_pct = abs(float(row["entry_price"]) - float(row["stop_loss"])) / float(row["entry_price"]) * 100
                                max_deviation = min(g.get("MAX_ENTRY_DEVIATION_PCT", 0.6), risk_pct * 0.5)
                                quote_valid, quote_reason = quote_is_waiting_for_trigger(
                                    row["direction"], float(row["entry_price"]), current_price, max_deviation
                                )
                            except Exception:
                                quote_valid, quote_reason, current_price = True, "QUOTE_UNAVAILABLE", None
                            if not quote_valid and quote_reason == "PRICE_MOVED_TOO_FAR":
                                async with pool.acquire() as conn:
                                    updated = await conn.execute("""
                                        UPDATE signals SET status='CANCELLED', closed_at=NOW(),
                                            exit_reason=$2, exit_price=$3
                                        WHERE id=$1 AND status='PENDING'
                                    """, row["id"], quote_reason, current_price)
                                if updated == "UPDATE 1":
                                    await notify_signal_status(
                                        row, "🚫 <b>СИГНАЛ ОТМЕНЁН</b> · цена ушла слишком далеко от входа. Не догоняй рынок."
                                    )
                                continue

                        if now >= expiry and not open_candle_touched:
                            async with pool.acquire() as conn:
                                updated = await conn.execute("""
                                    UPDATE signals SET status='CANCELLED', closed_at=NOW(),
                                        exit_reason='ENTRY_EXPIRED'
                                    WHERE id=$1 AND status='PENDING'
                                """, row["id"])
                            if updated == "UPDATE 1":
                                await notify_signal_status(
                                    row, "🚫 <b>СИГНАЛ ОТМЕНЁН</b> · цена не достигла уровня входа за 30 минут."
                                )
                            logging.info("Pending signal expired: id=%s coin=%s", row["id"], row["coin"])
                    continue

                start_ms = (
                    int(row["activated_at"].timestamp() * 1000)
                    if row["activated_at"] is not None
                    else signal_time_ms + M15
                )
                for candle in candles:
                    if int(candle["t"]) < start_ms:
                        continue
                    result = outcome(
                        row["direction"], row["entry_price"], row["stop_loss"],
                        row["take_profit"], candle
                    )
                    if not result:
                        continue
                    when = datetime.datetime.fromtimestamp((candle["t"] + M15) / 1000, datetime.timezone.utc)
                    async with pool.acquire() as conn:
                        updated = await conn.execute("""
                            UPDATE signals SET status=$1, result_r=$2, closed_at=$3,
                                exit_reason=$4, exit_price=$5
                            WHERE id=$6 AND status='ACTIVE'
                        """, result[0], result[1], when,
                            "STOP_LOSS" if result[0] == "LOSS" else "TAKE_PROFIT",
                            result[2], row["id"])
                    if updated == "UPDATE 1":
                        label = "🎯 ТЕЙК достигнут" if result[0] == "WIN" else "🛑 СТОП сработал"
                        await notify_signal_status(row, f"{label} · <b>{result[1]:+.2f}R</b>")
                    logging.info("Live signal closed: id=%s coin=%s status=%s R=%+.2f",
                                 row["id"], row["coin"], result[0], result[1])
                    break
            except Exception:
                logging.exception("Signal lifecycle monitor failed: id=%s coin=%s", row["id"], row["coin"])

    async def market_loop():
        refreshed = checked = last_heartbeat = 0
        while True:
            try:
                await ensure_score_schema()
                await check_live_signals()
                if time.time() - refreshed > 300:
                    refreshed = time.time()
                    await g["refresh_all_market_data"]()
                if time.time() - checked > 120:
                    checked = time.time()
                    await check_outcomes()
                if time.time() - last_heartbeat > 300:
                    last_heartbeat = time.time()
                    logging.info(
                        "Scalp market loop active: strategy=%s, coins=%s",
                        g["STRATEGY_VERSION"], len(g["COINS"])
                    )
            except Exception:
                logging.exception("scalp loop failed")
            await asyncio.sleep(20)

    def report(title, st):
        if not st:
            return f"🧪 <b>{title}</b>\nСделок не было."
        return (f"🧪 <b>{title}</b>\nСкальп 15м + тренд 1ч, до 52 дней, комиссия учтена\n\n"
                f"Сделок: {st['count']} (LONG {st['long_count']}, SHORT {st['short_count']})\n"
                f"В плюс: {st['win_rate']}%\nСредний результат: {st['avg_r']:+.2f}R\n"
                f"Всего: {st['total_r']:+.2f}R\nСерия убытков: {st['max_loss_streak']}")

    def report_all(per, st, *args):
        if not st:
            return "🧪 <b>Бэктест по всем монетам</b>\nСделок не было."
        lines = [
            "🧪 <b>Бэктест по всем 11 монетам</b>",
            "Стратегия: scalp 15m + тренд H1 · комиссия учтена",
            "",
            f"Всего сделок: <b>{st['count']}</b>",
            f"Win Rate: <b>{st['win_rate']}%</b>",
            f"Profit Factor: <b>{st['profit_factor'] if st['profit_factor'] is not None else '∞'}</b>",
            f"Средний результат: <b>{st['avg_r']:+.2f}R</b>",
            f"Итого: <b>{st['total_r']:+.2f}R</b>",
            f"LONG: {st['long_count']} · SHORT: {st['short_count']}",
            "",
            "📋 <b>По монетам</b>",
        ]
        for row in per:
            coin_stats = row.get("stats")
            if not coin_stats:
                lines.append(f"{row['coin']}: нет сделок / недостаточно истории")
                continue
            lines.append(
                f"{row['coin']}: {coin_stats['count']} сделок · "
                f"WR {coin_stats['win_rate']}% · PF "
                f"{coin_stats['profit_factor'] if coin_stats['profit_factor'] is not None else '∞'} · "
                f"{coin_stats['total_r']:+.2f}R"
            )
        lines += ["", "⚠️ Исторический тест не гарантирует будущую доходность."]
        return "\n".join(lines)

    g.update(STRATEGY_VERSION="v1.0-scalp15m", fetch_historical_klines=fetch,
             run_backtest=run_backtest, run_backtest_baseline=lambda *a, **kw: [],
             market_data_loop=market_loop,
             render_backtest=lambda coin, n, st: report(f"Бэктест · {coin}", st),
             render_backtest_all=report_all)

    # Version-scoped live + historical performance report.
    async def render_live_stats():
        pool = g.get("_DB_POOL")
        version = g.get("STRATEGY_VERSION", "unknown")
        if pool is None:
            return "📊 <b>Статистика стратегии</b>\n\n❌ PostgreSQL не подключён."

        async def live_period(days):
            async with pool.acquire() as conn:
                row = await conn.fetchrow("""
                    SELECT
                        COUNT(*) AS signals,
                        COUNT(*) FILTER (WHERE status='PENDING') AS pending,
                        COUNT(*) FILTER (WHERE status='ACTIVE') AS active,
                        COUNT(*) FILTER (WHERE status='CANCELLED') AS cancelled,
                        COUNT(*) FILTER (WHERE status='CANCELLED' AND exit_reason IN
                            ('ENTRY_EXPIRED', 'ENTRY_EXPIRED_BEFORE_PUBLICATION')) AS expired,
                        COUNT(*) FILTER (WHERE status='CANCELLED' AND exit_reason NOT IN
                            ('ENTRY_EXPIRED', 'ENTRY_EXPIRED_BEFORE_PUBLICATION')) AS stale,
                        COUNT(*) FILTER (WHERE status='WIN') AS wins,
                        COUNT(*) FILTER (WHERE status='LOSS') AS losses,
                        COALESCE(SUM(result_r) FILTER (WHERE status IN ('WIN','LOSS')),0) AS total_r,
                        COALESCE(SUM(result_r) FILTER (WHERE status='WIN'),0) AS gross_win,
                        ABS(COALESCE(SUM(result_r) FILTER (WHERE status='LOSS'),0)) AS gross_loss
                    FROM signals
                    WHERE source='live' AND strategy_version=$2
                      AND ($1::int IS NULL OR created_at >= NOW() - ($1::int * INTERVAL '1 day'))
                """, days, version)
            return dict(row)

        try:
            periods = [
                ("7 дней", await live_period(7)),
                ("30 дней", await live_period(30)),
                ("всё время", await live_period(None)),
            ]
            all_live = periods[-1][1]
            wins, losses = int(all_live["wins"] or 0), int(all_live["losses"] or 0)
            closed_count = wins + losses
            live_wr = wins / closed_count * 100 if closed_count else None

            async with pool.acquire() as conn:
                live_coins = await conn.fetch("""
                    SELECT coin, COUNT(*) AS trades,
                           COUNT(*) FILTER (WHERE status='WIN') AS wins,
                           COALESCE(SUM(result_r),0) AS total_r
                    FROM signals
                    WHERE source='live' AND strategy_version=$1 AND status IN ('WIN','LOSS')
                    GROUP BY coin ORDER BY total_r DESC, coin
                """, version)
                live_directions = await conn.fetch("""
                    SELECT direction, COUNT(*) AS trades,
                           COUNT(*) FILTER (WHERE status='WIN') AS wins,
                           COALESCE(SUM(result_r),0) AS total_r
                    FROM signals
                    WHERE source='live' AND strategy_version=$1 AND status IN ('WIN','LOSS')
                    GROUP BY direction ORDER BY direction
                """, version)
                score_summary = await conn.fetchrow("""
                    SELECT COUNT(*) AS closed,
                           COUNT(*) FILTER (WHERE score IS NOT NULL) AS scored,
                           COUNT(*) FILTER (WHERE score BETWEEN 90 AND 100) AS high_score,
                           COUNT(*) FILTER (WHERE score BETWEEN 90 AND 100 AND status='WIN') AS high_score_wins,
                           COALESCE(AVG(result_r) FILTER (WHERE score BETWEEN 90 AND 100),0) AS high_score_avg_r
                    FROM signals
                    WHERE source='live' AND strategy_version=$1 AND status IN ('WIN','LOSS')
                """, version)
                score_buckets = await conn.fetch("""
                    SELECT CASE
                        WHEN score < 70 THEN 'до 70'
                        WHEN score BETWEEN 70 AND 79 THEN '70–79'
                        WHEN score BETWEEN 80 AND 89 THEN '80–89'
                        ELSE '90–100'
                    END AS bucket,
                    COUNT(*) AS trades,
                    COUNT(*) FILTER (WHERE status='WIN') AS wins,
                    COALESCE(AVG(result_r),0) AS avg_r
                    FROM signals
                    WHERE source='live' AND strategy_version=$1
                      AND status IN ('WIN','LOSS') AND score IS NOT NULL
                    GROUP BY 1 ORDER BY MIN(score)
                """, version)
                backtest = await conn.fetchrow("""
                    SELECT COUNT(*) AS trades,
                           COUNT(*) FILTER (WHERE result_r > 0) AS wins,
                           COALESCE(SUM(result_r),0) AS total_r,
                           COALESCE(SUM(result_r) FILTER (WHERE result_r > 0),0) AS gross_win,
                           ABS(COALESCE(SUM(result_r) FILTER (WHERE result_r < 0),0)) AS gross_loss
                    FROM signals
                    WHERE source='backtest' AND strategy_version=$1
                """, version)
                backtest_coins = await conn.fetch("""
                    SELECT coin, COUNT(*) AS trades, COALESCE(SUM(result_r),0) AS total_r
                    FROM signals
                    WHERE source='backtest' AND strategy_version=$1
                    GROUP BY coin ORDER BY total_r DESC, coin
                """, version)

            def pf_label(gain, loss):
                gain, loss = float(gain or 0), float(loss or 0)
                return f"{gain / loss:.2f}" if loss > 0 else ("∞" if gain > 0 else "н/д")

            live_pf = pf_label(all_live["gross_win"], all_live["gross_loss"])
            live_total = float(all_live["total_r"] or 0)
            lines = [
                f"📊 <b>СТАТИСТИКА БОТА · {html.escape(str(version))}</b>",
                "",
                "📡 <b>СИГНАЛЫ LIVE · РЕЗУЛЬТАТ ПО СВЕЧАМ</b>",
                f"• Закрыто: <b>{closed_count}</b> · активных: <b>{int(all_live['active'] or 0)}</b> · ждут входа: <b>{int(all_live['pending'] or 0)}</b>",
                f"• Отменено: <b>{int(all_live['cancelled'] or 0)}</b> (цена ушла: {int(all_live['stale'] or 0)} · срок истёк: {int(all_live['expired'] or 0)})",
                f"• Прибыльных: <b>{live_wr:.1f}%</b>" if live_wr is not None else "• Прибыльных: н/д — нет закрытых сделок",
                f"• Итог: <b>{live_total:+.2f}R</b> {'🟢' if live_total >= 0 else '🔴'}",
                f"• Profit Factor: <b>{live_pf}</b>",
            ]
            if live_coins:
                best = live_coins[0]
                worst = min(live_coins, key=lambda x: float(x["total_r"] or 0))
                lines.extend([
                    f"• Лучшая монета: <b>{best['coin']} ({float(best['total_r']):+.2f}R)</b>",
                    f"• Худшая монета: <b>{worst['coin']} ({float(worst['total_r']):+.2f}R)</b>",
                ])

            lines.extend(["", "📅 <b>ДИНАМИКА LIVE</b>"])
            for label, row in periods:
                n = int(row["wins"] or 0) + int(row["losses"] or 0)
                wr = int(row["wins"] or 0) / n * 100 if n else None
                total = float(row["total_r"] or 0)
                lines.append(
                    f"• {label}: {n} закрыто · {wr:.1f}% · {total:+.2f}R"
                    if wr is not None else f"• {label}: пока нет закрытых сделок"
                )

            lines.extend(["", "🧭 <b>ПО НАПРАВЛЕНИЯМ · LIVE</b>"])
            for row in live_directions:
                n = int(row["trades"] or 0)
                wr = int(row["wins"] or 0) / n * 100 if n else 0
                lines.append(f"• {row['direction']}: {n} · WR {wr:.1f}% · {float(row['total_r']):+.2f}R")

            lines.extend(["", "⭐ <b>ОЦЕНКА УСЛОВИЙ · LIVE</b>"])
            scored, total_closed = int(score_summary["scored"] or 0), int(score_summary["closed"] or 0)
            lines.append(f"Баллы записаны: <b>{scored}/{total_closed}</b> · без балла: <b>{total_closed-scored}</b>")
            high_n = int(score_summary["high_score"] or 0)
            if high_n:
                high_wr = int(score_summary["high_score_wins"] or 0) / high_n * 100
                lines.append(f"90–100 баллов: <b>{high_n}</b> · WR {high_wr:.1f}% · среднее {float(score_summary['high_score_avg_r']):+.2f}R")
            for row in score_buckets:
                n = int(row["trades"] or 0)
                wr = int(row["wins"] or 0) / n * 100 if n else 0
                lines.append(f"• {row['bucket']}: {n} · WR {wr:.1f}% · avg {float(row['avg_r']):+.2f}R")

            bt_n, bt_wins = int(backtest["trades"] or 0), int(backtest["wins"] or 0)
            bt_wr = bt_wins / bt_n * 100 if bt_n else None
            bt_total = float(backtest["total_r"] or 0)
            lines.extend([
                "",
                "🧪 <b>ТЕСТ НА ИСТОРИИ</b>",
                f"• Сделок: <b>{bt_n}</b>",
                f"• Прибыльных: <b>{bt_wr:.1f}%</b>" if bt_wr is not None else "• Прибыльных: н/д",
                f"• Итог: <b>{bt_total:+.2f}R</b> {'🟢' if bt_total >= 0 else '🔴'}",
                f"• Profit Factor: <b>{pf_label(backtest['gross_win'], backtest['gross_loss'])}</b>",
            ])
            if backtest_coins:
                bt_best = backtest_coins[0]
                bt_worst = min(backtest_coins, key=lambda x: float(x["total_r"] or 0))
                lines.extend([
                    f"• Лучшая монета: <b>{bt_best['coin']} ({float(bt_best['total_r']):+.2f}R)</b>",
                    f"• Худшая монета: <b>{bt_worst['coin']} ({float(bt_worst['total_r']):+.2f}R)</b>",
                ])

            lines.extend([
                "",
                "ℹ️ R — результат в единицах первоначального риска. Отменённые и неактивированные сигналы не входят в Win Rate и итог.",
                "Проверка результата идёт по закрытым свечам 15м; это не подтверждение фактического исполнения ордера и не доходность счёта.",
                "Оценка 0–100 — совпадение критериев стратегии, а не вероятность прибыли.",
                "⚠️ Исторический тест в минусе — стратегия пока не доказала устойчивую доходность. Автоторговлю не включать.",
            ])
            return "\n".join(lines)[:3900]
        except Exception:
            g["logging"].exception("Strategy stats report failed")
            return "📊 <b>Статистика</b>\n\n❌ Не удалось прочитать результаты. Подробности в логах."

    g["render_stats"] = render_live_stats

    async def render_filter_stats():
        pool = g.get("_DB_POOL")
        if pool is None:
            return "🧱 <b>Воронка фильтров</b>\n\n❌ PostgreSQL не подключён."
        labels = {
            "volume_below_1.2x": "Объём ниже 1.2× среднего",
            "not_enough_h1_candles": "Недостаточно часовой истории",
            "h1_trend_or_candle_direction": "Нет совпадения тренда 1ч и свечи",
            "no_level_retest": "Нет подтверждённого ретеста уровня",
            "fewer_than_2_of_3_confirmations": "Меньше 2 подтверждений RSI/MACD/POC",
            "filters_rsi_macd_poc": "Не прошёл блок RSI/MACD/POC",
            "stop_distance_outside_0.3_3pct": "Стоп вне диапазона 0.3–3%",
            "filter_pass_rsi": "RSI прошёл",
            "filter_pass_macd": "MACD прошёл",
            "filter_pass_poc": "POC прошёл",
        }
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT metric, SUM(value) AS total
                    FROM signal_filter_diagnostics
                    WHERE created_at >= NOW() - INTERVAL '24 hours'
                    GROUP BY metric ORDER BY total DESC
                """)
                by_coin = await conn.fetch("""
                    SELECT coin, metric, SUM(value) AS total
                    FROM signal_filter_diagnostics
                    WHERE created_at >= NOW() - INTERVAL '24 hours'
                      AND metric NOT LIKE 'filter_pass_%'
                    GROUP BY coin, metric ORDER BY total DESC LIMIT 10
                """)
            if not rows:
                return "🧱 <b>Воронка фильтров · 24 часа</b>\n\nПока нет записанных проверок."
            lines = ["🧱 <b>Воронка фильтров · 24 часа</b>",
                     "Сколько раз каждое условие остановило или подтвердило сетап:", ""]
            for row in rows:
                metric = str(row["metric"])
                lines.append(f"• {labels.get(metric, metric)}: <b>{int(row['total'])}</b>")
            lines.extend(["", "🪙 <b>Чаще всего по монетам</b>"])
            for row in by_coin:
                lines.append(f"{row['coin']} · {labels.get(str(row['metric']), str(row['metric']))}: {int(row['total'])}")
            lines.extend(["", "ℹ️ Это число проверок/отказов по свечам, не количество уникальных сделок."])
            return "\n".join(lines)[:3900]
        except Exception:
            g["logging"].exception("Filter funnel report failed")
            return "🧱 <b>Воронка фильтров</b>\n\n❌ Не удалось прочитать диагностику."

    g["render_filters"] = render_filter_stats


    # исправления старого бота без правки bot.py
    parse, notify, recent = g["_parse_klines"], g["notify_channel"], g["get_recent_signals"]

    def parse_sorted(payload):                     # свечи по времени
        data = (payload or {}).get("data")
        if data:
            data = sorted(data, key=lambda x: int(x["time"] if isinstance(x, dict) else x[0]))
        return parse({"data": data})

    async def notify_with_chart(sig):
        # Сначала гарантируем обычный текстовый сигнал. Ошибка графика не теряет сигнал.
        if sig.get("reason") == "TESTSIGNAL" or sig.get("entry_reason") == "TESTSIGNAL":
            return await notify(sig)
        text_sent = await notify(sig)
        if not text_sent:
            return False
        candles = sig.get("chart_candles") or []
        if not candles:
            logging.warning("Signal chart skipped: no persisted candle snapshot for %s", sig.get("coin"))
            return True
        chart_bot = None
        try:
            from charting import render_signal_chart
            coin = str(sig.get("coin", "UNKNOWN")).upper()
            direction = str(sig.get("direction", "")).upper()
            entry = float(sig.get("entry_price"))
            stop = float(sig.get("sl_price", sig.get("stop_loss")))
            take = float(sig.get("tp_price", sig.get("take_profit")))
            signal_time = sig.get("signal_candle_time")
            png = render_signal_chart(
                candles, coin=coin, direction=direction, entry=entry,
                stop_loss=stop, take_profit=take,
                signal_time_ms=int(signal_time) if signal_time is not None else None,
            )
            tradingview_symbol = quote(f"BINGX:{coin}USDT.P", safe="")
            keyboard = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="Открыть график в TradingView",
                    url=f"https://www.tradingview.com/chart/?symbol={tradingview_symbol}",
                )
            ]])
            stamp = "свеча сигнала"
            side_ru = "ЛОНГ 🟢" if direction == "LONG" else "ШОРТ 🔴"
            caption = (
                f"📊 <b>{coin}/USDT · 15м</b>\n"
                f"{side_ru} · свеча сигнала\n"
                f"📍 Вход: <code>{entry:.8g}</code>\n"
                f"🛑 Стоп: <code>{stop:.8g}</code>\n"
                f"🎯 Тейк: <code>{take:.8g}</code>\n"
                "<i>График построен по закрытым свечам BingX, использованным стратегией. "
                "Это не скриншот TradingView.</i>"
            )
            chart_bot = g["Bot"](
                token=g["BOT_TOKEN"],
                default=g["DefaultBotProperties"](parse_mode=g["ParseMode"].HTML),
            )
            await chart_bot.send_photo(
                chat_id=g["SIGNAL_CHANNEL_ID"],
                photo=BufferedInputFile(png, filename=f"{coin.lower()}-15m-signal.png"),
                caption=caption,
                reply_markup=keyboard,
            )
            logging.info("Signal chart published: coin=%s direction=%s", coin, direction)
        except Exception:
            logging.exception("Signal chart failed; text signal was already delivered")
        finally:
            if chart_bot is not None:
                await chart_bot.session.close()
        return True

    async def notify_once(sig):                    # тестовый сигнал один раз
        return await notify_with_chart(sig)

    async def recent_fixed(limit=5, source="backtest"):
        if source != "backtest" or g["_DB_POOL"] is None:
            return await recent(limit=limit, source=source)
        async with g["_DB_POOL"].acquire() as conn:
            rows = await conn.fetch("""SELECT coin, direction, result_r, closed_at, created_at
                FROM signals WHERE source = 'backtest' AND strategy_version = $1
                AND status = 'CLOSED' ORDER BY closed_at DESC LIMIT $2""",
                g["STRATEGY_VERSION"], limit)
        return [dict(r) for r in rows]

    async def admin_only(handler, message, data):  # /dbtest только админу
        if (message.text or "").startswith("/dbtest"):
            if str(message.from_user.id) != g["ADMIN_USER_ID"]:
                return None
        return await handler(message, data)

    if "router" in g:
        g["router"].message.middleware(admin_only)
        g.update(_parse_klines=parse_sorted, notify_channel=notify_once, get_recent_signals=recent_fixed)


if __name__ == "__main__":
    import bot                                     # твой bot.py, без изменений
    apply(vars(bot))
    asyncio.run(bot.main())