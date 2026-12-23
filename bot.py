import asyncio
import datetime
from decimal import Decimal
import html
import json
import logging
import math
import os
import time

import aiohttp
import asyncpg
from aiogram import Bot, Dispatcher, Router, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, ForceReply, BufferedInputFile
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiohttp import web
from signal_format import format_signal_message
from tradingview import tradingview_chart_url
from tradingview_webhook import handle_tradingview_webhook, tradingview_webhook_health
from trade_journal import calculate_realized_r, parse_positive_price, calculate_realized_pnl, classify_trade_price_state, format_journal_outcome
from risk_manager import calculate_position_plan, calculate_reward_targets
from signal_chart import render_signal_chart
from strategy_diagnostics import format_signal_funnel
from terminal_ui import (render_terminal_home, terminal_home_keyboard, render_market,
                          market_keyboard, section_keyboard, render_risk_page, render_settings_page,
                          render_coin_overview, render_technical_details)
from upscale_readonly import (fetch_demo_accounts, format_demo_accounts, fetch_demo_terminal, format_demo_terminal)
from upscale_execution import execute_demo_signal

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
SIGNAL_CHANNEL_ID = os.getenv("SIGNAL_CHANNEL_ID", "").strip()
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID", "").strip()
STRATEGY_VERSION = "v1.0-scalp15m"

COINS = ["BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "AVAX", "LINK", "SUI", "ZEC"]

BINGX_BASE = "https://open-api.bingx.com"
BINGX_SYMBOL = {coin: f"{coin}-USDT" for coin in COINS}

STATUS_EMOJI = {
    "NONE": "⚪", "WATCH": "🟡", "INTEREST_ZONE": "🔵",
    "WAIT": "🟡", "LONG": "🟢", "SHORT": "🔴",
}


DATA_NOTE = "📡 <i>Рыночные данные BingX</i>"

_MARKET_CACHE: dict[str, dict] = {}
_SESSION: aiohttp.ClientSession | None = None
_DB_POOL: asyncpg.Pool | None = None


async def record_upscale_execution_event(
    signal_id: int,
    coin: str,
    status: str,
    reason: str | None = None,
    order_id: str | None = None,
    order_status: str | None = None,
    risk_usd: str | None = None,
    leverage: str | None = None,
    sl_verified: bool | None = None,
    tp_verified: bool | None = None,
) -> bool:
    """Persist the latest execution decision for a signal; never leak API credentials."""
    if _DB_POOL is None:
        logging.error("Execution journal unavailable: PostgreSQL pool is missing")
        return False
    try:
        async with _DB_POOL.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO upscale_execution_journal
                    (signal_id, coin, status, reason, order_id, order_status,
                     risk_usd, leverage, sl_verified, tp_verified, updated_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, NOW())
                ON CONFLICT (signal_id) DO UPDATE SET
                    coin = EXCLUDED.coin,
                    status = EXCLUDED.status,
                    reason = COALESCE(EXCLUDED.reason, upscale_execution_journal.reason),
                    order_id = COALESCE(EXCLUDED.order_id, upscale_execution_journal.order_id),
                    order_status = COALESCE(EXCLUDED.order_status, upscale_execution_journal.order_status),
                    risk_usd = COALESCE(EXCLUDED.risk_usd, upscale_execution_journal.risk_usd),
                    leverage = COALESCE(EXCLUDED.leverage, upscale_execution_journal.leverage),
                    sl_verified = COALESCE(EXCLUDED.sl_verified, upscale_execution_journal.sl_verified),
                    tp_verified = COALESCE(EXCLUDED.tp_verified, upscale_execution_journal.tp_verified),
                    updated_at = NOW()
                """,
                int(signal_id), str(coin), str(status)[:24],
                str(reason)[:500] if reason else None,
                str(order_id)[:120] if order_id else None,
                str(order_status)[:40] if order_status else None,
                Decimal(str(risk_usd)) if risk_usd is not None else None,
                Decimal(str(leverage)) if leverage is not None else None,
                sl_verified, tp_verified,
            )
        return True
    except Exception:
        logging.exception("Could not persist Upscale execution journal event: signal=%s", signal_id)
        return False


async def is_auto_execution_paused() -> bool:
    """Fail closed: unavailable DB/control row always blocks new Demo entries."""
    if _DB_POOL is None:
        return True
    try:
        async with _DB_POOL.acquire() as conn:
            paused = await conn.fetchval(
                "SELECT paused FROM auto_execution_control WHERE id = 1"
            )
        return True if paused is None else bool(paused)
    except Exception:
        logging.exception("Could not read persistent auto-execution stop; blocking entries")
        return True


async def set_auto_execution_paused(paused: bool) -> None:
    """Persist the admin-controlled kill switch for new Demo entries only."""
    if _DB_POOL is None:
        raise RuntimeError("PostgreSQL недоступен: переключатель не изменён.")
    async with _DB_POOL.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO auto_execution_control (id, paused, updated_at)
            VALUES (1, $1, NOW())
            ON CONFLICT (id) DO UPDATE
            SET paused = EXCLUDED.paused, updated_at = NOW()
            """,
            bool(paused),
        )


_BOT: Bot | None = None
_OUTBOX_READY = False
_BACKTEST_ALL_RUNNING = False
# C4.1: защита live-сигналов от повторного логирования.
_LIVE_SIGNALS_SENT: set[str] = set()
_LIVE_SIGNALS_ORDER: list[str] = []
LIVE_SIGNALS_MAX_HISTORY = 1000
LIVE_SIGNALS_INTERVAL_SECONDS = 15 * 60

# C4.3 Этап 4: параметры обработки transactional outbox.
OUTBOX_POLL_INTERVAL_SECONDS = 30
OUTBOX_CLAIM_LEASE_SECONDS = 300
OUTBOX_MAX_ATTEMPTS = 8
OUTBOX_MAX_BACKOFF_SECONDS = 1800




def is_candle_closed(candle_t_ms: int, interval_ms: int = 4 * 3600 * 1000) -> bool:
    """True, если свеча с timestamp открытия t_ms уже закрыта."""
    if not candle_t_ms:
        return False
    now_ms = int(time.time() * 1000)
    delta = now_ms - candle_t_ms
    if delta < 0:
        return False
    return delta >= interval_ms


async def _get_json(url: str, params: dict) -> dict | None:
    try:
        async with _SESSION.get(url, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
            if resp.status != 200:
                return None
            return await resp.json(content_type=None)
    except Exception as e:
        logging.warning(f"BingX request failed ({url}, {params}): {e}")
        return None


def _parse_klines(payload: dict) -> list[dict]:
    data = payload.get("data") if payload else None
    if not data:
        return []
    candles = []
    for item in data:
        try:
            if isinstance(item, dict):
                raw_t = item.get("time", item.get("timestamp", item.get("t")))
                o = float(item.get("open"))
                h = float(item.get("high"))
                l = float(item.get("low"))
                c = float(item.get("close"))
                v = float(item.get("volume", 0) or 0)
            elif isinstance(item, (list, tuple)) and len(item) >= 6:
                raw_t = item[0]
                o, h, l, c, v = (float(item[1]), float(item[2]),
                                 float(item[3]), float(item[4]), float(item[5]))
            else:
                continue
            if raw_t is None:
                continue
            candles.append({"t": int(float(raw_t)), "o": o, "h": h, "l": l, "c": c, "v": v})
        except (TypeError, ValueError):
            continue
    return candles


def _sma(values: list[float], length: int) -> float | None:
    if len(values) < length:
        return None
    return sum(values[-length:]) / length


def _ema_series(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    series = [sum(values[:period]) / period]
    multiplier = 2 / (period + 1)
    for price in values[period:]:
        series.append((price - series[-1]) * multiplier + series[-1])
    return series


def _ema_last(values: list[float], period: int) -> float | None:
    series = _ema_series(values, period)
    return series[-1] if series else None


def compute_rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100 - (100 / (1 + rs)), 1)


def compute_macd(closes: list[float], fast=12, slow=26, signal=9) -> dict | None:
    if len(closes) < slow + signal:
        return None
    ema_fast = _ema_series(closes, fast)
    ema_slow = _ema_series(closes, slow)
    offset = len(ema_fast) - len(ema_slow)
    macd_line = [ema_fast[i + offset] - ema_slow[i] for i in range(len(ema_slow))]
    if len(macd_line) < signal:
        return None
    signal_line = _ema_series(macd_line, signal)
    macd_val = macd_line[-1]
    signal_val = signal_line[-1]
    return {"macd": macd_val, "signal": signal_val, "hist": macd_val - signal_val}


def compute_atr(candles: list[dict], period: int = 14) -> float | None:
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        h, l, prev_c = candles[i]["h"], candles[i]["l"], candles[i - 1]["c"]
        trs.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


# ============================================================
# ШАГ 5 (исправлен): Определение рыночного режима
# ADX считается на ВСЕЙ истории до idx, а не на окне 100 свечей
# ============================================================

ADX_TREND_THRESHOLD = 20.0
ATR_VOLATILE_PCT = 4.0


def compute_adx(candles: list[dict], period: int = 14) -> float | None:
    """ADX по Уайлдеру. Возвращает последнее значение ADX."""
    if len(candles) < period * 2:
        return None

    trs, plus_dm, minus_dm = [], [], []
    for i in range(1, len(candles)):
        h, l = candles[i]["h"], candles[i]["l"]
        prev_h, prev_l, prev_c = candles[i - 1]["h"], candles[i - 1]["l"], candles[i - 1]["c"]

        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        up_move = h - prev_h
        down_move = prev_l - l

        plus_dm.append(up_move if (up_move > down_move and up_move > 0) else 0.0)
        minus_dm.append(down_move if (down_move > up_move and down_move > 0) else 0.0)
        trs.append(tr)

    def wilder(values: list[float], p: int) -> list[float]:
        if len(values) < p:
            return []
        result = [sum(values[:p])]
        for v in values[p:]:
            result.append(result[-1] - result[-1] / p + v)
        return result

    atr_series = wilder(trs, period)
    plus_di_series = wilder(plus_dm, period)
    minus_di_series = wilder(minus_dm, period)

    if not atr_series or not plus_di_series or not minus_di_series:
        return None

    n = min(len(atr_series), len(plus_di_series), len(minus_di_series))
    atr_series = atr_series[-n:]
    plus_di_series = plus_di_series[-n:]
    minus_di_series = minus_di_series[-n:]

    dx_series = []
    for p_di, m_di in zip(plus_di_series, minus_di_series):
        s = p_di + m_di
        dx_series.append(100 * abs(p_di - m_di) / s if s else 0.0)

    if len(dx_series) < period:
        return None
    # ADX — обычное усреднение Уайлдера над DX (0-100)
    adx = sum(dx_series[:period]) / period
    for dx in dx_series[period:]:
        adx = (adx * (period - 1) + dx) / period
    return adx

def classify_regime(candles: list[dict], idx: int) -> str:
    """TREND_UP / TREND_DOWN / RANGE / VOLATILE / UNKNOWN.
    ADX считается на всей истории до idx включительно (без утечки будущего)."""
    history = candles[:idx + 1]
    if len(history) < 30:
        return "UNKNOWN"

    adx = compute_adx(history)
    atr = compute_atr(history)
    price = history[-1]["c"]
    atr_pct = (atr / price * 100) if (atr and price) else 0.0

    if atr_pct > ATR_VOLATILE_PCT:
        return "VOLATILE"

    if adx is None:
        return "UNKNOWN"

    if adx < ADX_TREND_THRESHOLD:
        return "RANGE"

    closes = [c["c"] for c in history]
    sma20 = _sma(closes, 20)
    sma50 = _sma(closes, 50)

    if sma20 and sma50:
        if sma20 > sma50:
            return "TREND_UP"
        return "TREND_DOWN"

    return "UNKNOWN"


def describe_ema(price: float, ema20: float | None, ema50: float | None) -> str:
    if ema20 is None or ema50 is None:
        return "Недостаточно данных"
    if price > ema20 > ema50:
        return "Цена выше EMA20 и EMA50"
    if price < ema20 < ema50:
        return "Цена ниже EMA20 и EMA50"
    return "Цена между EMA20 и EMA50"


# MACD description helper; keep each return on its own line.
def describe_macd(macd: dict | None) -> str:
    if macd is None:
        return "Недостаточно данных"
    if macd["hist"] > 0:
        return "Бычье пересечение"
    if macd["hist"] < 0:
        return "Медвежье пересечение"
    return "Нейтрально"


def describe_volume(volumes: list[float]) -> str:
    if len(volumes) < 21:
        return "Недостаточно данных"
    avg = sum(volumes[-21:-1]) / 20
    last = volumes[-1]
    if avg == 0:
        return "Недостаточно данных"
    if last > avg * 1.2:
        return "Растёт"
    if last < avg * 0.8:
        return "Падает"
    return "Средний"


async def fetch_coin_data(coin: str) -> dict:
    symbol = BINGX_SYMBOL[coin]

    klines = await _get_json(
        f"{BINGX_BASE}/openApi/swap/v2/quote/klines",
        {"symbol": symbol, "interval": "4h", "limit": 100},
    )
    candles = _parse_klines(klines) if klines else []
    closes = [c["c"] for c in candles]
    volumes = [c["v"] for c in candles]

    price = closes[-1] if closes else None
    change_24h = None
    if len(closes) >= 7 and closes[-7]:
        change_24h = round((closes[-1] - closes[-7]) / closes[-7] * 100, 2)

    trend = "Недостаточно данных"
    sma20, sma50 = _sma(closes, 20), _sma(closes, 50)
    if sma20 and sma50:
        if sma20 > sma50 * 1.002:
            trend = "Восходящий"
        elif sma20 < sma50 * 0.998:
            trend = "Нисходящий"
        else:
            trend = "Боковой"

    if price is None:
        price_payload = await _get_json(
            f"{BINGX_BASE}/openApi/swap/v2/quote/price", {"symbol": symbol}
        )
        try:
            price = float(price_payload["data"]["price"])
        except (TypeError, KeyError, ValueError):
            price = None

    rsi = compute_rsi(closes)
    macd = compute_macd(closes)
    atr = compute_atr(candles)
    ema20 = _ema_last(closes, 20)
    ema50 = _ema_last(closes, 50)

    return {
        "coin": coin,
        "status": "NONE",
        "price": price,
        "change_24h": change_24h,
        "trend": trend,
        "rsi": rsi,
        "macd_desc": describe_macd(macd),
        "macd_hist": macd["hist"] if macd else None,
        "ema_desc": describe_ema(price, ema20, ema50) if price else "Недостаточно данных",
        "atr": atr,
        "atr_pct": round(atr / price * 100, 2) if atr and price else None,
        "volume_desc": describe_volume(volumes),
        "updated_at": time.time(),
        "ok": price is not None,
    }


async def fetch_historical_klines(symbol: str, interval: str = "4h", target: int = 1000) -> list[dict]:
    """Fetch a deduplicated, chronological candle history from BingX."""
    if target <= 0:
        return []

    all_by_time: dict[int, dict] = {}
    end_time = None
    for _ in range(10):
        if len(all_by_time) >= target:
            break
        params = {"symbol": symbol, "interval": interval, "limit": 500}
        if end_time is not None:
            params["endTime"] = end_time
        payload = await _get_json(f"{BINGX_BASE}/openApi/swap/v2/quote/klines", params)
        raw = payload.get("data") if payload else None
        if not raw:
            break

        batch_by_time: dict[int, dict] = {}
        for item in raw:
            try:
                if isinstance(item, dict):
                    t = int(item.get("time"))
                    o, h, l, c = (float(item.get("open")), float(item.get("high")),
                                  float(item.get("low")), float(item.get("close")))
                    v = float(item.get("volume", 0) or 0)
                elif isinstance(item, (list, tuple)) and len(item) >= 6:
                    t = int(item[0])
                    o, h, l, c, v = (float(item[1]), float(item[2]),
                                      float(item[3]), float(item[4]), float(item[5]))
                else:
                    continue
                prices = (o, h, l, c)
                if (t <= 0 or not all(math.isfinite(value) and value > 0 for value in prices)
                        or not math.isfinite(v) or v < 0
                        or l > min(o, c) or h < max(o, c) or l > h):
                    continue
                batch_by_time[t] = {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}
            except (TypeError, ValueError, OverflowError):
                continue

        if not batch_by_time:
            break
        batch = sorted(batch_by_time.values(), key=lambda x: x["t"])
        existing_min_t = min(all_by_time) if all_by_time else None
        if existing_min_t is not None:
            batch = [candle for candle in batch if candle["t"] < existing_min_t]
        if not batch:
            # The endpoint did not move the history window backwards; avoid looping on duplicates.
            break

        for candle in batch:
            all_by_time[candle["t"]] = candle
        next_end_time = batch[0]["t"] - 1
        if end_time is not None and next_end_time >= end_time:
            logging.warning("BingX kline pagination did not move backwards for %s", symbol)
            break
        end_time = next_end_time

    candles = sorted(all_by_time.values(), key=lambda x: x["t"])
    return candles[-target:]


BT_ZONE_LOOKBACK = 40
BT_PIVOT_WINDOW = 2
BT_RR_TARGET = 2.0
BT_FEE_R = 0.05
BT_BREAKOUT_MARGIN = 0.005
BT_RETEST_TOLERANCE = 0.006
BT_RETEST_WINDOW = 8


def find_pivot_level(candles: list[dict], end_idx: int, lookback: int, side: str,
                      pivot_window: int = BT_PIVOT_WINDOW) -> float | None:
    """Самый значимый пивот в окне."""
    start = max(end_idx - lookback, pivot_window)
    pivots = []
    for idx in range(start, end_idx - 2):
        lo, hi = idx - pivot_window, idx + pivot_window + 1
        if lo < 0 or hi > len(candles):
            continue
        segment = candles[lo:hi]
        center = candles[idx]
        if side == "low":
            if center["l"] == min(c["l"] for c in segment):
                pivots.append(center["l"])
        else:
            if center["h"] == max(c["h"] for c in segment):
                pivots.append(center["h"])
    if not pivots:
        return None
    return max(pivots) if side == "high" else min(pivots)


def run_backtest(candles: list[dict], zone_lookback=BT_ZONE_LOOKBACK, rr_target=BT_RR_TARGET,
                  fee_r=BT_FEE_R, breakout_margin=BT_BREAKOUT_MARGIN,
                  retest_tolerance=BT_RETEST_TOLERANCE, retest_window=BT_RETEST_WINDOW) -> list[dict]:
    """Стратегия: пробой значимого уровня + ретест. Цель 2R."""
    n = len(candles)
    trades = []
    pending: list[dict] = []
    i = zone_lookback + BT_PIVOT_WINDOW + 2

    while i < n - 1:
        sig = candles[i]

        pending = [p for p in pending if i - p["breakout_i"] <= retest_window]

        triggered = None
        for p in pending:
            if p["dir"] == "LONG":
                retest_touch = sig["l"] <= p["level"] * (1 + retest_tolerance)
                holds = sig["c"] > p["level"]
                bullish = sig["c"] > sig["o"]
                if retest_touch and holds and bullish:
                    triggered = p
                    break
            else:
                retest_touch = sig["h"] >= p["level"] * (1 - retest_tolerance)
                holds = sig["c"] < p["level"]
                bearish = sig["c"] < sig["o"]
                if retest_touch and holds and bearish:
                    triggered = p
                    break

        if triggered:
            pending = [p for p in pending if p is not triggered]
            direction = triggered["dir"]
            level = triggered["level"]

            # Фильтр: торгуем только SHORT в TREND_DOWN
            regime = classify_regime(candles, i)
            if regime != "TREND_DOWN" or direction != "SHORT":
                pending = [p for p in pending if p is not triggered]
                i += 1
                continue

            if i + 1 >= n:
                break
            entry = candles[i + 1]["o"]

            if direction == "LONG":
                sl = min(level * (1 - 0.005), sig["l"] * 0.998)
                risk = entry - sl
            else:
                sl = max(level * (1 + 0.005), sig["h"] * 1.002)
                risk = sl - entry

            if risk <= 0:
                i += 1
                continue

            tp = entry + rr_target * risk if direction == "LONG" else entry - rr_target * risk

            exit_r, exit_i = None, None
            for k in range(i + 1, n):
                c = candles[k]
                if direction == "LONG":
                    hit_sl, hit_tp = c["l"] <= sl, c["h"] >= tp
                else:
                    hit_sl, hit_tp = c["h"] >= sl, c["l"] <= tp
                if hit_sl:
                    exit_r, exit_i = -1.0, k
                    break
                if hit_tp:
                    exit_r, exit_i = rr_target, k
                    break

            if exit_r is None:
                last = candles[-1]["c"]
                exit_r = (last - entry) / risk if direction == "LONG" else (entry - last) / risk
                exit_i = n - 1

            exit_r -= fee_r
            trades.append({
                "dir": direction,
                "entry_i": i + 1,
                "exit_i": exit_i,
                "r": round(exit_r, 2),
                "regime": regime,
                "entry_time": candles[i + 1].get("t"),
                "exit_time": candles[exit_i].get("t"),
            })
            pending = []
            i = exit_i + 1
            continue

        resistance = find_pivot_level(candles, i, zone_lookback, "high")
        support = find_pivot_level(candles, i, zone_lookback, "low")

        recent_vol = [c["v"] for c in candles[max(0, i - 10):i]]
        avg_vol = sum(recent_vol) / len(recent_vol) if recent_vol else 0
        vol_ok = avg_vol == 0 or sig["v"] >= avg_vol

        if resistance and sig["c"] > resistance * (1 + breakout_margin) and vol_ok:
            already_pending = any(p["dir"] == "LONG" and p["level"] == resistance for p in pending)
            if not already_pending:
                pending.append({"level": resistance, "dir": "LONG", "breakout_i": i})

        if support and sig["c"] < support * (1 - breakout_margin) and vol_ok:
            already_pending = any(p["dir"] == "SHORT" and p["level"] == support for p in pending)
            if not already_pending:
                pending.append({"level": support, "dir": "SHORT", "breakout_i": i})

        i += 1

    return trades


def evaluate_last_candle(candles: list[dict], diagnostics: dict | None = None) -> dict | None:
    """Checks the existing live SHORT strategy; optional counters explain rejected setups."""
    stats = diagnostics if diagnostics is not None else {}
    # Each evaluation must start with clean counters; callers may reuse a dict.
    stats["history"] = {}
    stats["latest_stats"] = {}
    stats.pop("latest", None)
    stats.pop("blocking_setup", None)
    diagnostic_index = -1

    def count(key: str) -> None:
        bucket = stats["latest_stats"] if diagnostic_index == len(candles) - 1 else stats["history"]
        bucket[key] = bucket.get(key, 0) + 1

    if not candles:
        stats["result"] = "no_candles"
        return None
    if len(candles) < 100:
        stats["result"] = "insufficient_candles"
        stats["closed_candles"] = len(candles)
        return None

    n = len(candles)
    last_idx = n - 1
    candle_time = candles[last_idx].get("t")
    if candle_time is None:
        stats["result"] = "missing_last_candle_timestamp"
        return None

    latest = candles[last_idx]
    latest_support = find_pivot_level(candles, last_idx, BT_ZONE_LOOKBACK, "low")
    latest_resistance = find_pivot_level(candles, last_idx, BT_ZONE_LOOKBACK, "high")
    recent_volumes = [c["v"] for c in candles[max(0, last_idx - 10):last_idx]]
    latest_avg_volume = sum(recent_volumes) / len(recent_volumes) if recent_volumes else 0
    latest_vol_ok = latest_avg_volume == 0 or latest["v"] >= latest_avg_volume
    latest_regime = classify_regime(candles, last_idx)

    def distance_pct(price: float, level: float | None) -> float | None:
        if level is None or level == 0:
            return None
        return (price - level) / level * 100

    latest_short_breakout = bool(latest_support and latest["c"] < latest_support * (1 - BT_BREAKOUT_MARGIN))
    latest_long_breakout = bool(latest_resistance and latest["c"] > latest_resistance * (1 + BT_BREAKOUT_MARGIN))
    stats["latest"] = {
        "candle_time": candle_time, "regime": latest_regime,
        "volume": latest.get("v"), "avg_volume_10": latest_avg_volume, "vol_ok": latest_vol_ok,
        "support": latest_support, "resistance": latest_resistance,
        "distance_to_support_pct": distance_pct(latest["c"], latest_support),
        "distance_to_resistance_pct": distance_pct(latest["c"], latest_resistance),
        "short_breakout": latest_short_breakout, "short_breakout_vol_ok": latest_short_breakout and latest_vol_ok,
        "long_breakout": latest_long_breakout, "long_breakout_vol_ok": latest_long_breakout and latest_vol_ok,
        "result": "evaluating_latest_candle",
    }

    pending: list[dict] = []
    i = BT_ZONE_LOOKBACK + BT_PIVOT_WINDOW + 2

    while i <= last_idx:
        diagnostic_index = i
        sig = candles[i]
        pending = [p for p in pending if i - p["breakout_i"] <= BT_RETEST_WINDOW]

        triggered = None
        for p in pending:
            if p["dir"] == "LONG":
                retest_touch = sig["l"] <= p["level"] * (1 + BT_RETEST_TOLERANCE)
                holds = sig["c"] > p["level"]
                bullish = sig["c"] > sig["o"]
                if retest_touch and holds and bullish:
                    triggered = p
                    break
            else:
                retest_touch = sig["h"] >= p["level"] * (1 - BT_RETEST_TOLERANCE)
                holds = sig["c"] < p["level"]
                bearish = sig["c"] < sig["o"]
                if retest_touch and holds and bearish:
                    triggered = p
                    break

        if triggered is not None:
            count("retest_triggered")
            pending = [p for p in pending if p is not triggered]
            direction = triggered["dir"]
            level = triggered["level"]
            regime = classify_regime(candles, i)

            if direction != "SHORT":
                count("retest_rejected_direction")
                i += 1
                continue
            if regime != "TREND_DOWN":
                count("retest_rejected_regime_" + str(regime))
                i += 1
                continue

            if i == last_idx:
                entry = sig["c"]
                sl = max(level * (1 + 0.005), sig["h"] * 1.002)
                risk = sl - entry
                if risk <= 0:
                    count("retest_rejected_invalid_risk")
                    stats["result"] = "invalid_risk_on_latest_candle"
                    stats["latest"]["result"] = "invalid_risk_on_latest_candle"
                    stats["latest"]["rejected_signal"] = {
                        "direction": "SHORT", "entry_price": entry,
                        "sl_price": sl, "risk": risk,
                    }
                    return None
                tp = entry - BT_RR_TARGET * risk
                stats["result"] = "signal_found"
                stats["latest"]["result"] = "signal_found"
                stats["latest"]["signal"] = {"direction": "SHORT", "entry_price": entry, "sl_price": sl, "tp_price": tp, "rr": BT_RR_TARGET}
                return {
                    "direction": "SHORT",
                    "level": level,
                    "entry_price": entry,
                    "sl_price": sl,
                    "tp_price": tp,
                    "rr": BT_RR_TARGET,
                    "regime": regime,
                    "candle_time": candle_time,
                    "reason": "TREND_DOWN + пробой уровня + ретест + объём",
                }

            if i + 1 > last_idx:
                stats["result"] = "no_next_candle"
                return None

            entry = candles[i + 1]["o"]
            sl = max(level * (1 + 0.005), sig["h"] * 1.002)
            risk = sl - entry
            if risk <= 0:
                count("historical_retest_invalid_risk")
                i += 1
                continue
            tp = entry - BT_RR_TARGET * risk

            pending = []
            exit_i = None
            for k in range(i + 1, last_idx + 1):
                candle = candles[k]
                if candle["h"] >= sl:
                    exit_i = k
                    break
                if candle["l"] <= tp:
                    exit_i = k
                    break

            if exit_i is None:
                count("historical_retest_unresolved")
                stats["result"] = "historical_setup_unresolved"
                stats["blocking_setup"] = {
                    "status": "unresolved", "direction": direction,
                    "trigger_candle_time": sig.get("t"), "age_candles": last_idx - i,
                    "entry_price": entry, "sl_price": sl, "tp_price": tp,
                }
                stats["latest"]["result"] = "blocked_by_historical_setup_unresolved"
                return None
            if exit_i >= last_idx:
                count("historical_retest_exited_on_latest_candle")
                stats["result"] = "historical_setup_exited_on_latest_candle"
                stats["blocking_setup"] = {
                    "status": "exited_on_latest_candle", "direction": direction,
                    "trigger_candle_time": sig.get("t"), "age_candles": last_idx - i,
                    "entry_price": entry, "sl_price": sl, "tp_price": tp,
                }
                stats["latest"]["result"] = "blocked_by_historical_setup_exit_on_latest"
                return None

            count("historical_retest_not_latest")
            i = exit_i + 1
            continue

        resistance = find_pivot_level(candles, i, BT_ZONE_LOOKBACK, "high")
        support = find_pivot_level(candles, i, BT_ZONE_LOOKBACK, "low")

        recent_vol = [c["v"] for c in candles[max(0, i - 10):i]]
        avg_vol = sum(recent_vol) / len(recent_vol) if recent_vol else 0
        vol_ok = avg_vol == 0 or sig["v"] >= avg_vol

        long_breakout = bool(resistance and sig["c"] > resistance * (1 + BT_BREAKOUT_MARGIN))
        short_breakout = bool(support and sig["c"] < support * (1 - BT_BREAKOUT_MARGIN))
        if long_breakout and not vol_ok:
            count("breakout_rejected_volume_long")
        if short_breakout and not vol_ok:
            count("breakout_rejected_volume_short")

        if long_breakout and vol_ok:
            count("breakout_detected_long")
            already_pending = any(
                p["dir"] == "LONG" and p["level"] == resistance for p in pending
            )
            if not already_pending:
                pending.append({"level": resistance, "dir": "LONG", "breakout_i": i})

        if short_breakout and vol_ok:
            count("breakout_detected_short")
            already_pending = any(
                p["dir"] == "SHORT" and p["level"] == support for p in pending
            )
            if not already_pending:
                pending.append({"level": support, "dir": "SHORT", "breakout_i": i})

        i += 1

    latest_stats = stats["latest_stats"]
    # Prefer the most actionable reason for the latest candle. Retest evaluation
    # happens before breakout detection, so it takes precedence when it triggered.
    if latest_stats.get("retest_triggered"):
        result = "latest_retest_rejected_or_not_signal"
    elif latest_stats.get("breakout_rejected_volume_short") or (
        latest_short_breakout and not latest_vol_ok
    ):
        result = "latest_short_breakout_rejected_by_volume"
    elif latest_stats.get("breakout_detected_short") or latest_short_breakout:
        result = "latest_short_breakout_seen_but_no_valid_retest"
    elif latest_long_breakout and not latest_vol_ok:
        result = "latest_long_breakout_rejected_by_volume"
    elif latest_stats.get("breakout_detected_long") or latest_long_breakout:
        result = "latest_only_long_breakout_but_strategy_is_short_only"
    else:
        result = "latest_no_qualifying_breakout"
    stats["latest"]["result"] = result
    stats["result"] = result
    return None



async def save_live_signal(sig: dict, source: str = "live") -> int:
    """Сохраняет сигнал с указанным source. Возвращает ID или -1 при дубле/ошибке."""
    if _DB_POOL is None:
        logging.error("save_live_signal skipped: PostgreSQL is not connected")
        return -1
    if source == "live" and not _OUTBOX_READY:
        logging.error(
            "save_live_signal skipped: Outbox schema is not ready; "
            "refusing to create a live signal without a durable delivery task"
        )
        return -1
    try:
        coin = str(sig.get("coin", "")).upper().strip()
        direction = str(sig.get("direction", "")).upper().strip()
        entry = float(sig.get("entry_price"))
        sl = float(sig.get("sl_price", sig.get("stop_loss")))
        tp = float(sig.get("tp_price", sig.get("take_profit")))
        rr = float(sig.get("rr"))
        regime = str(sig.get("regime", "UNKNOWN"))
        reason = str(sig.get("reason", sig.get("entry_reason", "")))
        score = sig.get("score")
        score = int(score) if score is not None else None
        if score is not None and not 0 <= score <= 100:
            raise ValueError("score must be between 0 and 100")
        source = str(source).strip().lower()
        if source not in ("live", "test"):
            raise ValueError("source must be live or test")
        if not coin or direction not in ("LONG", "SHORT"):
            raise ValueError("missing coin or invalid direction")
        if not all(math.isfinite(v) and v > 0 for v in (entry, sl, tp, rr)):
            raise ValueError("entry/SL/TP/RR must be finite positive numbers")
        if direction == "SHORT" and not (sl > entry > tp):
            raise ValueError("SHORT requires SL > entry > TP")
        if direction == "LONG" and not (tp > entry > sl):
            raise ValueError("LONG requires TP > entry > SL")
        async with _DB_POOL.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", coin)
                existing = await conn.fetchval("""
                    SELECT id FROM signals
                    WHERE coin = $1 AND source = $2 AND status = 'ACTIVE'
                    LIMIT 1
                """, coin, source)
                if existing is not None:
                    logging.info("Live signal skipped: active signal already exists for %s (id=%s)", coin, existing)
                    return -1
                cooling = await conn.fetchval("""
                    SELECT id FROM signals
                    WHERE coin = $1 AND source = $2
                      AND (status IN ('WIN', 'LOSS')
                           OR (status = 'CLOSED' AND result_r IS NOT NULL))
                      AND closed_at >= NOW() - INTERVAL '4 hours'
                    ORDER BY closed_at DESC LIMIT 1
                """, coin, source)
                if cooling is not None:
                    logging.info("Live signal skipped: 4h cooldown for %s after id=%s", coin, cooling)
                    return -1
                row = await conn.fetchrow("""
                    INSERT INTO signals
                        (coin, direction, entry_price, stop_loss, take_profit,
                         status, entry_reason, strategy_version, source, regime, score)
                    VALUES ($1, $2, $3, $4, $5, 'ACTIVE', $6, $7, $8, $9, $10)
                    ON CONFLICT DO NOTHING
                    RETURNING id
                """, coin, direction, entry, sl, tp, reason, STRATEGY_VERSION, source, regime, score)
                if row is None:
                    logging.info("Live signal insert ignored by database constraint for %s", coin)
                    return -1
                signal_id = int(row["id"])
                payload = {
                    "coin": coin,
                    "direction": direction,
                    "entry_price": entry,
                    "sl_price": sl,
                    "tp_price": tp,
                    "rr": rr,
                    "regime": regime,
                    "reason": reason,
                    "score": score,
                    "score_items": sig.get("score_items", []),
                    "indicators": sig.get("indicators", {}),
                    "news_context": sig.get("news_context", {}),
                    "chart_candles": sig.get("chart_candles", []),
                }
                await conn.execute("""
                    INSERT INTO outbox (signal_id, kind, payload)
                    VALUES ($1, 'telegram_channel', $2)
                """, signal_id, json.dumps(payload))
                logging.info(
                    "Live signal and outbox task saved: id=%s coin=%s direction=%s",
                    signal_id, coin, direction,
                )
                return signal_id
    except Exception:
        logging.exception("save_live_signal failed")
        return -1


async def notify_channel(sig: dict) -> bool:
    """Публикует сигнал в канал; ошибки не прерывают live-цикл."""
    if not SIGNAL_CHANNEL_ID:
        logging.error("notify_channel skipped: SIGNAL_CHANNEL_ID is empty")
        return False
    try:
        coin = str(sig.get("coin", "UNKNOWN")).upper()
        direction = str(sig.get("direction", "")).upper()
        entry = float(sig.get("entry_price"))
        sl = float(sig.get("sl_price", sig.get("stop_loss")))
        tp = float(sig.get("tp_price", sig.get("take_profit")))
        rr = float(sig.get("rr"))
        regime = str(sig.get("regime", "UNKNOWN"))
        if direction not in ("LONG", "SHORT") or not all(
            math.isfinite(v) and v > 0 for v in (entry, sl, tp, rr)
        ):
            raise ValueError("invalid signal values")
        if direction == "SHORT" and not (sl > entry > tp):
            raise ValueError("invalid SHORT entry/SL/TP relationship")
        if direction == "LONG" and not (tp > entry > sl):
            raise ValueError("invalid LONG entry/SL/TP relationship")
        bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        try:
            text = format_signal_message({
                **sig,
                "coin": coin,
                "direction": direction,
                "entry_price": entry,
                "sl_price": sl,
                "tp_price": tp,
                "score": sig.get("score"),
                "reason": sig.get("reason", regime),
            })
            chart_candles = sig.get("chart_candles") or []
            if chart_candles:
                try:
                    chart_bytes = render_signal_chart(
                        chart_candles, coin, direction, entry, sl
                    )
                    await bot.send_photo(
                        chat_id=SIGNAL_CHANNEL_ID,
                        photo=BufferedInputFile(chart_bytes, filename=f"{coin.lower()}_signal.png"),
                        caption=f"📊 {coin}/USDT · 15м · {direction}\nАвторский график по закрытым свечам BingX; не скриншот TradingView.",
                    )
                except Exception:
                    # Chart failure must not block a valid signal from reaching the channel.
                    logging.exception("Could not render/send chart for %s", coin)
            await bot.send_message(
                chat_id=SIGNAL_CHANNEL_ID,
                text=text,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(
                        text="📈 Открыть в TradingView",
                        url=tradingview_chart_url(coin),
                    )
                ]]),
            )
        finally:
            await bot.session.close()
        logging.info("Live signal published: coin=%s direction=%s", coin, direction)
        return True
    except Exception:
        logging.exception("notify_channel failed")
        return False


