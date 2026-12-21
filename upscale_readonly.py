"""Read-only Upscale API client. All network calls in this module use GET only."""
from decimal import Decimal, InvalidOperation
import asyncio
import html
import os

import aiohttp

BASE_URL = "https://api.upscale.trade"
FP9 = Decimal("1000000000")
WATCH_ASSETS = {"BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "AVAX", "LINK", "SUI", "ZEC"}


class UpscaleAPIError(RuntimeError):
    """Sanitized API error; never contains request headers or credentials."""


def _fp9(value):
    try:
        return Decimal(str(value)) / FP9
    except (InvalidOperation, TypeError, ValueError):
        return None


def _fmt(value, places=2):
    if value is None:
        return "н/д"
    return f"{value:,.{places}f}"


def _fp9_usd(value) -> str:
    amount = _fp9(value)
    return f"{_fmt(amount)} $" if amount is not None else "н/д"


def _unwrap(payload):
    if isinstance(payload, dict) and "data" in payload:
        return payload["data"]
    return payload


async def _get(session: aiohttp.ClientSession, api_key: str, path: str, params=None):
    """One authenticated GET. No write method exists in this client."""
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with session.get(
            f"{BASE_URL}{path}",
            params=params,
            headers={"Accept": "application/json", "Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        ) as response:
            try:
                payload = await response.json(content_type=None)
            except Exception:
                payload = {}
            if response.status == 401:
                raise UpscaleAPIError("Upscale отклонил API-ключ (401).")
            if response.status == 403:
                raise UpscaleAPIError("Upscale запретил чтение (403): проверь права API Trading.")
            if response.status == 404:
                raise UpscaleAPIError("Upscale не нашёл указанный ресурс (404).")
            if response.status == 429:
                raise UpscaleAPIError("Лимит чтения Upscale (429). Повтори позже.")
            if response.status >= 500:
                raise UpscaleAPIError(f"Upscale временно недоступен ({response.status}).")
            if response.status < 200 or response.status >= 300:
                code = payload.get("error", "request_failed") if isinstance(payload, dict) else "request_failed"
                raise UpscaleAPIError(f"Ошибка Upscale {response.status}: {str(code)[:80]}.")
            return _unwrap(payload)
    except asyncio.TimeoutError:
        raise UpscaleAPIError("Тайм-аут соединения с Upscale.") from None
    except aiohttp.ClientError:
        raise UpscaleAPIError("Не удалось соединиться с api.upscale.trade.") from None


async def fetch_demo_accounts(session: aiohttp.ClientSession, api_key: str) -> list[dict]:
    """Fetch active demo accounts only; performs exactly one GET request."""
    if not api_key or not api_key.startswith("usk_"):
        raise UpscaleAPIError("Ключ отсутствует или имеет неверный формат (ожидается usk_…).")
    payload = await _get(session, api_key, "/accounts/with-risk-status")
    if isinstance(payload, dict):
        payload = payload.get("accounts", payload.get("data", []))
    if not isinstance(payload, list):
        raise UpscaleAPIError("Upscale вернул неожиданный формат списка аккаунтов.")
    return [
        item for item in payload
        if isinstance(item, dict)
        and str(item.get("type", "")).lower() == "demo"
        and str(item.get("status", "")).lower() == "active"
    ]


def _select_demo_account(accounts: list[dict], account_id: str | None = None) -> dict:
    eligible = [
        item for item in accounts
        if isinstance(item, dict)
        and str(item.get("type", "")).lower() == "demo"
        and str(item.get("status", "")).lower() == "active"
        and bool(item.get("apiTrading"))
        and item.get("accountId")
    ]
    if account_id:
        eligible = [item for item in eligible if str(item.get("accountId")) == account_id]
    if len(eligible) != 1:
        if not eligible:
            raise UpscaleAPIError(
                "Не найден активный Demo-счёт с включённым API Trading. "
                "Проверь API Trading и UPSCALE_DEMO_ACCOUNT_ID."
            )
        raise UpscaleAPIError(
            "Найдено несколько подходящих Demo-счетов. "
            "Задай точный UPSCALE_DEMO_ACCOUNT_ID в Render; выбор наугад запрещён."
        )
    return eligible[0]


async def fetch_demo_terminal(session: aiohttp.ClientSession, api_key: str,
                              account_id: str | None = None) -> dict:
    """Read markets, risk, active positions and active orders for one eligible Demo account."""
    if not api_key or not api_key.startswith("usk_"):
        raise UpscaleAPIError("Ключ отсутствует или имеет неверный формат (ожидается usk_…).")
    accounts = await fetch_demo_accounts(session, api_key)
    selected = _select_demo_account(accounts, account_id or os.getenv("UPSCALE_DEMO_ACCOUNT_ID", "").strip() or None)
    selected_id = str(selected["accountId"])

    markets, risk, positions, orders = await asyncio.gather(
        _get(session, api_key, "/v2/markets", {"accountId": selected_id}),
        _get(session, api_key, f"/accounts/{selected_id}/risk-status"),
        _get(session, api_key, f"/positions/{selected_id}/active"),
        _get(session, api_key, f"/orders/{selected_id}/active"),
    )
    if not isinstance(markets, list) or not isinstance(positions, list) or not isinstance(orders, list):
        raise UpscaleAPIError("Upscale вернул неожиданный формат рынков, позиций или ордеров.")
    if not isinstance(risk, dict):
        raise UpscaleAPIError("Upscale вернул неожиданный формат снимка риска.")
    return {
        "account": selected,
        "risk": risk,
        "markets": markets,
        "positions": positions,
        "orders": orders,
    }


def format_demo_accounts(accounts: list[dict]) -> str:
    """Render a compact Telegram summary without exposing full account IDs."""
    if not accounts:
        return (
            "🟡 <b>Upscale API подключён</b>\n"
            "Активный Demo-аккаунт не найден. Проверь аккаунт в личном кабинете."
        )
    lines = ["🟢 <b>UPSCALE DEMO · СВЯЗЬ ЕСТЬ</b>"]
    for index, account in enumerate(accounts, start=1):
        risk = account.get("riskStatus") or {}
        account_id = str(account.get("accountId", ""))
        masked_id = f"…{account_id[-6:]}" if account_id else "н/д"
        lines.extend([
            "",
            f"<b>Demo #{index}</b> · <code>{html.escape(masked_id)}</code>",
            f"Статус: {html.escape(str(account.get('status', 'н/д')))}",
            f"API Trading: {'включён' if bool(account.get('apiTrading')) else 'выключен'}",
        ])
        if risk:
            lines.extend([
                f"Баланс: <b>{_fp9_usd(risk.get('currentBalance'))}</b>",
                f"Equity: <b>{_fp9_usd(risk.get('currentEquity'))}</b>",
            ])
        else:
            lines.append(f"Начальный номинал: <b>{_fp9_usd(account.get('initialAccountBalance'))}</b>")
            lines.append("Снимок риска недоступен.")
        phase = account.get("currentPhase")
        if phase:
            lines.append(f"Фаза: {html.escape(str(phase))}")
    lines.extend(["", "Открытых ордеров не создавал. Проверка только на чтение."])
    return "\n".join(lines)


def format_demo_terminal(snapshot: dict) -> str:
    account, risk = snapshot["account"], snapshot["risk"]
    account_id = str(account.get("accountId", ""))
    lines = [
        "🟢 <b>UPSCALE DEMO · ТЕРМИНАЛ</b>",
        f"Demo · <code>…{html.escape(account_id[-6:])}</code> · {html.escape(str(account.get('currentPhase', 'н/д')))}",
        f"Баланс: <b>{_fp9_usd(risk.get('currentBalance'))}</b> · Equity: <b>{_fp9_usd(risk.get('currentEquity'))}</b>",
    ]
    for key, label in (("dayStartEquity", "Equity на начало дня"),
                       ("maxEquity", "Максимальное Equity")):
        if risk.get(key) is not None:
            lines.append(f"{label}: {_fp9_usd(risk[key])}")

    # Show the API Trading account rules from Upscale's own risk snapshot.
    if risk.get("tradingDays") is not None:
        lines.append(f"Прибыльных дней в периоде: {risk['tradingDays']}")

    if risk.get("consistencyRuleApplies") is True:
        ratio = _fp9(risk.get("consistencyRuleRatio"))
        limit = _fp9(risk.get("consistencyRuleLimit"))
        met = risk.get("consistencyRuleMet")
        if ratio is not None and limit is not None:
            state = "выполнено" if met is True else ("не выполнено" if met is False else "ожидает расчёта")
            lines.append(
                f"🧭 Правило 30%: лучший день {ratio * 100:.1f}% / "
                f"лимит {limit * 100:.1f}% · {state}"
            )
        else:
            lines.append("🧭 Правило 30%: ожидает данных прибыльного периода.")
        best_day = _fp9(risk.get("maxPeriodDailyEquityDelta"))
        best_day_at = risk.get("maxPeriodDailyEquityDeltaAt")
        if best_day is not None:
            suffix = f" · {html.escape(str(best_day_at))}" if best_day_at else ""
            lines.append(f"Лучший день периода: {_fmt(best_day)} ${suffix}")

    elif risk.get("consistencyRuleApplies") is False:
        lines.append("🧭 Правило 30%: не применяется на текущей фазе.")

    if risk.get("consistencyRuleApplies") is True:
        lines.extend([
            "",
            "⚠️ <b>ПРАВИЛА API TRADING</b>",
            "Прибыльное закрытие раньше 60 сек. после открытия/увеличения не засчитывается; убыток и комиссии учитываются.",
        ])

    market_by_id = {}
    selected_markets = []
    for market in snapshot["markets"]:
        config = market.get("config") or {}
        asset = str(config.get("baseAsset", "")).upper()
        if asset not in WATCH_ASSETS:
            continue
        market_by_id[str(market.get("id", ""))] = asset
        selected_markets.append(market)
    lines.extend(["", f"📈 <b>РЫНКИ · {len(selected_markets)} из списка</b>"])
    if not selected_markets:
        lines.append("Подходящие крипторынки не найдены.")
    for market in selected_markets:
        config, state, settings = market.get("config") or {}, market.get("state") or {}, market.get("settings") or {}
        asset = str(config.get("baseAsset", "")).upper()
        price = _fp9(state.get("indexPrice"))
        change = market.get("change") or {}
        initial = change.get("initialPrice")
        pct = None
        try:
            if initial and price is not None and float(initial) > 0:
                pct = (float(price) - float(initial)) / float(initial) * 100
        except (TypeError, ValueError):
            pct = None
        lev = settings.get("maxLeverageByAccount") or {}
        lev_text = ", ".join(
            f"{html.escape(str(k))}: {_fmt(_fp9(v), 1)}x"
            for k, v in lev.items()
        ) if isinstance(lev, dict) and lev else "н/д"
        status = "закрыт" if settings.get("isClosed") else ("пауза" if settings.get("isPaused") else "доступен")
        lines.append(
            f"• <b>{html.escape(asset)}</b> {_fmt(price, 6)} $"
            + (f" ({pct:+.2f}%/24ч)" if pct is not None else "")
            + f" · плечо {lev_text} · {status}"
        )

    lines.extend(["", f"🧭 <b>ОТКРЫТЫЕ ПОЗИЦИИ · {len(snapshot['positions'])}</b>"])
    if not snapshot["positions"]:
        lines.append("Открытых позиций нет.")
    for position in snapshot["positions"][:12]:
        asset = market_by_id.get(str(position.get("market")), "рынок")
        size = _fp9(position.get("size"))
        margin = _fp9(position.get("margin"))
        notional = _fp9(position.get("notional"))
        lines.append(
            f"• {html.escape(asset)} · {html.escape(str(position.get('direction', '—')).upper())}"
            f" · размер {_fmt(size, 6)} · номинал {_fmt(notional)} $"
            f" · маржа {_fmt(margin)} $"
        )

    lines.extend(["", f"🧾 <b>АКТИВНЫЕ ОРДЕРА · {len(snapshot['orders'])}</b>"])
    if not snapshot["orders"]:
        lines.append("Ожидающих ордеров нет.")
    for order in snapshot["orders"][:12]:
        asset = market_by_id.get(str(order.get("market")), "рынок")
        lines.append(
            f"• {html.escape(asset)} · {html.escape(str(order.get('type', '—')))}"
            f" · {html.escape(str(order.get('direction', '—')).upper())}"
            f" · статус {html.escape(str(order.get('status', '—')))}"
        )
    lines.extend(["", "Этот снимок получен запросами чтения; новые сделки обрабатывает отдельный Demo-модуль с защитными проверками."])
    return "\n".join(lines)


def build_demo_order_preview(account: dict, market: dict, direction: str,
                             reserve_usd: Decimal, leverage: Decimal,
                             stop_price: Decimal, take_price: Decimal) -> dict:
    """Validate a proposed order and return a preview only; never submits an order."""
    if str(account.get("type", "")).lower() != "demo" or str(account.get("status", "")).lower() != "active":
        raise UpscaleAPIError("Запрещено: выбранный счёт не является активным Demo.")
    allowlisted_id = os.getenv("UPSCALE_DEMO_ACCOUNT_ID", "").strip()
    if not allowlisted_id or str(account.get("accountId")) != allowlisted_id:
        raise UpscaleAPIError("Запрещено: задай точный UPSCALE_DEMO_ACCOUNT_ID для Demo-счёта.")
    if not account.get("apiTrading"):
        raise UpscaleAPIError("Запрещено: API Trading выключен на выбранном Demo.")
    if not account.get("accountId") or not market.get("id"):
        raise UpscaleAPIError("Не хватает accountId или marketId.")
    if direction not in ("long", "short"):
        raise UpscaleAPIError("Направление должно быть long или short.")
    if not reserve_usd.is_finite() or reserve_usd <= 0 or reserve_usd > Decimal("25"):
        raise UpscaleAPIError("Резерв для будущего теста должен быть > 0 и не больше 25 USD.")
    if not leverage.is_finite() or leverage < 1 or leverage > 2:
        raise UpscaleAPIError("Для первого теста разрешено только плечо от 1x до 2x.")
    if not stop_price.is_finite() or not take_price.is_finite() or stop_price <= 0 or take_price <= 0:
        raise UpscaleAPIError("Stop и Take должны быть положительными.")
    settings = market.get("settings") or {}
    if settings.get("isClosed") or settings.get("isPaused") or settings.get("isCloseOnly"):
        raise UpscaleAPIError("Рынок закрыт, на паузе или разрешает только закрытие.")
    base = str((market.get("config") or {}).get("baseAsset", "")).upper()
    if base not in WATCH_ASSETS:
        raise UpscaleAPIError("Этот актив не входит в разрешённый список.")
    price = _fp9((market.get("state") or {}).get("indexPrice"))
    if price is None or price <= 0:
        raise UpscaleAPIError("Нет корректной актуальной цены рынка.")
    if direction == "long" and not (stop_price < price < take_price):
        raise UpscaleAPIError("Для LONG требуется Stop < цена < Take.")
    if direction == "short" and not (take_price < price < stop_price):
        raise UpscaleAPIError("Для SHORT требуется Take < цена < Stop.")
    return {
        "accountId": str(account["accountId"]),
        "marketId": str(market["id"]),
        "asset": base,
        "direction": direction,
        "reserveUsd": str(reserve_usd),
        "leverage": str(leverage),
        "indexPrice": str(price),
        "stopPrice": str(stop_price),
        "takePrice": str(take_price),
        "execution": "DISABLED_PREVIEW_ONLY",
    }
