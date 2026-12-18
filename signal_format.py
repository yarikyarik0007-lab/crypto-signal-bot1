"""Compact Russian-language signal messages for the Telegram channel."""
from __future__ import annotations

import html
import math


def _number(value: float) -> str:
    return f"{value:.8g}"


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
        lines.append(f"⭐ Оценка условий: <b>{score}/100</b>")

    lines.extend([
        "",
        "📍 <b>УРОВНИ СДЕЛКИ</b>",
        f"Вход: <code>{_number(entry)}</code>",
        f"Стоп: <code>{_number(stop)}</code> ({stop_sign}{stop_pct:.2f}%)",
        f"Тейк: <code>{_number(take)}</code> ({take_sign}{take_pct:.2f}%)",
        f"Риск / прибыль: <b>1 : {rr:.2f}</b>",
    ])

    regime = str(sig.get("regime", ""))
    regime_label = {
        "TREND_UP": "Часовой тренд направлен вверх",
        "TREND_DOWN": "Часовой тренд направлен вниз",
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

    lines.extend([
        "",
        "⚠️ Бот отправляет сигналы, но не открывает реальные сделки.",
        "<i>Оценка показывает совпадение условий, а не вероятность прибыли. Плечо — отдельная настройка.</i>",
    ])
    return "\\n".join(lines)
