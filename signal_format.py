"""Readable Russian Telegram signal format with explicit risk context."""
from __future__ import annotations

import html
import math


MAX_TEST_LEVERAGE = 5


def _number(value: float) -> str:
    return f"{value:.8g}"


def _optional_pct(value) -> str | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError("percentage fields must be finite and non-negative")
    return f"{number:.2f}%"


def format_signal_message(sig: dict) -> str:
    coin = html.escape(str(sig.get("coin", "—")).upper())
    direction = str(sig.get("direction", "")).upper()
    if direction not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT")

    entry = float(sig.get("entry_price"))
    stop = float(sig.get("sl_price", sig.get("stop_loss")))
    take = float(sig.get("tp_price", sig.get("take_profit")))
    if not all(math.isfinite(x) and x > 0 for x in (entry, stop, take)):
        raise ValueError("signal prices must be finite and positive")
    if direction == "LONG" and not take > entry > stop:
        raise ValueError("invalid LONG price ordering")
    if direction == "SHORT" and not stop > entry > take:
        raise ValueError("invalid SHORT price ordering")

    risk = abs(entry - stop)
    reward = abs(take - entry)
    rr = reward / risk
    stop_pct = risk / entry * 100
    take_pct = reward / entry * 100
    is_long = direction == "LONG"
    side = "🟢 LONG 📈" if is_long else "🔴 SHORT 📉"
    stop_sign, take_sign = ("−", "+") if is_long else ("+", "−")

    lines = [f"🪙 <b>{coin} · {side}</b>"]
    score = sig.get("score")
    if score is not None:
        score = int(score)
        if not 0 <= score <= 100:
            raise ValueError("score must be between 0 and 100")
        lines.append(f"⭐ Сила совпадения условий: <b>{score}/100</b>")

    lines.extend([
        "",
        "📍 <b>ПЛАН СДЕЛКИ</b>",
        f"Вход: <code>{_number(entry)}</code>",
        f"Стоп: <code>{_number(stop)}</code> ({stop_sign}{stop_pct:.2f}% от входа)",
        f"Тейк: <code>{_number(take)}</code> ({take_sign}{take_pct:.2f}% от входа)",
        f"Соотношение риск/прибыль: <b>1 : {rr:.2f}</b>",
    ])

    timeframe = sig.get("timeframe")
    signal_time = sig.get("signal_time")
    if timeframe or signal_time:
        lines.append("⏱ " + " · ".join(
            html.escape(str(x)) for x in (timeframe, signal_time) if x
        ))
    market_label = sig.get("market_label")
    if market_label:
        lines.append("🏦 Рынок: <b>" + html.escape(str(market_label)) + "</b>")

    regime = str(sig.get("regime", ""))
    regime_label = {
        "TREND_UP": "Часовой тренд направлен вверх",
        "TREND_DOWN": "Часовой тренд направлен вниз",
        "RANGE": "Рынок во флэте",
        "VOLATILE": "Повышенная волатильность",
    }.get(regime)
    reason = str(sig.get("reason", "")).strip()
    if reason == "TESTSIGNAL":
        lines.insert(0, "🧪 <b>ТЕСТОВЫЙ СИГНАЛ — НЕ ТОРГОВАТЬ</b>")
        reason = ""
    if regime_label or reason:
        lines.extend(["", "🔎 <b>ПОЧЕМУ ПОЯВИЛСЯ СИГНАЛ</b>"])
        if regime_label:
            lines.append("✅ " + regime_label)
        if reason:
            lines.append("• " + html.escape(reason))

    confirmations = []
    for key, label in (
        ("volume_reason", "Объём"),
        ("rsi_reason", "RSI"),
        ("macd_reason", "MACD"),
        ("level_reason", "Уровень"),
        ("poc_reason", "POC"),
        ("atr_reason", "ATR"),
    ):
        value = sig.get(key)
        if value:
            confirmations.append(f"• {label}: {html.escape(str(value))}")
    if confirmations:
        lines.extend(["", "🧩 <b>ПОДТВЕРЖДЕНИЯ</b>", *confirmations])

    indicators = sig.get("indicators")
    if isinstance(indicators, dict):
        metric_labels = (
            ("rsi", "RSI 15м", ""),
            ("macd_hist", "MACD hist", ""),
            ("macd_hist_change", "Изменение MACD hist", ""),
            ("volume_ratio", "Объём / средний", "×"),
            ("retest_level", "Уровень ретеста", ""),
            ("poc", "POC профиля объёма", ""),
            ("atr_pct", "ATR 15м", "%"),
            ("ema20_h1", "EMA20 1ч", ""),
            ("ema50_h1", "EMA50 1ч", ""),
        )
        metric_lines = []
        for key, label, suffix in metric_labels:
            value = indicators.get(key)
            if value is None:
                continue
            try:
                number = float(value)
                if math.isfinite(number):
                    metric_lines.append(f"• {label}: <code>{number:.6g}{suffix}</code>")
            except (TypeError, ValueError, OverflowError):
                continue
        if metric_lines:
            lines.extend(["", "📐 <b>ЗНАЧЕНИЯ ИНДИКАТОРОВ</b>", *metric_lines])

    score_items = sig.get("score_items")
    if isinstance(score_items, list):
        score_lines = []
        for item in score_items:
            if not isinstance(item, dict):
                continue
            title = html.escape(str(item.get("title", item.get("key", "Фактор"))))
            detail = html.escape(str(item.get("detail", "нет данных")))
            try:
                points = int(item.get("points", 0))
            except (TypeError, ValueError, OverflowError):
                points = 0
            mark = "✅" if item.get("passed") else "▫️"
            score_lines.append(f"{mark} {title}: {points} б. · {detail}")
        if score_lines:
            lines.extend(["", "🧮 <b>ИЗ ЧЕГО СЛОЖИЛСЯ SCORE</b>", *score_lines])

    news_context = sig.get("news_context")
    if isinstance(news_context, dict):
        news_status = str(news_context.get("status", "unavailable"))
        news_lines = [str(news_context.get("note", "Новостной статус не подтверждён."))]
        for headline in news_context.get("headlines", [])[:3]:
            if not isinstance(headline, dict):
                continue
            severity = "🚨" if headline.get("severity") == "HIGH" else "📰"
            source = html.escape(str(headline.get("source", "Источник")))
            title = html.escape(str(headline.get("title", "")))
            published = html.escape(str(headline.get("published_at", ""))[:16].replace("T", " "))
            news_lines.append(f"{severity} {source} · {published} UTC: {title}")
        lines.extend(["", "🗞 <b>НОВОСТНОЙ ФИЛЬТР</b>", *news_lines])

    entry_status = sig.get("entry_status")
    if entry_status:
        lines.extend(["", "🎯 <b>УСЛОВИЕ ВХОДА</b>", html.escape(str(entry_status))])

    # The strategy/research configuration is capped at 5x. This is not an
    # instruction to use leverage and does not imply that a trade is executed.
    leverage = sig.get("leverage")
    if leverage is not None:
        leverage = float(leverage)
        if not math.isfinite(leverage) or leverage < 1 or leverage > MAX_TEST_LEVERAGE:
            raise ValueError("leverage must be between 1x and 5x")
        leverage_line = f"Плечо в расчёте: <b>{leverage:g}×</b> (информационно)"
    else:
        leverage_line = "Плечо ботом не применяется; тестовые сценарии проверяем до 5×."
    lines.extend([
        "",
        "🛡 <b>РИСК И ОГРАНИЧЕНИЯ</b>",
        "Бот не открывает сделки и не управляет маржой.",
        leverage_line,
    ])

    risk_pct = _optional_pct(sig.get("risk_pct"))
    if risk_pct is not None:
        lines.append(f"Риск на сделку от депозита: {risk_pct}")
    position_size = sig.get("position_size")
    if position_size is not None:
        size = float(position_size)
        if not math.isfinite(size) or size <= 0:
            raise ValueError("position_size must be finite and positive")
        lines.append(f"Расчётный объём позиции: <code>{_number(size)}</code>")

    costs = []
    fee_pct = _optional_pct(sig.get("commission_pct"))
    slippage_pct = _optional_pct(sig.get("slippage_pct"))
    if fee_pct is not None:
        costs.append(f"комиссия {fee_pct}")
    if slippage_pct is not None:
        costs.append(f"проскальзывание {slippage_pct}")
    if costs:
        lines.append("Учтённые расходы: " + " · ".join(costs))

    lines.extend([
        "Вход не догонять: если цена ушла от уровня — сделку пропустить.",
        "",
        "⚠️ Это сигнал для анализа. Автоматического исполнения сделок нет.",
        "<i>Оценка 0–100 — совпадение условий, а не вероятность прибыли. "
        "Плечо увеличивает как прибыль, так и убыток; лимит 5× относится только к исследовательским сценариям. "
        "Результат не гарантирован.</i>",
    ])
    return "\n".join(lines)