async def notify_signal_expired(sig: dict) -> bool:
    """Best-effort channel notice when a 15m entry window expires without a fill."""
    if not SIGNAL_CHANNEL_ID:
        return False
    coin = str(sig.get("coin", "UNKNOWN")).upper()
    direction = str(sig.get("direction", "")).upper()
    try:
        bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        try:
            await bot.send_message(
                chat_id=SIGNAL_CHANNEL_ID,
                text=(
                    f"⛔ <b>СИГНАЛ ОТМЕНЁН · {html.escape(coin)} {html.escape(direction)}</b>\n"
                    "Окно входа по 15-минутному сетапу истекло: стоп и тейк не были достигнуты. "
                    "Не открывай позицию по старому сообщению; дождись нового подтверждённого сигнала."
                ),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="📈 Открыть в TradingView", url=tradingview_chart_url(coin))
                ]]),
            )
        finally:
            await bot.session.close()
        return True
    except Exception:
        logging.exception("Could not send expired signal notice for %s", coin)
        return False


async def outbox_worker() -> None:
    """Доставляет PENDING-задачи Outbox с ограниченными повторами и backoff."""
    while True:
        if _DB_POOL is None:
            await asyncio.sleep(OUTBOX_POLL_INTERVAL_SECONDS)
            continue

        task = None
        try:
            # Короткая транзакция атомарно забирает одну задачу.
            # Lease не даёт другому worker забрать её, пока выполняется отправка.
            async with _DB_POOL.acquire() as conn:
                async with conn.transaction():
                    task = await conn.fetchrow(
                        """
                        WITH candidate AS (
                            SELECT id
                            FROM outbox
                            WHERE status = 'PENDING'
                              AND kind = 'telegram_channel'
                              AND next_attempt_at <= NOW()
                            ORDER BY next_attempt_at, id
                            LIMIT 1
                            FOR UPDATE SKIP LOCKED
                        )
                        UPDATE outbox AS o
                        SET attempts = o.attempts + 1,
                            next_attempt_at = NOW() + ($1::int * INTERVAL '1 second')
                        FROM candidate
                        WHERE o.id = candidate.id
                        RETURNING o.id, o.signal_id, o.payload, o.attempts
                        """,
                        OUTBOX_CLAIM_LEASE_SECONDS,
                    )
        except Exception:
            logging.exception("Outbox worker failed to claim a task")
            await asyncio.sleep(OUTBOX_POLL_INTERVAL_SECONDS)
            continue

        if task is None:
            await asyncio.sleep(OUTBOX_POLL_INTERVAL_SECONDS)
            continue

        outbox_id = int(task["id"])
        attempts = int(task["attempts"])
        error_text = None
        sent = False

        try:
            payload = task["payload"]
            # asyncpg обычно возвращает JSONB как str без пользовательского codec.
            if isinstance(payload, str):
                payload = json.loads(payload)
            if not isinstance(payload, dict):
                raise ValueError("Outbox payload must be a JSON object")
            sent = await notify_channel(payload)
            if not sent:
                raise RuntimeError("notify_channel returned False")
        except Exception as exc:
            error_text = str(exc)[:2000]
            logging.warning(
                "Outbox delivery failed: id=%s signal_id=%s attempt=%s error=%s",
                outbox_id, task["signal_id"], attempts, error_text,
            )

        try:
            async with _DB_POOL.acquire() as conn:
                if sent:
                    await conn.execute(
                        """
                        UPDATE outbox
                        SET status = 'SENT',
                            sent_at = NOW(),
                            last_error = NULL
                        WHERE id = $1 AND status = 'PENDING'
                        """,
                        outbox_id,
                    )
                    logging.info(
                        "Outbox delivery succeeded: id=%s signal_id=%s attempts=%s",
                        outbox_id, task["signal_id"], attempts,
                    )
                else:
                    if attempts >= OUTBOX_MAX_ATTEMPTS:
                        status = "FAILED"
                        delay_seconds = 0
                    else:
                        status = "PENDING"
                        delay_seconds = min(
                            30 * (2 ** max(0, attempts - 1)),
                            OUTBOX_MAX_BACKOFF_SECONDS,
                        )
                    await conn.execute(
                        """
                        UPDATE outbox
                        SET status = $2,
                            last_error = $3,
                            next_attempt_at = NOW() + ($4::int * INTERVAL '1 second')
                        WHERE id = $1 AND status = 'PENDING'
                        """,
                        outbox_id, status, error_text or "Unknown delivery error",
                        delay_seconds,
                    )
                    logging.info(
                        "Outbox task rescheduled: id=%s status=%s attempts=%s delay_seconds=%s",
                        outbox_id, status, attempts, delay_seconds,
                    )
        except Exception:
            # Если Telegram принял сообщение, а запись SENT не сохранилась,
            # задача может быть отправлена повторно после lease. Это at-least-once delivery.
            logging.exception("Outbox worker failed to persist delivery result: id=%s", outbox_id)


async def outbox_worker_supervisor() -> None:
    """Перезапускает outbox_worker при неожиданном завершении."""
    while True:
        try:
            await outbox_worker()
        except asyncio.CancelledError:
            logging.info("Outbox worker supervisor cancelled")
            raise
        except Exception:
            logging.exception("outbox_worker crashed, restarting in 10s")
            await asyncio.sleep(10)


