import pytest

from risk_manager import calculate_position_plan, calculate_reward_targets


def test_long_spot_position_size_uses_account_risk_not_leverage():
    plan = calculate_position_plan(
        direction="LONG", market="spot", capital=10_000,
        risk_pct=1, entry=100, stop=95,
    )
    assert plan.risk_amount == pytest.approx(100)
    assert plan.quantity == pytest.approx(20)
    assert plan.notional == pytest.approx(2_000)
    assert plan.estimated_margin == pytest.approx(2_000)
    assert plan.max_loss_before_costs == pytest.approx(100)


def test_short_perpetual_position_size_and_margin():
    plan = calculate_position_plan(
        direction="SHORT", market="perpetual", capital=5_000,
        risk_pct=0.5, entry=200, stop=210, leverage=5,
    )
    assert plan.risk_amount == pytest.approx(25)
    assert plan.quantity == pytest.approx(2.5)
    assert plan.notional == pytest.approx(500)
    assert plan.estimated_margin == pytest.approx(100)


def test_leverage_does_not_increase_risk_based_quantity():
    one_x = calculate_position_plan(
        direction="LONG", market="perpetual", capital=1_000,
        risk_pct=1, entry=50, stop=48, leverage=1,
    )
    ten_x = calculate_position_plan(
        direction="LONG", market="perpetual", capital=1_000,
        risk_pct=1, entry=50, stop=48, leverage=10,
    )
    assert ten_x.quantity == pytest.approx(one_x.quantity)
    assert ten_x.risk_amount == pytest.approx(one_x.risk_amount)
    assert ten_x.estimated_margin == pytest.approx(one_x.estimated_margin / 10)


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(direction="SHORT", market="spot", capital=1000, risk_pct=1, entry=10, stop=11),
        dict(direction="LONG", market="spot", capital=1000, risk_pct=1, entry=10, stop=10),
        dict(direction="SHORT", market="perpetual", capital=1000, risk_pct=1, entry=10, stop=9),
        dict(direction="LONG", market="perpetual", capital=1000, risk_pct=0, entry=10, stop=9),
        dict(direction="LONG", market="perpetual", capital=1000, risk_pct=1, entry=10, stop=9, leverage=0),
    ],
)
def test_invalid_position_inputs_are_rejected(kwargs):
    with pytest.raises(ValueError):
        calculate_position_plan(**kwargs)



def test_numeric_strings_are_normalized():
    plan = calculate_position_plan(
        direction="long", market="spot", capital="1000",
        risk_pct="1", entry="10", stop="9",
    )
    assert plan.risk_amount == pytest.approx(10)
    assert plan.quantity == pytest.approx(10)


def test_non_finite_inputs_are_rejected():
    with pytest.raises(ValueError):
        calculate_position_plan(
            direction="LONG", market="spot", capital=1000,
            risk_pct=float("nan"), entry=10, stop=9,
        )



def test_overflowing_position_plan_is_rejected():
    with pytest.raises(ValueError):
        calculate_position_plan(
            direction="LONG", market="spot", capital=1e308,
            risk_pct=100, entry=1e308, stop=1,
        )



def test_reward_targets_long_are_calculated_from_original_stop_distance():
    assert calculate_reward_targets("LONG", 100, 95) == (105, 110, 115)


def test_reward_targets_short_are_calculated_from_original_stop_distance():
    assert calculate_reward_targets("SHORT", 100, 105) == (95, 90, 85)


@pytest.mark.parametrize(
    "direction,entry,stop",
    [("LONG", 100, 101), ("SHORT", 100, 99), ("SIDEWAYS", 100, 95), ("LONG", 0, 1)],
)
def test_reward_targets_reject_invalid_trade_geometry(direction, entry, stop):
    with pytest.raises(ValueError):
        calculate_reward_targets(direction, entry, stop)


def test_reward_targets_reject_invalid_multiples():
    with pytest.raises(ValueError):
        calculate_reward_targets("LONG", 100, 95, (1, 0, 3))
