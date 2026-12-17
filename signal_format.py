"""Русскоязычный формат сигнала с расчётом уровней и разбором условий."""
from __future__ import annotations
import html
import math


def _number(value: float) -> str:
    return f"{value:.8g}"


def _analysis_lines(items: list[dict]) -> list[str]:
    by_key = {item.get("key"): item for item in items if isinstance(item, dict)}
    lines = []
    for key, title in (
        ("trend", "Тренд 1ч"), ("volume", "Объём"), ("level", "Уровень"),
        ("rsi", "RSI"), ("macd", "MACD"), ("poc", "POC"), ("atr", "Стоп / ATR"),
    ):
        item = by_key.get(key)
        if not item:
            continue
        detail = str(item.get("detail", "нет данных"))
        if key == "trend":
            detail = {"TREND_UP": "восходящий", "TREND_DOWN": "нисходящий"}.get(detail, detail)
        elif key == "volume" and detail not in ("нет данных", "средний объём недоступен"):
            detail += " от среднего"
        elif key == "macd" and detail in ("импульс в сторону сделки", "нет подтверждения"):
            detail = "импульс подтверждает движение" if item.get("passed") else "пока нет подтверждения"
        lines.append(f"{'🟢' if item.get('passed') else '🟡'} {title}: {html.escape(detail)}")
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
    risk, reward = abs(entry - stop), abs(take - entry)
    rr, stop_pct, take_pct = reward / risk, risk / entry * 100, reward / entry * 100
    is_long = direction == "LONG"
    side = "ЛОНГ 📈 🟢" if is_long else "ШОРТ 📉 🔴"
    stop_sign, take_sign = ("−", "+") if is_long else ("+", "−")
    lines = [
        f"🪙 <b>{coin} · {side}</b>", "",
        f"📍 Вход: <b>{_number(entry)}</b>",
        f"🛑 Стоп: <b>{_number(stop)}</b> ({stop_sign}{stop_pct:.2f}%)",
        f"🎯 Тейк: <b>{_number(take)}</b> ({take_sign}{take_pct:.2f}%)", "",
        f"⚖️ Риск / прибыль: <b>1 : {rr:.2f}</b>",
    ]
    score = sig.get("score")
    if score is not None:
        score = int(score)
        if not 0 <= score <= 100:
            raise ValueError("score must be between 0 and 100")
        lines.append(f"⭐ Оценка условий: <b>{score}/100</b>")
    lines.extend(["", "📊 <b>ПОЧЕМУ ПОЯВИЛСЯ СИГНАЛ</b>"])
    analysis = sig.get("analysis") or []
    lines.extend(_analysis_lines(analysis) if analysis else [
        "• " + html.escape(str(sig.get("reason", "условия стратегии выполнены")))
    ])
    order_type = "Buy Stop-Market" if is_long else "Sell Stop-Market"
    lines.extend([
        "", "⏳ <b>УСЛОВИЕ ВХОДА</b>",
        f"Ждём достижения цены {_number(entry)}. Тип ордера: <b>{order_type}</b> (триггерный стоп-ордер, не обычный лимитный).",
        "Ордер выставляется вручную — бот не открывает сделки и не видит фактическое исполнение. Касание входа отслеживается по закрытым свечам 15м. Срок сигнала 30 минут; если цена прошла уровень или ушла слишком далеко, сигнал отменяется.",
        "", "⚠️ Плечо и размер позиции бот не задаёт. Рассчитывайте риск отдельно; сигнал не гарантирует прибыль.",
        "", "<i>Оценка отражает совпадение критериев стратегии, а не вероятность выигрыша.</i>",
    ])
    message = "\n".join(lines)
    if sig.get("reason") == "TESTSIGNAL":
        message = "🧪 <b>ТЕСТОВЫЙ СИГНАЛ — НЕ ТОРГОВАТЬ</b>\n\n" + message
    return message
