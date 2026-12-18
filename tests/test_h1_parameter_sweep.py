from research_h1_parameter_sweep import build_grid, _pf


def test_h1_sweep_grid_is_predeclared_and_bounded():
    configs = build_grid()
    assert len(configs) == 54
    assert len({cfg["name"] for cfg in configs}) == 54
    assert {cfg["direction"] for cfg in configs} == {"LONG", "SHORT"}
    assert {cfg["adx_min"] for cfg in configs} == {15.0, 18.0, 22.0}
    assert {cfg["stop_atr"] for cfg in configs} == {1.75, 2.25, 2.75}
    assert {cfg["take_r"] for cfg in configs} == {3.0}


def test_h1_sweep_uses_frozen_execution_controls():
    for cfg in build_grid():
        assert cfg["entry_ttl_bars"] == 2
        assert cfg["cooldown_bars"] == 16
        assert cfg["fee_rate_round_trip"] == 0.0012


def test_profit_factor_gate_handles_missing_and_infinity():
    assert _pf({"profit_factor": 1.25}) == 1.25
    assert _pf({"profit_factor": "infinity"}) == 99.0
    assert _pf({"profit_factor": None}) == 0.0