def evaluate_signal_candle_outcome(signal: dict, candle: dict) -> dict | None:
    """Evaluate one closed OHLC candle; if both levels are touched, assume SL first."""
    try:
        direction = str(signal.get("direction", "")).upper()
        entry = float(signal["entry_price"])
        sl = float(signal["stop_loss"])
        tp = float(signal["take_profit"])
        high = float(candle["h"])
        low = float(candle["l"])
        values = (entry, sl, tp, high, low)
        if direction not in ("LONG", "SHORT") or not all(
            math.isfinite(v) and v > 0 for v in values
        ):
            return None
        # Reject malformed candle ranges and stop/target levels on the wrong side.
        if low > high:
            return None
        if direction == "LONG":
            if not sl < entry < tp:
                return None
        elif not tp < entry < sl:
            return None

        risk = abs(entry - sl)
        if risk <= 0:
            return None
        if direction == "SHORT":
            hit_sl = high >= sl
            hit_tp = low <= tp
        else:
            hit_sl = low <= sl
            hit_tp = high >= tp
        if not hit_sl and not hit_tp:
            return None
        # If both levels are touched within one OHLC candle, conservatively count SL first.
        is_loss = hit_sl
        gross_r = -1.0 if is_loss else abs(tp - entry) / risk
        return {
            "status": "LOSS" if is_loss else "WIN",
            "result_r": round(gross_r - BT_FEE_R, 2),
        }
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _first_full_candle_ms(created_at, interval_ms: int = 4 * 3600 * 1000) -> int:
    """Не использует свечу, открывшуюся до сохранения сигнала."""
    created_ms = int(created_at.timestamp() * 1000)
    return ((created_ms + interval_ms - 1) // interval_ms) * interval_ms


async def check_live_signal_outcomes() -> None:
    """Отслеживает только live-сигналы и атомарно записывает первый подтверждённый TP/SL."""
    if _DB_POOL is None:
        return
    try:
        async with _DB_POOL.acquire() as conn:
            rows = await conn.fetch("""
                SELECT id, coin, direction, entry_price, stop_loss, take_profit, created_at
                FROM signals
                WHERE source = 'live' AND status = 'ACTIVE'
                ORDER BY created_at, id
            """)
    except Exception:
        logging.exception("Live outcome monitor could not load active signals")
        return

    if not rows:
        return

    by_coin: dict[str, list[dict]] = {}
    for row in rows:
        item = dict(row)
        by_coin.setdefault(str(item["coin"]).upper(), []).append(item)

    interval_ms = 4 * 3600 * 1000
    for coin, signals in by_coin.items():
        symbol = BINGX_SYMBOL.get(coin)
        if not symbol:
            logging.warning("Live outcome monitor: unsupported coin=%s", coin)
            continue
        try:
            candles = await fetch_historical_klines(symbol, interval="4h", target=200)
            if not candles:
                logging.warning("Live outcome monitor: no candles for %s", coin)
                continue
            closed_candles = [
                candle for candle in candles
                if candle.get("t") and is_candle_closed(int(candle["t"]), interval_ms)
            ]
            for signal in signals:
                first_candle_ms = _first_full_candle_ms(signal["created_at"], interval_ms)
                levels = {
                    "direction": signal["direction"],
                    "entry_price": signal["entry_price"],
                    "stop_loss": signal["stop_loss"],
                    "take_profit": signal["take_profit"],
                }
                for candle in closed_candles:
                    candle_ms = int(candle["t"])
                    if candle_ms < first_candle_ms:
                        continue
                    outcome = evaluate_signal_candle_outcome(levels, candle)
                    if outcome is None:
                        continue
                    closed_at_ms = candle_ms + interval_ms
                    # Условие status='ACTIVE' защищает от двойного закрытия при гонке/перезапуске.
                    async with _DB_POOL.acquire() as conn:
                        async with conn.transaction():
                            await conn.execute(
                                "SELECT pg_advisory_xact_lock(hashtext($1))",
                                coin,
                            )
                            updated_id = await conn.fetchval("""
                                UPDATE signals
                                SET status = $1,
                                    result_r = $2,
                                    closed_at = to_timestamp($3::double precision / 1000.0)
                                WHERE id = $4
                                  AND source = 'live'
                                  AND status = 'ACTIVE'
                                RETURNING id
                            """, outcome["status"], outcome["result_r"], closed_at_ms, signal["id"])
                    if updated_id is not None:
                        logging.info(
                            "LIVE SIGNAL CLOSED: id=%s coin=%s status=%s result_r=%+.2f candle_t=%s",
                            updated_id, coin, outcome["status"], outcome["result_r"], candle_ms,
                        )
                    break
        except Exception:
            logging.exception("Live outcome monitor failed for coin=%s", coin)


async def check_live_signals() -> None:
    """C4.1: ищет live-сигналы по всем монетам; только логирование."""
    found_count = 0
    checked_count = 0

    for coin in COINS:
        checked_count += 1
        try:
            symbol = BINGX_SYMBOL[coin]
            candles = await fetch_historical_klines(symbol, interval="4h", target=200)

            if not candles:
                logging.warning("Live signals: %s — no candles received", coin)
                continue

            last_t = candles[-1].get("t")
            if not last_t:
                logging.warning(
                    "Live signals: %s — invalid candle timestamp",
                    coin
                )
                continue

            logging.info(
                "Live check: coin=%s last_candle_t=%s closed=%s",
                coin, last_t, is_candle_closed(last_t)
            )

            if not is_candle_closed(last_t):
                closed_candles = candles[:-1]
            else:
                closed_candles = candles

            if len(closed_candles) < 100:
                logging.warning(
                    "Live signals: %s — insufficient closed candles: %s",
                    coin, len(closed_candles)
                )
                continue

            diagnostics: dict = {}
            sig = await asyncio.to_thread(evaluate_last_candle, closed_candles, diagnostics)
            if sig is None:
                logging.info(
                    "Live signal diagnostics: coin=%s result=%s counters=%s",
                    coin, diagnostics.get("result", "no_signal"), diagnostics
                )
                continue

            if sig.get("direction") != "SHORT" or sig.get("regime") != "TREND_DOWN":
                continue
            sig["coin"] = coin

            candle_time = sig.get("candle_time")
            if candle_time is None:
                continue

            key = f"{coin}:{candle_time}"
            if key in _LIVE_SIGNALS_SENT:
                continue

            found_count += 1
            signal_id = await save_live_signal(sig)
            if signal_id > 0:
                # Mark the candle only after the database confirms the signal and outbox row were saved.
                _LIVE_SIGNALS_SENT.add(key)
                _LIVE_SIGNALS_ORDER.append(key)

                while len(_LIVE_SIGNALS_ORDER) > LIVE_SIGNALS_MAX_HISTORY:
                    oldest_key = _LIVE_SIGNALS_ORDER.pop(0)
                    _LIVE_SIGNALS_SENT.discard(oldest_key)

                logging.info(
                    "LIVE SIGNAL SAVED (outbox queued): id=%s coin=%s candle_time=%s",
                    signal_id, coin, candle_time,
                )
                logging.info(
                    "LIVE SIGNAL: coin=%s dir=%s entry=%.8f sl=%.8f tp=%.8f "
                    "regime=%s candle_time=%s rr=%.2f reason=%s",
                    coin, sig["direction"], sig["entry_price"], sig["sl_price"],
                    sig["tp_price"], sig["regime"], sig["candle_time"],
                    sig["rr"], sig["reason"]
                )
            else:
                logging.info(
                    "Live signal not saved (signal_id=%s; duplicate, cooldown, or DB error): coin=%s candle_time=%s",
                    signal_id, coin, candle_time,
                )

        except Exception:
            logging.exception("Live signals check failed for coin=%s", coin)

    logging.info(
        "Live signals check: checked %s coins, found %s signals",
        checked_count, found_count
    )


def run_backtest_baseline(candles: list[dict], rr_target: float = 2.0,
                          fee_r: float = BT_FEE_R) -> list[dict]:
    """Baseline: входим SHORT на каждой свече в TREND_DOWN, без логики пробоя.
    SL = 1% от цены, TP = rr_target * risk. Цель — сравнить с основной стратегией."""
    n = len(candles)
    trades = []
    i = 50  # пропускаем первые 50 свечей для расчёта ADX

    while i < n - 1:
        # Определяем режим только для свечей, где он валиден
        regime = classify_regime(candles, i)
        if regime != "TREND_DOWN":
            i += 1
            continue

        sig = candles[i]
        entry = candles[i + 1]["o"]
        risk = entry * 0.01  # 1% от цены
        if risk <= 0:
            i += 1
            continue

        sl = entry + risk
        tp = entry - rr_target * risk  # SHORT

        exit_r, exit_i = None, None
        for k in range(i + 1, n):
            c = candles[k]
            hit_sl = c["h"] >= sl
            hit_tp = c["l"] <= tp
            if hit_sl:
                exit_r, exit_i = -1.0, k
                break
            if hit_tp:
                exit_r, exit_i = rr_target, k
                break

        if exit_r is None:
            last = candles[-1]["c"]
            exit_r = (entry - last) / risk
            exit_i = n - 1

        exit_r -= fee_r
        trades.append({
            "dir": "SHORT",
            "entry_i": i + 1,
            "exit_i": exit_i,
            "r": round(exit_r, 2),
            "regime": "TREND_DOWN",
            "entry_time": candles[i + 1].get("t"),
            "exit_time": candles[exit_i].get("t"),
        })
        i = exit_i + 1  # одна сделка за раз, как в основной стратегии

    return trades


def summarize_trades(trades: list[dict]) -> dict | None:
    if not trades:
        return None
    wins = [t["r"] for t in trades if t["r"] > 0]
    losses = [t["r"] for t in trades if t["r"] <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    max_win_streak = cur_win = 0
    max_loss_streak = cur_loss = 0
    for t in trades:
        if t["r"] > 0:
            cur_win += 1
            cur_loss = 0
        else:
            cur_loss += 1
            cur_win = 0
        max_win_streak = max(max_win_streak, cur_win)
        max_loss_streak = max(max_loss_streak, cur_loss)
    return {
        "count": len(trades),
        "win_rate": round(len(wins) / len(trades) * 100, 1),
        "avg_r": round(sum(t["r"] for t in trades) / len(trades), 2),
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "max_win_streak": max_win_streak,
        "max_loss_streak": max_loss_streak,
        "total_r": round(sum(t["r"] for t in trades), 2),
        "long_count": sum(1 for t in trades if t["dir"] == "LONG"),
        "short_count": sum(1 for t in trades if t["dir"] == "SHORT"),
    }


def summarize_by_regime(trades: list[dict]) -> dict:
    """Группирует сделки по режимам и считает статистику по каждому."""
    buckets: dict[str, list[dict]] = {}
    for t in trades:
        r = t.get("regime", "UNKNOWN")
        buckets.setdefault(r, []).append(t)
    return {regime: summarize_trades(ts) for regime, ts in buckets.items()}


def summarize_by_regime_and_dir(trades: list[dict]) -> dict:
    """Группирует сделки по комбинации (режим, направление)."""
    buckets: dict[str, list[dict]] = {}
    for t in trades:
        r = t.get("regime", "UNKNOWN")
        d = t.get("dir", "UNKNOWN")
        key = f"{r}|{d}"
        buckets.setdefault(key, []).append(t)
    return {key: summarize_trades(ts) for key, ts in buckets.items()}


def summarize_by_quarter(trades: list[dict]) -> dict:
    """Группирует сделки по кварталам (YYYY-QN)."""
    import datetime
    buckets: dict[str, list[dict]] = {}
    for t in trades:
        ts = t.get("entry_time")
        if ts is None:
            continue
        # BingX отдаёт timestamp в миллисекундах
        dt = datetime.datetime.utcfromtimestamp(ts / 1000)
        q = (dt.month - 1) // 3 + 1
        key = f"{dt.year}-Q{q}"
        buckets.setdefault(key, []).append(t)
    return {key: summarize_trades(ts) for key, ts in buckets.items()}


def summarize_by_month(trades: list[dict]) -> dict:
    """Группирует сделки по месяцам (YYYY-MM)."""
    import datetime
    buckets: dict[str, list[dict]] = {}
    for t in trades:
        ts = t.get("entry_time")
        if ts is None:
            continue
        dt = datetime.datetime.utcfromtimestamp(ts / 1000)
        key = f"{dt.year}-{dt.month:02d}"
        buckets.setdefault(key, []).append(t)
    return {key: summarize_trades(ts) for key, ts in buckets.items()}


def split_trades_by_time(trades: list[dict], in_sample_ratio: float = 0.75) -> tuple[list[dict], list[dict]]:
    """Делит сделки по временному диапазону: первые 75% истории и последние 25%."""
    dated = [t for t in trades if t.get("entry_time") is not None]
    if len(dated) < 4:
        return dated, []
    dated.sort(key=lambda t: t["entry_time"])
    first_ts = dated[0]["entry_time"]
    last_ts = dated[-1]["entry_time"]
    cutoff_ts = first_ts + (last_ts - first_ts) * in_sample_ratio
    is_trades = [t for t in dated if t["entry_time"] < cutoff_ts]
    oos_trades = [t for t in dated if t["entry_time"] >= cutoff_ts]
    if len(is_trades) < 2 or len(oos_trades) < 2:
        return dated, []
    return is_trades, oos_trades


# Market quotes refresh every 5 minutes, while setup scoring runs every
# 15 minutes. Keep the last scored status when replacing quote fields so a
# routine price refresh cannot reset every coin to NONE between score passes.
_MARKET_STATUS_FIELDS = (
    "status", "score", "direction", "score_items", "near_level", "level",
    "trend_15m", "active_signal", "signal_entry", "signal_sl", "signal_tp",
    "news_risk", "news_headlines",
)


async def refresh_all_market_data():
    results = await asyncio.gather(*(fetch_coin_data(c) for c in COINS), return_exceptions=True)
    for coin, result in zip(COINS, results):
        if isinstance(result, Exception):
            logging.warning(f"Failed to refresh {coin}: {result}")
            continue
        previous = _MARKET_CACHE.get(coin, {})
        for field in _MARKET_STATUS_FIELDS:
            if field in previous:
                result[field] = previous[field]
        _MARKET_CACHE[coin] = result


async def market_data_loop():
    """Обновляет кэш каждые 5 минут. Проверяет live-сигналы каждые 15 минут."""
    loop = asyncio.get_running_loop()
    next_live_check = 0.0
    iteration = 0

    while True:
        iteration += 1
        try:
            await refresh_all_market_data()

            try:
                await check_live_signal_outcomes()
            except Exception:
                # Outcome monitoring must never prevent new-signal discovery.
                logging.exception("Live outcome monitor iteration failed")

            now = loop.time()
            if now >= next_live_check:
                next_live_check = loop.time() + LIVE_SIGNALS_INTERVAL_SECONDS
                await check_live_signals()

            logging.info(
                "Market loop heartbeat: iteration=%s, next_live_check_in=%ss",
                iteration, int(next_live_check - loop.time())
            )

        except Exception:
            logging.exception("Market data loop failed")

        await asyncio.sleep(300)


async def market_data_supervisor():
    """Перезапускает market_data_loop при неожиданном завершении."""
    while True:
        try:
            await market_data_loop()
        except asyncio.CancelledError:
            logging.info("Market data supervisor cancelled")
            raise
        except Exception:
            logging.exception("market_data_loop crashed, restarting in 10s")
            await asyncio.sleep(10)


def get_all_states() -> dict:
    return {c: _MARKET_CACHE.get(c, {"coin": c, "status": "NONE", "price": None,
                                      "change_24h": None, "trend": "н/д", "ok": False})
            for c in COINS}


def get_coin_state(coin: str) -> dict:
    return get_all_states()[coin]


def _group_lines(states: dict, statuses: tuple) -> list:
    result = []
    for st in statuses:
        coins = [c for c in COINS if states[c]["status"] == st]
        if coins:
            result.append(f"{STATUS_EMOJI[st]} " + " · ".join(coins))
    return result


def render_main_menu(states: dict) -> str:
    return render_terminal_home(states)


def render_coin_card(state: dict) -> str:
    return render_coin_overview(state)


def render_details(state: dict) -> str:
    return render_technical_details(state)


def render_legend() -> str:
    return "\n".join([
        "ℹ️ <b>Памятка</b>",
        "",
        "Бот показывает реальные данные BingX и цветные статусы.",
        "",
        "🟢 <b>LONG</b> — сигнал в сторону роста.",
        "🔴 <b>SHORT</b> — сигнал в сторону снижения.",
        "🔵 <b>Зона интереса</b> — сетап формируется рядом с уровнем.",
        "🟡 <b>WAIT</b> — ждём подтверждения.",
        "🟡 <b>Наблюдение</b> — условия только начинают складываться.",
        "⚪ <b>Нет сигнала</b> — подходящего сетапа сейчас нет.",
        "Цветной кружок показывает статус монеты. Цвета самих кнопок Telegram не настраиваются — эмодзи служат маркерами разделов.",
        "",
        "<b>Индикаторы в «Деталях»</b>",
        "RSI — перекупленность/перепроданность (0–100)",
        "MACD — соотношение быстрой и медленной скользящих",
        "EMA — положение цены относительно средних за 20 и 50 свечей",
        "ATR — средняя волатильность (пригодится для стопа)",
    ])


def render_backtest(coin: str, candles_count: int, stats: dict | None) -> str:
    lines = [f"🧪 <b>Бэктест · {coin}</b>", DATA_NOTE, ""]
    lines.append(f"История: {candles_count} свечей по 4ч (~{candles_count // 6} дней)")
    lines.append("Стратегия: пробой уровня + ретест, цель 2R")
    lines.append("")

    if not stats:
        lines.append("За этот период сделок по правилам стратегии не было.")
        return "\n".join(lines)

    lines += [
        f"Сделок: {stats['count']} (LONG {stats['long_count']} · SHORT {stats['short_count']})",
        f"Win Rate: {stats['win_rate']}%",
        f"Средний результат: {stats['avg_r']:+.2f}R",
        f"Profit Factor: {stats['profit_factor'] if stats['profit_factor'] is not None else '∞'}",
        f"Суммарный результат: {stats['total_r']:+.2f}R",
        f"Макс. серия побед: {stats['max_win_streak']}",
        f"Макс. серия убытков: {stats['max_loss_streak']}",
        "",
    ]

    if stats["count"] < 20:
        lines.append("⚠️ Сделок мало — это ознакомительный прогон, а не статистика.")
    lines.append("Комиссия учтена приблизительно (−0.05R за сделку).")
    return "\n".join(lines)


def render_backtest_all(per_coin: list[dict], overall: dict | None, all_trades: list[dict] | None = None, baseline_stats: dict | None = None) -> str:
    lines = ["🧪 <b>Бэктест по всем монетам</b>", DATA_NOTE, ""]
    lines.append(f"Версия стратегии: {STRATEGY_VERSION}")
    lines.append("Стратегия: пробой уровня + ретест, цель 2R")
    lines.append("История: до 4000 свечей по 4ч на монету (~666 дней)")
    lines.append("")

    if not overall:
        lines.append("За этот период сделок по правилам стратегии не было.")
        return "\n".join(lines)

    lines += [
        f"📊 <b>Итого по всем монетам</b>",
        f"Сделок: {overall['count']} (LONG {overall['long_count']} · SHORT {overall['short_count']})",
        f"Win Rate: {overall['win_rate']}%",
        f"Средний результат: {overall['avg_r']:+.2f}R",
        f"Profit Factor: {overall['profit_factor'] if overall['profit_factor'] is not None else '∞'}",
        f"Суммарный результат: {overall['total_r']:+.2f}R",
        f"Макс. серия побед: {overall['max_win_streak']}",
        f"Макс. серия убытков: {overall['max_loss_streak']}",
        "",
        "📋 <b>По монетам</b>",
    ]

    for row in per_coin:
        if row["stats"] is None:
            lines.append(f"{row['coin']}: нет сделок")
        else:
            s = row["stats"]
            lines.append(
                f"{row['coin']}: {s['count']} сделок, {s['avg_r']:+.2f}R сред., "
                f"{s['total_r']:+.2f}R итого"
            )

    if all_trades:
        regime_stats = summarize_by_regime(all_trades)
        if regime_stats:
            lines += ["", "🎯 <b>По рыночным режимам</b>"]
            regime_order = ["TREND_UP", "TREND_DOWN", "RANGE", "VOLATILE", "UNKNOWN"]
            for reg in regime_order:
                s = regime_stats.get(reg)
                if not s:
                    continue
                lines.append(
                    f"{reg}: {s['count']} сделок, WR {s['win_rate']}%, "
                    f"avg {s['avg_r']:+.2f}R, PF {s['profit_factor'] if s['profit_factor'] is not None else '∞'}"
                )

    if all_trades:
        regime_dir_stats = summarize_by_regime_and_dir(all_trades)
        if regime_dir_stats:
            lines += ["", "🎯🎯 <b>По режимам + направлению</b>"]
            regime_order = ["TREND_UP", "TREND_DOWN", "RANGE", "VOLATILE", "UNKNOWN"]
            dir_order = ["LONG", "SHORT"]
            for reg in regime_order:
                for d in dir_order:
                    s = regime_dir_stats.get(f"{reg}|{d}")
                    if not s or s["count"] < 3:
                        continue
                    lines.append(
                        f"{reg} + {d}: {s['count']} сделок, "
                        f"WR {s['win_rate']}%, avg {s['avg_r']:+.2f}R"
                    )

    if all_trades:
        # Walk-forward: только TREND_DOWN + SHORT по кварталам
        td_shorts = [t for t in all_trades
                     if t.get("regime") == "TREND_DOWN" and t.get("dir") == "SHORT"]
        q_stats = summarize_by_quarter(td_shorts)
        if q_stats:
            lines += ["", "📅 <b>TREND_DOWN+SHORT по кварталам</b>"]
            for q in sorted(q_stats.keys()):
                s = q_stats[q]
                if not s:
                    continue
                lines.append(
                    f"{q}: {s['count']} сделок, WR {s['win_rate']}%, "
                    f"avg {s['avg_r']:+.2f}R, итого {s['total_r']:+.2f}R"
                )

    # Разбивка TREND_DOWN+SHORT по месяцам
    if all_trades:
        td_shorts = [t for t in all_trades
                     if t.get("regime") == "TREND_DOWN" and t.get("dir") == "SHORT"]
        m_stats = summarize_by_month(td_shorts)
        if m_stats:
            lines += ["", "📅 <b>TREND_DOWN+SHORT по месяцам</b>"]
            for m in sorted(m_stats.keys()):
                s = m_stats[m]
                if not s:
                    continue
                lines.append(
                    f"{m}: {s['count']} сделок, WR {s['win_rate']}%, "
                    f"avg {s['avg_r']:+.2f}R"
                )

    # Baseline
    if baseline_stats:
        lines += ["", "⚖️ <b>Baseline (шорт в TREND_DOWN без логики пробоя)</b>"]
        lines.append(
            f"Сделок: {baseline_stats['count']}, WR {baseline_stats['win_rate']}%, "
            f"avg {baseline_stats['avg_r']:+.2f}R, PF "
            f"{baseline_stats['profit_factor'] if baseline_stats['profit_factor'] is not None else '∞'}, "
            f"итого {baseline_stats['total_r']:+.2f}R"
        )

    # Walk-forward: in-sample vs out-of-sample
    if all_trades:
        is_trades, oos_trades = split_trades_by_time(all_trades, 0.75)
        if is_trades and oos_trades:
            is_stats = summarize_trades(is_trades)
            oos_stats = summarize_trades(oos_trades)
            lines += ["", "🔬 <b>Walk-forward (in-sample 75% / out-of-sample 25%)</b>"]
            if is_stats:
                lines.append(
                    f"IS: {is_stats['count']} сделок, WR {is_stats['win_rate']}%, "
                    f"avg {is_stats['avg_r']:+.2f}R, PF "
                    f"{is_stats['profit_factor'] if is_stats['profit_factor'] is not None else '∞'}, "
                    f"итого {is_stats['total_r']:+.2f}R"
                )
            if oos_stats:
                lines.append(
                    f"OOS: {oos_stats['count']} сделок, WR {oos_stats['win_rate']}%, "
                    f"avg {oos_stats['avg_r']:+.2f}R, PF "
                    f"{oos_stats['profit_factor'] if oos_stats['profit_factor'] is not None else '∞'}, "
                    f"итого {oos_stats['total_r']:+.2f}R"
                )
            if is_stats and oos_stats:
                is_avg = is_stats["avg_r"]
                oos_avg = oos_stats["avg_r"]
                if is_avg > 0.15 and oos_avg > 0.15:
                    lines.append("✅ Эдж подтверждён на OOS")
                elif is_avg > 0.15 and oos_avg > 0:
                    lines.append("⚠️ OOS слабее IS, но в плюсе — приемлемо")
                elif is_avg > 0.15 and oos_avg <= 0:
                    lines.append("❌ OOS в минусе — эдж может быть подогнан")
                else:
                    lines.append("⚠️ Эдж не подтверждён по порогу avg > +0.15R")

    if overall["count"] < 100:
        lines += ["", "⚠️ Суммарной выборки всё ещё немного — выводы предварительные."]
    lines.append("Комиссия учтена приблизительно (−0.05R за сделку).")
    return "\n".join(lines)


def render_news_placeholder() -> str:
    return "📰 <b>Новости</b>\n\nМодуль новостного анализа будет подключён позже."


async def get_stats(source: str) -> dict:
    """Возвращает статистику завершённых сделок выбранного источника."""
    if source not in ("backtest", "live"):
        raise ValueError("source должен быть backtest или live")
    if _DB_POOL is None:
        raise RuntimeError("PostgreSQL не подключён")

    async with _DB_POOL.acquire() as conn:
        if source == "backtest":
            summary = await conn.fetchrow("""
                SELECT
                    COUNT(*) AS total_signals,
                    COUNT(*) FILTER (
                        WHERE status = 'CLOSED' AND result_r IS NOT NULL
                    ) AS closed_count,
                    COUNT(*) FILTER (
                        WHERE status = 'CLOSED' AND result_r > 0
                    ) AS wins,
                    COUNT(*) FILTER (
                        WHERE status = 'CLOSED' AND result_r < 0
                    ) AS losses,
                    COUNT(*) FILTER (
                        WHERE status = 'CLOSED' AND result_r = 0
                    ) AS breakeven,
                    COUNT(*) FILTER (
                        WHERE status = 'CLOSED' AND direction = 'LONG'
                    ) AS long_count,
                    COUNT(*) FILTER (
                        WHERE status = 'CLOSED' AND direction = 'SHORT'
                    ) AS short_count,
                    COALESCE(SUM(result_r) FILTER (
                        WHERE status = 'CLOSED' AND result_r IS NOT NULL
                    ), 0) AS total_r,
                    COALESCE(SUM(result_r) FILTER (
                        WHERE status = 'CLOSED' AND result_r > 0
                    ), 0) AS gross_profit_r,
                    COALESCE(SUM(result_r) FILTER (
                        WHERE status = 'CLOSED' AND result_r < 0
                    ), 0) AS gross_loss_r
                FROM signals
                WHERE source = 'backtest' AND strategy_version = $1
            """, STRATEGY_VERSION)
            by_coin = await conn.fetch("""
                SELECT coin,
                       COUNT(*) FILTER (
                           WHERE status = 'CLOSED' AND result_r IS NOT NULL
                       ) AS trades,
                       COALESCE(SUM(result_r) FILTER (
                           WHERE status = 'CLOSED' AND result_r IS NOT NULL
                       ), 0) AS total_r
                FROM signals
                WHERE source = 'backtest' AND strategy_version = $1
                GROUP BY coin
                HAVING COUNT(*) FILTER (
                    WHERE status = 'CLOSED' AND result_r IS NOT NULL
                ) > 0
                ORDER BY total_r DESC, coin
            """, STRATEGY_VERSION)
        else:
            summary = await conn.fetchrow("""
                SELECT
                    COUNT(*) AS total_signals,
                    COUNT(*) FILTER (
                        WHERE status IN ('WIN', 'LOSS') AND result_r IS NOT NULL
                    ) AS closed_count,
                    COUNT(*) FILTER (
                        WHERE status = 'WIN' AND result_r IS NOT NULL
                    ) AS wins,
                    COUNT(*) FILTER (
                        WHERE status = 'LOSS' AND result_r IS NOT NULL
                    ) AS losses,
                    COUNT(*) FILTER (
                        WHERE status IN ('WIN', 'LOSS') AND result_r = 0
                    ) AS breakeven,
                    COUNT(*) FILTER (
                        WHERE status IN ('WIN', 'LOSS') AND direction = 'LONG'
                    ) AS long_count,
                    COUNT(*) FILTER (
                        WHERE status IN ('WIN', 'LOSS') AND direction = 'SHORT'
                    ) AS short_count,
                    COUNT(*) FILTER (WHERE status = 'ACTIVE') AS open_count,
                    COALESCE(SUM(result_r) FILTER (
                        WHERE status IN ('WIN', 'LOSS') AND result_r IS NOT NULL
                    ), 0) AS total_r,
                    COALESCE(SUM(result_r) FILTER (
                        WHERE status = 'WIN' AND result_r IS NOT NULL
                    ), 0) AS gross_profit_r,
                    COALESCE(SUM(result_r) FILTER (
                        WHERE status = 'LOSS' AND result_r IS NOT NULL
                    ), 0) AS gross_loss_r
                FROM signals
                WHERE source = 'live'
            """)
            by_coin = await conn.fetch("""
                SELECT coin,
                       COUNT(*) FILTER (
                           WHERE status IN ('WIN', 'LOSS') AND result_r IS NOT NULL
                       ) AS trades,
                       COALESCE(SUM(result_r) FILTER (
                           WHERE status IN ('WIN', 'LOSS') AND result_r IS NOT NULL
                       ), 0) AS total_r
                FROM signals
                WHERE source = 'live'
                GROUP BY coin
                HAVING COUNT(*) FILTER (
                    WHERE status IN ('WIN', 'LOSS') AND result_r IS NOT NULL
                ) > 0
                ORDER BY total_r DESC, coin
            """)

    data = dict(summary)
    data["by_coin"] = [dict(row) for row in by_coin]
    closed = int(data["closed_count"] or 0)
    wins = int(data["wins"] or 0)
    losses = int(data["losses"] or 0)
    data["win_rate"] = (wins / (wins + losses) * 100) if wins + losses else None
    data["avg_r"] = (float(data["total_r"] or 0) / closed) if closed else None
    gross_profit = float(data["gross_profit_r"] or 0)
    gross_loss = abs(float(data["gross_loss_r"] or 0))
    data["profit_factor"] = (gross_profit / gross_loss) if gross_loss > 0 else (float("inf") if gross_profit > 0 else None)
    data["total_r"] = float(data["total_r"] or 0)
    return data


async def get_recent_signals(limit: int = 5, source: str = "backtest") -> list[dict]:
    """Последние завершённые сделки; created_at — время записи в БД."""
    if source not in ("backtest", "live"):
        raise ValueError("source должен быть backtest или live")
    if _DB_POOL is None:
        raise RuntimeError("PostgreSQL не подключён")

    async with _DB_POOL.acquire() as conn:
        if source == "backtest":
            rows = await conn.fetch("""
                SELECT coin, direction, result_r, closed_at, created_at
                FROM signals
                WHERE source = 'backtest'
                  AND strategy_version = $1
                  AND status IN ('WIN', 'LOSS')
                  AND result_r IS NOT NULL
                ORDER BY COALESCE(closed_at, created_at) DESC, id DESC
                LIMIT $2
            """, STRATEGY_VERSION, max(1, min(int(limit), 20)))
        else:
            rows = await conn.fetch("""
                SELECT coin, direction, result_r, closed_at, created_at
                FROM signals
                WHERE source = 'live'
                  AND status IN ('WIN', 'LOSS')
                  AND result_r IS NOT NULL
                ORDER BY COALESCE(closed_at, created_at) DESC, id DESC
                LIMIT $1
            """, max(1, min(int(limit), 20)))
    return [dict(row) for row in rows]


def _format_r(value: float) -> str:
    return f"{value:+.2f}R".replace("-", "−")


def _render_stats_section(title: str, stats: dict, recent: list[dict], live: bool = False) -> list[str]:
    lines = [title]
    total_signals = int(stats.get("total_signals") or 0)
    closed = int(stats.get("closed_count") or 0)
    open_count = int(stats.get("open_count") or 0)
    lines.append(f"Сделок закрыто: <b>{closed}</b>")
    if live:
        lines.append(f"Активных сигналов: <b>{open_count}</b>")
    if closed == 0:
        lines.append("Пока нет завершённых сделок.")
        if live and total_signals == 0:
            lines.append("Ждём первого live-сигнала.")
        return lines

    win_rate = stats.get("win_rate")
    avg_r = stats.get("avg_r")
    pf = stats.get("profit_factor")
    lines.append(
        f"Win Rate: <b>{win_rate:.1f}%</b>" if win_rate is not None
        else "Win Rate: <b>н/д</b>"
    )
    lines.append(f"Средний результат: <b>{_format_r(avg_r)}</b>" if avg_r is not None else "Средний результат: <b>н/д</b>")
    if pf is None:
        pf_text = "н/д"
    elif pf == float("inf"):
        pf_text = "∞ (убытков нет)"
    else:
        pf_text = f"{pf:.2f}"
    lines.append(f"Profit Factor: <b>{pf_text}</b>")
    lines.append(f"Total R: <b>{_format_r(float(stats.get('total_r') or 0))}</b>")
    lines.append(
        f"LONG: {int(stats.get('long_count') or 0)} · "
        f"SHORT: {int(stats.get('short_count') or 0)}"
    )

    by_coin = stats.get("by_coin") or []
    if by_coin:
        best = by_coin[0]
        worst = min(by_coin, key=lambda row: float(row.get("total_r") or 0))
        lines.append(f"🏆 Лучшая монета: <b>{best['coin']} ({_format_r(float(best['total_r']))})</b>")
        lines.append(f"📉 Худшая монета: <b>{worst['coin']} ({_format_r(float(worst['total_r']))})</b>")
    if recent:
        lines.append("")
        lines.append("<b>Последние сделки:</b>")
        for trade in recent:
            stamp = trade.get("closed_at") or trade.get("created_at")
            date_text = stamp.strftime("%d.%m") if stamp else "дата н/д"
            lines.append(
                f"{trade['coin']} {trade['direction']}: "
                f"<b>{_format_r(float(trade['result_r']))}</b> · {date_text}"
            )
    return lines


async def render_stats() -> str:
    """Формирует раздельную статистику бэктеста и live по данным PostgreSQL."""
    if _DB_POOL is None:
        return "📊 <b>Статистика</b>\n\n❌ PostgreSQL не подключён."

    try:
        backtest = await get_stats("backtest")
        live = await get_stats("live")
        recent_backtest = await get_recent_signals(limit=5, source="backtest")
        recent_live = await get_recent_signals(limit=3, source="live")

        lines = [
            "📊 <b>Статистика стратегии</b>",
            f"Версия рабочего алгоритма: <code>{STRATEGY_VERSION}</code>",
            "",
        ]
        lines.extend(_render_stats_section("🧪 <b>Бэктест · тестирование</b>", backtest, recent_backtest))
        lines.extend(["", "🔴 <b>Live · реальные сделки</b>"])
        lines.extend(_render_stats_section("", live, recent_live, live=True))
        lines.extend([
            "",
            "ℹ️ Бэктест и live считаются отдельно.",
            "Время в списке — дата закрытия, если она записана; иначе дата создания записи в БД.",
        ])
        text = "\n".join(line for line in lines if line is not None)
        # Telegram ограничивает длину сообщения 4096 символами.
        return text[:4000]
    except Exception:
        logging.exception("render_stats failed")
        return "📊 <b>Статистика</b>\n\n❌ Не удалось прочитать данные. Проверь логи Render."


def main_menu_keyboard(states: dict) -> InlineKeyboardMarkup:
    return terminal_home_keyboard(states)


def more_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="📰 Новости", callback_data="news"),
        InlineKeyboardButton(text="🧪 Бэктест всех монет", callback_data="backtest_all"),
    )
    builder.row(InlineKeyboardButton(text="👁 Demo · только просмотр", callback_data="upscale_info"))
    builder.row(InlineKeyboardButton(text="📐 Индикатор зон TradingView", callback_data="indicator_zones"))
    builder.row(InlineKeyboardButton(text="🏠 Главное меню", callback_data="back"))
    return builder.as_markup()


