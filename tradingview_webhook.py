"""Authenticated, observation-only TradingView webhook receiver.

Incoming alerts are stored for diagnostics. This module deliberately has no
exchange or order-execution integration.
"""
from __future__ import annotations

import hmac
import logging
import math
import re

from aiohttp import web


ALLOWED_COINS = {
    "BTC", "ETH", "SOL", "XRP", "BNB", "DOGE",
    "ADA", "AVAX", "LINK", "SUI", "ZEC",
}
ALLOWED_INTERVAL = "15"
EXPECTED_SOURCE = "CRYPTO_DESK_ZONES"
EXPECTED_EVENT = "ENTRY_LEVEL_CROSS"
TICKER_RE = re.compile(r"^BINGX:([A-Z0-9]{2,12})USDT\.P$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{24,128}$")


class InvalidWebhook(ValueError):
    pass


class UnauthorizedWebhook(PermissionError):
    pass


def _positive_number(payload: dict, key: str) -> float:
    try:
        value = float(payload[key])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise InvalidWebhook(f"invalid_{key}") from None
    if not math.isfinite(value) or value <= 0:
        raise InvalidWebhook(f"invalid_{key}")
    return value


def validate_tradingview_alert(payload: object, expected_token: str) -> dict:
    """Validate and normalize one closed-bar CRYPTO DESK ZONES alert."""
    if not expected_token or not TOKEN_RE.fullmatch(expected_token):
        raise InvalidWebhook("webhook_not_configured")
    if not isinstance(payload, dict):
        raise InvalidWebhook("json_object_required")

    supplied_token = payload.get("token")
    if not isinstance(supplied_token, str) or not hmac.compare_digest(
        supplied_token, expected_token
    ):
        raise UnauthorizedWebhook("invalid_token")

    if payload.get("source") != EXPECTED_SOURCE:
        raise InvalidWebhook("invalid_source")
    if payload.get("event") != EXPECTED_EVENT:
        raise InvalidWebhook("unsupported_event")

    ticker = payload.get("ticker")
    if not isinstance(ticker, str):
        raise InvalidWebhook("invalid_ticker")
    match = TICKER_RE.fullmatch(ticker)
    if not match or match.group(1) not in ALLOWED_COINS:
        raise InvalidWebhook("unsupported_market")

    interval = str(payload.get("interval", ""))
    if interval != ALLOWED_INTERVAL:
        raise InvalidWebhook("unsupported_timeframe")

    direction = payload.get("direction")
    if direction not in {"LONG", "SHORT"}:
        raise InvalidWebhook("invalid_direction")

    price = _positive_number(payload, "price")
    entry = _positive_number(payload, "entry")
    stop = _positive_number(payload, "stop")
    take = _positive_number(payload, "take")

    if direction == "LONG" and not stop < entry < take:
        raise InvalidWebhook("invalid_long_levels")
    if direction == "SHORT" and not take < entry < stop:
        raise InvalidWebhook("invalid_short_levels")

    try:
        bar_time_ms = int(payload["bar_time_ms"])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise InvalidWebhook("invalid_bar_time") from None
    if bar_time_ms <= 0:
        raise InvalidWebhook("invalid_bar_time")

    return {
        "ticker": ticker,
        "coin": match.group(1),
        "direction": direction,
        "event": EXPECTED_EVENT,
        "timeframe": interval,
        "price": price,
        "entry": entry,
        "stop": stop,
        "take": take,
        "bar_time_ms": bar_time_ms,
    }


async def tradingview_webhook_health(request: web.Request) -> web.Response:
    ready = bool(
        request.app.get("tv_webhook_token")
        and request.app.get("tv_schema_ready")
        and request.app.get("db_pool") is not None
    )
    return web.json_response(
        {"status": "ready" if ready else "not_configured"},
        status=200 if ready else 503,
    )


async def handle_tradingview_webhook(request: web.Request) -> web.Response:
    """Accept an authenticated alert for storage only; never place an order."""
    token = request.app.get("tv_webhook_token", "")
    pool = request.app.get("db_pool")
    if not token or not request.app.get("tv_schema_ready") or pool is None:
        return web.json_response({"error": "webhook_not_configured"}, status=503)

    if request.content_length is not None and request.content_length > 4096:
        return web.json_response({"error": "payload_too_large"}, status=413)
    if request.content_type != "application/json":
        return web.json_response({"error": "application_json_required"}, status=415)

    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "invalid_json"}, status=400)

    try:
        alert = validate_tradingview_alert(payload, token)
    except UnauthorizedWebhook:
        return web.json_response({"error": "unauthorized"}, status=401)
    except InvalidWebhook as exc:
        return web.json_response({"error": str(exc)}, status=400)

    try:
        result = await pool.execute(
            """
            INSERT INTO tradingview_alerts
                (ticker, coin, direction, event, timeframe, price, entry,
                 stop, take, bar_time_ms, received_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, NOW())
            ON CONFLICT (ticker, timeframe, event, bar_time_ms) DO NOTHING
            """,
            alert["ticker"], alert["coin"], alert["direction"], alert["event"],
            alert["timeframe"], str(alert["price"]), str(alert["entry"]),
            str(alert["stop"]), str(alert["take"]), alert["bar_time_ms"],
        )
    except Exception:
        logging.exception("Could not persist validated TradingView alert")
        return web.json_response({"error": "storage_unavailable"}, status=503)

    inserted = str(result).endswith(" 1")
    logging.info(
        "TradingView alert received: ticker=%s direction=%s timeframe=%s inserted=%s",
        alert["ticker"], alert["direction"], alert["timeframe"], inserted,
    )
    return web.json_response(
        {"status": "accepted", "stored": inserted, "execution": "disabled"},
        status=202,
    )
