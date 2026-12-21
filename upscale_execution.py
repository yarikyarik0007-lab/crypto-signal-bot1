"""Fail-closed Upscale Demo execution client.

Order placement is disabled unless UPSCALE_AUTO_TRADING_ENABLED=true and the exact
UPSCALE_DEMO_ACCOUNT_ID is configured. All numeric API values use Decimal/fp9.
"""
from __future__ import annotations

import os
import uuid
from decimal import Decimal, ROUND_DOWN, InvalidOperation

from upscale_readonly import BASE_URL, FP9, WATCH_ASSETS, UpscaleAPIError, _unwrap

RISK_FRACTION = Decimal("0.01")
MAX_LEVERAGE = Decimal("5")
MAX_POSITIONS = 2
INTERNAL_DAILY_DD = Decimal("0.02")
INTERNAL_TOTAL_DD = Decimal("0.05")
COST_BUFFER_RATE = Decimal("0.0015")
MIN_FREE_BALANCE_BUFFER = Decimal("0.10")


def from_fp9(raw) -> Decimal:
    if raw is None:
        raise UpscaleAPIError("Не хватает обязательного числового поля Upscale.")
    try:
        value = Decimal(str(raw)) / FP9
    except (InvalidOperation, TypeError, ValueError):
        raise UpscaleAPIError("Upscale вернул некорректное fp9-значение.") from None
    if not value.is_finite():
        raise UpscaleAPIError("Upscale вернул нечисловое значение.")
    return value


def to_fp9(value: Decimal) -> str:
    if not value.is_finite():
        raise UpscaleAPIError("Нельзя отправить нечисловое значение.")
    return str(int((value * FP9).to_integral_value(rounding=ROUND_DOWN)))


def _decimal(value, label):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise UpscaleAPIError(f"Некорректное значение: {label}.") from None
    if not result.is_finite():
        raise UpscaleAPIError(f"Некорректное значение: {label}.")
    return result


def assess_account_risk(account: dict, risk: dict, projected_loss: Decimal) -> dict:
    """Apply conservative internal limits and the exact limits returned by Upscale."""
    if account.get("type") != "demo" or account.get("status") != "active" or not account.get("apiTrading"):
        raise UpscaleAPIError("Торговля разрешена только на активном Demo с включённым API Trading.")
    if account.get("antifraudStatus") != "normal":
        raise UpscaleAPIError("Статус проверки Upscale не normal; новые входы заблокированы.")

    equity = from_fp9(risk.get("currentEquity"))
    day_start = from_fp9(risk.get("dayStartEquity"))
    initial = from_fp9(account.get("initialAccountBalance"))
    if min(equity, day_start, initial) <= 0 or projected_loss <= 0:
        raise UpscaleAPIError("Снимок Equity или начальный баланс некорректен.")

    daily_raw = account.get("maxDailyDrawdown")
    daily_limit_pct = _decimal(daily_raw, "maxDailyDrawdown") if daily_raw is not None else Decimal("0")
    total_raw = account.get("maxTotalDrawdown")
    trailing_raw = account.get("maxTrailingTotalDrawdown")
    total_limit_pct = _decimal(total_raw, "maxTotalDrawdown") if total_raw is not None else Decimal("0")
    trailing_limit_pct = _decimal(trailing_raw, "maxTrailingTotalDrawdown") if trailing_raw is not None else Decimal("0")
    if total_limit_pct <= 0 and trailing_limit_pct <= 0:
        raise UpscaleAPIError("Не удалось определить официальный общий лимит просадки этой фазы.")

    internal_daily = day_start * INTERNAL_DAILY_DD
    official_daily = day_start * daily_limit_pct / 100 if daily_limit_pct > 0 else internal_daily
    daily_cap = min(official_daily * Decimal("0.50"), internal_daily)
    daily_used = max(Decimal("0"), day_start - equity)
    if daily_used + projected_loss > daily_cap:
        raise UpscaleAPIError("Вход заблокирован: исчерпан внутренний дневной лимит риска.")

    drawdown_base_raw = account.get("drawdownBase")
    if total_limit_pct > 0:
        total_base = from_fp9(drawdown_base_raw) if drawdown_base_raw is not None else initial
        total_used = max(Decimal("0"), total_base - equity)
        total_cap = total_base * total_limit_pct / 100
        stop_level = account.get("maxDrawdownStop")
        if stop_level is not None:
            total_cap = min(total_cap, total_base - from_fp9(stop_level))
    else:
        max_equity = from_fp9(risk.get("maxEquity"))
        total_used = max(Decimal("0"), max_equity - equity)
        total_cap = max_equity * trailing_limit_pct / 100
        stop_level = account.get("maxDrawdownStop")
        if stop_level is not None:
            total_cap = min(total_cap, max_equity - from_fp9(stop_level))
    total_cap = min(total_cap * Decimal("0.50"), initial * INTERNAL_TOTAL_DD)
    if total_used + projected_loss > total_cap:
        raise UpscaleAPIError("Вход заблокирован: недостаточный запас до общей просадки.")

    consistency_applies = bool(risk.get("consistencyRuleApplies"))
    consistency_met = risk.get("consistencyRuleMet")
    return {
        "equity": equity,
        "daily_headroom": daily_cap - daily_used,
        "total_headroom": total_cap - total_used,
        "consistency_applies": consistency_applies,
        "consistency_met": consistency_met,
    }