def coin_card_keyboard(coin: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="📐 Тех. анализ", callback_data=f"details:{coin}"),
        InlineKeyboardButton(text="🧪 Исторический тест", callback_data=f"backtest:{coin}"),
    )
    builder.row(InlineKeyboardButton(
        text="📈 Открыть в TradingView", url=tradingview_chart_url(coin)
    ))
    builder.row(InlineKeyboardButton(
        text="📐 Индикатор зон", callback_data="indicator_zones"
    ))
    builder.row(
        InlineKeyboardButton(text="🔄 Обновить", callback_data=f"coin:{coin}"),
        InlineKeyboardButton(text="🌐 Обзор рынка", callback_data="market"),
    )
    return builder.as_markup()


def back_keyboard(coin: str | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if coin:
        builder.row(InlineKeyboardButton(
            text="📈 Открыть в TradingView", url=tradingview_chart_url(coin)
        ))
        builder.row(InlineKeyboardButton(text="⬅️ К монете", callback_data=f"coin:{coin}"))
    builder.row(InlineKeyboardButton(text="☰ Ещё", callback_data="more"))
    builder.row(InlineKeyboardButton(text="🏠 Главное меню", callback_data="back"))
    return builder.as_markup()

router = Router()


@router.callback_query(F.data == "indicator_zones")
async def send_zones_indicator(callback: CallbackQuery):
    """Send the Pine source directly in Telegram instead of sending users to GitHub."""
    await callback.answer("Готовлю файл индикатора…")
    source_url = (
        "https://raw.githubusercontent.com/yarikyarik0007-lab/"
        "crypto-signal-bot1/main/tradingview/crypto_desk_zones.pine"
    )
    try:
        if _SESSION is not None and not _SESSION.closed:
            async with _SESSION.get(source_url, timeout=aiohttp.ClientTimeout(total=15)) as response:
                response.raise_for_status()
                source = await response.read()
        else:
            async with aiohttp.ClientSession() as session:
                async with session.get(source_url, timeout=aiohttp.ClientTimeout(total=15)) as response:
                    response.raise_for_status()
                    source = await response.read()
        if not source or len(source) > 200_000:
            raise ValueError("Некорректный размер файла индикатора")
        await callback.message.answer_document(
            BufferedInputFile(source, filename="crypto_desk_zones.pine"),
            caption=(
                "📐 <b>CRYPTO DESK ZONES · Pine Script v6</b>\n\n"
                "1. Открой TradingView и нужный график.\n"
                "2. Перейди в Pine Editor.\n"
                "3. Открой полученный файл, скопируй код и вставь его в редактор.\n"
                "4. Нажми «Добавить на график».\n\n"
                "Уровни Entry / SL / TP и зоны задаются в настройках индикатора вручную."
            ),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="📈 Открыть Pine Editor", url="https://www.tradingview.com/pine/")
            ]]),
        )
    except Exception:
        logging.exception("Could not send TradingView zones indicator")
        await callback.message.answer(
            "❌ Не удалось загрузить файл индикатора. Попробуй ещё раз чуть позже."
        )


@router.channel_post()
async def log_private_channel_id(message: Message):
    """Временная диагностика: фиксирует ID канала при новом посте."""
    chat = message.chat
    logging.info(
        "CHANNEL_ID_DISCOVERED chat_id=%s chat_type=%s title=%s",
        chat.id, chat.type, (chat.title or "")[:100],
    )



@router.message(CommandStart())
async def cmd_start(message: Message):
    if not _MARKET_CACHE:
        await refresh_all_market_data()
    states = get_all_states()
    await message.answer(render_main_menu(states), reply_markup=main_menu_keyboard(states))


@router.message(Command("test_channel"))
async def cmd_test_channel(message: Message):
    """Отправляет в канал одно техническое сообщение; доступно только администраторам канала."""
    if message.chat.type != "private":
        await message.answer("Открой личный чат с ботом и запусти /test_channel.")
        return

    if not message.from_user:
        await message.answer("Не удалось определить пользователя Telegram.")
        return

    if not SIGNAL_CHANNEL_ID:
        await message.answer(
            "❌ Не задан SIGNAL_CHANNEL_ID в Render Environment. "
            "Добавьте ID канала и повторите тест."
        )
        return

    try:
        admins = await message.bot.get_chat_administrators(chat_id=SIGNAL_CHANNEL_ID)
        is_channel_admin = any(admin.user.id == message.from_user.id for admin in admins)
        if not is_channel_admin:
            await message.answer("⛔ Тест доступен только администратору целевого канала.")
            return
    except Exception:
        logging.exception("Could not verify channel administrators for test")
        await message.answer(
            "❌ Не удалось проверить права канала. Убедитесь, что бот добавлен "
            "в канал администратором с правом публикации."
        )
        return

    try:
        await message.bot.send_message(
            chat_id=SIGNAL_CHANNEL_ID,
            text="🧪 ТЕСТ: бот может писать в канал. Это техническая проверка, не торговый сигнал.",
        )
        await message.answer("✅ Тестовое сообщение отправлено в канал. Проверьте публикацию.")
        logging.info("Test channel message sent by Telegram user %s", message.from_user.id)
    except Exception:
        logging.exception("Test channel message failed")
        await message.answer(
            "❌ Не получилось отправить сообщение. Проверьте ID канала и права бота."
        )



