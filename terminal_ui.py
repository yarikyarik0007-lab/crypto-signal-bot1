"""Compact personal Telegram UI for the CRYPTO DESK terminal."""
from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

COIN_EMOJI = {
    "BTC": "₿", "ETH": "◆", "SOL": "◎", "XRP": "✕", "BNB": "◆",
    "DOGE": "Ð", "ADA": "◈", "AVAX": "▲", "LINK": "⬡", "SUI": "💧", "ZEC": "ⓩ",
}
STATUS = {
    "NONE": "⚪", "WATCH": "🟠", "INTEREST_ZONE": "🎯",
    "WAIT": "⏳", "LONG": "🟢", "SHORT": "🔴",
}
STATUS_LABEL = {
    "NONE": "Нет сетапа", "WATCH": "Наблюдение",
    "INTEREST_ZONE": "Уровень рядом", "WAIT": "Ждём вход",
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
    waiting = [s for s in values if s.get("status") == "WAIT"]
    zones = [s for s in values if s.get("status") == "INTEREST_ZONE"]
    watch = [s for s in values if s.get("status") == "WATCH"]
    online = sum(bool(s.get("ok")) for s in values)

    groups = [
        ("🟢", "СИГНАЛ LONG/SHORT", ("LONG", "SHORT")),
        ("⏳", "ЖДЁМ", ("WAIT",)),
        ("🎯", "УРОВЕНЬ", ("INTEREST_ZONE",)),
        ("🟠", "СЛЕЖУ", ("WATCH",)),
        ("⚪", "ПУСТО", ("NONE",)),
    ]
    lines = [
        "✦ <b>CRYPTO DESK</b>",
        f"Аналитика BingX · исполнение: Upscale Demo",
        f"Данные рынка: {online}/{len(values)} монет",
        "",
        f"Сетапы: <b>{len(active)}</b>  ·  Внимание: <b>{len(waiting) + len(zones) + len(watch)}</b>",
        "",
    ]
    for emoji, label, statuses in groups:
        coins = [s.get("coin", "—") for s in values if s.get("status") in statuses]
        if coins:
            lines.append(f"{emoji} <b>{label}</b>  " + " · ".join(coins))
    lines += ["", "<i>Нажми монету или открой нужный раздел.</i>"]
    return "\n".join(lines)


def terminal_home_keyboard(states: dict) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🌐 Рынок", callback_data="market"),
        InlineKeyboardButton(text="🎯 Сигналы", callback_data="signals"),
    )
    builder.row(
        InlineKeyboardButton(text="🛡 Риск", callback_data="risk"),
        InlineKeyboardButton(text="📒 Журнал", callback_data="journal"),
    )
    builder.row(
        InlineKeyboardButton(text="📊 Статистика", callback_data="analytics"),
        InlineKeyboardButton(text="⚙️ Настройки", callback_data="settings"),
    )
    builder.row(
        InlineKeyboardButton(text="🪙 Монеты", callback_data="coins"),
        InlineKeyboardButton(text="🔄 Обновить", callback_data="refresh"),
    )
    builder.row(
        InlineKeyboardButton(text="📊 Upscale Demo", callback_data="upscale_info"),
        InlineKeyboardButton(text="☰ Ещё", callback_data="more"),
    )
    builder.row(InlineKeyboardButton(text="ℹ️ Памятка", callback_data="legend"))
    return builder.as_markup()


def render_market(states: dict) -> str:
    groups = [
        ("🟢 <b>СИГНАЛЫ · LONG/SHORT</b>", ("LONG", "SHORT")),
        ("⏳ <b>ЖДЁМ ПОДТВЕРЖДЕНИЕ</b>", ("WAIT",)),
        ("🎯 <b>УРОВЕНЬ РЯДОМ</b>", ("INTEREST_ZONE",)),
        ("🟠 <b>НАБЛЮДЕНИЕ</b>", ("WATCH",)),
        ("⚪ <b>БЕЗ СЕТАПА</b>", ("NONE",)),
    ]
    lines = ["🌐 <b>ОБЗОР РЫНКА</b>", "<i>BingX · текущие котировки</i>", ""]
    for title, statuses in groups:
        rows = [s for s in states.values() if s.get("status") in statuses]
        if rows:
            lines.append(f"{title} · {len(rows)}")
            for state in rows:
                coin = state.get("coin", "—")
                lines.append(
                    f"<b>{coin}</b>  <code>{_price(state.get('price'))}</code>  "
                    f"<i>{_change(state.get('change_24h'))}</i>"
                )
            lines.append("")
    return "\n".join(lines).strip()