def calculate_existing_stop_risk(positions: list, orders: list, cost_rate: Decimal) -> Decimal:
    """Sum worst-case loss to verified active stops; block if any open position lacks one."""
    total = Decimal("0")
    for position in positions:
        if position.get("status") != "opened":
            continue
        position_id = str(position.get("idx") or "")
        if not position_id:
            raise UpscaleAPIError("У открытой позиции нет ID; новые входы заблокированы.")
        stop_order = next((order for order in orders
                           if order.get("type") == "stop"
                           and order.get("status") == "active"
                           and str(order.get("positionId") or "") == position_id), None)
        if stop_order is None:
            raise UpscaleAPIError("У открытой позиции не найден активный Stop Loss; новые входы заблокированы.")
        size = from_fp9(position.get("size"))
        notional = from_fp9(position.get("notional"))
        entry = notional / size if size > 0 else Decimal("0")
        stop = from_fp9(stop_order.get("triggerPrice"))
        if size <= 0 or entry <= 0 or stop <= 0:
            raise UpscaleAPIError("Не удалось проверить риск существующей позиции.")
        total += size * abs(entry - stop) + notional * cost_rate
    return total


def build_order_plan(account: dict, risk: dict, market: dict, signal: dict,
                     positions: list, orders: list) -> dict:
    """Create a risk-sized market order payload; no network writes occur here."""
    if str(account.get("type", "")).lower() != "demo":
        raise UpscaleAPIError("Реальный счёт запрещён.")
    allowlisted = os.getenv("UPSCALE_DEMO_ACCOUNT_ID", "").strip()
    if not allowlisted or str(account.get("accountId")) != allowlisted:
        raise UpscaleAPIError("Точный UPSCALE_DEMO_ACCOUNT_ID не совпадает; вход запрещён.")
    if account.get("status") != "active" or not account.get("apiTrading"):
        raise UpscaleAPIError("Demo неактивен или API Trading выключен.")
    if account.get("currentPhase") not in ("active_evaluation", "active_verification", "funded"):
        raise UpscaleAPIError("Фаза аккаунта не допускает новые сделки.")
    active_entries = [o for o in orders if o.get("status") == "active"
                      and o.get("type") in ("market", "limit", "stop_market", "stop_limit")]
    if len(positions) + len(active_entries) >= MAX_POSITIONS:
        raise UpscaleAPIError("Достигнут лимит двух одновременных позиций/входящих ордеров.")
    if any(str(p.get("market")) == str(market.get("id")) for p in positions):
        raise UpscaleAPIError("По этой монете уже есть открытая позиция.")
    if any(str(o.get("market")) == str(market.get("id")) and o.get("type") in ("market", "limit", "stop_market", "stop_limit") for o in orders):
        raise UpscaleAPIError("По этой монете уже есть активный входящий ордер.")

    config = market.get("config") or {}
    settings = market.get("settings") or {}
    asset = str(config.get("baseAsset", "")).upper()
    if asset not in WATCH_ASSETS:
        raise UpscaleAPIError("Актив не входит в разрешённый список.")
    if str(config.get("category", "")).lower() != "crypto" or str(account.get("availableMarkets", "")).lower() not in ("crypto", "all"):
        raise UpscaleAPIError("Категория рынка не разрешена для этого аккаунта.")
    if settings.get("isClosed") or settings.get("isPaused") or settings.get("isCloseOnly"):
        raise UpscaleAPIError("Рынок закрыт, приостановлен или разрешает только закрытие.")

    direction = str(signal.get("direction", "")).upper()
    if direction not in ("LONG", "SHORT"):
        raise UpscaleAPIError("Направление сигнала не распознано.")
    entry = _decimal(signal.get("entry_price"), "entry")
    stop = _decimal(signal.get("sl_price"), "stop")
    take = _decimal(signal.get("tp_price"), "take")
    price = from_fp9((market.get("state") or {}).get("indexPrice"))
    if min(entry, stop, take, price) <= 0:
        raise UpscaleAPIError("Цена входа/стопа/тейка должна быть положительной.")
    # Do not chase: current exchange index must remain within 0.15% of signal entry.
    if abs(price - entry) / entry > Decimal("0.0015"):
        raise UpscaleAPIError("Цена ушла от сигнала более чем на 0,15%; вход пропущен.")
    if direction == "LONG" and not stop < price < take:
        raise UpscaleAPIError("Для LONG требуется Stop < цена < Take.")
    if direction == "SHORT" and not take < price < stop:
        raise UpscaleAPIError("Для SHORT требуется Take < цена < Stop.")

    leverage_map = settings.get("maxLeverageByAccount") or {}
    account_type = str(account.get("type", "")).lower()
    account_leverage_raw = leverage_map.get(account_type) if isinstance(leverage_map, dict) else None
    if account_leverage_raw is not None:
        account_leverage = from_fp9(account_leverage_raw)
    elif isinstance(leverage_map, dict) and leverage_map:
        # Some Upscale market snapshots expose account-type enum keys ("0", "1", "2")
        # instead of the documented string key ("demo"). Until the enum mapping is
        # exposed, use the LOWEST valid cap across every account type. This is
        # conservative for Demo and can never grant more leverage than any category.
        limits = [from_fp9(value) for value in leverage_map.values()]
        positive_limits = [value for value in limits if value > 0]
        if len(positive_limits) != len(limits) or not positive_limits:
            raise UpscaleAPIError("Upscale вернул некорректные лимиты плеча; вход заблокирован.")
        account_leverage = min(positive_limits)
    else:
        raise UpscaleAPIError("Upscale не вернул лимит плеча; вход заблокирован.")
    leverage = min(MAX_LEVERAGE, account_leverage)
    if leverage < 1:
        raise UpscaleAPIError("Рынок не поддерживает плечо от 1x.")
    if not signal.get("signal_id"):
        raise UpscaleAPIError("Нет стабильного ID сигнала для защиты от повторного ордера.")

    equity = from_fp9((risk or {}).get("currentEquity"))
    risk_budget = equity * RISK_FRACTION
    distance = abs(price - stop)
    # Reserve 0.15% of entry notional for round-trip costs/slippage, on top of stop distance.
    fee_rate = from_fp9(settings.get("fee"))
    spread_limit = from_fp9(settings.get("spreadLimit"))
    cost_rate = max(COST_BUFFER_RATE, fee_rate * Decimal("2") + (spread_limit or Decimal("0")))
    min_stop_ratio = from_fp9(settings.get("minStopTriggerDistanceRatio"))
    if distance / price < min_stop_ratio:
        raise UpscaleAPIError("Стоп ближе минимальной дистанции Upscale; вход запрещён, чтобы риск не вырос после коррекции биржей.")
    per_unit_risk = distance + price * cost_rate
    quantity = risk_budget / per_unit_risk
    notional = quantity * price
    margin = notional / leverage
    reserve_cost_rate = max(Decimal("0.001"), fee_rate + (spread_limit or Decimal("0")) + Decimal("0.001"))
    reserve = margin + notional * reserve_cost_rate
    free_balance = from_fp9((risk or {}).get("freeBalance")) if risk.get("freeBalance") is not None else None
    if free_balance is not None and reserve > free_balance * (Decimal("1") - MIN_FREE_BALANCE_BUFFER):
        raise UpscaleAPIError("Недостаточно свободного баланса с резервом 10%.")
    projected_loss = quantity * distance + quantity * price * cost_rate
    existing_open_risk = calculate_existing_stop_risk(positions, orders, cost_rate)
    risk_check = assess_account_risk(account, risk, projected_loss + existing_open_risk)
    if projected_loss > risk_budget:
        raise UpscaleAPIError("Расчётный риск превышает 1% Equity.")

    side_cap_raw = settings.get("maxOpenNotionalLong" if direction == "LONG" else "maxOpenNotionalShort")
    side_cap = from_fp9(side_cap_raw) if side_cap_raw is not None else Decimal("0")
    if side_cap > 0 and notional > side_cap:
        raise UpscaleAPIError("Размер позиции превышает лимит открытого номинала рынка.")
    if market.get("schedule") and market["schedule"].get("inPause"):
        raise UpscaleAPIError("Рынок сейчас на плановой паузе.")
    state = market.get("state") or {}
    current_spread = from_fp9(state.get("vpiSpread"))
    max_spread = from_fp9(settings.get("maxPriceSpread"))
    if max_spread > 0 and current_spread > max_spread:
        raise UpscaleAPIError("Текущий спред выше разрешённого лимита рынка.")
    block_timestamp = state.get("blockTimestamp")
    import time
    if not block_timestamp or abs(time.time() * 1000 - float(block_timestamp)) > 30_000:
        raise UpscaleAPIError("Котировка Upscale устарела; вход пропущен.")

    return {
        "accountId": str(account["accountId"]),
        "marketId": str(market["id"]),
        "type": "market",
        "direction": direction.lower(),
        "amount": to_fp9(reserve),
        "sizeMode": "base",
        "baseSize": to_fp9(quantity),
        "leverage": to_fp9(leverage),
        "stopTriggerPrice": to_fp9(stop),
        "takeTriggerPrice": to_fp9(take),
        "asset": asset,
        "entryPrice": str(price),
        "stopPrice": str(stop),
        "takePrice": str(take),
        "quantity": str(quantity),
        "notional": str(notional),
        "margin": str(margin),
        "reserve": str(reserve),
        "riskUsd": str(projected_loss),
        "existingOpenRiskUsd": str(existing_open_risk),
        "aggregateRiskUsd": str(projected_loss + existing_open_risk),
        "riskPct": str(projected_loss / equity * 100),
        "leverageValue": str(leverage),
        "riskCheck": risk_check,
        "idempotencyKey": str(uuid.uuid5(uuid.NAMESPACE_URL, f"upscale-demo-signal:{signal['signal_id']}")),
    }


