"""Read-only Upscale Public API helpers.

This module deliberately exposes GET-only account inspection. It has no order
creation, cancellation, position closing, or other write endpoint.
"""
from decimal import Decimal, InvalidOperation
import asyncio
import html

import aiohttp


BASE_URL = "https://api.upscale.trade"
FP9 = Decimal("1000000000")


class UpscaleAPIError(RuntimeError):
    """Sanitized API error; never contains request headers or credentials."""


def _fp9_usd(value) -> str:
    try:
        amount = Decimal(str(value)) / FP9
    except (InvalidOperation, TypeError, ValueError):
        return "н/д"
    return f"{amount:,.2f} $"


async def fetch_demo_accounts(session: aiohttp.ClientSession, api_key: str) -> list[dict]:
    """Fetch active demo accounts only; performs exactly one GET request."""
    if not api_key or not api_key.startswith("usk_"):
        raise UpscaleAPIError("Ключ отсутствует или имеет неверный формат (ожидается usk_…).")

    url = f"{BASE_URL}/accounts/with-risk-status"
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with session.get(
            url,
            headers={"Accept": "application/json", "Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        ) as response:
            try:
                payload = await response.json(content_type=None)
            except Exception:
                payload = {}

            if response.status == 401:
                raise UpscaleAPIError("Upscale отклонил API-ключ (401). Проверь ключ в Render.")
            if response.status == 403:
                raise UpscaleAPIError("Upscale запретил чтение аккаунтов (403). Проверь доступ API.")
            if response.status == 429:
                raise UpscaleAPIError("Лимит запросов Upscale (429). Повтори проверку позже.")
            if response.status >= 500:
                raise UpscaleAPIError(f"Upscale временно недоступен ({response.status}).")
            if response.status < 200 or response.status >= 300:
                error_code = payload.get("error") if isinstance(payload, dict) else None
                safe_code = str(error_code or "request_failed")[:80]
                raise UpscaleAPIError(f"Ошибка Upscale {response.status}: {safe_code}.")
    except asyncio.TimeoutError:
        raise UpscaleAPIError("Тайм-аут соединения с Upscale.") from None
    except aiohttp.ClientError:
        raise UpscaleAPIError("Не удалось соединиться с api.upscale.trade.") from None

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
        api_enabled = bool(account.get("apiTrading"))
        lines.extend([
            "",
            f"<b>Demo #{index}</b> · <code>{html.escape(masked_id)}</code>",
            f"Статус: {html.escape(str(account.get('status', 'н/д')))}",
            f"API Trading: {'включён' if api_enabled else 'выключен'}",
        ])
        if risk:
            lines.extend([
                f"Баланс: <b>{_fp9_usd(risk.get('currentBalance'))}</b>",
                f"Equity: <b>{_fp9_usd(risk.get('currentEquity'))}</b>",
            ])
        else:
            lines.append("Баланс: нет доступа к снимку риска для этого аккаунта.")
        phase = account.get("currentPhase")
        if phase:
            lines.append(f"Фаза: {html.escape(str(phase))}")

    lines.extend(["", "Открытых ордеров не создавал. Проверка только на чтение."])
    return "\n".join(lines)
