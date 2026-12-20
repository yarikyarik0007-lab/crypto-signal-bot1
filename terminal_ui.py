"""Compact, consistent Telegram UI for the CRYPTO DESK terminal."""
from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

COIN_EMOJI = {
    "BTC": "₿", "ETH": "◆", "SOL": "◎", "XRP": "✕", "BNB": "◆",
    "DOGE": "Ð", "ADA": "◈", "AVAX": "▲", "LINK": "⬡", "SUI": "💧", "ZEC": "ⓩ",
}
STATUS = {
    "NONE": "⚪", "WATCH": "🟠", "INTEREST_ZONE": "🔵",
    "WAIT": "🟡", "LONG": "🟢", "SHORT": "🔴",
}
STATUS_LABEL = {
    "NONE": "Нет сетапа", "WATCH": "Наблюдение",
    "INTEREST_ZONE": "Зона интереса", "WAIT": "Ждём подтверждение",
    "LONG": "LONG", "SHORT": "SHORT",
}


def _price(value):
    if value is None:
        return "—"
    try:
        number = float(value)
        return f"${number:,.4f}" if abs(number) < 1 else f"${number:,.2f}"
    except (TypeError, ValueError, OverflowError):
        return "—"


def _change(value):
    try:
        return f"{float(value):+.2f}%"
    except (TypeError, ValueError, OverflowError):
        return "н/д"


def render_terminal_home(states: dict) -> str:
    values = list(states.values())
    active = [s for s in values if s.get("status") in ("LONG", "SHORT")]
    watch = [s for s in values if s.get("status") in ("INTEREST_ZONE", "WAIT", "WATCH")]
    online = [s for s in values if s.get("ok")]
    focus = sorted(
        [s for s in values if s.get("status") not in (None, "NONE")],
        key=lambda s: (s.get("score") or 0, abs(s.get("change_24h") or 0)),
        reverse=True,
    )[:4]
    lines = [
        "╭━━━━━━━━━━━━━━━━━━━━╮",
        "      ✦ <b>CRYPTO DESK</b>",
        "   <i>Личный торговый аналитик</i>",
        "╰━━━━━━━━━━━━━━━━━━━━╯",
        "",
        f"🟢 Сетапы: <b>{len(active)}</b>     🟡 Внимание: <b>{len(watch)}</b>",
        f"📡 Данные BingX: <b>{len(online)}/{len(values)}</b> монет",
        "",
        "━━━━━━━━━━━━━━━━━━━━",
        " <b>МОНИТОРИНГ РЫНКА</b>",
    ]
    if focus:
        for state in focus:
            coin = state.get("coin", "—")
            status = state.get("status", "NONE")
            lines.append(
                f"{STATUS.get(status, '⚪')} <b>{coin}</b>  "
                f"<code>{_price(state.get('price'))}</code>  "
                f"<i>{_change(state.get('change_24h'))}</i>  "
                f"· {STATUS_LABEL.get(status, 'Статус неизвестен')}"
            )
            if state.get("score") is not None:
                lines[-1] += f"  ·  {int(state['score'])}/100"
    else:
        lines.append("Пока нет монет в активной зоне внимания.")
    lines += [
        "",
        "━━━━━━━━━━━━━━━━━━━━",
        "<i>Выбери раздел ниже. Сигналы — только после фильтров; "
        "решение о сделке всегда остаётся за тобой.</i>",
    ]
    return "\n".join(lines)


def terminal_home_keyboard(states: dict) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🌐 Рынок", callback_data="market"),
        InlineKeyboardButton(text="🎯 Сигналы", callback_data="signals"),
    )
    builder.row(
        InlineKeyboardButton(text="🛡 Мой риск", callback_data="risk"),
        InlineKeyboardButton(text="📒 Журнал", callback_data="journal"),
    )
    builder.row(
        InlineKeyboardButton(text="📊 Аналитика", callback_data="analytics"),
        InlineKeyboardButton(text="⚙️ Настройки", callback_data="settings"),
    )
    builder.row(
        InlineKeyboardButton(text="🪙 Монеты", callback_data="coins"),
        InlineKeyboardButton(text="🔄 Обновить", callback_data="refresh"),
    )
    builder.row(
        InlineKeyboardButton(text="☰ Ещё", callback_data="more"),
        InlineKeyboardButton(text="ℹ️ Легенда", callback_data="legend"),
    )
    return builder.as_markup()