@router.message(Command("testsignal"))
async def cmd_testsignal(message: Message):
    """Создаёт тестовый live-сигнал BTC; доступен только ADMIN_USER_ID."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    try:
        price_payload = await _get_json(
            f"{BINGX_BASE}/openApi/swap/v2/quote/price",
            {"symbol": BINGX_SYMBOL["BTC"]},
        )
        try:
            entry = float(price_payload["data"]["price"])
        except (TypeError, KeyError, ValueError):
            await message.answer("❌ Не удалось получить текущую цену BTC с BingX.")
            return
        if not math.isfinite(entry) or entry <= 0:
            await message.answer("❌ Получена некорректная цена BTC.")
            return
        risk = entry * 0.005
        sig = {
            "coin": "BTC", "direction": "SHORT",
            "entry_price": entry, "sl_price": entry + risk,
            "tp_price": entry - risk * 2, "rr": 2.0,
            "regime": "TEST", "reason": "TESTSIGNAL",
            "entry_reason": "TESTSIGNAL",
        }
        signal_id = await save_live_signal(sig, source="test")
        if signal_id > 0:
            sent = await notify_channel(sig)
            await message.answer(
                f"✅ Тестовый сигнал сохранён: id={signal_id}. В канал: {sent}"
            )
        else:
            await message.answer(
                "⚠️ Тестовый сигнал не сохранён "
                "(активный BTC уже есть или cooldown 4ч)."
            )
    except Exception:
        logging.exception("/testsignal failed")
        await message.answer("❌ Ошибка /testsignal. Подробности — в логах Render.")


async def _send_long_message(message: Message, lines: list[str], limit: int = 3500):
    """Отправляет длинный отчёт частями по строкам, сохраняя HTML-теги."""
    chunks = []
    current = ""
    for line in lines:
        if len(current) + len(line) + 1 > limit:
            if current:
                chunks.append(current)
            current = line
        else:
            current = (current + "\n" + line) if current else line
    if current:
        chunks.append(current)

    for chunk in chunks:
        await message.answer(chunk)


@router.message(Command("dbsignal"))
async def cmd_dbsignal(message: Message):
    """Read-only lookup of one signal; administrator only."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return

    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Неверный id")
        return

    signal_id = int(parts[1])
    if signal_id <= 0:
        await message.answer("Неверный id")
        return

    if _DB_POOL is None:
        await message.answer("❌ PostgreSQL не подключён.")
        return

    try:
        async with _DB_POOL.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, coin, direction, source, status, created_at,
                       entry_price, stop_loss AS sl_price,
                       take_profit AS tp_price, result_r, closed_at
                FROM signals
                WHERE id = $1
                """,
                signal_id,
            )

        if row is None:
            await message.answer(f"Запись id={signal_id} не найдена")
            return

        def display_value(value):
            if value is None:
                return "—"
            if isinstance(value, datetime.datetime):
                return value.isoformat()
            return str(value)

        fields = [
            ("id", row["id"]),
            ("coin", row["coin"]),
            ("direction", row["direction"]),
            ("source", row["source"]),
            ("status", row["status"]),
            ("created_at", row["created_at"]),
            ("entry_price", row["entry_price"]),
            ("sl_price", row["sl_price"]),
            ("tp_price", row["tp_price"]),
            ("result_r", row["result_r"]),
            ("closed_at", row["closed_at"]),
        ]
        output = ["🔎 <b>Сигнал PostgreSQL</b>"]
        output.extend(
            f"<b>{label}:</b> {html.escape(display_value(value))}"
            for label, value in fields
        )
        await message.answer("\n".join(output))
    except Exception:
        logging.exception("dbsignal failed")
        await message.answer("❌ Ошибка чтения PostgreSQL. Подробности — в логах Render.")

@router.message(Command("dbtest"))
async def cmd_dbtest(message: Message):
    """Показывает состояние записей PostgreSQL по источникам."""
    if _DB_POOL is None:
        await message.answer("❌ PostgreSQL не подключён.")
        return

    try:
        async with _DB_POOL.acquire() as conn:
            summary = await conn.fetchrow("""
                SELECT
                    COUNT(*) AS total_count,

                    COUNT(*) FILTER (
                        WHERE source = 'backtest'
                    ) AS backtest_count,
                    COUNT(DISTINCT coin) FILTER (
                        WHERE source = 'backtest'
                    ) AS backtest_coins,
                    COALESCE(SUM(result_r) FILTER (
                        WHERE source = 'backtest'
                    ), 0) AS backtest_sum_r,

                    COUNT(*) FILTER (
                        WHERE source = 'live' AND status = 'ACTIVE'
                    ) AS live_active,
                    COUNT(*) FILTER (
                        WHERE source = 'live' AND status = 'WIN'
                    ) AS live_wins,
                    COUNT(*) FILTER (
                        WHERE source = 'live' AND status = 'LOSS'
                    ) AS live_losses,
                    COUNT(DISTINCT coin) FILTER (
                        WHERE source = 'live'
                    ) AS live_coins,

                    COUNT(*) FILTER (
                        WHERE source = 'test'
                    ) AS test_count,
                    COUNT(*) FILTER (
                        WHERE source = 'test' AND status = 'ACTIVE'
                    ) AS test_active,
                    COUNT(*) FILTER (
                        WHERE source = 'test' AND status = 'WIN'
                    ) AS test_wins,
                    COUNT(*) FILTER (
                        WHERE source = 'test' AND status = 'LOSS'
                    ) AS test_losses,
                    COUNT(*) FILTER (
                        WHERE source = 'test' AND status = 'CLOSED'
                    ) AS test_closed,
                    COUNT(DISTINCT coin) FILTER (
                        WHERE source = 'test'
                    ) AS test_coins,

                    COUNT(*) FILTER (
                        WHERE source IS NULL
                           OR source NOT IN ('backtest', 'live', 'test')
                    ) AS unknown_source
                FROM signals
            """)

            by_coin = await conn.fetch("""
                SELECT coin,
                       COUNT(*) AS trade_count,
                       COALESCE(SUM(result_r), 0) AS sum_r
                FROM signals
                WHERE source = 'backtest'
                GROUP BY coin
                ORDER BY coin
            """)

            live_by_coin = await conn.fetch("""
                SELECT coin,
                       COUNT(*) FILTER (
                           WHERE status = 'ACTIVE'
                       ) AS active_count,
                       COUNT(*) FILTER (
                           WHERE status = 'WIN'
                       ) AS wins,
                       COUNT(*) FILTER (
                           WHERE status = 'LOSS'
                       ) AS losses,
                       COUNT(*) AS total_count
                FROM signals
                WHERE source = 'live'
                GROUP BY coin
                ORDER BY coin
            """)

            test_by_coin = await conn.fetch("""
                SELECT coin,
                       COUNT(*) FILTER (
                           WHERE status = 'ACTIVE'
                       ) AS active_count,
                       COUNT(*) FILTER (
                           WHERE status = 'WIN'
                       ) AS wins,
                       COUNT(*) FILTER (
                           WHERE status = 'LOSS'
                       ) AS losses,
                       COUNT(*) FILTER (
                           WHERE status = 'CLOSED'
                       ) AS closed_count,
                       COUNT(*) AS total_count
                FROM signals
                WHERE source = 'test'
                GROUP BY coin
                ORDER BY coin
            """)

            recent_rows = await conn.fetch("""
                SELECT id, source, status, coin
                FROM signals
                ORDER BY id DESC
                LIMIT 5
            """)

        lines = [
            "🗄 <b>Проверка PostgreSQL</b>",
            f"Всего строк: <b>{summary['total_count']}</b>",
            "",
            "📊 <b>Backtest</b>",
            f"Записей: <b>{summary['backtest_count']}</b>",
            f"Монет: <b>{summary['backtest_coins']}</b>",
            f"Сумма result_r: <b>{float(summary['backtest_sum_r']):+.2f}R</b>",
            "",
            "📡 <b>Live-сигналы</b>",
            f"Активных: <b>{summary['live_active']}</b>",
            f"WIN: <b>{summary['live_wins']}</b> · "
            f"LOSS: <b>{summary['live_losses']}</b>",
            f"Монет: <b>{summary['live_coins']}</b>",
            "",
            "🧪 <b>Test-сигналы</b>",
            f"Всего: <b>{summary['test_count']}</b>",
            f"Активных: <b>{summary['test_active']}</b>",
            f"WIN: <b>{summary['test_wins']}</b> · "
            f"LOSS: <b>{summary['test_losses']}</b>",
            f"CLOSED: <b>{summary['test_closed']}</b>",
            f"Монет: <b>{summary['test_coins']}</b>",
        ]

        if summary["unknown_source"] > 0:
            lines.extend([
                "",
                "⚠️ <b>Неизвестный source</b>",
                f"Записей: <b>{summary['unknown_source']}</b>",
            ])

        lines.extend(["", "<b>Backtest по монетам:</b>"])
        if by_coin:
            for row in by_coin:
                lines.append(
                    f"{row['coin']}: {row['trade_count']} сделок, "
                    f"{float(row['sum_r']):+.2f}R"
                )
        else:
            lines.append("Записей backtest пока нет.")

        lines.extend(["", "<b>Live по монетам:</b>"])
        if live_by_coin:
            for row in live_by_coin:
                lines.append(
                    f"{row['coin']}: {row['active_count']} активных, "
                    f"WIN {row['wins']}, LOSS {row['losses']} "
                    f"(всего {row['total_count']})"
                )
        else:
            lines.append("Live-записей пока нет.")

        lines.extend(["", "<b>Test по монетам:</b>"])
        if test_by_coin:
            for row in test_by_coin:
                lines.append(
                    f"{row['coin']}: {row['active_count']} активных, "
                    f"WIN {row['wins']}, LOSS {row['losses']}, "
                    f"CLOSED {row['closed_count']} "
                    f"(всего {row['total_count']})"
                )
        else:
            lines.append("Test-записей пока нет.")

        lines.extend(["", "<b>Последние 5 записей:</b>"])
        if recent_rows:
            for row in recent_rows:
                lines.append(
                    f"id={row['id']} · source={html.escape(str(row['source'] or '—'))} · "
                    f"status={html.escape(str(row['status'] or '—'))} · "
                    f"coin={html.escape(str(row['coin'] or '—'))}"
                )
        else:
            lines.append("Записей пока нет.")

        await _send_long_message(message, lines)

    except Exception:
        logging.exception("dbtest failed")
        await message.answer(
            "❌ Ошибка чтения PostgreSQL. Подробности — в логах Render."
        )


@router.callback_query(F.data == "market")
async def cb_market(callback: CallbackQuery):
    states = get_all_states()
    await callback.message.edit_text(render_market(states), reply_markup=market_keyboard(states))
    await callback.answer()


@router.callback_query(F.data == "market_refresh")
async def cb_market_refresh(callback: CallbackQuery):
    await callback.answer("Обновляю котировки BingX…")
    await refresh_all_market_data()
    states = get_all_states()
    await callback.message.edit_text(render_market(states), reply_markup=market_keyboard(states))


@router.callback_query(F.data == "coins")
async def cb_coins(callback: CallbackQuery):
    states = get_all_states()
    await callback.message.edit_text(
        "🪙 <b>МОИ МОНЕТЫ</b>\nВыбери актив, чтобы открыть карточку и технические детали.",
        reply_markup=market_keyboard(states),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("signals"))
async def cb_signals(callback: CallbackQuery):
    await callback.answer()
    try:
        offset = max(0, int(callback.data.split(":", 1)[1])) if ":" in callback.data else 0
    except (TypeError, ValueError):
        offset = 0
    page_size = 2
    total_count = 0
    lines = ["🎯 <b>СИГНАЛЫ</b>", "<i>Подробные карточки · по 2 сетапа на странице</i>", ""]
    builder = InlineKeyboardBuilder()
    if _DB_POOL is None:
        lines.append("⚠️ PostgreSQL пока не подключён.")
    else:
        try:
            async with _DB_POOL.acquire() as conn:
                total_count = int(await conn.fetchval("""
                    SELECT COUNT(*) FROM signals
                    WHERE source = 'live' AND status = 'ACTIVE'
                """) or 0)
                rows = await conn.fetch("""
                    SELECT s.id, s.coin, s.direction, s.entry_price, s.stop_loss, s.take_profit,
                           s.score, s.regime, s.entry_reason, s.created_at,
                           signal_payload.payload AS analysis_payload
                    FROM signals s
                    LEFT JOIN LATERAL (
                        SELECT payload - 'chart_candles' AS analysis_payload
                        FROM outbox
                        WHERE signal_id = s.id AND kind = 'telegram_channel'
                        ORDER BY id DESC
                        LIMIT 1
                    ) AS signal_payload ON TRUE
                    WHERE s.source = 'live' AND s.status = 'ACTIVE'
                    ORDER BY s.created_at DESC LIMIT $1 OFFSET $2
                """, page_size, offset)
            if not rows:
                lines.append("Сейчас активных сетапов нет.")
                lines.append("Бот продолжает сканировать рынок и отправит прошедшие фильтры сигналы в канал.")
            for row in rows:
                coin = str(row["coin"]).upper()
                direction = str(row["direction"]).upper()
                target_text = "Ориентиры TP1/TP2/TP3: н/д"
                if row["entry_price"] is not None and row["stop_loss"] is not None:
                    try:
                        t1, t2, t3 = calculate_reward_targets(
                            direction, float(row["entry_price"]), float(row["stop_loss"])
                        )
                        target_text = f"Ориентиры 1R/2R/3R: <code>{t1:,.6g}</code> · <code>{t2:,.6g}</code> · <code>{t3:,.6g}</code>"
                    except ValueError:
                        pass
                analysis = row["analysis_payload"] or {}
                if isinstance(analysis, str):
                    try:
                        analysis = json.loads(analysis)
                    except (TypeError, ValueError):
                        analysis = {}
                if not isinstance(analysis, dict):
                    analysis = {}
                signal_text = format_signal_message({
                    "coin": coin,
                    "direction": direction,
                    "entry_price": float(row["entry_price"]),
                    "sl_price": float(row["stop_loss"]),
                    "tp_price": float(row["take_profit"]),
                    "score": row["score"],
                    "regime": row["regime"] or "UNKNOWN",
                    "reason": row["entry_reason"] or analysis.get("reason") or "Причина сетапа не сохранена в записи.",
                    "timeframe": "15м · тренд 1ч",
                    "market_label": "BingX Perpetual",
                    "entry_status": "Окно входа — первая полная свеча 15м. Если цена ушла от уровня, пропусти сигнал.",
                    "score_items": analysis.get("score_items", []),
                    "indicators": analysis.get("indicators", {}),
                    "news_context": analysis.get("news_context", {}),
                })
                lines += [
                    signal_text,
                    target_text,
                    "",
                ]
                signal_id = int(row["id"])
                builder.row(
                    InlineKeyboardButton(text="🟢 Я вошёл", callback_data=f"signal_enter:{signal_id}"),
                    InlineKeyboardButton(text="🟡 Пропустить", callback_data=f"signal_skip:{signal_id}"),
                )
                builder.row(InlineKeyboardButton(text="🔵 Заметка", callback_data=f"signal_note:{signal_id}"))
                builder.row(InlineKeyboardButton(
                    text=f"📈 {coin} · TradingView",
                    url=tradingview_chart_url(coin),
                ))
                builder.row(InlineKeyboardButton(
                    text="🟡 Рассчитать позицию",
                    callback_data=f"signal_size:{signal_id}",
                ))
        except Exception:
            logging.exception("Could not render active signals")
            lines.append("❌ Не удалось загрузить сигналы из PostgreSQL.")
    if total_count > page_size:
        navigation = []
        if offset > 0:
            navigation.append(InlineKeyboardButton(
                text="⬅️ Предыдущие", callback_data=f"signals:{max(0, offset - page_size)}"
            ))
        if offset + page_size < total_count:
            navigation.append(InlineKeyboardButton(
                text="Следующие ➡️", callback_data=f"signals:{offset + page_size}"
            ))
        if navigation:
            builder.row(*navigation)
    builder.row(
        InlineKeyboardButton(text="🔄 Обновить", callback_data=f"signals:{offset}"),
        InlineKeyboardButton(text="🏠 Терминал", callback_data="back"),
    )
    await callback.message.edit_text("\n".join(lines), reply_markup=builder.as_markup())


@router.callback_query(F.data.startswith("signal_enter:") | F.data.startswith("signal_skip:"))
async def cb_signal_decision(callback: CallbackQuery):
    if _DB_POOL is None or callback.from_user is None:
        await callback.answer("Журнал сейчас недоступен.", show_alert=True)
        return
    try:
        action, raw_id = callback.data.split(":", 1)
        signal_id = int(raw_id)
        decision = "ENTERED" if action == "signal_enter" else "SKIPPED"
        async with _DB_POOL.acquire() as conn:
            exists = await conn.fetchval("SELECT 1 FROM signals WHERE id = $1 AND source = 'live'", signal_id)
            if not exists:
                await callback.answer("Сигнал не найден.", show_alert=True)
                return
            await conn.execute("""
                DELETE FROM signal_user_prompts
                WHERE signal_id = $1 AND user_id = $2
            """, signal_id, int(callback.from_user.id))
            await conn.execute("""
                INSERT INTO signal_user_actions (signal_id, user_id, decision)
                VALUES ($1, $2, $3)
                ON CONFLICT (signal_id, user_id)
                DO UPDATE SET decision = EXCLUDED.decision,
                    actual_entry_price = NULL, market_at_entry = NULL, last_monitor_alert = NULL,
                    last_monitor_alert_at = NULL, capital_at_entry = NULL, actual_quantity = NULL,
                    entry_fee_usd = NULL, exit_fee_usd = NULL, funding_fee_usd = NULL,
                    exit_price = NULL, realized_r = NULL, realized_pnl_usd = NULL,
                    realized_pnl_pct = NULL, closed_at = NULL, updated_at = NOW()
            """, signal_id, int(callback.from_user.id), decision)
            if decision == "ENTERED":
                prompt = await callback.message.answer(
                    f"Введи фактическую цену входа для сигнала #{signal_id}. Например: 67250.5",
                    reply_markup=ForceReply(selective=True, input_field_placeholder="Цена входа"),
                )
                await conn.execute("""
                    INSERT INTO signal_user_prompts (prompt_message_id, user_id, signal_id, kind)
                    VALUES ($1, $2, $3, 'ENTRY')
                    ON CONFLICT (prompt_message_id, user_id) DO NOTHING
                """, prompt.message_id, int(callback.from_user.id), signal_id)
        await callback.answer("Сигнал пропущен." if decision == "SKIPPED" else "Жду фактическую цену входа.", show_alert=decision == "SKIPPED")
    except (ValueError, TypeError):
        await callback.answer("Некорректный идентификатор сигнала.", show_alert=True)
    except Exception:
        logging.exception("Could not save personal signal decision")
        await callback.answer("Не удалось сохранить решение.", show_alert=True)


@router.callback_query(F.data.startswith("signal_size:"))
async def cb_signal_size(callback: CallbackQuery):
    if _DB_POOL is None or callback.from_user is None:
        await callback.answer("Журнал недоступен.", show_alert=True)
        return
    try:
        signal_id = int(callback.data.split(":", 1)[1])
        async with _DB_POOL.acquire() as conn:
            signal = await conn.fetchrow("""
                SELECT coin, direction, entry_price, stop_loss
                FROM signals WHERE id = $1 AND source = 'live'
            """, signal_id)
            settings = await conn.fetchrow("""
                SELECT capital, risk_pct, max_daily_loss_pct, market, leverage
                FROM user_risk_settings WHERE user_id = $1
            """, int(callback.from_user.id))
            today_pnl = await conn.fetchval("""
                SELECT COALESCE(SUM(realized_pnl_usd), 0)
                FROM signal_user_actions
                WHERE user_id = $1
                  AND closed_at >= (date_trunc('day', NOW() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
            """, int(callback.from_user.id))
        if not signal:
            await callback.answer("Сигнал не найден.", show_alert=True)
            return
        if not settings or any(settings[k] is None for k in ("capital", "risk_pct", "market")):
            await callback.answer("Сначала заполни капитал, риск и рынок в разделе «Мой риск».", show_alert=True)
            return
        if signal["entry_price"] is None or signal["stop_loss"] is None:
            await callback.answer("У сигнала нет корректных цены входа или стопа.", show_alert=True)
            return
        daily_limit_amount = (
            float(settings["capital"]) * float(settings["max_daily_loss_pct"]) / 100
            if settings["max_daily_loss_pct"] is not None else None
        )
        daily_pnl = float(today_pnl or 0)
        if daily_limit_amount is not None and daily_pnl <= -daily_limit_amount:
            await callback.answer(
                "По закрытым сделкам из журнала дневной лимит убытка уже достигнут. Новый расчёт позиции остановлен.",
                show_alert=True,
            )
            return
        reward_targets = calculate_reward_targets(
            str(signal["direction"]), float(signal["entry_price"]), float(signal["stop_loss"])
        )
        plan = calculate_position_plan(
            direction=str(signal["direction"]),
            market=str(settings["market"]),
            capital=float(settings["capital"]),
            risk_pct=float(settings["risk_pct"]),
            entry=float(signal["entry_price"]),
            stop=float(signal["stop_loss"]),
            leverage=float(settings["leverage"] or 1),
        )
        text = "\n".join([
            f"🧮 <b>РАСЧЁТ ПОЗИЦИИ · {html.escape(str(signal['coin']))}</b>",
            f"Направление: <b>{plan.direction}</b> · рынок: <b>{plan.market.upper()}</b>",
            f"Вход: <code>{plan.entry:,.8g}</code>",
            f"Стоп: <code>{plan.stop:,.8g}</code> · дистанция: <b>{plan.stop_distance_pct:.2f}%</b>",
            f"TP1 (1R): <code>{reward_targets[0]:,.8g}</code> · TP2 (2R): <code>{reward_targets[1]:,.8g}</code> · TP3 (3R): <code>{reward_targets[2]:,.8g}</code>",
            "",
            f"Капитал: <b>{plan.capital:,.2f} USDT</b>",
            f"Риск: <b>{plan.risk_pct:g}% = {plan.risk_amount:,.2f} USDT</b>",
            f"Количество: <b>{plan.quantity:,.8g} {html.escape(str(signal['coin']))}</b>",
            f"Номинал позиции: <b>{plan.notional:,.2f} USDT</b>",
            f"Плечо: <b>{plan.leverage:g}x</b> · ориентир маржи: <b>{plan.estimated_margin:,.2f} USDT</b>",
            f"Результат закрытых сделок сегодня (UTC): <b>{daily_pnl:+.2f} USDT</b>",
            f"Дневной лимит: <b>{daily_limit_amount:,.2f} USDT</b>" if daily_limit_amount is not None else "Дневной лимит не задан",
            "",
            "TP1/TP2/TP3 — уровни 1R/2R/3R от первоначального стопа, а не подтверждённые цели стратегии. Сверь их с ближайшими поддержками/сопротивлениями.",
            "Дневной контроль учитывает только сделки, которые ты полностью записал в журнал. Это не блокировка на бирже.",
            "Оценка до комиссий, funding, проскальзывания, контрактных множителей и округления по правилам биржи. Проверь доступную маржу и ликвидационный риск отдельно.",
        ])
        await callback.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📈 Открыть в TradingView", url=tradingview_chart_url(str(signal["coin"])))
        ]]))
        await callback.answer("Расчёт готов.")
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
    except Exception:
        logging.exception("Could not calculate signal position size")
        await callback.answer("Не удалось рассчитать размер позиции.", show_alert=True)


@router.callback_query(F.data.startswith("signal_note:"))
async def cb_signal_note(callback: CallbackQuery):
    if _DB_POOL is None or callback.from_user is None:
        await callback.answer("Журнал сейчас недоступен.", show_alert=True)
        return
    try:
        signal_id = int(callback.data.split(":", 1)[1])
        async with _DB_POOL.acquire() as conn:
            exists = await conn.fetchval("SELECT 1 FROM signals WHERE id = $1 AND source = 'live'", signal_id)
            if not exists:
                await callback.answer("Сигнал не найден.", show_alert=True)
                return
            prompt = await callback.message.answer(
                f"Напиши заметку к сигналу #{signal_id} (до 1000 символов).",
                reply_markup=ForceReply(selective=True, input_field_placeholder="Моя заметка"),
            )
            await conn.execute("""
                INSERT INTO signal_user_prompts (prompt_message_id, user_id, signal_id, kind)
                VALUES ($1, $2, $3, 'NOTE')
                ON CONFLICT (prompt_message_id, user_id) DO NOTHING
            """, prompt.message_id, int(callback.from_user.id), signal_id)
        await callback.answer("Жду заметку.")
    except (ValueError, TypeError):
        await callback.answer("Некорректный идентификатор сигнала.", show_alert=True)
    except Exception:
        logging.exception("Could not create signal note prompt")
        await callback.answer("Не удалось запросить заметку.", show_alert=True)


@router.callback_query(F.data.startswith("signal_close:"))
async def cb_signal_close(callback: CallbackQuery):
    if _DB_POOL is None or callback.from_user is None:
        await callback.answer("Журнал сейчас недоступен.", show_alert=True)
        return
    try:
        signal_id = int(callback.data.split(":", 1)[1])
        async with _DB_POOL.acquire() as conn:
            action = await conn.fetchrow("""
                SELECT decision, actual_entry_price, closed_at
                FROM signal_user_actions WHERE signal_id = $1 AND user_id = $2
            """, signal_id, int(callback.from_user.id))
            if not action or action["decision"] != "ENTERED" or action["actual_entry_price"] is None:
                await callback.answer("Сначала зафиксируй фактический вход.", show_alert=True)
                return
            if action["closed_at"] is not None:
                await callback.answer("Сделка уже закрыта.", show_alert=True)
                return
            prompt = await callback.message.answer(
                f"Введи фактическую цену выхода для сделки #{signal_id}.",
                reply_markup=ForceReply(selective=True, input_field_placeholder="Цена выхода"),
            )
            await conn.execute("""
                INSERT INTO signal_user_prompts (prompt_message_id, user_id, signal_id, kind)
                VALUES ($1, $2, $3, 'EXIT')
                ON CONFLICT (prompt_message_id, user_id) DO NOTHING
            """, prompt.message_id, int(callback.from_user.id), signal_id)
        await callback.answer("Жду цену выхода.")
    except (ValueError, TypeError):
        await callback.answer("Некорректный идентификатор сигнала.", show_alert=True)
    except Exception:
        logging.exception("Could not create exit prompt")
        await callback.answer("Не удалось запросить цену выхода.", show_alert=True)


async def _recalculate_user_realized_pnl(conn, signal_id: int, user_id: int):
    row = await conn.fetchrow("""
        SELECT a.actual_entry_price, a.exit_price, a.actual_quantity,
               a.entry_fee_usd, a.exit_fee_usd, a.funding_fee_usd,
               s.direction, COALESCE(a.capital_at_entry, r.capital) AS capital
        FROM signal_user_actions a
        JOIN signals s ON s.id = a.signal_id
        LEFT JOIN user_risk_settings r ON r.user_id = a.user_id
        WHERE a.signal_id = $1 AND a.user_id = $2
    """, signal_id, user_id)
    if not row or any(row[k] is None for k in (
        "actual_entry_price", "exit_price", "actual_quantity", "capital"
    )):
        return None
    result = calculate_realized_pnl(
        row["direction"],
        row["actual_entry_price"],
        row["exit_price"],
        row["actual_quantity"],
        row["capital"],
        row["entry_fee_usd"] or 0,
        row["exit_fee_usd"] or 0,
        row["funding_fee_usd"] or 0,
    )
    await conn.execute("""
        UPDATE signal_user_actions
        SET realized_pnl_usd = $1, realized_pnl_pct = $2, updated_at = NOW()
        WHERE signal_id = $3 AND user_id = $4
    """, result.net_pnl_usd, result.pnl_pct_of_capital, signal_id, user_id)
    return result


@router.callback_query(F.data.startswith("signal_quantity:") | F.data.startswith("signal_costs:"))
async def cb_signal_trade_details(callback: CallbackQuery):
    if _DB_POOL is None or callback.from_user is None:
        await callback.answer("Журнал недоступен.", show_alert=True)
        return
    try:
        action, raw_id = callback.data.split(":", 1)
        signal_id = int(raw_id)
        kind = "QUANTITY" if action == "signal_quantity" else "COSTS"
        async with _DB_POOL.acquire() as conn:
            action_row = await conn.fetchrow("""
                SELECT decision, actual_entry_price
                FROM signal_user_actions WHERE signal_id = $1 AND user_id = $2
            """, signal_id, int(callback.from_user.id))
            if not action_row or action_row["decision"] != "ENTERED" or action_row["actual_entry_price"] is None:
                await callback.answer("Сначала зафиксируй фактический вход.", show_alert=True)
                return
            prompt_text = (
                "Введи фактическое количество монет (например, 0.025)."
                if kind == "QUANTITY"
                else "Введи три значения через пробел: комиссия входа, комиссия выхода, funding в USDT. Пример: 0.12 0.13 -0.02. Комиссии — неотрицательные, funding может быть отрицательным."
            )
            prompt = await callback.message.answer(
                prompt_text,
                reply_markup=ForceReply(
                    selective=True,
                    input_field_placeholder="Количество" if kind == "QUANTITY" else "0.12 0.13 -0.02",
                ),
            )
            await conn.execute("""
                INSERT INTO signal_user_prompts (prompt_message_id, user_id, signal_id, kind)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (prompt_message_id, user_id) DO NOTHING
            """, prompt.message_id, int(callback.from_user.id), signal_id, kind)
        await callback.answer("Жду данные.")
    except (ValueError, TypeError):
        await callback.answer("Некорректный идентификатор.", show_alert=True)
    except Exception:
        logging.exception("Could not request trade quantity/costs")
        await callback.answer("Не удалось запросить данные сделки.", show_alert=True)


@router.message(F.reply_to_message)
async def handle_signal_journal_reply(message: Message):
    if _DB_POOL is None or message.from_user is None or message.reply_to_message is None:
        return
    try:
        async with _DB_POOL.acquire() as conn:
            prompt = await conn.fetchrow("""
                SELECT signal_id, kind FROM signal_user_prompts
                WHERE prompt_message_id = $1 AND user_id = $2
            """, message.reply_to_message.message_id, int(message.from_user.id))
            if not prompt:
                risk_prompt = await conn.fetchrow("""
                    SELECT kind FROM user_risk_prompts
                    WHERE prompt_message_id = $1 AND user_id = $2
                """, message.reply_to_message.message_id, int(message.from_user.id))
                if not risk_prompt:
                    return
                risk_kind = str(risk_prompt["kind"])
                try:
                    raw_value = (message.text or "").strip().replace(",", ".").replace(" ", "")
                    value = float(raw_value)
                    if not math.isfinite(value) or value <= 0:
                        raise ValueError
                    limits = {"RISK_PCT": 5.0, "DAILY_LOSS": 20.0, "LEVERAGE": 5.0}
                    if risk_kind in limits and value > limits[risk_kind]:
                        await message.reply(f"Значение должно быть не больше {limits[risk_kind]:g}.")
                        return
                    if risk_kind == "LEVERAGE" and value < 1:
                        await message.reply("Плечо должно быть не меньше 1.")
                        return
                except (TypeError, ValueError):
                    await message.reply("Не распознал число. Введи положительное число, например 1000 или 0.5.")
                    return
                column = {
                    "CAPITAL": "capital",
                    "RISK_PCT": "risk_pct",
                    "DAILY_LOSS": "max_daily_loss_pct",
                    "LEVERAGE": "leverage",
                }[risk_kind]
                async with conn.transaction():
                    await conn.execute(f"""
                        INSERT INTO user_risk_settings (user_id, {column})
                        VALUES ($1, $2)
                        ON CONFLICT (user_id) DO UPDATE
                        SET {column} = EXCLUDED.{column}, updated_at = NOW()
                    """, int(message.from_user.id), value)
                    await conn.execute("""
                        DELETE FROM user_risk_prompts
                        WHERE prompt_message_id = $1 AND user_id = $2
                    """, message.reply_to_message.message_id, int(message.from_user.id))
                await message.reply("Настройка сохранена.")
                await message.answer(
                    await _render_user_risk(int(message.from_user.id)),
                    reply_markup=_risk_keyboard(int(message.from_user.id)),
                )
                return
            signal_id, kind = int(prompt["signal_id"]), str(prompt["kind"])
            price = None
            quantity = None
            costs = None
            note = None
            if kind in ("ENTRY", "EXIT"):
                price = parse_positive_price(message.text or "")
                if price is None:
                    await message.reply("Не распознал цену. Введи положительное число, например 67250.5.")
                    return
            elif kind == "QUANTITY":
                quantity = parse_positive_price(message.text or "")
                if quantity is None:
                    await message.reply("Количество должно быть положительным числом, например 0.025.")
                    return
            elif kind == "COSTS":
                try:
                    parts = (message.text or "").replace(",", ".").split()
                    if len(parts) != 3:
                        raise ValueError
                    costs = tuple(float(part) for part in parts)
                    if not all(math.isfinite(value) for value in costs):
                        raise ValueError
                    if costs[0] < 0 or costs[1] < 0:
                        await message.reply("Комиссии входа и выхода не могут быть отрицательными. Funding может быть отрицательным.")
                        return
                except (TypeError, ValueError, OverflowError):
                    await message.reply("Нужно три числа: комиссия входа, комиссия выхода, funding. Пример: 0.12 0.13 -0.02.")
                    return
            else:
                note = (message.text or "").strip()
                if not note or len(note) > 1000:
                    await message.reply("Заметка должна содержать от 1 до 1000 символов.")
                    return
            async with conn.transaction():
                if kind == "ENTRY":
                    entry_settings = await conn.fetchrow(
                        "SELECT capital, market FROM user_risk_settings WHERE user_id = $1",
                        int(message.from_user.id),
                    )
                    capital_at_entry = entry_settings["capital"] if entry_settings else None
                    market_at_entry = entry_settings["market"] if entry_settings else None
                    await conn.execute("""
                        UPDATE signal_user_actions
                        SET decision = 'ENTERED', actual_entry_price = $1,
                            capital_at_entry = $2, market_at_entry = $3, updated_at = NOW()
                        WHERE signal_id = $4 AND user_id = $5
                    """, price, capital_at_entry, market_at_entry, signal_id, int(message.from_user.id))
                elif kind == "NOTE":
                    await conn.execute("""
                        INSERT INTO signal_user_notes (signal_id, user_id, note)
                        VALUES ($1, $2, $3)
                        ON CONFLICT (signal_id, user_id)
                        DO UPDATE SET note = EXCLUDED.note, updated_at = NOW()
                    """, signal_id, int(message.from_user.id), note)
                    await conn.execute("""
                        UPDATE signal_user_actions SET note = $1, updated_at = NOW()
                        WHERE signal_id = $2 AND user_id = $3
                    """, note, signal_id, int(message.from_user.id))
                elif kind == "QUANTITY":
                    await conn.execute("""
                        UPDATE signal_user_actions
                        SET actual_quantity = $1, updated_at = NOW()
                        WHERE signal_id = $2 AND user_id = $3
                    """, quantity, signal_id, int(message.from_user.id))
                    pnl_result = await _recalculate_user_realized_pnl(conn, signal_id, int(message.from_user.id))
                elif kind == "COSTS":
                    await conn.execute("""
                        UPDATE signal_user_actions
                        SET entry_fee_usd = $1, exit_fee_usd = $2,
                            funding_fee_usd = $3, updated_at = NOW()
                        WHERE signal_id = $4 AND user_id = $5
                    """, *costs, signal_id, int(message.from_user.id))
                    pnl_result = await _recalculate_user_realized_pnl(conn, signal_id, int(message.from_user.id))
                elif kind == "EXIT":
                    trade = await conn.fetchrow("""
                        SELECT a.actual_entry_price, s.direction, s.stop_loss
                        FROM signal_user_actions a JOIN signals s ON s.id = a.signal_id
                        WHERE a.signal_id = $1 AND a.user_id = $2 FOR UPDATE
                    """, signal_id, int(message.from_user.id))
                    realized_r = calculate_realized_r(
                        trade["direction"], trade["actual_entry_price"], price, trade["stop_loss"]
                    )
                    await conn.execute("""
                        UPDATE signal_user_actions
                        SET exit_price = $1, realized_r = $2, closed_at = NOW(), updated_at = NOW()
                        WHERE signal_id = $3 AND user_id = $4 AND closed_at IS NULL
                    """, price, realized_r, signal_id, int(message.from_user.id))
                    pnl_result = await _recalculate_user_realized_pnl(conn, signal_id, int(message.from_user.id))
                await conn.execute("""
                    DELETE FROM signal_user_prompts WHERE prompt_message_id = $1 AND user_id = $2
                """, message.reply_to_message.message_id, int(message.from_user.id))
        if kind == "ENTRY":
            entry_markup = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="📦 Указать количество", callback_data=f"signal_quantity:{signal_id}")],
                [InlineKeyboardButton(text="💸 Комиссии и funding", callback_data=f"signal_costs:{signal_id}")],
                [InlineKeyboardButton(text="🏁 Закрыть сделку", callback_data=f"signal_close:{signal_id}")],
            ])
            await message.reply(f"Вход сохранён: <b>{price:,.8g}</b>.", reply_markup=entry_markup)
        elif kind == "NOTE":
            await message.reply("Заметка сохранена в журнале.")
        elif kind == "QUANTITY":
            await message.reply("Фактическое количество сохранено." + (
                f"\nЧистый результат: <b>{pnl_result.net_pnl_usd:+.2f} USDT ({pnl_result.pnl_pct_of_capital:+.2f}%)</b>."
                if pnl_result else ""
            ))
        elif kind == "COSTS":
            await message.reply("Комиссии и funding сохранены." + (
                f"\nЧистый результат: <b>{pnl_result.net_pnl_usd:+.2f} USDT ({pnl_result.pnl_pct_of_capital:+.2f}%)</b>."
                if pnl_result else "\nПосле закрытия и указания количества бот сможет рассчитать чистый PnL."
            ))
        else:
            result_text = f"{realized_r:+.2f}R" if realized_r is not None else "R не рассчитан: проверь стоп сигнала"
            pnl_text = (
                f"\nЧистый PnL: <b>{pnl_result.net_pnl_usd:+.2f} USDT ({pnl_result.pnl_pct_of_capital:+.2f}%)</b>."
                if pnl_result else "\nДля расчёта PnL добавь фактическое количество и комиссии."
            )
            await message.reply(
                f"Сделка закрыта по цене <b>{price:,.8g}</b>. Результат: <b>{result_text}</b>." + pnl_text
            )
    except Exception:
        logging.exception("Could not process signal journal reply")
        await message.reply("Не удалось сохранить запись. Проверь журнал или попробуй ещё раз.")


def _risk_keyboard(user_id: int, market: str | None = None):
    rows = [
        [InlineKeyboardButton(text="🔵 Капитал", callback_data="risk_edit:CAPITAL"),
         InlineKeyboardButton(text="🟡 Риск на сделку", callback_data="risk_edit:RISK_PCT")],
        [InlineKeyboardButton(text="🔴 Дневной лимит", callback_data="risk_edit:DAILY_LOSS"),
         InlineKeyboardButton(text="🔵 Плечо", callback_data="risk_edit:LEVERAGE")],
        [InlineKeyboardButton(text="Spot", callback_data="risk_market:spot"),
         InlineKeyboardButton(text="Perpetual", callback_data="risk_market:perpetual")],
        [InlineKeyboardButton(text="🔔 Включить / выключить мониторинг", callback_data="risk_monitor:toggle")],
        [InlineKeyboardButton(text="🏠 Терминал", callback_data="back")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _render_user_risk(user_id: int) -> str:
    if _DB_POOL is None:
        return "🛡 <b>МОЙ РИСК</b>\n\nPostgreSQL не подключён — настройки не сохранены."
    async with _DB_POOL.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT capital, risk_pct, max_daily_loss_pct, market, leverage, monitor_enabled FROM user_risk_settings WHERE user_id = $1",
            user_id,
        )
        today_pnl = await conn.fetchval("""
            SELECT COALESCE(SUM(realized_pnl_usd), 0)
            FROM signal_user_actions
            WHERE user_id = $1
              AND closed_at >= (date_trunc('day', NOW() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
        """, user_id)
    if not row:
        row = {"capital": None, "risk_pct": None, "max_daily_loss_pct": None, "market": None, "leverage": 1, "monitor_enabled": False}
    fmt = lambda value, suffix="": (f"{float(value):,.4g}{suffix}" if value is not None else "не задано")
    market_label = {"spot": "Spot", "perpetual": "Perpetual"}.get(row["market"], "не выбран")
    daily_amount = (
        float(row["capital"]) * float(row["max_daily_loss_pct"]) / 100
        if row["capital"] is not None and row["max_daily_loss_pct"] is not None else None
    )
    daily_pnl = float(today_pnl or 0)
    remaining_loss_budget = max(0.0, daily_amount - max(0.0, -daily_pnl)) if daily_amount is not None else None
    return "\n".join([
        "🛡 <b>МОЙ РИСК</b>",
        "<i>Персональные настройки хранятся отдельно для твоего Telegram ID</i>",
        "",
        f"Капитал: <b>{fmt(row['capital'])}</b>",
        f"Риск на сделку: <b>{fmt(row['risk_pct'], '%')}</b>",
        f"Дневной лимит убытка: <b>{fmt(row['max_daily_loss_pct'], '%')}</b>" +
        (f" · {daily_amount:,.2f} USDT" if daily_amount is not None else ""),
        f"Результат закрытых сделок сегодня (UTC): <b>{daily_pnl:+.2f} USDT</b>",
        f"Остаток дневного лимита: <b>{remaining_loss_budget:,.2f} USDT</b>" if remaining_loss_budget is not None else "Остаток дневного лимита: не задан",
        f"Рынок: <b>{market_label}</b>",
        f"Плечо для расчёта: <b>{fmt(row['leverage'], 'x')}</b>",
        f"Мониторинг открытых сделок: <b>{'включён' if row['monitor_enabled'] else 'выключен'}</b>",
        "При включении бот предупредит при приближении к стопу/тейку (0,25R) и при достижении уровня.",
        "Уведомления не закрывают позицию и не подтверждают исполнение ордера на бирже.",
        "",
        "Укажи параметры кнопками ниже. Пока капитал, риск и рынок не заданы, объём позиции не рассчитывается.",
        "Размер позиции будет считаться от расстояния до стопа. Плечо меняет оценку маржи, но не допустимый убыток.",
        "Дневной лимит останавливает новые расчёты позиции только после достижения порога по закрытым сделкам из журнала.",
        "Открытый плавающий PnL, незаписанные сделки и будущие комиссии в этот контроль не входят — это не биржевой защитный лимит.",
        "Расчёт предварительный: без комиссий, funding, проскальзывания и биржевых шагов количества.",
    ])


@router.callback_query(F.data == "risk")
async def cb_risk(callback: CallbackQuery):
    await callback.answer()
    user_id = int(callback.from_user.id)
    await callback.message.edit_text(await _render_user_risk(user_id), reply_markup=_risk_keyboard(user_id))


@router.callback_query(F.data.startswith("risk_edit:"))
async def cb_risk_edit(callback: CallbackQuery):
    if _DB_POOL is None or callback.from_user is None:
        await callback.answer("Хранилище недоступно.", show_alert=True)
        return
    kind = callback.data.split(":", 1)[1]
    prompts = {
        "CAPITAL": ("Введи размер капитала в USDT (например, 1000).", "Капитал USDT"),
        "RISK_PCT": ("Введи риск на одну сделку в процентах (например, 0.5). Допустимо больше 0 и не более 5%.", "Риск %"),
        "DAILY_LOSS": ("Введи максимальный дневной убыток в процентах от капитала (например, 2). Допустимо больше 0 и не более 20%.", "Дневной лимит %"),
        "LEVERAGE": ("Введи плечо для расчёта Perpetual (например, 3). На этапе тестирования допустимо от 1 до 5.", "Плечо"),
    }
    if kind not in prompts:
        await callback.answer("Неизвестный параметр.", show_alert=True)
        return
    if kind == "LEVERAGE":
        async with _DB_POOL.acquire() as conn:
            current_market = await conn.fetchval(
                "SELECT market FROM user_risk_settings WHERE user_id = $1",
                int(callback.from_user.id),
            )
        if current_market == "spot":
            await callback.answer("Для Spot плечо не используется — расчёт остаётся 1x.", show_alert=True)
            return
    prompt = await callback.message.answer(
        prompts[kind][0],
        reply_markup=ForceReply(selective=True, input_field_placeholder=prompts[kind][1]),
    )
    async with _DB_POOL.acquire() as conn:
        await conn.execute("""
            INSERT INTO user_risk_prompts (prompt_message_id, user_id, kind)
            VALUES ($1, $2, $3)
            ON CONFLICT (prompt_message_id, user_id) DO NOTHING
        """, prompt.message_id, int(callback.from_user.id), kind)
    await callback.answer("Жду значение.")


@router.callback_query(F.data == "risk_monitor:toggle")
async def cb_risk_monitor_toggle(callback: CallbackQuery):
    if _DB_POOL is None or callback.from_user is None:
        await callback.answer("Хранилище недоступно.", show_alert=True)
        return
    user_id = int(callback.from_user.id)
    async with _DB_POOL.acquire() as conn:
        current = await conn.fetchval(
            "SELECT monitor_enabled FROM user_risk_settings WHERE user_id = $1",
            user_id,
        )
        enabled = not bool(current)
        await conn.execute("""
            INSERT INTO user_risk_settings (user_id, monitor_enabled)
            VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET
                monitor_enabled = EXCLUDED.monitor_enabled,
                updated_at = NOW()
        """, user_id, enabled)
        if not enabled:
            await conn.execute("""
                UPDATE signal_user_actions
                SET last_monitor_alert = NULL, last_monitor_alert_at = NULL
                WHERE user_id = $1 AND closed_at IS NULL
            """, user_id)
    await callback.answer("Мониторинг включён." if enabled else "Мониторинг выключен.")
    await callback.message.edit_text(
        await _render_user_risk(user_id),
        reply_markup=_risk_keyboard(user_id),
    )


@router.callback_query(F.data.startswith("risk_market:"))
async def cb_risk_market(callback: CallbackQuery):
    if _DB_POOL is None or callback.from_user is None:
        await callback.answer("Хранилище недоступно.", show_alert=True)
        return
    market = callback.data.split(":", 1)[1]
    if market not in ("spot", "perpetual"):
        await callback.answer("Неизвестный рынок.", show_alert=True)
        return
    async with _DB_POOL.acquire() as conn:
        await conn.execute("""
            INSERT INTO user_risk_settings (user_id, market)
            VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET market = EXCLUDED.market,
                leverage = CASE WHEN EXCLUDED.market = 'spot' THEN 1 ELSE user_risk_settings.leverage END,
                updated_at = NOW()
        """, int(callback.from_user.id), market)
    await callback.answer("Рынок сохранён.")
    await callback.message.edit_text(
        await _render_user_risk(int(callback.from_user.id)),
        reply_markup=_risk_keyboard(int(callback.from_user.id), market),
    )


@router.callback_query(F.data.startswith("journal"))
async def cb_journal(callback: CallbackQuery):
    await callback.answer()
    filter_key = callback.data.split(":", 1)[1] if ":" in callback.data else "all"
    filter_sql = {
        "all": "TRUE",
        "open": "a.decision = 'ENTERED' AND a.actual_entry_price IS NOT NULL AND a.closed_at IS NULL",
        "closed": "a.decision = 'ENTERED' AND a.closed_at IS NOT NULL",
        "skipped": "a.decision = 'SKIPPED'",
    }.get(filter_key, "TRUE")
    filter_title = {"all": "Все", "open": "Открытые", "closed": "Закрытые", "skipped": "Пропущенные"}.get(filter_key, "Все")
    lines = ["📒 <b>ЖУРНАЛ СДЕЛОК</b>", f"<i>Фильтр: {filter_title}</i>", ""]
    builder = InlineKeyboardBuilder()
    if _DB_POOL is None:
        lines.append("⚠️ PostgreSQL пока не подключён.")
    else:
        try:
            async with _DB_POOL.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT s.id, s.coin, s.direction, s.status, s.entry_price, s.stop_loss,
                           s.take_profit, s.result_r, s.created_at, s.closed_at,
                           a.decision AS user_decision, a.note AS action_note,
                           a.actual_entry_price, a.actual_quantity, a.exit_price AS user_exit_price,
                           a.realized_r AS user_realized_r, a.realized_pnl_usd,
                           a.realized_pnl_pct, a.closed_at AS user_closed_at,
                           n.note AS user_note
                    FROM signals s
                    LEFT JOIN signal_user_actions a
                      ON a.signal_id = s.id AND a.user_id = $1
                    LEFT JOIN signal_user_notes n
                      ON n.signal_id = s.id AND n.user_id = $1
                    WHERE s.source = 'live' AND {filter_sql}
                    ORDER BY s.created_at DESC LIMIT 12
                """.format(filter_sql=filter_sql), int(callback.from_user.id) if callback.from_user else 0)
            if not rows:
                lines.append("Записей пока нет. Новые live-сигналы появятся здесь автоматически.")
            for row in rows:
                direction = str(row["direction"]).upper()
                emoji = "🟢" if direction == "LONG" else "🔴"
                status = str(row["status"]).upper()
                result = format_journal_outcome(
                    row["result_r"], row["user_realized_r"],
                    row["realized_pnl_usd"], row["realized_pnl_pct"],
                )
                stamp = row["user_closed_at"] or row["created_at"]
                date = stamp.strftime("%d.%m %H:%M UTC") if stamp else "время н/д"
                decision = {
                    "ENTERED": "✅ Ты отметил, что вошёл",
                    "SKIPPED": "⏭ Ты пропустил этот сигнал",
                }.get(row["user_decision"], "— Решение пока не отмечено")
                lines.append(
                    f"{emoji} <b>{row['coin']} {direction}</b> · {html.escape(status)}{result}\n"
                    f"Сигнал: {_format_price(row['entry_price'])} · SL {_format_price(row['stop_loss'])} · "
                    f"TP {_format_price(row['take_profit'])}\n"
                    f"Твой вход: {_format_price(row['actual_entry_price'])} · выход: {_format_price(row['user_exit_price'])}\n"
                    f"Количество: {_format_price(row['actual_quantity'])} · {decision}"

                    + f"\n<i>{date}</i>"
                )
                if row["user_decision"] == "ENTERED" and row["actual_entry_price"] is not None:
                    builder.row(
                        InlineKeyboardButton(text=f"📦 {row['coin']} · объём", callback_data=f"signal_quantity:{row['id']}"),
                        InlineKeyboardButton(text=f"💸 {row['coin']} · расходы", callback_data=f"signal_costs:{row['id']}"),
                    )
                if row["user_note"]:
                    lines.append("Заметка: " + html.escape(str(row["user_note"])))
                lines.append("")
        except Exception:
            logging.exception("Could not render live journal")
            lines.append("❌ Не удалось загрузить журнал из PostgreSQL.")
    builder.row(
        InlineKeyboardButton(text="Все", callback_data="journal:all"),
        InlineKeyboardButton(text="Открытые", callback_data="journal:open"),
    )
    builder.row(
        InlineKeyboardButton(text="Закрытые", callback_data="journal:closed"),
        InlineKeyboardButton(text="Пропущенные", callback_data="journal:skipped"),
    )
    builder.row(
        InlineKeyboardButton(text="🔵 Рынок", callback_data="market"),
        InlineKeyboardButton(text="🟢 Сигналы", callback_data="signals"),
    )
    builder.row(
        InlineKeyboardButton(text="🟡 Аналитика", callback_data="analytics"),
        InlineKeyboardButton(text="🏠 Терминал", callback_data="back"),
    )
    await callback.message.edit_text("\n".join(lines), reply_markup=builder.as_markup())


def _format_price(value):
    if value is None:
        return "—"
    try:
        number = float(value)
        return f"{number:,.6g}"
    except (TypeError, ValueError):
        return "—"


async def render_personal_analytics(user_id: int, days: int | None = 30) -> str:
    """Summarise only the calling user's manually recorded live trades."""
    if _DB_POOL is None:
        return "📊 <b>Моя аналитика</b>\n\n❌ PostgreSQL не подключён."
    period = "За всё время" if days is None else f"За последние {days} дней"
    try:
        async with _DB_POOL.acquire() as conn:
            totals = await conn.fetchrow("""
                SELECT
                    COUNT(*) FILTER (WHERE a.decision = 'ENTERED' AND a.closed_at IS NOT NULL) AS closed_count,
                    COUNT(*) FILTER (WHERE a.decision = 'ENTERED' AND a.closed_at IS NOT NULL
                                     AND a.realized_pnl_usd IS NOT NULL) AS measured_count,
                    COUNT(*) FILTER (WHERE a.decision = 'ENTERED' AND a.actual_entry_price IS NOT NULL
                                     AND a.closed_at IS NULL) AS open_count,
                    COUNT(*) FILTER (WHERE a.decision = 'SKIPPED') AS skipped_count,
                    COUNT(*) FILTER (WHERE a.realized_pnl_usd > 0) AS wins,
                    COUNT(*) FILTER (WHERE a.realized_pnl_usd < 0) AS losses,
                    COALESCE(SUM(a.realized_pnl_usd), 0) AS net_pnl,
                    COALESCE(SUM(a.realized_pnl_usd) FILTER (WHERE a.realized_pnl_usd > 0), 0) AS gross_profit,
                    COALESCE(SUM(a.realized_pnl_usd) FILTER (WHERE a.realized_pnl_usd < 0), 0) AS gross_loss,
                    AVG(a.realized_r) FILTER (WHERE a.realized_r IS NOT NULL) AS avg_r,
                    AVG(a.realized_pnl_pct) FILTER (WHERE a.realized_pnl_pct IS NOT NULL) AS avg_pct
                FROM signal_user_actions a
                JOIN signals s ON s.id = a.signal_id
                WHERE a.user_id = $1 AND s.source = 'live'
                  AND ($2::int IS NULL OR COALESCE(a.closed_at, a.updated_at) >= NOW() - ($2 * INTERVAL '1 day'))
            """, user_id, days)
            by_coin = await conn.fetch("""
                SELECT s.coin,
                       COUNT(*) FILTER (WHERE a.realized_pnl_usd IS NOT NULL) AS measured,
                       COALESCE(SUM(a.realized_pnl_usd), 0) AS net_pnl,
                       COUNT(*) FILTER (WHERE a.realized_pnl_usd > 0) AS wins
                FROM signal_user_actions a
                JOIN signals s ON s.id = a.signal_id
                WHERE a.user_id = $1 AND s.source = 'live'
                  AND a.closed_at IS NOT NULL AND a.realized_pnl_usd IS NOT NULL
                  AND ($2::int IS NULL OR a.closed_at >= NOW() - ($2 * INTERVAL '1 day'))
                GROUP BY s.coin
                ORDER BY net_pnl DESC
                LIMIT 5
            """, user_id, days)
            by_direction = await conn.fetch("""
                SELECT s.direction, COUNT(*) AS trades,
                       COALESCE(SUM(a.realized_pnl_usd), 0) AS net_pnl,
                       COUNT(*) FILTER (WHERE a.realized_pnl_usd > 0) AS wins
                FROM signal_user_actions a
                JOIN signals s ON s.id = a.signal_id
                WHERE a.user_id = $1 AND s.source = 'live'
                  AND a.closed_at IS NOT NULL AND a.realized_pnl_usd IS NOT NULL
                  AND ($2::int IS NULL OR a.closed_at >= NOW() - ($2 * INTERVAL '1 day'))
                GROUP BY s.direction
                ORDER BY s.direction
            """, user_id, days)
        closed = int(totals["closed_count"] or 0)
        measured = int(totals["measured_count"] or 0)
        wins, losses = int(totals["wins"] or 0), int(totals["losses"] or 0)
        decided = wins + losses
        win_rate = wins / decided * 100 if decided else None
        gross_profit = float(totals["gross_profit"] or 0)
        gross_loss = float(totals["gross_loss"] or 0)
        profit_factor = gross_profit / abs(gross_loss) if gross_loss < 0 else (float("inf") if gross_profit > 0 else None)
        profit_factor_text = "∞*" if math.isinf(profit_factor or 0) else (f"{profit_factor:.2f}" if profit_factor is not None else "—")
        fmt = lambda value: f"{float(value):+.2f}" if value is not None else "—"
        lines = [
            "📊 <b>МОЯ АНАЛИТИКА</b>",
            f"<i>{period} · только твои записи</i>",
            "",
            f"Закрыто сделок: <b>{closed}</b> · с полным PnL: <b>{measured}</b>",
            f"Открыто в журнале: <b>{int(totals['open_count'] or 0)}</b> · пропущено: <b>{int(totals['skipped_count'] or 0)}</b>",
            f"Победы / убытки: <b>{wins} / {losses}</b>",
            f"Win rate: <b>{win_rate:.1f}%</b>" if win_rate is not None else "Win rate: —",
            f"Чистый PnL: <b>{fmt(totals['net_pnl'])} USDT</b>",
            f"Profit Factor: <b>{profit_factor_text}</b>" + (" (нет убыточных сделок)" if profit_factor_text == "∞*" else ""),
            f"Средний результат: <b>{fmt(totals['avg_r'])}R</b> · {fmt(totals['avg_pct'])}%",
            "",
            "<b>По монетам</b>",
        ]
        if by_coin:
            lines.extend(
                f"• {html.escape(str(row['coin']))}: {int(row['measured'])} сделок · {fmt(row['net_pnl'])} USDT"
                for row in by_coin
            )
        else:
            lines.append("Пока нет закрытых сделок с рассчитанным PnL.")
        lines.extend(["", "<b>По направлению</b>"])
        if by_direction:
            lines.extend(
                f"• {row['direction']}: {int(row['trades'])} сделок · {fmt(row['net_pnl'])} USDT · побед {int(row['wins'])}"
                for row in by_direction
            )
        else:
            lines.append("Недостаточно данных.")
        if closed > measured:
            lines.extend(["", f"⚠️ {closed - measured} закрытых сделок без полного PnL не входят в Win rate и Profit Factor."])
        lines.extend(["", "Статистика основана на данных, которые ты сам внёс в журнал; пропущенные комиссии и незаполненные сделки искажают результат."])
        return "\n".join(lines)[:3900]
    except Exception:
        logging.exception("render_personal_analytics failed")
        return "📊 <b>Моя аналитика</b>\n\n❌ Не удалось прочитать личную статистику."


@router.callback_query(F.data.startswith("analytics"))
async def cb_analytics(callback: CallbackQuery):
    user_id = int(callback.from_user.id) if callback.from_user else 0
    days = None
    if ":" in callback.data:
        key = callback.data.split(":", 1)[1]
        days = {"7": 7, "30": 30, "all": None, "strategy": -1}.get(key, 30)
    if days == -1:
        await callback.answer()
        await callback.message.edit_text(await render_stats(), reply_markup=section_keyboard())
        return
    await callback.answer()
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="7 дней", callback_data="analytics:7"),
        InlineKeyboardButton(text="30 дней", callback_data="analytics:30"),
        InlineKeyboardButton(text="Всё время", callback_data="analytics:all"),
    )
    builder.row(
        InlineKeyboardButton(text="📊 Статистика стратегии", callback_data="analytics:strategy"),
        InlineKeyboardButton(text="📒 Журнал", callback_data="journal"),
    )
    builder.row(InlineKeyboardButton(text="🏠 Терминал", callback_data="back"))
    await callback.message.edit_text(
        await render_personal_analytics(user_id, days),
        reply_markup=builder.as_markup(),
    )


@router.callback_query(F.data == "settings")
async def cb_settings(callback: CallbackQuery):
    await callback.message.edit_text(render_settings_page(), reply_markup=section_keyboard())
    await callback.answer()


@router.callback_query(F.data == "back")
async def cb_back(callback: CallbackQuery):
    states = get_all_states()
    await callback.message.edit_text(render_main_menu(states), reply_markup=main_menu_keyboard(states))
    await callback.answer()


@router.callback_query(F.data == "refresh")
async def cb_refresh(callback: CallbackQuery):
    await callback.answer("Обновляю данные с BingX…")
    await refresh_all_market_data()
    states = get_all_states()
    await callback.message.edit_text(render_main_menu(states), reply_markup=main_menu_keyboard(states))


@router.callback_query(F.data == "legend")
async def cb_legend(callback: CallbackQuery):
    await callback.message.edit_text(render_legend(), reply_markup=back_keyboard())
    await callback.answer()


@router.callback_query(F.data == "more")
async def cb_more(callback: CallbackQuery):
    await callback.message.edit_text(
        "☰ <b>Дополнительные разделы</b>\n\n"
        "Новости, исторические тесты и демо-режим.",
        reply_markup=more_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "upscale_info")
async def cb_upscale_info(callback: CallbackQuery):
    if not ADMIN_USER_ID or str(callback.from_user.id) != ADMIN_USER_ID:
        await callback.answer("Только для администратора.", show_alert=True)
        return
    api_key = os.getenv("UPSCALE_API_KEY", "").strip()
    if not api_key or _SESSION is None:
        await callback.answer("Upscale API пока недоступен.", show_alert=True)
        return
    await callback.answer()
    await callback.message.edit_text("Загружаю Upscale Demo: баланс, риск и позиции…")
    try:
        snapshot = await fetch_demo_terminal(_SESSION, api_key)
        await callback.message.edit_text(format_demo_terminal(snapshot), reply_markup=more_keyboard())
    except Exception as exc:
        logging.warning("Upscale Demo menu read failed: %s", exc)
        await callback.message.edit_text(
            "⚠️ <b>Upscale Demo</b>\n" + html.escape(str(exc)),
            reply_markup=more_keyboard(),
        )


@router.callback_query(F.data.startswith("coin:"))
async def cb_coin_card(callback: CallbackQuery):
    coin = callback.data.split(":")[1]
    await callback.answer("Обновляю…")
    state = await fetch_coin_data(coin)
    _MARKET_CACHE[coin] = state
    await callback.message.edit_text(render_coin_card(state), reply_markup=coin_card_keyboard(coin))


@router.callback_query(F.data.startswith("backtest:"))
async def cb_backtest(callback: CallbackQuery):
    coin = callback.data.split(":")[1]
    await callback.answer("Скачиваю историю и считаю бэктест… это займёт немного времени")
    symbol = BINGX_SYMBOL[coin]
    candles = await fetch_historical_klines(symbol, interval="4h", target=4000)
    if len(candles) < 100:
        await callback.message.edit_text(
            f"🧪 <b>Бэктест · {coin}</b>\n{DATA_NOTE}\n\nНе удалось получить достаточно истории, попробуйте позже.",
            reply_markup=back_keyboard(coin),
        )
        return
    trades = run_backtest(candles)
    stats = summarize_trades(trades)
    await callback.message.edit_text(
        render_backtest(coin, len(candles), stats), reply_markup=back_keyboard(coin)
    )


async def _perform_backtest_all(message: Message):
    global _BACKTEST_ALL_RUNNING
    try:
        per_coin = []
        all_trades = []
        candles_by_coin = {}

        # Историю скачиваем один раз и используем для обеих стратегий.
        for index, coin in enumerate(COINS, start=1):
            await message.edit_text(
                "🧪 <b>Бэктест по всем монетам</b>\n"
                f"Обработка {index}/{len(COINS)}: <b>{coin}</b>\n"
                "Загружаю историю и рассчитываю сделки…"
            )
            candles = await fetch_historical_klines(
                BINGX_SYMBOL[coin], interval="4h", target=4000
            )
            candles_by_coin[coin] = candles
            if len(candles) < 100:
                per_coin.append({"coin": coin, "stats": None})
            else:
                # CPU-heavy calculations must not block Telegram's asyncio event loop.
                trades = await asyncio.to_thread(run_backtest, candles)
                stats = summarize_trades(trades)
                per_coin.append({"coin": coin, "stats": stats})
                all_trades.extend(trades)
                saved_count = await save_backtest_signals(
                    trades, coin, STRATEGY_VERSION
                )
                logging.info(
                    "Backtest progress: coin=%s trades=%s saved=%s",
                    coin, len(trades), saved_count,
                )

            if index % 3 == 0 or index == len(COINS):
                await message.edit_text(
                    f"🧪 <b>Бэктест по всем монетам</b>\n"
                    f"Загружено: {index}/{len(COINS)}. Считаю стратегии…"
                )
            await asyncio.sleep(0.2)

        overall = summarize_trades(all_trades)

        # Baseline использует уже загруженные свечи — без повторных запросов к BingX.
        # Показываем отдельный этап: baseline заметно тяжелее основной стратегии.
        await message.edit_text(
            "🧪 <b>Бэктест по всем монетам</b>\n"
            "Основная стратегия рассчитана. Считаю baseline: 0/11…"
        )
        baseline_trades = []
        eligible = [(coin, candles) for coin, candles in candles_by_coin.items() if len(candles) >= 100]
        for index, (coin, candles) in enumerate(eligible, start=1):
            baseline_trades.extend(await asyncio.to_thread(run_backtest_baseline, candles))
            await message.edit_text(
                "🧪 <b>Бэктест по всем монетам</b>\n"
                f"Основная стратегия готова. Baseline: {index}/{len(eligible)} ({coin})…"
            )

        baseline_stats = summarize_trades(baseline_trades)
        await message.edit_text(
            render_backtest_all(per_coin, overall, all_trades, baseline_stats),
            reply_markup=back_keyboard()
        )
    except Exception:
        logging.exception("Backtest-all failed")
        try:
            await message.edit_text(
                "⚠️ <b>Не удалось завершить бэктест.</b>\n"
                "Проверьте логи и попробуйте ещё раз позже.",
                reply_markup=back_keyboard()
            )
        except Exception:
            logging.exception("Could not show backtest error to user")
    finally:
        _BACKTEST_ALL_RUNNING = False


@router.callback_query(F.data == "backtest_all")
async def cb_backtest_all(callback: CallbackQuery):
    global _BACKTEST_ALL_RUNNING
    if _BACKTEST_ALL_RUNNING:
        await callback.answer("Бэктест уже выполняется, дождись результата.")
        return

    _BACKTEST_ALL_RUNNING = True
    await callback.answer("Запустил бэктест. Результат появится в этом сообщении.")
    try:
        await callback.message.edit_text(
            "🧪 <b>Бэктест по всем монетам</b>\n"
            "Подготовка данных BingX…",
            reply_markup=back_keyboard()
        )
    except Exception:
        _BACKTEST_ALL_RUNNING = False
        raise

    asyncio.create_task(_perform_backtest_all(callback.message))


@router.callback_query(F.data.startswith("details:"))
async def cb_details(callback: CallbackQuery):
    coin = callback.data.split(":")[1]
    state = get_coin_state(coin)
    await callback.message.edit_text(render_details(state), reply_markup=back_keyboard(coin))
    await callback.answer()


@router.callback_query(F.data == "news")
async def cb_news(callback: CallbackQuery):
    await callback.message.edit_text(render_news_placeholder(), reply_markup=back_keyboard())
    await callback.answer()


@router.callback_query(F.data == "stats")
async def cb_stats(callback: CallbackQuery):
    await callback.answer()
    text = await render_stats()
    await callback.message.edit_text(text, reply_markup=back_keyboard())


async def start_web_server():
    app = web.Application(client_max_size=4096)
    app["db_pool"] = _DB_POOL
    app["tv_webhook_token"] = os.getenv("TRADINGVIEW_WEBHOOK_TOKEN", "").strip()
    app["tv_schema_ready"] = False
    if _DB_POOL is not None:
        try:
            await _DB_POOL.execute("""
                CREATE TABLE IF NOT EXISTS tradingview_alerts (
                    id BIGSERIAL PRIMARY KEY,
                    ticker TEXT NOT NULL,
                    coin TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    event TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    price NUMERIC NOT NULL,
                    entry NUMERIC NOT NULL,
                    stop NUMERIC NOT NULL,
                    take NUMERIC NOT NULL,
                    bar_time_ms BIGINT NOT NULL,
                    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (ticker, timeframe, event, bar_time_ms)
                )
            """)
            app["tv_schema_ready"] = True
        except Exception:
            logging.exception("Could not prepare TradingView webhook storage")
    app.router.add_get("/", lambda request: web.Response(text="Crypto Signals bot is running"))
    app.router.add_get("/webhook/tradingview/health", tradingview_webhook_health)
    app.router.add_post("/webhook/tradingview", handle_tradingview_webhook)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Web server started on port {port}")


async def ensure_personal_tables(conn) -> None:
    """Create per-user journal and risk settings tables; safe to run repeatedly."""
    # Личные решения пользователя по сигналам не меняют общий статус сетапа.
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS signal_user_actions (
            signal_id BIGINT NOT NULL REFERENCES signals(id) ON DELETE CASCADE,
            user_id BIGINT NOT NULL,
            decision TEXT NOT NULL CHECK (decision IN ('ENTERED', 'SKIPPED')),
            note TEXT,
            actual_entry_price DOUBLE PRECISION,
            market_at_entry TEXT CHECK (market_at_entry IN ('spot', 'perpetual')),
            last_monitor_alert TEXT,
            last_monitor_alert_at TIMESTAMPTZ,
            capital_at_entry DOUBLE PRECISION,
            actual_quantity DOUBLE PRECISION,
            entry_fee_usd DOUBLE PRECISION,
            exit_fee_usd DOUBLE PRECISION,
            funding_fee_usd DOUBLE PRECISION,
            realized_pnl_usd DOUBLE PRECISION,
            realized_pnl_pct DOUBLE PRECISION,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (signal_id, user_id)
        )
    """)
    await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_signal_user_actions_user
        ON signal_user_actions (user_id, updated_at DESC)
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS exit_price DOUBLE PRECISION
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS realized_r DOUBLE PRECISION
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS closed_at TIMESTAMPTZ
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS market_at_entry TEXT
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS last_monitor_alert TEXT
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS last_monitor_alert_at TIMESTAMPTZ
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS capital_at_entry DOUBLE PRECISION
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS actual_quantity DOUBLE PRECISION
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS entry_fee_usd DOUBLE PRECISION
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS exit_fee_usd DOUBLE PRECISION
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS funding_fee_usd DOUBLE PRECISION
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS realized_pnl_usd DOUBLE PRECISION
    """)
    await conn.execute("""
        ALTER TABLE signal_user_actions ADD COLUMN IF NOT EXISTS realized_pnl_pct DOUBLE PRECISION
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS signal_user_notes (
            signal_id BIGINT NOT NULL REFERENCES signals(id) ON DELETE CASCADE,
            user_id BIGINT NOT NULL,
            note TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (signal_id, user_id)
        )
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS signal_user_prompts (
            prompt_message_id BIGINT NOT NULL,
            user_id BIGINT NOT NULL,
            signal_id BIGINT NOT NULL REFERENCES signals(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('ENTRY', 'NOTE', 'EXIT', 'QUANTITY', 'COSTS')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (prompt_message_id, user_id)
        )
    """)
    await conn.execute("""
        ALTER TABLE signal_user_prompts DROP CONSTRAINT IF EXISTS signal_user_prompts_kind_check
    """)
    await conn.execute("""
        ALTER TABLE signal_user_prompts ADD CONSTRAINT signal_user_prompts_kind_check
        CHECK (kind IN ('ENTRY', 'NOTE', 'EXIT', 'QUANTITY', 'COSTS'))
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_risk_settings (
            user_id BIGINT PRIMARY KEY,
            capital DOUBLE PRECISION,
            risk_pct DOUBLE PRECISION,
            max_daily_loss_pct DOUBLE PRECISION,
            market TEXT CHECK (market IN ('spot', 'perpetual')),
            monitor_enabled BOOLEAN NOT NULL DEFAULT FALSE,
            leverage DOUBLE PRECISION NOT NULL DEFAULT 1,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    await conn.execute("""
        ALTER TABLE user_risk_settings ADD COLUMN IF NOT EXISTS monitor_enabled BOOLEAN NOT NULL DEFAULT FALSE
    """)
    # Keep previously saved settings within the agreed research limit.
    await conn.execute("""
        UPDATE user_risk_settings SET leverage = 5, updated_at = NOW()
        WHERE leverage > 5
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_risk_prompts (
            prompt_message_id BIGINT NOT NULL,
            user_id BIGINT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('CAPITAL', 'RISK_PCT', 'DAILY_LOSS', 'LEVERAGE')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (prompt_message_id, user_id)
        )
    """)



async def fetch_current_market_price(coin: str, market: str) -> float | None:
    """Fetch a fresh public BingX last price for the selected market."""
    coin = str(coin).upper()
    if coin not in BINGX_SYMBOL or market not in ("spot", "perpetual"):
        return None
    path = (
        "/openApi/spot/v2/ticker/price"
        if market == "spot"
        else "/openApi/swap/v1/ticker/price"
    )
    payload = await _get_json(f"{BINGX_BASE}{path}", {"symbol": BINGX_SYMBOL[coin]})
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, list):
        data_rows = [row for row in data if isinstance(row, dict)]
        item = next(
            (row for row in data_rows if row.get("symbol") == BINGX_SYMBOL[coin]),
            data_rows[0] if data_rows else None,
        )
    elif isinstance(data, dict):
        item = data
    else:
        item = None
    if not isinstance(item, dict):
        return None
    try:
        price = float(item.get("price"))
        timestamp = item.get("timestamp", item.get("time"))
        if not math.isfinite(price) or price <= 0:
            return None
        if timestamp is not None:
            timestamp = int(timestamp)
            if timestamp > 0 and abs(int(time.time() * 1000) - timestamp) > 60_000:
                return None
        return price
    except (TypeError, ValueError, OverflowError):
        return None


async def monitor_user_trades() -> None:
    """Send per-user warnings when a manually entered trade nears or touches SL/TP."""
    if _DB_POOL is None or _BOT is None:
        return
    async with _DB_POOL.acquire() as conn:
        rows = await conn.fetch("""
            SELECT a.signal_id, a.user_id, a.actual_entry_price, a.last_monitor_alert,
                   s.coin, s.direction, s.stop_loss, s.take_profit,
                   COALESCE(a.market_at_entry, r.market) AS market
            FROM signal_user_actions a
            JOIN signals s ON s.id = a.signal_id
            LEFT JOIN user_risk_settings r ON r.user_id = a.user_id
            WHERE a.decision = 'ENTERED'
              AND a.actual_entry_price IS NOT NULL
              AND a.closed_at IS NULL
              AND COALESCE(a.market_at_entry, r.market) IN ('spot', 'perpetual')
              AND r.monitor_enabled IS TRUE
            ORDER BY a.updated_at DESC
            LIMIT 200
        """)
    pairs = list(dict.fromkeys(
        (str(row["coin"]).upper(), str(row["market"])) for row in rows
    ))
    pair_prices = await asyncio.gather(
        *(fetch_current_market_price(coin, market) for coin, market in pairs)
    )
    price_cache = dict(zip(pairs, pair_prices))
    for row in rows:
        coin = str(row["coin"]).upper()
        market = str(row["market"])
        current_price = price_cache.get((coin, market))
        if current_price is None:
            continue
        try:
            state = classify_trade_price_state(
                row["direction"],
                row["actual_entry_price"],
                row["stop_loss"],
                row["take_profit"],
                current_price,
            )
        except (TypeError, ValueError):
            logging.warning("Skipping malformed manual trade monitor row: signal_id=%s user_id=%s",
                            row["signal_id"], row["user_id"])
            continue

        previous_state = row["last_monitor_alert"]
        if state == previous_state:
            continue
        if state == "CLEAR":
            if previous_state is not None:
                async with _DB_POOL.acquire() as conn:
                    await conn.execute("""
                        UPDATE signal_user_actions
                        SET last_monitor_alert = NULL, last_monitor_alert_at = NULL
                        WHERE signal_id = $1 AND user_id = $2 AND closed_at IS NULL
                    """, row["signal_id"], row["user_id"])
            continue

        labels = {
            "STOP_HIT": ("⛔ Стоп-уровень достигнут", "Цена достигла или прошла стоп. Проверь фактическое исполнение на бирже."),
            "TARGET_HIT": ("🎯 Целевой уровень достигнут", "Цена достигла или прошла тейк. Проверь фактическое исполнение на бирже."),
            "NEAR_STOP": ("⚠️ Цена приблизилась к стопу", "Риск по позиции вырос: цена находится в пределах 0,25R от стопа."),
            "NEAR_TARGET": ("🔔 Цена приблизилась к тейку", "Цена находится в пределах 0,25R от целевого уровня."),
        }
        title, detail = labels[state]
        message_text = (
            f"{title} · <b>{html.escape(coin)} {html.escape(str(row['direction']))}</b>\n"
            f"Сделка из журнала #{int(row['signal_id'])} · {market.upper()}\n"
            f"Текущая цена BingX: <code>{current_price:.8g}</code>\n"
            f"{detail}\n"
            "Бот не закрывает позицию и не подтверждает исполнение ордера. Проверь биржу и внеси фактическую цену выхода в журнал."
        )
        try:
            await _BOT.send_message(
                chat_id=int(row["user_id"]),
                text=message_text,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="📈 Открыть в TradingView", url=tradingview_chart_url(coin, market))
                ], [
                    InlineKeyboardButton(text="📒 Открыть журнал", callback_data="journal:open")
                ]]),
            )
            async with _DB_POOL.acquire() as conn:
                await conn.execute("""
                    UPDATE signal_user_actions
                    SET last_monitor_alert = $1, last_monitor_alert_at = NOW()
                    WHERE signal_id = $2 AND user_id = $3 AND closed_at IS NULL
                """, state, row["signal_id"], row["user_id"])
        except Exception:
            logging.exception("Could not send manual trade monitor alert: signal_id=%s user_id=%s",
                              row["signal_id"], row["user_id"])


async def init_database() -> None:
    """Подключается к PostgreSQL и создаёт таблицы signals и outbox."""
    global _DB_POOL, _OUTBOX_READY
    _OUTBOX_READY = False

    if not DATABASE_URL:
        logging.warning("DATABASE_URL не задан — PostgreSQL отключён.")
        return

    try:
        _DB_POOL = await asyncpg.create_pool(
            dsn=DATABASE_URL,
            min_size=1,
            max_size=5,
            command_timeout=10,
        )
        async with _DB_POOL.acquire() as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS signals (
                    id BIGSERIAL PRIMARY KEY,
                    coin TEXT NOT NULL,
                    direction TEXT NOT NULL CHECK (direction IN ('LONG', 'SHORT')),
                    entry_price DOUBLE PRECISION,
                    stop_loss DOUBLE PRECISION,
                    take_profit DOUBLE PRECISION,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    result_r DOUBLE PRECISION,
                    result_usd DOUBLE PRECISION,
                    result_pct DOUBLE PRECISION,
                    entry_reason TEXT,
                    strategy_version TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    closed_at TIMESTAMPTZ,
                    exit_reason TEXT,
                    exit_price DOUBLE PRECISION
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS auto_execution_control (
                    id SMALLINT PRIMARY KEY CHECK (id = 1),
                    paused BOOLEAN NOT NULL DEFAULT FALSE,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS upscale_execution_journal (
                    signal_id BIGINT PRIMARY KEY REFERENCES signals(id) ON DELETE CASCADE,
                    coin TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT,
                    order_id TEXT,
                    order_status TEXT,
                    risk_usd NUMERIC,
                    leverage NUMERIC,
                    sl_verified BOOLEAN,
                    tp_verified BOOLEAN,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_upscale_execution_journal_updated
                ON upscale_execution_journal (updated_at DESC)
            """)
            await conn.execute("""
                INSERT INTO auto_execution_control (id, paused)
                VALUES (1, FALSE)
                ON CONFLICT (id) DO NOTHING
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_signals_created_at
                ON signals (created_at DESC)
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_signals_status
                ON signals (status)
            """)
            await ensure_personal_tables(conn)
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'live'
            """)
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS regime TEXT
            """)
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS score SMALLINT
            """)
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS exit_reason TEXT
            """)
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS exit_price DOUBLE PRECISION
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_signals_source
                ON signals (source)
            """)
            # Уникальный индекс — дополнительная защита от двух активных live-сигналов
            # на одну монету. Ошибка здесь не должна отключать весь PostgreSQL.
            try:
                duplicates = await conn.fetch("""
                    SELECT coin, COUNT(*) AS cnt
                    FROM signals
                    WHERE source = 'live' AND status = 'ACTIVE'
                    GROUP BY coin
                    HAVING COUNT(*) > 1
                    ORDER BY coin
                """)
                if duplicates:
                    duplicate_summary = [(row["coin"], row["cnt"]) for row in duplicates]
                    logging.warning(
                        "Duplicates found for active live signals: %s. "
                        "Skipping unique index creation; resolve duplicates before retrying.",
                        duplicate_summary,
                    )
                else:
                    await conn.execute("""
                        CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_active_live_signal
                        ON signals (coin)
                        WHERE source = 'live' AND status = 'ACTIVE'
                    """)
                    logging.info("Unique index for live signals ensured.")
            except Exception:
                logging.exception(
                    "Failed to ensure unique index for active live signals. "
                    "PostgreSQL remains available, but duplicate live signals may be possible."
                )
            # Outbox is required for live signals: a signal and its delivery task
            # must be committed atomically. Keep the DB pool available for diagnostics,
            # but explicitly disable live signal writes if migration/validation fails.
            try:
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS outbox (
                        id BIGSERIAL PRIMARY KEY,
                        signal_id BIGINT NOT NULL,
                        kind TEXT NOT NULL DEFAULT 'telegram_channel',
                        payload JSONB NOT NULL,
                        status TEXT NOT NULL DEFAULT 'PENDING'
                            CHECK (status IN ('PENDING', 'SENT', 'FAILED')),
                        attempts INT NOT NULL DEFAULT 0,
                        last_error TEXT,
                        next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        sent_at TIMESTAMPTZ,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_outbox_pending
                    ON outbox (next_attempt_at)
                    WHERE status = 'PENDING'
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_outbox_signal_id
                    ON outbox (signal_id)
                """)
                # CREATE TABLE IF NOT EXISTS does not repair an incompatible old table.
                await conn.fetchval("""
                    SELECT id, signal_id, kind, payload, status, attempts,
                           last_error, next_attempt_at, sent_at, created_at
                    FROM outbox
                    LIMIT 0
                """)
                _OUTBOX_READY = True
                logging.info("Outbox table and required columns are ready.")
            except Exception:
                _OUTBOX_READY = False
                logging.exception(
                    "CRITICAL: Outbox is not ready. Live signal writes are disabled "
                    "until the schema problem is fixed."
                )

            await conn.fetchval("SELECT 1")
        if _OUTBOX_READY:
            logging.info("PostgreSQL подключён; таблицы signals и outbox готовы.")
        else:
            logging.error(
                "PostgreSQL подключён, но Outbox не готов: сохранение live-сигналов отключено."
            )
    except Exception:
        _OUTBOX_READY = False
        logging.exception("Не удалось подключиться к PostgreSQL; бот продолжит работу без БД.")
        if _DB_POOL is not None:
            await _DB_POOL.close()
            _DB_POOL = None


