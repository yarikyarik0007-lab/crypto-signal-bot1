"""Formatting helpers for persistent live-signal scan diagnostics."""
from __future__ import annotations

import html
import json
from collections import Counter


def _details(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}
    return {}


def format_signal_funnel(rows) -> str:
    """Render a compact 24h scan funnel from DB rows."""
    if not rows:
        return (
            "🔎 <b>ВОРОНКА СИГНАЛОВ · 24 ЧАСА</b>\n\n"
            "Диагностических записей пока нет. Они появятся после очередного закрытия 15м свечи."
        )

    results = Counter()
    reasons = Counter()
    coins = set()
    scores = []
    for row in rows:
        result = str(row.get("result") or "UNKNOWN")
        results[result] += 1
        if row.get("coin"):
            coins.add(str(row["coin"]).upper())
        if row.get("score") is not None:
            scores.append(int(row["score"]))
        details = _details(row.get("details"))
        if result == "FILTERED":
            for key, value in details.items():
                if key.startswith("filter_pass_"):
                    continue
                try:
                    count = int(value)
                except (TypeError, ValueError):
                    count = 0
                if count > 0:
                    reasons[key] += count
        elif result in ("QUALITY_GATE_BLOCK", "NEWS_BLOCK"):
            reason = details.get("reason")
            if reason:
                reasons[str(reason)] += 1

    total = sum(results.values())
    created = results["SIGNAL_CREATED"]
    found = results["SIGNAL_FOUND"] + results["SIGNAL_CREATED"] + quality + news
    filtered = results["FILTERED"]
    quality = results["QUALITY_GATE_BLOCK"]
    news = results["NEWS_BLOCK"]
    lines = [
        "🔎 <b>ВОРОНКА СИГНАЛОВ · 24 ЧАСА</b>",
        "",
        f"Проверок: <b>{total}</b> · монет: <b>{len(coins)}</b>",
        f"Сетапы найдены: <b>{found}</b>",
        f"Сигналы созданы: <b>{created}</b>",
        f"Отсев базовыми условиями: <b>{filtered}</b>",
        f"Не прошли качество 85+: <b>{quality}</b>",
        f"Блокировка новостями: <b>{news}</b>",
    ]
    if scores:
        lines.append(f"Средняя оценка сканирования: <b>{sum(scores) / len(scores):.1f}/100</b>")
    if reasons:
        lines.extend(["", "<b>ЧАЩЕ ВСЕГО ОТСЕИВАЕТ</b>"])
        labels = {
            "volume_below_1.2x": "Объём ниже 1,2×",
            "h1_trend_or_candle_direction": "Нет совпадения тренда/свечи 1H",
            "not_enough_h1_candles": "Недостаточно истории 1H",
            "no_level_retest": "Нет ретеста уровня",
            "filters_rsi_macd_poc": "Не прошли RSI/MACD/POC",
            "fewer_than_2_of_3_confirmations": "Меньше 2 из 3 подтверждений",
            "stop_distance_outside_0.3_3pct": "Стоп вне диапазона 0,3–3%",
            "score_below_85_or_not_ready": "Оценка ниже 85 или не готово",
            "fresh_high_impact_news": "Важные новости",
        }
        for key, count in reasons.most_common(5):
            lines.append(f"• {html.escape(labels.get(key, key))}: <b>{count}</b>")
    lines.extend(["", "<i>Это статистика фильтра, не прогноз доходности. Условия входа не ослабляются.</i>"])
    return "\n".join(lines)