def render_market(states: dict) -> str:
    groups = [
        ("🟢 LONG", "LONG"), ("🔴 SHORT", "SHORT"),
        ("🔵 ЗОНА ИНТЕРЕСА", "INTEREST_ZONE"),
        ("🟡 ЖДЁМ ПОДТВЕРЖДЕНИЕ", "WAIT"),
        ("🟠 НАБЛЮДЕНИЕ", "WATCH"), ("⚪ БЕЗ СЕТАПА", "NONE"),
    ]
    lines = [
        "╭━━━━━━━━━━━━━━━━━━━━╮",
        "       🌐 <b>ОБЗОР РЫНКА</b>",
        "╰━━━━━━━━━━━━━━━━━━━━╯",
        "<i>Котировки BingX · обновление по запросу</i>",
        "",
    ]
    for title, status in groups:
        rows = [s for s in states.values() if s.get("status") == status]
        if rows:
            lines.append(f"<b>{title}</b>")
            for state in rows:
                coin = state.get("coin", "—")
                lines.append(
                    f"{COIN_EMOJI.get(coin, '●')} <b>{coin}</b>  "
                    f"<code>{_price(state.get('price'))}</code>  "
                    f"<i>{_change(state.get('change_24h'))}</i>"
                )
            lines.append("")
    return "\n".join(lines).strip()


def market_keyboard(states: dict) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for coin, state in states.items():
        status = state.get("status", "NONE")
        builder.button(
            text=f"{STATUS.get(status, '⚪')} {COIN_EMOJI.get(coin, '●')} {coin}",
            callback_data=f"coin:{coin}",
        )
    builder.adjust(3)
    builder.row(
        InlineKeyboardButton(text="🔄 Обновить", callback_data="market_refresh"),
        InlineKeyboardButton(text="🏠 Терминал", callback_data="back"),
    )
    return builder.as_markup()


def section_keyboard(back="back") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🌐 Рынок", callback_data="market"),
        InlineKeyboardButton(text="🎯 Сигналы", callback_data="signals"),
    )
    builder.row(
        InlineKeyboardButton(text="🛡 Мой риск", callback_data="risk"),
        InlineKeyboardButton(text="📒 Журнал", callback_data="journal"),
    )
    builder.row(
        InlineKeyboardButton(text="📊 Аналитика", callback_data="analytics"),
        InlineKeyboardButton(text="⚙️ Настройки", callback_data="settings"),
    )
    builder.row(InlineKeyboardButton(text="🏠 Терминал", callback_data=back))
    return builder.as_markup()


def render_risk_page() -> str:
    return "\n".join([
        "╭━━━━━━━━━━━━━━━━━━━━╮",
        "        🛡 <b>МОЙ РИСК</b>",
        "╰━━━━━━━━━━━━━━━━━━━━╯",
        "",
        "Персональный контроль риска:",
        "• размер позиции рассчитывается от капитала и стопа;",
        "• дневной лимит и плечо задаются отдельно;",
        "• Spot и Perpetual имеют разные правила;",
        "• мониторинг сделок включается только вручную.",
        "",
        "⚠️ До заполнения параметров бот не будет придумывать размер позиции.",
        "Цель движения 2–5% — не риск от депозита.",
    ])


def render_settings_page() -> str:
    return "\n".join([
        "╭━━━━━━━━━━━━━━━━━━━━╮",
        "      ⚙️ <b>НАСТРОЙКИ</b>",
        "╰━━━━━━━━━━━━━━━━━━━━╯",
        "",
        "📡 Источник котировок: <b>BingX</b>",
        "🪙 Мониторинг: <b>11 монет</b>",
        "🧠 Режим: <b>аналитика без автоторговли</b>",
        "📣 Сигналы: <b>только после фильтров</b>",
        "",
        "Параметры капитала, риска, рынка и мониторинга",
        "настраиваются отдельно для твоего Telegram ID.",
        "",
        "🔒 Торговые API-ключи не нужны.",
        "Бот анализирует рынок, а решение и исполнение остаются за тобой.",
    ])