def _ms_to_datetime(value: int | float | None) -> datetime.datetime | None:
    """Конвертирует timestamp свечи в миллисекундах в UTC datetime."""
    if value is None:
        return None
    try:
        return datetime.datetime.fromtimestamp(float(value) / 1000, tz=datetime.timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


async def save_backtest_signals(
    trades: list[dict], coin: str,
    strategy_version: str,
) -> int:
    """Сохраняет сделки бэктеста в БД. Возвращает число сохранённых строк."""
    if _DB_POOL is None or not trades:
        return 0

    rows = []
    for trade in trades:
        direction = trade.get("dir")
        if direction not in ("LONG", "SHORT"):
            continue
        entry_dt = _ms_to_datetime(trade.get("entry_time"))
        exit_dt = _ms_to_datetime(trade.get("exit_time"))
        if entry_dt is None:
            entry_dt = datetime.datetime.now(datetime.timezone.utc)
        if exit_dt is None:
            exit_dt = entry_dt
        rows.append((
            coin,
            direction,
            float(trade["entry_price"]) if trade.get("entry_price") is not None else None,
            float(trade["stop_loss"]) if trade.get("stop_loss") is not None else None,
            float(trade["take_profit"]) if trade.get("take_profit") is not None else None,
            float(trade.get("r", 0.0)),
            "CLOSED",
            trade.get("entry_reason"),
            trade.get("exit_reason"),
            float(trade["exit_price"]) if trade.get("exit_price") is not None else None,
            strategy_version,
            trade.get("regime"),
            "backtest",
            int(trade["score"]) if trade.get("score") is not None else None,
            entry_dt,
            exit_dt,
        ))

    if not rows:
        logging.warning("Backtest save skipped for %s: no valid trades", coin)
        return 0

    try:
        async with _DB_POOL.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """
                    DELETE FROM signals
                    WHERE source = 'backtest'
                      AND coin = $1
                      AND strategy_version = $2
                    """,
                    coin, strategy_version,
                )
                await conn.executemany(
                    """
                    INSERT INTO signals
                        (coin, direction, entry_price, stop_loss, take_profit,
                         result_r, status, entry_reason, exit_reason, exit_price,
                         strategy_version, regime, source, score, created_at, closed_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10,
                            $11, $12, $13, $14, $15, $16)
                    """,
                    rows,
                )
        logging.info(
            "Backtest signals saved: coin=%s strategy=%s count=%s",
            coin, strategy_version, len(rows),
        )
        return len(rows)
    except Exception:
        logging.exception("save_backtest_signals failed for %s", coin)
        return 0


