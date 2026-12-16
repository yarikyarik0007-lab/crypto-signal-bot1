import math

from scoring import SCORE_WEIGHTS, daily_risk_snapshot, score_at_index, score_coin


def make_candles(count=400, trend=True):
    candles = []
    price = 100.0
    for i in range(count):
        if trend:
            price += 0.03
        candle = {
            "t": i * 900_000,
            "o": price - 0.01,
            "h": price + 0.08,
            "l": price - 0.08,
            "c": price,
            "v": 200.0 if i == count - 1 else 100.0,
        }
        candles.append(candle)
    return candles


def test_weights_sum_to_100():
    assert sum(SCORE_WEIGHTS.values()) == 100


def test_short_history_returns_safe_none():
    result = score_coin(make_candles(50))
    assert result["score"] == 0
    assert result["status"] == "NONE"
    assert result["direction"] is None
    assert len(result["items"]) == 7


def test_flat_market_has_no_trend_and_no_score():
    result = score_coin(make_candles(400, trend=False))
    assert result["status"] == "NONE"
    assert result["score"] == 0
    assert result["direction"] is None


def test_score_is_bounded_and_contains_all_conditions():
    result = score_coin(make_candles(400))
    assert 0 <= result["score"] <= 100
    assert result["status"] in {"NONE", "WATCH", "INTEREST_ZONE", "WAIT"}
    assert result["direction"] in {"LONG", "SHORT", None}
    assert len(result["items"]) == 7
    assert all(0 <= item["points"] <= 25 for item in result["items"])


def test_future_suffix_does_not_change_historical_score():
    candles = make_candles(420)
    cutoff = 399
    expected = score_at_index(candles, cutoff)
    # Изменяем все свечи после точки оценки: исторический балл обязан совпасть.
    for candle in candles[cutoff + 1:]:
        candle["o"] = 1_000_000.0
        candle["h"] = 1_000_001.0
        candle["l"] = 999_999.0
        candle["c"] = 1_000_000.5
        candle["v"] = 1_000_000.0
    assert score_at_index(candles, cutoff) == expected


def test_score_at_index_uses_only_available_prefix():
    candles = make_candles(420)
    result = score_at_index(candles, 399)
    assert result == score_coin(candles[:400])
    assert score_at_index(candles, -1)["status"] == "NONE"
    assert score_at_index(candles, len(candles))["status"] == "NONE"


def test_malformed_candle_data_fails_closed():
    candles = make_candles(400)
    candles[-1]["c"] = math.nan
    result = score_coin(candles)
    assert result["score"] == 0
    assert result["status"] == "NONE"



def test_daily_risk_guard_locks_at_daily_loss_limit():
    assert daily_risk_snapshot(-3.57, 0)["locked"] is True
    assert daily_risk_snapshot(-2.0, 1)["locked"] is True
    assert daily_risk_snapshot(-2.99, 0)["locked"] is False


def test_daily_risk_guard_fails_closed_on_missing_or_invalid_data():
    assert daily_risk_snapshot(None, 0)["locked"] is True
    assert daily_risk_snapshot(float("nan"), 0)["locked"] is True
    assert daily_risk_snapshot(-1.0, None)["locked"] is True


def test_daily_risk_guard_reports_adjusted_exposure():
    state = daily_risk_snapshot(-1.25, 1)
    assert state["day_r"] == -1.25
    assert state["active_count"] == 1
    assert state["risk_adjusted_r"] == -2.25
    assert state["locked"] is False