async def _api(session, api_key, method, path, body=None, idempotency_key=None):
    headers = {"Accept": "application/json", "Authorization": f"Bearer {api_key}"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if idempotency_key:
        headers["x-idempotency-key"] = idempotency_key
    async with session.request(method, f"{BASE_URL}{path}", json=body, headers=headers) as response:
        payload = None if response.status == 204 else await response.json(content_type=None)
        if response.status < 200 or response.status >= 300:
            code = payload.get("error", "request_failed") if isinstance(payload, dict) else "request_failed"
            raise UpscaleAPIError(f"Upscale {method} отклонён ({response.status}: {str(code)[:80]}).")
        return _unwrap(payload)


async def execute_demo_signal(session, api_key: str, account: dict, risk: dict,
                              market: dict, signal: dict, positions: list, orders: list) -> dict:
    """Submit one protected Demo entry only when explicitly enabled in environment."""
    if os.getenv("UPSCALE_AUTO_TRADING_ENABLED", "").lower() not in ("1", "true", "yes"):
        raise UpscaleAPIError("Автоисполнение выключено: UPSCALE_AUTO_TRADING_ENABLED не включён.")
    if not api_key or not api_key.startswith("usk_"):
        raise UpscaleAPIError("Нет корректного UPSCALE_API_KEY.")
    plan = build_order_plan(account, risk, market, signal, positions, orders)
    payload = {key: plan[key] for key in (
        "accountId", "marketId", "type", "direction", "amount", "sizeMode",
        "baseSize", "leverage", "stopTriggerPrice", "takeTriggerPrice"
    )}
    order = await _api(session, api_key, "POST", "/orders", payload, plan["idempotencyKey"])
    if not isinstance(order, dict) or order.get("status") in ("canceled_by_error", "canceled", "canceled_by_update"):
        raise UpscaleAPIError("Upscale не принял входящий ордер.")
    if order.get("status") not in ("executed", "active"):
        raise UpscaleAPIError("Upscale вернул неподтверждённый статус входящего ордера; исполнение не засчитано.")

    account_id = str(account["accountId"])
    import asyncio
    positions, active_orders = await asyncio.gather(
        _api(session, api_key, "GET", "/positions/" + account_id + "/active"),
        _api(session, api_key, "GET", "/orders/" + account_id + "/active"),
    )
    if not isinstance(positions, list) or not isinstance(active_orders, list):
        raise UpscaleAPIError("Не удалось сверить открытые позиции и защитные ордера.")

    order_id = str(order.get("id") or "")
    if order.get("status") == "executed":
        position = next((p for p in positions
                         if str(p.get("market")) == str(market["id"])
                         and str(p.get("direction", "")).lower() == payload["direction"]
                         and p.get("status") == "opened"), None)
        if position is None:
            raise UpscaleAPIError("Вход исполнен, но позиция не найдена при контрольном чтении.")
        position_id = str(position.get("idx") or "")
        children = [o for o in active_orders
                    if str(o.get("positionId") or "") == position_id
                    or (order_id and str(o.get("parentOrderId") or "") == order_id)]
        has_stop = any(o.get("type") == "stop" and o.get("status") == "active" for o in children)
        has_take = any(o.get("type") == "take" and o.get("status") == "active" for o in children)
        if not (has_stop and has_take):
            try:
                await _api(session, api_key, "POST", "/orders", {
                    "accountId": account_id,
                    "marketId": str(market["id"]),
                    "type": "take",
                    "direction": payload["direction"],
                    "positionId": position_id,
                    "amount": str(position["size"]),
                    "triggerPrice": "0",
                }, str(uuid.uuid5(uuid.NAMESPACE_URL, "upscale-demo-emergency-close:" + (order_id or position_id))))
            except Exception as close_error:
                raise UpscaleAPIError(
                    "КРИТИЧНО: не подтверждены SL/TP, аварийное закрытие также не подтверждено. "
                    "Немедленно проверь позицию в Upscale: " + str(close_error)[:120]
                ) from None
            raise UpscaleAPIError("Не подтверждены оба защитных ордера; отправлено аварийное закрытие позиции.")
    elif order.get("status") == "active":
        # A pending entry must retain both attached protection prices. If not,
        # cancel it immediately rather than leave an unprotected future fill.
        pending = next((o for o in active_orders if order_id and str(o.get("id") or "") == order_id), None)
        stop_raw = (pending or order).get("stopTriggerPrice")
        take_raw = (pending or order).get("takeTriggerPrice")
        try:
            protected = from_fp9(stop_raw) > 0 and from_fp9(take_raw) > 0
        except UpscaleAPIError:
            protected = False
        if not protected:
            if not order_id:
                raise UpscaleAPIError(
                    "КРИТИЧНО: ожидающая заявка без подтверждённых SL/TP и без ID для отмены. "
                    "Немедленно проверь активные ордера в Upscale."
                )
            try:
                await _api(session, api_key, "DELETE", "/orders/" + order_id)
            except Exception as cancel_error:
                raise UpscaleAPIError(
                    "КРИТИЧНО: SL/TP ожидающей заявки не подтверждены, отмена не подтверждена. "
                    "Немедленно проверь ордер в Upscale: " + str(cancel_error)[:120]
                ) from None
            raise UpscaleAPIError("SL/TP ожидающей заявки не подтверждены; заявка отменена.")
    return {
        "order": order,
        "plan": plan,
        "positions": positions,
        "activeOrders": active_orders,
        "protectionVerified": True,
    }