@router.message(Command("dbindexes"))
async def cmd_dbindexes(message: Message):
    """Read-only: показывает реальные индексы signals; доступ только администратору."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    if _DB_POOL is None:
        await message.answer("⚠️ PostgreSQL не подключён. Проверь DATABASE_URL и логи Render.")
        return

    try:
        async with _DB_POOL.acquire() as conn:
            rows = await conn.fetch("""
                SELECT schemaname, indexname, indexdef
                FROM pg_indexes
                WHERE tablename = 'signals'
                  AND schemaname = current_schema()
                ORDER BY indexname
            """)
            database = await conn.fetchval("SELECT current_database()")
        lines = [f"🔎 <b>Индексы таблицы signals</b>", f"База: <code>{html.escape(str(database))}</code>", ""]
        if not rows:
            lines.append("Индексы не найдены в текущей схеме.")
        else:
            for row in rows:
                lines.append(f"<b>{html.escape(str(row['indexname']))}</b>")
                lines.append(f"<code>{html.escape(str(row['indexdef']))}</code>")
                lines.append("")
        output = "\n".join(lines)
        # Telegram ограничивает длину сообщения; отправляем несколькими частями при необходимости.
        while output:
            chunk = output[:3500]
            if len(output) > 3500 and "\n" in chunk:
                chunk = chunk.rsplit("\n", 1)[0]
            await message.answer(chunk)
            output = output[len(chunk):].lstrip("\n")
    except Exception:
        logging.exception("/dbindexes failed")
        await message.answer("❌ Не удалось прочитать индексы. Подробности — в логах Render.")


@router.message(Command("upscale"))
async def cmd_upscale(message: Message):
    """Read-only Upscale account check. This handler has no order-writing calls."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return

    api_key = os.getenv("UPSCALE_API_KEY", "").strip()
    if not api_key:
        await message.answer("UPSCALE_API_KEY не задан в Render Environment.")
        return
    if _SESSION is None:
        await message.answer("HTTP-сессия ещё не готова. Попробуй через несколько секунд.")
        return

    status = await message.answer("Проверяю Upscale Demo…")
    try:
        accounts = await fetch_demo_accounts(_SESSION, api_key)
        await status.edit_text(format_demo_accounts(accounts))
    except Exception as exc:
        # The client raises sanitized errors and never includes request headers or the API key.
        logging.warning("Upscale read-only check failed: %s", exc)
        await status.edit_text(f"Upscale: {html.escape(str(exc))}")


