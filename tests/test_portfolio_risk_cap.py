from research.frequency_strategy_test import simulate_portfolio_cap


def test_portfolio_cap_skips_simultaneous_group_without_priority_bias():
    trades = [
        {"coin": "BTC", "direction": "LONG", "entry_time": 100, "exposure_end_time": 200, "r": 1.0},
        {"coin": "ETH", "direction": "SHORT", "entry_time": 100, "exposure_end_time": 200, "r": -1.0},
        {"coin": "SOL", "direction": "LONG", "entry_time": 100, "exposure_end_time": 200, "r": 1.0},
    ]
    accepted, skipped, peak = simulate_portfolio_cap(trades, 2)
    assert accepted == []
    assert skipped == 3
    assert peak == 0


def test_portfolio_cap_releases_positions_at_exposure_end():
    trades = [
        {"coin": "BTC", "direction": "LONG", "entry_time": 100, "exposure_end_time": 200, "r": 1.0},
        {"coin": "ETH", "direction": "SHORT", "entry_time": 200, "exposure_end_time": 300, "r": -1.0},
    ]
    accepted, skipped, peak = simulate_portfolio_cap(trades, 1)
    assert len(accepted) == 2
    assert skipped == 0
    assert peak == 1


def test_portfolio_cap_rejects_invalid_limit():
    try:
        simulate_portfolio_cap([], 0)
    except ValueError:
        pass
    else:
        raise AssertionError("zero position cap must be rejected")

def test_portfolio_cap_tracks_peak_after_a_position_is_reused():
    trades = [
        {"coin": "BTC", "direction": "LONG", "entry_time": 0, "exposure_end_time": 10, "r": 1.0},
        {"coin": "ETH", "direction": "SHORT", "entry_time": 0, "exposure_end_time": 10, "r": -1.0},
        {"coin": "SOL", "direction": "LONG", "entry_time": 0, "exposure_end_time": 10, "r": 1.0},
        {"coin": "XRP", "direction": "SHORT", "entry_time": 5, "exposure_end_time": 15, "r": -1.0},
        {"coin": "BNB", "direction": "LONG", "entry_time": 10, "exposure_end_time": 20, "r": 1.0},
    ]
    accepted, skipped, peak = simulate_portfolio_cap(trades, 2)
    assert len(accepted) == 2
    assert skipped == 3
    assert peak == 2
