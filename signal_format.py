"""Короткий русскоязычный формат сигнала для Telegram-канала."""
from __future__ import annotations

import html
import math


def _number(value: float) -> str:
    return f"{value:.8g}"


def _analysis_lines(items: list[dict]) -> list[str]:
    by_key = {item.get("key"): item for item in items if isinstance(item, dict)}
    lines = []
    for key, title in (
        ("trend", "Тренд 1ч"),
        ("level", "Цена у уровня"),
        ("volume", "Объём"),
        ("rsi", "RSI"),
        ("macd", "MACD"),
        ("poc", "POC рядом с уровнем"),
        ("atr", "Стоп"),
    ):
        item = by_key.get(key)
        if not item:
            continue
        detail = str(item.get("detail", "нет данных"))
        if key == "trend":
            detail = {"TREND_UP": "восходящий", "TREND_DOWN": "нисходящий"}.get(detail, detail)
        elif key == "volume" and detail not in ("нет данных", "средний объём недоступен"):
            detail += " от среднего"
        elif key == "macd":
            detail = "есть подтверждение" if item.get("passed") else "нет подтверждения"
        icon = "✅" if item.get("passed") else "⚠️"
        lines.append(f"{icon} {title}: {html.escape(detail)}")
    return lines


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
    side = "🟢 ЛОНГ 📈" if is_long else "🔴 ШОРТ 📉"
    stop_sign, take_sign = ("−", "+") if is_long else ("+", "−")

    lines = [
        f"🪙 <b>{coin} · {side}</b>",
    ]
    score = sig.get("score")
    if score is not None:
        score = int(score)
        if not 0 <= score <= 100:
            raise ValueError("score must be between 0 and 100")
        lines.append(f"⭐ Условия: <b>{score}/100</b>")

    lines.extend([
        "",
        "📍 <b>УРОВНИ</b>",
        f"Вход: <code>{_number(entry)}</code>",
        f"Стоп: <code>{_number(stop)}</code> ({stop_sign}{stop_pct:.2f}%)",
        f"Тейк: <code>{_number(take)}</code> ({take_sign}{take_pct:.2f}%)",
        f"Риск / прибыль: <b>1 : {rr:.2f}</b>",
        "",
        "🔎 <b>ПОЧЕМУ СИГНАЛ</b>",
    ])

    analysis = sig.get("analysis") or []
    lines.extend(
        _analysis_lines(analysis)
        if analysis
        else ["• " + html.escape(str(sig.get("reason", "условия стратегии выполнены")))]
    )

    entry_action = (
        f"Ждём роста цены до {_number(entry)}."
        if is_long
        else f"Ждём снижения цены до {_number(entry)}."
    )
    lines.extend([
        "",
        "⏳ <b>ЧТО ДЕЛАТЬ</b>",
        entry_action,
        "Срок ожидания — 30 минут. Если цена уже прошла уровень или ушла слишком далеко, сигнал отменяется. Не догоняй рынок.",
        "Бот отслеживает касание по закрытым свечам 15м, но не открывает сделки и не подтверждает фактическое исполнение.",
        "",
        "⚠️ Плечо и размер позиции рассчитываются отдельно — бот их не задаёт.",
        "<i>Оценка показывает совпадение условий, а не вероятность прибыли.</i>",
    ])

    message = "\\n".join(lines)
    if sig.get("reason") == "TESTSIGNAL":
        message = "🧪 <b>ТЕСТОВЫЙ СИГНАЛ — НЕ ТОРГОВАТЬ</b>\\n\\n" + message
    return message