@router.message(Command("upscale_id"))
async def cmd_upscale_id(message: Message):
    """Show the exact Demo UUID only to the admin in a private chat."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    if message.chat.type != "private":
        await message.answer("Открой личный чат с ботом и повтори /upscale_id — ID не показываю в группах.")
        return
    api_key = os.getenv("UPSCALE_API_KEY", "").strip()
    if not api_key or _SESSION is None:
        await message.answer("Upscale API пока недоступен. Проверь UPSCALE_API_KEY и повтори позже.")
        return
    try:
        accounts = await fetch_demo_accounts(_SESSION, api_key)
        if not accounts:
            await message.answer("Активный Demo с включённым API Trading не найден.")
            return
        lines = ["🔐 <b>Точный Demo ID</b>", ""]
        for index, account in enumerate(accounts, start=1):
            account_id = str(account.get("accountId") or "")
            if account_id:
                lines.append(f"Demo #{index}: <code>{html.escape(account_id)}</code>")
        lines.extend([
            "",
            "Скопируй UUID в Render → Environment → UPSCALE_DEMO_ACCOUNT_ID.",
            "Не отправляй API-ключ никому и не публикуй этот ID.",
        ])
        await message.answer("\n".join(lines))
    except Exception as exc:
        logging.warning("Upscale account ID lookup failed: %s", exc)
        await message.answer(f"Upscale: {html.escape(str(exc))}")


@router.message(Command("tv_token"))
async def cmd_tv_token(message: Message):
    """Reveal the dedicated TradingView webhook token only to the admin privately."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    if message.chat.type != "private":
        await message.answer("Открой личный чат с ботом и повтори /tv_token.")
        return
    token = os.getenv("TRADINGVIEW_WEBHOOK_TOKEN", "").strip()
    if not token:
        await message.answer("Webhook-токен ещё не настроен в Render.")
        return
    await message.answer(
        "🔐 <b>TRADINGVIEW WEBHOOK TOKEN</b>\n\n"
        f"<code>{html.escape(token)}</code>\n\n"
        "Вставь его в поле Webhook token индикатора CRYPTO DESK ZONES. "
        "Это отдельный токен только для приёма уведомлений; API-ключи биржи сюда не подходят. "
        "Не публикуй его и не отправляй в группы."
    )


@router.message(Command("auto_stop"))
async def cmd_auto_stop(message: Message):
    """Emergency stop: block new Demo entries without touching open positions."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    if message.chat.type != "private":
        await message.answer("Открой личный чат с ботом и повтори /auto_stop.")
        return
    try:
        await set_auto_execution_paused(True)
        await message.answer(
            "🛑 <b>АВТООТКРЫТИЕ ОСТАНОВЛЕНО</b>\n\n"
            "Новые входы на Upscale Demo заблокированы. Аналитика и сигналы продолжают работать. "
            "Уже открытые позиции и их SL/TP не затрагиваются.\n\n"
            "Для повторного включения: /auto_resume"
        )
    except Exception as exc:
        logging.exception("Could not activate auto-execution stop")
        await message.answer(f"❌ Не удалось подтвердить остановку: {html.escape(str(exc))}. "
                             "Считай автооткрытие заблокированным до проверки БД.")


@router.message(Command("auto_resume"))
async def cmd_auto_resume(message: Message):
    """Explicit admin action to allow new Demo entries again."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    if message.chat.type != "private":
        await message.answer("Открой личный чат с ботом и повтори /auto_resume.")
        return
    try:
        await set_auto_execution_paused(False)
        enabled = os.getenv("UPSCALE_AUTO_TRADING_ENABLED", "").lower() in ("1", "true", "yes")
        if enabled:
            await message.answer(
                "🟢 <b>АВТООТКРЫТИЕ РАЗРЕШЕНО</b>\n\n"
                "Новые Demo-входы снова допускаются, но только при прохождении всех проверок стратегии, "
                "лимитов риска и защитных SL/TP."
            )
        else:
            await message.answer(
                "Переключатель снят, но автоисполнение всё ещё выключено в Render: "
                "UPSCALE_AUTO_TRADING_ENABLED не включён."
            )
    except Exception as exc:
        logging.exception("Could not resume auto-execution")
        await message.answer(f"❌ Не удалось изменить переключатель: {html.escape(str(exc))}")


@router.message(Command("auto_status"))
async def cmd_auto_status(message: Message):
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    if message.chat.type != "private":
        await message.answer("Открой личный чат с ботом и повтори /auto_status.")
        return
    enabled = os.getenv("UPSCALE_AUTO_TRADING_ENABLED", "").lower() in ("1", "true", "yes")
    paused = await is_auto_execution_paused()
    state = "🛑 ОСТАНОВЛЕНО" if paused else "🟢 РАЗРЕШЕНО"
    await message.answer(
        "<b>АВТООТКРЫТИЕ · DEMO</b>\n"
        f"Переключатель: <b>{state}</b>\n"
        f"Переменная Render: <b>{'включена' if enabled else 'выключена'}</b>\n\n"
        "Остановка блокирует только новые входы; открытые позиции не закрываются."
    )


@router.message(Command("daily_stats"))
async def cmd_daily_stats(message: Message):
    """Admin-only daily signal performance summary in Europe/Rome time."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    if message.chat.type != "private":
        await message.answer("Открой личный чат с ботом и повтори /daily_stats.")
        return
    if _DB_POOL is None:
        await message.answer("PostgreSQL недоступен: статистику сейчас не прочитать.")
        return
    try:
        async with _DB_POOL.acquire() as conn:
            row = await conn.fetchrow("""
                WITH bounds AS (
                    SELECT date_trunc('day', NOW() AT TIME ZONE 'Europe/Rome')
                           AT TIME ZONE 'Europe/Rome' AS day_start
                )
                SELECT
                    COUNT(*)::int AS total,
                    COUNT(*) FILTER (WHERE direction = 'LONG')::int AS longs,
                    COUNT(*) FILTER (WHERE direction = 'SHORT')::int AS shorts,
                    COUNT(*) FILTER (WHERE status = 'ACTIVE')::int AS active,
                    COUNT(*) FILTER (WHERE status = 'EXPIRED')::int AS expired,
                    COUNT(*) FILTER (WHERE status = 'WIN')::int AS wins,
                    COUNT(*) FILTER (WHERE status = 'LOSS')::int AS losses,
                    ROUND(AVG(score)::numeric, 1) AS avg_score,
                    ROUND(COALESCE(SUM(result_r) FILTER (WHERE status IN ('WIN','LOSS')), 0)::numeric, 2) AS total_r,
                    ROUND(AVG(result_r) FILTER (WHERE status IN ('WIN','LOSS'))::numeric, 2) AS avg_r
                FROM signals, bounds
                WHERE source = 'live'
                  AND created_at >= bounds.day_start
                  AND created_at < bounds.day_start + INTERVAL '1 day'
            """)
        total = row["total"] or 0
        wins, losses = row["wins"] or 0, row["losses"] or 0
        closed = wins + losses
        win_rate = (wins / closed * 100) if closed else None
        rate_text = f"{win_rate:.1f}%" if win_rate is not None else "пока нет закрытых результатов"
        avg_score = f"{row['avg_score']:.1f}" if row["avg_score"] is not None else "—"
        avg_r = f"{row['avg_r']:+.2f}R" if row["avg_r"] is not None else "—"
        await message.answer(
            "📊 <b>CRYPTO DESK · СТАТИСТИКА ЗА СЕГОДНЯ</b>\n"
            f"Сигналов: <b>{total}</b> · LONG: <b>{row['longs'] or 0}</b> · SHORT: <b>{row['shorts'] or 0}</b>\n"
            f"Активных: <b>{row['active'] or 0}</b> · Истекло: <b>{row['expired'] or 0}</b>\n\n"
            f"Закрытые результаты: <b>{wins} WIN / {losses} LOSS</b>\n"
            f"Win rate: <b>{rate_text}</b>\n"
            f"Итог: <b>{(row['total_r'] or 0):+.2f}R</b> · Средний результат: <b>{avg_r}</b>\n"
            f"Средний балл сигналов: <b>{avg_score}/100</b>\n\n"
            "Статистика сигналов и их виртуальных результатов; реальные ордера не открываются."
        )
    except Exception:
        logging.exception("Could not read daily signal statistics")
        await message.answer("❌ Не удалось прочитать дневную статистику. Попробуй ещё раз позже.")


@router.message(Command("signal_funnel"))
async def cmd_signal_funnel(message: Message):
    """Admin-only 24h view of strategy scan rejections and created signals."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    if message.chat.type != "private":
        await message.answer("Открой личный чат с ботом и повтори /signal_funnel.")
        return
    if _DB_POOL is None:
        await message.answer("PostgreSQL недоступен: воронку сигналов сейчас не прочитать.")
        return
    try:
        async with _DB_POOL.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT coin, result, details, score, ready, candle_open
                FROM strategy_scan_diagnostics
                WHERE candle_open >= NOW() - INTERVAL '24 hours'
                ORDER BY candle_open DESC
                LIMIT 3000
                """
            )
        await message.answer(format_signal_funnel(rows))
    except Exception:
        logging.exception("Could not read strategy scan diagnostics")
        await message.answer(
            "❌ Не удалось прочитать воронку. Если это первый запуск после обновления, "
            "дождись следующего закрытия 15м свечи и повтори команду."
        )


@router.message(Command("upscale_diagnostics"))
async def cmd_upscale_diagnostics(message: Message):
    """Admin-only view of the latest Demo execution decisions."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    if message.chat.type != "private":
        await message.answer("Открой личный чат с ботом и повтори /upscale_diagnostics.")
        return
    if _DB_POOL is None:
        await message.answer("PostgreSQL недоступен: журнал исполнения сейчас не прочитать.")
        return
    try:
        async with _DB_POOL.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT signal_id, coin, status, reason, order_id, order_status,
                       risk_usd, leverage, sl_verified, tp_verified, updated_at
                FROM upscale_execution_journal
                ORDER BY updated_at DESC
                LIMIT 12
                """
            )
        if not rows:
            await message.answer(
                "📋 <b>UPSCALE · ЖУРНАЛ ИСПОЛНЕНИЯ</b>\n\n"
                "Записей пока нет. Они появятся при следующем сигнале, для которого проверяется автоисполнение."
            )
            return
        lines = ["📋 <b>UPSCALE · ЖУРНАЛ ИСПОЛНЕНИЯ</b>", ""]
        for row in rows:
            lines.append(
                f"<b>#{int(row['signal_id'])} · {html.escape(str(row['coin']))}</b> — "
                f"<b>{html.escape(str(row['status']))}</b>"
            )
            if row["order_id"]:
                lines.append(f"Ордер: <code>{html.escape(str(row['order_id']))}</code> · "
                             f"{html.escape(str(row['order_status'] or '—'))}")
            if row["risk_usd"] is not None or row["leverage"] is not None:
                lines.append(
                    f"Риск: {html.escape(str(row['risk_usd'] or '—'))} $ · "
                    f"плечо: {html.escape(str(row['leverage'] or '—'))}×"
                )
            if row["sl_verified"] is not None or row["tp_verified"] is not None:
                lines.append(
                    f"Защита: SL {'✓' if row['sl_verified'] else '✗'} · "
                    f"TP {'✓' if row['tp_verified'] else '✗'}"
                )
            if row["reason"]:
                lines.append(f"Причина: {html.escape(str(row['reason'])[:220])}")
            lines.append("")
        output = "\n".join(lines)
        await message.answer(output[:3900])
    except Exception:
        logging.exception("Could not read Upscale execution journal")
        await message.answer("❌ Не удалось прочитать журнал. Подробности — в логах Render.")


@router.message(Command("upscale_status"))
async def cmd_upscale_status(message: Message):
    """Read-only Demo terminal: markets, risk, active positions and orders."""
    if not message.from_user or not ADMIN_USER_ID or str(message.from_user.id) != ADMIN_USER_ID:
        await message.answer("⛔ Команда доступна только администратору.")
        return
    api_key = os.getenv("UPSCALE_API_KEY", "").strip()
    if not api_key:
        await message.answer("UPSCALE_API_KEY не задан в Render Environment.")
        return
    if _SESSION is None:
        await message.answer("HTTP-сессия ещё не готова. Попробуй через несколько секунд.")
        return
    status = await message.answer("Загружаю рынки, риск, позиции и ордера Upscale…")
    try:
        snapshot = await fetch_demo_terminal(_SESSION, api_key)
        output = format_demo_terminal(snapshot)
        await status.edit_text(output[:3900])
    except Exception as exc:
        logging.warning("Upscale read-only terminal failed: %s", exc)
        await status.edit_text(f"Upscale: {html.escape(str(exc))}")


async def main():
    global _SESSION, _BOT

    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN не задан. Добавьте переменную окружения BOT_TOKEN "
            "со значением токена от @BotFather."
        )

    logging.basicConfig(level=logging.INFO)

    await init_database()
    _SESSION = aiohttp.ClientSession()

    _BOT = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    bot = _BOT
    dp = Dispatcher()
    dp.include_router(router)

    await bot.delete_webhook(drop_pending_updates=True)
    await asyncio.gather(
        dp.start_polling(bot),
        start_web_server(),
        market_data_supervisor(),
        outbox_worker_supervisor(),
    )


if __name__ == "__main__":
    asyncio.run(main())
