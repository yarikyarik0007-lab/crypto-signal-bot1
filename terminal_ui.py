"""Compact visual dashboard and navigation for the Telegram trading terminal."""
from __future__ import annotations

from datetime import datetime, timezone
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


def _price(value):
    if value is None:
        return "—"
    try:
        return f"${float(value):,.4f}" if abs(float(value)) < 1 else f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"


def render_terminal_home(states: dict) -> str:
    active = [s for s in states.values() if s.get("status") in ("LONG", "SHORT")]
    watch = [s for s in states.values() if s.get("status") in ("INTEREST_ZONE", "WAIT", "WATCH")]
    ok = [s for s in states.values() if s.get("ok")]
    lines = [
        "✦ <b>CRYPTO DESK</b>",
        "<i>Твой личный торговый терминал · BingX</i>",
        "",
        f"🟢 Активные сетапы: <b>{len(active)}</b>     🟡 В ожидании: <b>{len(watch)}</b>",
        f"📡 Мониторинг: <b>{len(ok)}/{len(states)}</b> монет с данными",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "<b>СЕЙЧАС В ФОКУСЕ</b>",
    ]
    focus = sorted(
        [s for s in states.values() if s.get("status") != "NONE"],
        key=lambda s: (s.get("score") or 0, s.get("change_24h") or 0),
        reverse=True,
    )[:5]
    if not focus:
        lines.append("Пока нет монет в активной зоне внимания.")
    for state in focus:
        coin = state.get("coin", "—")
        emoji = STATUS.get(state.get("status"), "⚪")
        change = state.get("change_24h")
        change_text = f"{float(change):+.2f}%" if change is not None else "н/д"
        lines.append(f"{emoji} <b>{coin}</b>  {_price(state.get('price'))}  ·  {change_text}")
    lines += [
        "",
        "━━━━━━━━━━━━━━━━━━",
        "<i>Выбирай раздел — подробности, причины и уровни будут внутри.</i>",
    ]
    return "\n".join(lines)


def terminal_home_keyboard(states: dict) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🌐 Обзор рынка", callback_data="market"),
        InlineKeyboardButton(text="🎯 Сигналы", callback_data="signals"),
    )
    builder.row(
        InlineKeyboardButton(text="🛡 Мой риск", callback_data="risk"),
        InlineKeyboardButton(text="📒 Журнал", callback_data="journal"),
    )
    builder.row(
        InlineKeyboardButton(text="📈 Аналитика", callback_data="analytics"),
        InlineKeyboardButton(text="⚙️ Настройки", callback_data="settings"),
    )
    builder.row(
        InlineKeyboardButton(text="🪙 Все монеты", callback_data="coins"),
        InlineKeyboardButton(text="🔄 Обновить рынок", callback_data="refresh"),
    )
    builder.row(InlineKeyboardButton(text="ℹ️ Легенда цветов", callback_data="legend"))
    return builder.as_markup()


def render_market(states: dict) -> str:
    groups = [
        ("🟢 LONG", "LONG"), ("🔴 SHORT", "SHORT"),
        ("🔵 Зона интереса", "INTEREST_ZONE"), ("🟡 Ждём подтверждение", "WAIT"),
        ("🟠 Наблюдение", "WATCH"), ("⚪ Без сетапа", "NONE"),
    ]
    lines = ["🌐 <b>ОБЗОР РЫНКА</b>", "<i>Котировки и статус по последним данным BingX</i>", ""]
    for title, status in groups:
        rows = [s for s in states.values() if s.get("status") == status]
        if rows:
            lines.append(f"<b>{title}</b>")
            for s in rows:
                ch = s.get("change_24h")
                change = f"{float(ch):+.2f}%" if ch is not None else "н/д"
                lines.append(f"  {COIN_EMOJI.get(s.get('coin'), '●')} {s.get('coin')}  {_price(s.get('price'))}  ·  {change}")
            lines.append("")
    return "\n".join(lines).strip()


def market_keyboard(states: dict) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for coin, state in states.items():
        builder.button(
            text=f"{STATUS.get(state.get('status'), '⚪')} {COIN_EMOJI.get(coin, '●')} {coin}",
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
        InlineKeyboardButton(text="📒 Журнал", callback_data="journal"),
        InlineKeyboardButton(text="📈 Аналитика", callback_data="analytics"),
    )
    builder.row(InlineKeyboardButton(text="🏠 Терминал", callback_data=back))
    return builder.as_markup()


def render_risk_page() -> str:
    return "\n".join([
        "🛡 <b>МОЙ РИСК</b>",
        "<i>Риск-контроль перед сделкой</i>",
        "",
        "Здесь будут рассчитываться:",
        "• размер позиции от капитала и стоп-дистанции;",
        "• риск в деньгах и процентах;",
        "• допустимый дневной убыток;",
        "• суммарная нагрузка и корреляция позиций;",
        "• отдельные лимиты для Spot и Perpetual.",
        "",
        "⚠️ Пока персональный капитал и лимиты не заданы, бот не будет придумывать размер позиции.",
        "Цель движения 2–5% не означает риск 2–5% от депозита.",
    ])


def render_settings_page() -> str:
    return "\n".join([
        "⚙️ <b>НАСТРОЙКИ ТЕРМИНАЛА</b>",
        "",
        "Текущий источник котировок: <b>BingX</b>",
        "Рабочий мониторинг: <b>11 монет</b>",
        "Текущий режим: <b>аналитика без автоторговли</b>",
        "Публикация подтверждённых сигналов: <b>в сигнальный канал</b>",
        "",
        "Капитал, риск, дневной лимит и рынок задаются в разделе «Мой риск».",
        "Эти параметры хранятся отдельно для каждого пользователя.",
        "Пока нет подключения торгового API и автоматического исполнения.",
        "",
        "Сигналы анализируются ботом, решение и сделка остаются за тобой.",
        "API-ключи для торговли не нужны.",
    ])
