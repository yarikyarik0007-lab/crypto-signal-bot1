"""Скальп 15м (лонг и шорт), тренд 1ч. Запуск: python strategy.py"""
import asyncio, datetime, json, logging, os, time

from news_filter import fetch_coin_news

M15, H1 = 900_000, 3_600_000
FEE = 0.0012         # комиссия вход + выход 0.1% и проскальзывание 0.02%
DAY_STOP_R = -3.0
COOLDOWN = 16        # свечей после закрытия (4 часа, как в базе)


def resolve_first_entry_candle(outcome_fn, direction, entry, stop, take, candles):
    """Resolve a 15m setup only against its first complete candle.

    Live signals expire after this entry window. Later candles must never
    rescue a missed setup in historical tests.
    """
    if not candles:
        return None
    return outcome_fn(direction, entry, stop, take, candles[0])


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
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS strategy_scan_diagnostics (
                        candle_open TIMESTAMPTZ NOT NULL,
                        coin TEXT NOT NULL,
                        result TEXT NOT NULL,
                        details JSONB NOT NULL DEFAULT '{}'::jsonb,
                        score SMALLINT,
                        ready BOOLEAN,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        PRIMARY KEY (candle_open, coin)
                    )
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_strategy_scan_diagnostics_updated
                    ON strategy_scan_diagnostics (updated_at DESC)
                """)
            score_schema_ready = True
            logging.info("Signal score schema is ready")
        except Exception:
            logging.exception("Could not prepare signal score schema; scoring remains display-only")
        return score_schema_ready


    async def save_scan_diagnostic(coin, candle_ms, result, details=None, score_data=None):
        """Persist one read-only scan outcome; diagnostics must never block a trade."""
        pool = g.get("_DB_POOL")
        if pool is None:
            return
        try:
            candle_open = datetime.datetime.fromtimestamp(candle_ms / 1000, tz=datetime.timezone.utc)
            details_json = json.dumps(details or {}, ensure_ascii=False, default=str)
            await pool.execute(
                """
                INSERT INTO strategy_scan_diagnostics
                    (candle_open, coin, result, details, score, ready, updated_at)
                VALUES ($1, $2, $3, $4::jsonb, $5, $6, NOW())
                ON CONFLICT (candle_open, coin) DO UPDATE SET
                    result = EXCLUDED.result,
                    details = EXCLUDED.details,
                    score = EXCLUDED.score,
                    ready = EXCLUDED.ready,
                    updated_at = NOW()
                """,
                candle_open, str(coin), str(result), details_json,
                int(score_data["score"]) if score_data and score_data.get("score") is not None else None,
                bool(score_data["ready"]) if score_data and score_data.get("ready") is not None else None,
            )
        except Exception:
            logging.exception("Could not persist scan diagnostic: coin=%s candle=%s", coin, candle_ms)

    def hours(k):
        out = {}
        for c in k:
            out.setdefault(c["t"] // H1, []).append(c)
        return [v[-1]["c"] for v in out.values() if len(v) == 4]

    def evaluate(k, diagnostics=None):
        """k: закрытые 15м свечи, последние 400. Диагностика не меняет торговые условия."""
        def reject(reason):
            if diagnostics is not None:
                diagnostics[reason] = diagnostics.get(reason, 0) + 1
            return None

        s, prev = k[-1], k[-61:-3]
        avg = sum(c["v"] for c in k[-21:-1]) / 20
        if not avg or s["v"] < avg * 1.2:
            return reject("volume_below_1.2x")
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
        if sum(ok) < 2:
            if diagnostics is not None:
                diagnostics["filters_rsi_macd_poc"] = diagnostics.get("filters_rsi_macd_poc", 0) + 1
                diagnostics["filter_pass_rsi"] = diagnostics.get("filter_pass_rsi", 0) + int(ok[0])
                diagnostics["filter_pass_macd"] = diagnostics.get("filter_pass_macd", 0) + int(ok[1])
                diagnostics["filter_pass_poc"] = diagnostics.get("filter_pass_poc", 0) + int(ok[2])
            return reject("fewer_than_2_of_3_confirmations")
        if diagnostics is not None:
            diagnostics["filter_pass_rsi"] = diagnostics.get("filter_pass_rsi", 0) + int(ok[0])
            diagnostics["filter_pass_macd"] = diagnostics.get("filter_pass_macd", 0) + int(ok[1])
            diagnostics["filter_pass_poc"] = diagnostics.get("filter_pass_poc", 0) + int(ok[2])
        price, atr = s["c"], atr_(k[-100:])
        dist = max(1.2 * atr, (price - touch) * d + 0.2 * atr)
        if not 0.003 <= dist / price <= 0.03:
            return reject("stop_distance_outside_0.3_3pct")
        names = [n for n, v in zip(("RSI", "MACD", "объём у уровня"), ok) if v]
        return {"direction": "LONG" if d == 1 else "SHORT", "entry_price": price,
                "sl_price": price - d * dist, "tp_price": price + d * dist * 2, "rr": 2.0,
                "regime": "TREND_UP" if d == 1 else "TREND_DOWN",
                "indicators": {
                    "rsi": float(r),
                    "macd_hist": float(m["hist"]),
                    "macd_hist_change": float(m["hist"] - mp["hist"]),
                    "volume_ratio": float(s["v"] / avg) if avg else None,
                    "retest_level": float(level),
                    "poc": float(poc),
                    "atr": float(atr),
                    "atr_pct": float(atr / price * 100) if price else None,
                    "ema20_h1": float(f),
                    "ema50_h1": float(sl_),
                },
                "reason": "15м отскок от уровня, объём, " + ", ".join(names)}

    def outcome(direction, entry, stop, take, c):
        d = 1 if direction == "LONG" else -1
        hit_sl = c["l"] <= stop if d == 1 else c["h"] >= stop
        hit_tp = c["h"] >= take if d == 1 else c["l"] <= take
        if not (hit_sl or hit_tp):
            return None
        risk = abs(entry - stop)
        gross = -1.0 if hit_sl else abs(take - entry) / risk   # обе в свече: стоп
        r = round(gross - FEE * entry / risk, 2)
        return ("LOSS" if hit_sl else "WIN"), r, (stop if hit_sl else take)

    def run_backtest(k, **_):
        trades, i = [], 400
        while i < len(k) - 1:
            quality = g["score_at_index"](k, i)
            if int(quality.get("score", 0)) < 85 or not quality.get("ready"):
                i += 1
                continue
            sig = evaluate(k[i-399:i+1])
            if not sig:
                i += 1
                continue
            j = i + 1
            res = resolve_first_entry_candle(
                outcome, sig["direction"], sig["entry_price"],
                sig["sl_price"], sig["tp_price"], k[j:j + 1]
            )
            if res is None:
                # Match live behaviour: the setup expires after its first
                # complete 15m entry candle if neither SL nor TP was hit.
                i += 1
                continue
            score_value = quality["score"]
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
                "entry_time": k[i+1]["t"],
                "exit_time": k[j]["t"],
            })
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
                active_rows = await conn.fetch("""SELECT coin, direction, entry_price, stop_loss, take_profit
                    FROM signals WHERE source = 'live' AND status = 'ACTIVE'""")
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
                            WHERE status = 'ACTIVE' AND strategy_version = $1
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
                    cache.update({
                        "status": active["direction"],
                        "active_signal": True,
                        "signal_entry": active["entry_price"],
                        "signal_sl": active["stop_loss"],
                        "signal_tp": active["take_profit"],
                    })
                    continue
                cache["active_signal"] = False

                if risk_state.get("locked"):
                    logging.info(
                        "Scalp diagnostic: coin=%s candle=%s result=daily_risk_guard day_r=%s adjusted_r=%s active=%s",
                        coin, last_open, risk_state.get("day_r"),
                        risk_state.get("risk_adjusted_r"), risk_state.get("active_count")
                    )
                    continue
                diagnostics = {}
                sig = await asyncio.to_thread(evaluate, k[-400:], diagnostics)
                scan_result = "SIGNAL_FOUND" if sig else "FILTERED"
                logging.info("Scalp diagnostic: coin=%s candle=%s result=%s details=%s",
                             coin, last_open, scan_result, diagnostics)
                await save_scan_diagnostic(coin, last_open, scan_result, diagnostics, score_data)
                if sig:
                    # High-conviction mode: require >=85/100 and all mandatory
                    # trend/level/volume/ATR conditions before a live signal.
                    if int(score_data.get("score", 0)) < 85 or not score_data.get("ready"):
                        logging.info(
                            "Scalp diagnostic: coin=%s candle=%s result=quality_gate_block score=%s ready=%s",
                            coin, last_open, score_data.get("score"), score_data.get("ready")
                        )
                        await save_scan_diagnostic(
                            coin, last_open, "QUALITY_GATE_BLOCK",
                            {"reason": "score_below_85_or_not_ready"}, score_data,
                        )
                        cache["status"] = "WAIT" if score_data.get("score", 0) >= 70 else cache.get("status", "WATCH")
                        continue
                    news_context = await fetch_coin_news(g.get("_SESSION"), coin)
                    if news_context.get("block_signal"):
                        cache.update({
                            "status": "WAIT",
                            "news_risk": True,
                            "news_headlines": news_context.get("headlines", []),
                        })
                        logging.warning(
                            "Signal blocked by fresh high-impact news: coin=%s headlines=%s",
                            coin, [item.get("title") for item in news_context.get("headlines", [])],
                        )
                        await save_scan_diagnostic(
                            coin, last_open, "NEWS_BLOCK",
                            {"reason": "fresh_high_impact_news"}, score_data,
                        )
                        continue
                    sig["news_context"] = news_context
                    sig["coin"] = coin
                    sig["score"] = score_data["score"]
                    sig["score_items"] = score_data.get("items", [])
                    # Attach only closed candles used by this signal so the outbox
                    # can render a self-contained chart without another market request.
                    sig["chart_candles"] = k[-80:]
                    signal_id = await g["save_live_signal"](sig)
                    if signal_id > 0:
                        await save_scan_diagnostic(
                            coin, last_open, "SIGNAL_CREATED",
                            {"signal_id": signal_id, "direction": sig["direction"]}, score_data,
                        )
                        sig["signal_id"] = signal_id
                        if os.getenv("UPSCALE_AUTO_TRADING_ENABLED", "").lower() in ("1", "true", "yes"):
                            try:
                                api_key = os.getenv("UPSCALE_API_KEY", "").strip()
                                if not api_key or g.get("_SESSION") is None:
                                    raise RuntimeError("Upscale API key or HTTP session is unavailable")
                                snapshot = await g["fetch_demo_terminal"](g["_SESSION"], api_key)
                                market = next(
                                    (item for item in snapshot["markets"]
                                     if str((item.get("config") or {}).get("baseAsset", "")).upper() == coin),
                                    None,
                                )
                                if market is None:
                                    raise RuntimeError(f"Upscale market is unavailable for {coin}")
                                if await g["is_auto_execution_paused"]():
                                    await g["record_upscale_execution_event"](
                                        signal_id, coin, "PAUSED",
                                        reason="Автооткрытие остановлено администратором.",
                                    )
                                    logging.warning(
                                        "UPSCALE DEMO AUTO-ENTRY PAUSED signal=%s coin=%s",
                                        signal_id, coin,
                                    )
                                else:
                                    journal_ready = await g["record_upscale_execution_event"](
                                        signal_id, coin, "ATTEMPTING",
                                        reason="Проверки Demo и отправка ордера начаты.",
                                    )
                                    if not journal_ready:
                                        raise RuntimeError("Журнал исполнения недоступен; вход заблокирован.")
                                    execution = await g["execute_demo_signal"](
                                        g["_SESSION"], api_key, snapshot["account"], snapshot["risk"],
                                        market, sig, snapshot["positions"], snapshot["orders"],
                                    )
                                    plan = execution.get("plan") or {}
                                    order = execution.get("order") or {}
                                    protection_verified = bool(execution.get("protectionVerified"))
                                    journal_finalized = await g["record_upscale_execution_event"](
                                        signal_id, coin, "PROTECTED",
                                        order_id=str(order.get("id") or "") or None,
                                        order_status=str(order.get("status") or "") or None,
                                        risk_usd=str(plan.get("riskUsd") or "") or None,
                                        leverage=str(plan.get("leverageValue") or "") or None,
                                        sl_verified=protection_verified,
                                        tp_verified=protection_verified,
                                    )
                                    if not journal_finalized:
                                        logging.critical(
                                            "UPSCALE ORDER PROTECTED BUT JOURNAL FINAL UPDATE FAILED signal=%s order=%s",
                                            signal_id, order.get("id"),
                                        )
                                    logging.warning(
                                        "UPSCALE DEMO ORDER ACCEPTED signal=%s coin=%s order=%s risk_usd=%s leverage=%s",
                                        signal_id, coin, order.get("id"),
                                        plan.get("riskUsd"), plan.get("leverageValue"),
                                    )
                            except Exception as execution_error:
                                error_text = str(execution_error)[:500]
                                event_status = "CRITICAL" if "КРИТИЧНО" in error_text.upper() else "BLOCKED"
                                await g["record_upscale_execution_event"](
                                    signal_id, coin, event_status, reason=error_text,
                                )
                                logging.exception(
                                    "UPSCALE DEMO AUTO-ENTRY BLOCKED signal=%s coin=%s reason=%s",
                                    signal_id, coin, error_text[:180],
                                )
                        else:
                            await g["record_upscale_execution_event"](
                                signal_id, coin, "DISABLED",
                                reason="UPSCALE_AUTO_TRADING_ENABLED выключен.",
                            )
                        cache.update({
                            "status": sig["direction"],
                            "active_signal": True,
                            "signal_entry": sig["entry_price"],
                            "signal_sl": sig["sl_price"],
                            "signal_tp": sig["tp_price"],
                        })
                        active_by_coin[coin] = {
                            "direction": sig["direction"],
                            "entry_price": sig["entry_price"],
                            "stop_loss": sig["sl_price"],
                            "take_profit": sig["tp_price"],
                        }
            except Exception:
                logging.exception("scalp check failed: %s", coin)

    async def check_outcomes():
        pool = g["_DB_POOL"]
        if pool is None:
            return
        async with pool.acquire() as conn:
            rows = await conn.fetch("""SELECT id, coin, direction, entry_price, stop_loss,
                take_profit, created_at FROM signals
                WHERE source = 'live' AND status = 'ACTIVE'""")
        for row in rows:
            made = int(row["created_at"].timestamp() * 1000)
            first = made // M15 * M15
            if made - first > 200_000:
                first += M15
            resolved = False
            candles = await closed(row["coin"], 1000)
            for c in candles:
                if c["t"] < first:
                    continue
                if c["t"] >= first + M15:
                    break  # only the first full 15m candle belongs to this entry window
                res = outcome(row["direction"], row["entry_price"], row["stop_loss"], row["take_profit"], c)
                if not res:
                    continue
                when = datetime.datetime.fromtimestamp((c["t"] + M15) / 1000, datetime.timezone.utc)
                async with pool.acquire() as conn:
                    await conn.execute("""UPDATE signals SET status = $1, result_r = $2,
                        closed_at = $3, exit_reason = $4, exit_price = $5
                        WHERE id = $6 AND status = 'ACTIVE'""",
                        res[0], res[1], when,
                        "STOP_LOSS" if res[0] == "LOSS" else "TAKE_PROFIT",
                        res[2], row["id"])
                market_cache = g["_MARKET_CACHE"].get(str(row["coin"]).upper())
                if market_cache is not None:
                    market_cache.update({
                        "status": "WATCH",
                        "active_signal": False,
                        "signal_entry": None,
                        "signal_sl": None,
                        "signal_tp": None,
                    })
                resolved = True
                break

            # This strategy is built around a 15m setup: after one full candle
            # without a stop/target event, the original entry is no longer chased.
            age_seconds = (datetime.datetime.now(datetime.timezone.utc) - row["created_at"]).total_seconds()
            if not resolved and age_seconds >= 15 * 60:
                async with pool.acquire() as conn:
                    expired_id = await conn.fetchval("""UPDATE signals
                        SET status = 'EXPIRED', closed_at = NOW(), exit_reason = 'ENTRY_WINDOW_EXPIRED'
                        WHERE id = $1 AND status = 'ACTIVE'
                        RETURNING id""", row["id"])
                if expired_id:
                    market_cache = g["_MARKET_CACHE"].get(str(row["coin"]).upper())
                    if market_cache is not None:
                        market_cache.update({
                            "status": "WAIT",
                            "active_signal": False,
                            "signal_entry": None,
                            "signal_sl": None,
                            "signal_tp": None,
                        })
                    notifier = g.get("notify_signal_expired")
                    if notifier:
                        await notifier(dict(row))
                    logging.info("Live signal expired after 15m entry window: id=%s coin=%s", row["id"], row["coin"])

    async def market_loop():
        refreshed = checked = last_heartbeat = 0
        last_user_trade_monitor = 0
        while True:
            try:
                await ensure_score_schema()
                await check_live_signals()
                if time.time() - last_user_trade_monitor >= 60:
                    last_user_trade_monitor = time.time()
                    try:
                        await g["monitor_user_trades"]()
                    except Exception:
                        logging.exception("Manual user trade monitor failed")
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
            return "🧪 <b>Бэктест по всем монетам</b>\\nСделок не было."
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
        return "\\n".join(lines)

    g.update(STRATEGY_VERSION="v1.0-scalp15m", fetch_historical_klines=fetch,
             run_backtest=run_backtest, run_backtest_baseline=lambda *a, **kw: [],
             market_data_loop=market_loop,
             render_backtest=lambda coin, n, st: report(f"Бэктест · {coin}", st),
             render_backtest_all=report_all)

    # исправления старого бота без правки bot.py
    parse, notify, recent = g["_parse_klines"], g["notify_channel"], g["get_recent_signals"]

    def parse_sorted(payload):                     # свечи по времени
        data = (payload or {}).get("data")
        if data:
            data = sorted(data, key=lambda x: int(x["time"] if isinstance(x, dict) else x[0]))
        return parse({"data": data})

    async def notify_once(sig):                    # тестовый сигнал один раз
        if sig.get("entry_reason") == "TESTSIGNAL":
            return True
        return await notify(sig)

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