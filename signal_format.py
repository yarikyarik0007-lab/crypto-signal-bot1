"""Russian live-signal formatter; presentation only, no trading actions."""
from __future__ import annotations
import html
import math

def _number(value: float) -> str:
    return f"{value:.8g}"

def _analysis_lines(items: list[dict]) -> list[str]:
    by_key = {item.get("key"): item for item in items if isinstance(item, dict)}
    lines = []
    trend = by_key.get("trend", {})
    trend_detail = str(trend.get("detail", ""))
    trend_text = {"TREND_UP": "восходящий", "TREND_DOWN": "нисходящий"}.get(trend_detail, trend_detail or "нет данных")
    lines.append(f"{'🟢' if trend.get('passed') else '🟡'} Тренд 1ч: {html.escape(trend_text)}")
    volume = by_key.get("volume", {})
    volume_text = str(volume.get("detail", "нет данных"))
    if volume_text not in ("нет данных", "средний объём недоступен"):
        volume_text += " от среднего"
    lines.append(f"{'🟢' if volume.get('passed') else '🟡'} Объём: {html.escape(volume_text)}")
    rsi = by_key.get("rsi", {})
    rsi_text = str(rsi.get("detail", "нет данных"))
    if rsi_text.startswith("RSI "):
        rsi_text += " · рабочая зона" if rsi.get("passed") else " · вне рабочей зоны"
    lines.append(f"{'🟢' if rsi.get('passed') else '🟡'} {html.escape(rsi_text)}")
    macd = by_key.get("macd", {})
    macd_text = "импульс подтверждает движение" if macd.get("passed") else "пока нет подтверждения"
    lines.append(f"{'🟢' if macd.get('passed') else '🟡'} MACD: {macd_text}")
    level = by_key.get("level", {})
    lines.append(f"{'🟢' if level.get('passed') else '🟡'} Уровень: {html.escape(str(level.get('detail', 'данные недоступны')))}")
    poc = by_key.get("poc", {})
    lines.append(f"{'🟢' if poc.get('passed') else '🟡'} POC: {html.escape(str(poc.get('detail', 'нет данных')))}")
    atr = by_key.get("atr", {})
    lines.append(f"{'🟢' if atr.get('passed') else '🟡'} Стоп: {html.escape(str(atr.get('detail', 'не рассчитан')))}")
    return lines

def format_signal_message(sig: dict) -> str:
    coin = html.escape(str(sig.get("coin", "—")).upper())
    direction = str(sig.get("direction", "")).upper()
    if direction not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT")
    entry = float(sig.get("entry_price"))
    stop = float(sig.get("sl_price", sig.get("stop_loss")))
    take = float(sig.get("tp_price", sig.get("take_profit")))
    score = sig.get("score")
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
    if score is not None:
        score_value = int(score)
        if not 0 <= score_value <= 100:
            raise ValueError("score must be between 0 and 100")
        lines.append(f"⭐ Оценка условий: <b>{score_value}/100</b>")
    lines.extend(["", "📊 <b>ПОЧЕМУ ПОЯВИЛСЯ СИГНАЛ</b>"])
    analysis = sig.get("analysis") or []
    if analysis:
        lines.extend(_analysis_lines(analysis))
    else:
        lines.append("• " + html.escape(str(sig.get("reason", "условия стратегии выполнены"))))
    lines.extend([
        "", "⏳ <b>УСЛОВИЕ ВХОДА</b>",
        "Сигнал рассчитан по закрытой свече 15м. Цена могла измениться после формирования — перед входом проверьте актуальную котировку и не догоняйте рынок.",
        "", "⚠️ Плечо и размер позиции бот не задаёт. Рассчитывайте риск отдельно; сигнал не гарантирует прибыль.",
        "", "<i>Оценка отражает совпадение критериев стратегии, а не вероятность выигрыша.</i>",
    ])
    message = "\\n".join(lines)
    if sig.get("reason") == "TESTSIGNAL":
        message = "🧪 <b>ТЕСТОВЫЙ СИГНАЛ — НЕ ТОРГОВАТЬ</b>\\n\\n" + message
    return message