def market_keyboard(states: dict) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for coin, state in states.items():
        status = state.get("status", "NONE")
        builder.button(
            text=f"{STATUS.get(status, '⚪')} {coin}",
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
        InlineKeyboardButton(text="🛡 Риск", callback_data="risk"),
        InlineKeyboardButton(text="📒 Журнал", callback_data="journal"),
    )
    builder.row(
        InlineKeyboardButton(text="📊 Статистика", callback_data="analytics"),
        InlineKeyboardButton(text="⚙️ Настройки", callback_data="settings"),
    )
    builder.row(InlineKeyboardButton(text="🏠 Терминал", callback_data=back))
    return builder.as_markup()


def render_coin_overview(state: dict) -> str:
    coin = state.get("coin", "—")
    status = state.get("status", "NONE")
    if not state.get("ok"):
        return f"🪙 <b>{coin}</b> · {STATUS.get(status, '⚪')}\n\n⏳ Данные BingX недоступны. Обнови."
    return "\n".join([
        f"🪙 <b>{coin}</b> · {STATUS.get(status, '⚪')} <b>{STATUS_LABEL.get(status, 'Нет статуса')}</b>",
        "",
        f"💰 <b>{_price(state.get('price'))}</b>  ·  24ч <b>{_change(state.get('change_24h'))}</b>",
        f"Тренд: <b>{state.get('trend') or 'н/д'}</b>",
        "",
        "Статус — стадия сетапа, не команду на вход.",
    ])


def render_technical_details(state: dict) -> str:
    coin = state.get("coin", "—")
    if not state.get("ok"):
        return f"📐 <b>{coin} · АНАЛИЗ</b>\n\nДанные BingX недоступны."
    rsi = state.get("rsi")
    rsi_text = f"{float(rsi):.1f}" if rsi is not None else "н/д"
    if rsi is None:
        rsi_hint = "нет данных"
    elif float(rsi) >= 70:
        rsi_hint = "перегрет"
    elif float(rsi) <= 30:
        rsi_hint = "перепроданность"
    else:
        rsi_hint = "нейтрально"
    atr = state.get("atr")
    atr_pct = state.get("atr_pct")
    atr_text = f"{_price(atr)} · {float(atr_pct):.2f}%" if atr is not None and atr_pct is not None else "н/д"
    return "\n".join([
        f"📐 <b>{coin} · ТЕХНИКА</b>",
        "",
        f"RSI (14): <b>{rsi_text}</b> · {rsi_hint}",
        f"MACD: <b>{state.get('macd_desc') or 'н/д'}</b>",
        f"EMA: <b>{state.get('ema_desc') or 'н/д'}</b>",
        f"Объём: <b>{state.get('volume_desc') or 'н/д'}</b>",
        f"ATR (14): <b>{atr_text}</b>",
        "<i>Индикаторы — контекст, не самостоятельный сигнал.</i>",
    ])


def render_risk_page() -> str:
    return "\n".join([
        "🛡 <b>МОЙ РИСК</b>",
        "",
        "• Риск на сделку: максимум 1% Equity по стопу.",
        "• Плечо: до 5×, но не выше фактического лимита рынка. При неоднозначном лимите используется самый консервативный cap.",
        "• Размер позиции считается от стопа, не от маржи.",
        "• Стоп и тейк должны прикрепиться при открытии.",
        "",
        "При недоступности данных риска или защитных ордеров вход блокируется.",
        "Детали счёта: /upscale_status",
    ])


def render_settings_page() -> str:
    return "\n".join([
        "⚙️ <b>НАСТРОЙКИ</b>",
        "",
        "Сигналы: <b>BingX · 15м вход / 1ч тренд</b>",
        "Исполнение: <b>только Upscale Demo</b>",
        "Риск: <b>1% Equity по стопу</b> · плечо до <b>5× или лимита рынка</b>",
        "Фильтр качества: <b>85/100+</b> · меньше, но строже.",
        "Счёт и позиции: <b>/upscale_status</b>",
    ])
