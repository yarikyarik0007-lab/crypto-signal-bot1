"""Research-only frequency/quality backtest. Never imported by production bot."""
import asyncio
import csv
import json
import os
import sys
import bisect
import random
import logging
import math
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import aiohttp
import bot

_EXCLUDED_COINS = {coin.strip().upper() for coin in os.getenv("BT_EXCLUDE_COINS", "").split(",") if coin.strip()}
COINS = [coin for coin in list(bot.COINS) if coin.upper() not in _EXCLUDED_COINS]
if not COINS:
    raise RuntimeError("BT_EXCLUDE_COINS removed every coin from the research universe")
BASE_TARGET = int(os.getenv("BT_CANDLES", "4000"))
# Use 20,000 1h candles (~2.3 years) to cover more market regimes and
# align the 1h calendar span with 5,000 4h candles. This applies only to
# the isolated research harness; production history and bot settings are untouched.
TARGETS = {
    "1h": int(os.getenv("BT_CANDLES_1H", "20000")),
    "2h": int(os.getenv("BT_CANDLES_2H", str(BASE_TARGET))),
    "4h": int(os.getenv("BT_CANDLES_4H", str(BASE_TARGET))),
}
TRAIN_FRACTION = 0.70
OUT = Path(os.getenv("BT_OUT_DIR", "frequency-results"))
OUT.mkdir(exist_ok=True)

CONFIGS = [
    {"name": "A_4h_current_short_only", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short"},
    {"name": "A2_4h_long_only", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long"},
    {"name": "A3_4h_both_trend_aligned", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "trend_both"},
    {"name": "A4_4h_both_moderate", "interval": "4h", "margin": 0.003, "volume": 0.8,
     "tol": 0.008, "window": 12, "mode": "trend_both"},
    # Predeclared 4h BTC-regime checks: test whether market alignment avoids the latest SHORT regime failure.
    {"name": "G1_4h_short_confirmed_by_btc4h", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_market_htf", "market_htf": "4h"},
    {"name": "G2_4h_short_local_and_btc4h", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_dual_market_htf", "market_htf": "4h"},
    {"name": "G3_4h_long_confirmed_by_btc4h", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_market_htf", "market_htf": "4h"},
    {"name": "G4_4h_long_local_and_btc4h", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_dual_market_htf", "market_htf": "4h"},
    # Predeclared exit-sensitivity tests: use next-bar open for time exits, not the signal bar close.
    {"name": "H1_4h_short_time_stop_6", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short", "max_hold_bars": 6},
    {"name": "H2_4h_short_time_stop_12", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short", "max_hold_bars": 12},
    {"name": "H3_4h_short_dual_btc_time_stop_6", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_dual_market_htf", "market_htf": "4h", "max_hold_bars": 6},
    {"name": "H4_4h_long_dual_btc_time_stop_6", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_dual_market_htf", "market_htf": "4h", "max_hold_bars": 6},
    # Predeclared cross-direction regime family: allow LONG and SHORT only when local 4h and BTC 4h agree.
    {"name": "I1_4h_both_directions_dual_btc", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "trend_both_dual_market_htf", "market_htf": "4h"},
    {"name": "I2_4h_both_directions_dual_btc_time_stop_6", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "trend_both_dual_market_htf", "market_htf": "4h", "max_hold_bars": 6},
    {"name": "I3_4h_both_directions_dual_btc_time_stop_12", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "trend_both_dual_market_htf", "market_htf": "4h", "max_hold_bars": 12},
    # Predeclared regime-invalidation exits: decide at candle close, fill at next candle open.
    {"name": "J1_4h_short_btc_regime_flip_exit", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_market_htf", "market_htf": "4h",
     "exit_on_market_regime_flip": True},
    {"name": "J2_4h_short_dual_regime_flip_exit", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_dual_market_htf", "market_htf": "4h",
     "exit_on_local_regime_flip": True, "exit_on_market_regime_flip": True},
    {"name": "J3_4h_long_dual_regime_flip_exit", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_dual_market_htf", "market_htf": "4h",
     "exit_on_local_regime_flip": True, "exit_on_market_regime_flip": True},
    {"name": "J4_4h_both_dual_regime_flip_exit", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "trend_both_dual_market_htf", "market_htf": "4h",
     "exit_on_local_regime_flip": True, "exit_on_market_regime_flip": True},
    # Predeclared breakeven sensitivity. Activation is based on candle CLOSE and applies
    # from the next candle, avoiding optimistic intrabar ordering assumptions.
    {"name": "K1_4h_short_breakeven_after_1R", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short", "breakeven_after_R": 1.0},
    {"name": "K2_4h_short_breakeven_after_0_75R", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short", "breakeven_after_R": 0.75},
    {"name": "K3_2h_long_rr_2_5_breakeven_after_1R", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_htf", "htf": "4h", "rr_target": 2.5,
     "breakeven_after_R": 1.0},
    {"name": "K4_2h_long_rr_2_5_breakeven_after_0_75R", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_htf", "htf": "4h", "rr_target": 2.5,
     "breakeven_after_R": 0.75},
    {"name": "B_1h_current_short_only", "interval": "1h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short"},
    {"name": "B1_1h_long_only", "interval": "1h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long"},
    {"name": "B2_2h_current_short_only", "interval": "2h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short"},
    {"name": "B3_2h_long_only", "interval": "2h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long"},
    {"name": "C2_2h_balanced_both_directions", "interval": "2h", "margin": 0.003, "volume": 0.8,
     "tol": 0.008, "window": 12, "mode": "trend_both"},
    {"name": "D2_2h_stricter_both_directions", "interval": "2h", "margin": 0.004, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "trend_both"},
    {"name": "C_1h_balanced_both_directions", "interval": "1h", "margin": 0.003, "volume": 0.8,
     "tol": 0.008, "window": 12, "mode": "trend_both"},
    {"name": "D_1h_more_opportunities", "interval": "1h", "margin": 0.0025, "volume": 0.8,
     "tol": 0.010, "window": 16, "mode": "trend_both"},
    {"name": "E_1h_volume_filter_removed", "interval": "1h", "margin": 0.003, "volume": 0.0,
     "tol": 0.008, "window": 12, "mode": "trend_both"},
    {"name": "F_2h_long_confirmed_by_4h", "interval": "2h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_htf", "htf": "4h"},
    {"name": "F2_1h_long_confirmed_by_4h", "interval": "1h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_htf", "htf": "4h"},
    {"name": "F3_2h_long_confirmed_by_4h_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_htf", "htf": "4h"},
    {"name": "F4_2h_long_confirmed_by_4h_balanced", "interval": "2h", "margin": 0.003, "volume": 0.8,
     "tol": 0.008, "window": 12, "mode": "long_htf", "htf": "4h"},
    {"name": "F5_1h_short_confirmed_by_4h", "interval": "1h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_htf", "htf": "4h"},
    {"name": "F6_1h_both_directions_confirmed_by_4h", "interval": "1h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "trend_both_htf", "htf": "4h"},
    {"name": "F7_2h_short_confirmed_by_4h", "interval": "2h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_htf", "htf": "4h"},
    {"name": "F8_2h_long_confirmed_by_4h_rr_1_5", "interval": "2h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_htf", "htf": "4h", "rr_target": 1.5},
    {"name": "F9_2h_long_confirmed_by_4h_rr_2_5", "interval": "2h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_htf", "htf": "4h", "rr_target": 2.5},
    {"name": "F10_2h_long_confirmed_by_local_and_4h", "interval": "2h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_dual_htf", "htf": "4h"},
    {"name": "F11_2h_short_confirmed_by_local_and_4h", "interval": "2h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_dual_htf", "htf": "4h"},
    {"name": "F12_2h_long_dual_htf_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_htf", "htf": "4h"},
    {"name": "F13_2h_short_dual_htf_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_dual_htf", "htf": "4h"},
    # Predeclared sensitivity checks for the 2h high-RR LONG and 4h-confirmed SHORT.
    {"name": "F14_2h_long_confirmed_by_4h_rr_2_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_htf", "htf": "4h", "rr_target": 2.5},
    {"name": "F15_2h_long_dual_htf_rr_2_5", "interval": "2h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_dual_htf", "htf": "4h", "rr_target": 2.5},
    {"name": "F16_2h_short_confirmed_by_4h_rr_2_5", "interval": "2h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_htf", "htf": "4h", "rr_target": 2.5},
    # Cross-market regime hypotheses: require BTC's last closed 4h regime to align.
    {"name": "F17_2h_long_btc4h_rr_2_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_market_htf", "market_htf": "4h", "rr_target": 2.5},
    {"name": "F18_2h_short_btc4h_rr_2_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_market_htf", "market_htf": "4h", "rr_target": 2.5},
    {"name": "F19_2h_long_local_and_btc4h_rr_2_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.5},
    {"name": "F20_2h_short_local_and_btc4h_rr_2_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 2.5},
    # Predeclared RR=2.0 sensitivity checks for BTC-regime filters; no new thresholds.
    {"name": "F21_2h_long_btc4h_rr_2_0_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_market_htf", "market_htf": "4h", "rr_target": 2.0},
    {"name": "F22_2h_long_local_and_btc4h_rr_2_0_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0},
    {"name": "F23_2h_short_btc4h_rr_2_0_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_market_htf", "market_htf": "4h", "rr_target": 2.0},
    {"name": "F24_2h_short_local_and_btc4h_rr_2_0_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 2.0},
    # Predeclared RR=1.5 sensitivity checks; all other thresholds match the strict BTC-regime variants.
    {"name": "F25_2h_long_btc4h_rr_1_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_market_htf", "market_htf": "4h", "rr_target": 1.5},
    {"name": "F26_2h_long_local_and_btc4h_rr_1_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 1.5},
    {"name": "F27_2h_short_btc4h_rr_1_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_market_htf", "market_htf": "4h", "rr_target": 1.5},
    {"name": "F28_2h_short_local_and_btc4h_rr_1_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 1.5},
    # Predeclared 4h SHORT take-profit sensitivity: same entry rules, fixed RR 1.5 or 2.5.
    {"name": "L1_4h_short_rr_1_5", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short", "rr_target": 1.5},
    {"name": "L2_4h_short_rr_2_5", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short", "rr_target": 2.5},
    {"name": "L3_4h_short_btc4h_rr_1_5", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_market_htf", "market_htf": "4h", "rr_target": 1.5},
    {"name": "L4_4h_short_btc4h_rr_2_5", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_market_htf", "market_htf": "4h", "rr_target": 2.5},
    {"name": "L5_4h_short_dual_btc_rr_1_5", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 1.5},
    {"name": "L6_4h_short_dual_btc_rr_2_5", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 2.5},
    # New predeclared hypothesis: local and BTC regimes must agree at both breakout and retest.
    {"name": "M1_4h_short_dual_breakout_retest_rr_2_0", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True},
    {"name": "M2_4h_long_dual_breakout_retest_rr_2_0", "interval": "4h", "margin": 0.005, "volume": 1.0,
     "tol": 0.006, "window": 8, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True},
    {"name": "M3_2h_short_dual_btc_breakout_retest_rr_2_0_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True},
    {"name": "M4_2h_long_dual_btc_breakout_retest_rr_2_0_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True},
    {"name": "M5_2h_short_dual_btc_breakout_retest_rr_1_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 1.5,
     "require_breakout_regime_confirmation": True},
    {"name": "M6_2h_long_dual_btc_breakout_retest_rr_1_5_strict", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 1.5,
     "require_breakout_regime_confirmation": True},
    # Predeclared 2h LONG exit-management checks on the same M4 entry filter.
    # M7 exits at the next open after a local or BTC regime flip; M8 uses a causal 6-bar time stop.
    {"name": "M7_2h_long_dual_breakout_retest_rr_2_0_regime_flip", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "exit_on_local_regime_flip": True,
     "exit_on_market_regime_flip": True},
    {"name": "M8_2h_long_dual_breakout_retest_rr_2_0_time_stop_6", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "max_hold_bars": 6},
    # Predeclared 1h analogues of the strict 2h local+BTC regime family.
    # These are evaluated on the longer 1h history; no thresholds are tuned on holdout.
    {"name": "N1_1h_long_local_and_btc4h_rr_2_0_strict", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True},
    {"name": "N2_1h_short_local_and_btc4h_rr_2_0_strict", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True},
    # Require two distinct completed BTC 4h candles to agree at both breakout and retest.
    # This is a predeclared persistence hypothesis, not a holdout-tuned threshold.
    {"name": "N3_1h_long_btc4h_persistence_2_rr_2_0", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "market_regime_min_bars": 2},
    {"name": "N4_1h_short_btc4h_persistence_2_rr_2_0", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "market_regime_min_bars": 2},
    # Controlled 1h LONG exit-management ablation on the fixed N1 entry rules.
    # These are predeclared causal exits; no entry thresholds are changed.
    {"name": "N5_1h_long_n1_regime_flip_exit_rr_2_0", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "exit_on_local_regime_flip": True,
     "exit_on_market_regime_flip": True},
    {"name": "N6_1h_long_n1_time_stop_12_rr_2_0", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "max_hold_bars": 12},
    {"name": "N7_1h_long_n1_breakeven_after_0_75R_rr_2_0", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "breakeven_after_R": 0.75},
    {"name": "N8_1h_long_n1_breakeven_after_1R_rr_2_0", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "breakeven_after_R": 1.0},
    # Controlled 2h ablation: same entry definitions as F21/F22, adding only
    # two completed BTC 4h regime bars at both breakout and retest.
    {"name": "O1_2h_long_btc4h_persistence_2_rr_2_0", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "market_regime_min_bars": 2},
    {"name": "O2_2h_long_local_and_btc4h_persistence_2_rr_2_0", "interval": "2h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "market_regime_min_bars": 2},
    # Conservative execution sensitivity: identical N1-N4 entries, but a stop crossed
    # at candle open is filled at that open rather than optimistically at the stop.
    {"name": "P1_1h_long_n1_gap_aware_stop_rr_2_0", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "gap_aware_stop": True},
    {"name": "P2_1h_short_n2_gap_aware_stop_rr_2_0", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "gap_aware_stop": True},
    {"name": "P3_1h_long_n3_persistence_gap_aware_stop_rr_2_0", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "long_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "market_regime_min_bars": 2, "gap_aware_stop": True},
    {"name": "P4_1h_short_n4_persistence_gap_aware_stop_rr_2_0", "interval": "1h", "margin": 0.006, "volume": 1.2,
     "tol": 0.005, "window": 6, "mode": "short_dual_market_htf", "market_htf": "4h", "rr_target": 2.0,
     "require_breakout_regime_confirmation": True, "market_regime_min_bars": 2, "gap_aware_stop": True},
]


def run_window(candles, cfg, regimes=None, htf_regimes=None, start_idx=0, end_idx=None, market_regimes=None, market_regime_age=None):
    """Simulate only entries and exits inside [start_idx, end_idx).

    Earlier candles are available only for causal indicator/pivot warm-up. The
    pending-setup queue and position state are reset at each evaluation window.
    Trades still open at the window boundary are censored, not marked to market.
    """
    n = len(candles)
    end_idx = n if end_idx is None else min(n, max(0, end_idx))
    min_start = bot.BT_ZONE_LOOKBACK + bot.BT_PIVOT_WINDOW + 2
    i = max(min_start, max(0, start_idx))
    if end_idx <= i + 1:
        return []

    trades, pending = [], []
    rr_target = float(cfg.get("rr_target", bot.BT_RR_TARGET))
    market_regime_min_bars = int(cfg.get("market_regime_min_bars", 0))
    if market_regime_min_bars and market_regime_age is None:
        raise RuntimeError("market regime persistence requires aligned BTC regime-age data")
    while i < end_idx - 1:
        sig = candles[i]
        pending = [p for p in pending if i - p["breakout_i"] <= cfg["window"]]
        triggered = None
        regime = regimes[i] if regimes is not None else bot.classify_regime(candles, i)
        htf_regime = htf_regimes[i] if htf_regimes is not None else None
        market_regime = market_regimes[i] if market_regimes is not None else "UNKNOWN"
        for p in pending:
            # Optional causal BTC-regime persistence: count distinct completed
            # higher-timeframe candles, not repeated lower-timeframe alignments.
            if market_regime_min_bars and (
                int(market_regime_age[i]) < market_regime_min_bars
                or int(p.get("breakout_market_regime_age", 0)) < market_regime_min_bars
            ):
                continue
            # Filter direction/regime before selecting a retest. Otherwise an
            # ineligible pending setup can mask an eligible setup on the same candle.
            if cfg["mode"] == "short" and (p["dir"] != "SHORT" or regime != "TREND_DOWN"):
                continue
            if cfg["mode"] == "long" and (p["dir"] != "LONG" or regime != "TREND_UP"):
                continue
            if cfg["mode"] == "long_htf" and (p["dir"] != "LONG" or htf_regime != "TREND_UP"):
                continue
            if cfg["mode"] == "short_htf" and (p["dir"] != "SHORT" or htf_regime != "TREND_DOWN"):
                continue
            if cfg["mode"] == "long_market_htf" and (p["dir"] != "LONG" or market_regime != "TREND_UP"):
                continue
            if cfg["mode"] == "short_market_htf" and (p["dir"] != "SHORT" or market_regime != "TREND_DOWN"):
                continue
            if cfg["mode"] == "long_dual_market_htf" and (
                p["dir"] != "LONG" or regime != "TREND_UP" or market_regime != "TREND_UP"
            ):
                continue
            if cfg["mode"] == "short_dual_market_htf" and (
                p["dir"] != "SHORT" or regime != "TREND_DOWN" or market_regime != "TREND_DOWN"
            ):
                continue
            if cfg["mode"] == "long_dual_htf" and (
                p["dir"] != "LONG" or regime != "TREND_UP" or htf_regime != "TREND_UP"
            ):
                continue
            if cfg["mode"] == "short_dual_htf" and (
                p["dir"] != "SHORT" or regime != "TREND_DOWN" or htf_regime != "TREND_DOWN"
            ):
                continue
            if cfg["mode"] == "trend_both_htf":
                if (p["dir"] == "LONG" and htf_regime != "TREND_UP") or (
                    p["dir"] == "SHORT" and htf_regime != "TREND_DOWN"
                ):
                    continue
            if cfg["mode"] == "trend_both":
                if (p["dir"] == "LONG" and regime != "TREND_UP") or (
                    p["dir"] == "SHORT" and regime != "TREND_DOWN"
                ):
                    continue
            if cfg["mode"] == "trend_both_dual_market_htf":
                if (
                    (p["dir"] == "LONG" and (regime != "TREND_UP" or market_regime != "TREND_UP"))
                    or (p["dir"] == "SHORT" and (regime != "TREND_DOWN" or market_regime != "TREND_DOWN"))
                ):
                    continue
            if cfg.get("require_breakout_regime_confirmation"):
                breakout_expected = "TREND_UP" if p["dir"] == "LONG" else "TREND_DOWN"
                if p.get("breakout_regime") != breakout_expected:
                    continue
                if cfg.get("market_htf") and p.get("breakout_market_regime") != breakout_expected:
                    continue
            if p["dir"] == "LONG":
                touch = sig["l"] <= p["level"] * (1 + cfg["tol"])
                valid = touch and sig["c"] > p["level"] and sig["c"] > sig["o"]
            else:
                touch = sig["h"] >= p["level"] * (1 - cfg["tol"])
                valid = touch and sig["c"] < p["level"] and sig["c"] < sig["o"]
            if valid:
                triggered = p
                break

        if triggered:
            pending = [p for p in pending if p is not triggered]
            direction, level = triggered["dir"], triggered["level"]
            entry = candles[i + 1]["o"]
            if direction == "LONG":
                sl = min(level * (1 - 0.005), sig["l"] * 0.998)
                risk = entry - sl
                tp = entry + rr_target * risk
            else:
                sl = max(level * (1 + 0.005), sig["h"] * 1.002)
                risk = sl - entry
                tp = entry - rr_target * risk
            if risk <= 0:
                i += 1
                continue

            exit_r, exit_i, exit_reason = None, None, None
            exit_price = None
            breakeven_after_r = cfg.get("breakeven_after_R")
            breakeven_active = False
            # Crucially, never inspect candles beyond this evaluation window.
            for k in range(i + 1, end_idx):
                c = candles[k]
                active_sl = entry if breakeven_active else sl
                if direction == "LONG":
                    open_hit_sl, open_hit_tp = c["o"] <= active_sl, c["o"] >= tp
                    hit_sl, hit_tp = c["l"] <= active_sl, c["h"] >= tp
                else:
                    open_hit_sl, open_hit_tp = c["o"] >= active_sl, c["o"] <= tp
                    hit_sl, hit_tp = c["h"] >= active_sl, c["l"] <= tp

                # Optional conservative gap execution. A resting target is credited
                # only at its limit; a stop-market order crossed at the open is filled
                # at the worse opening price. If no opening gap exists, retain the
                # conservative intrabar stop-first tie-break below.
                if cfg.get("gap_aware_stop") and open_hit_tp:
                    exit_price = tp
                    exit_r, exit_i, exit_reason = rr_target, k, "target_gap"
                    break
                if cfg.get("gap_aware_stop") and open_hit_sl:
                    exit_price = c["o"]
                    exit_r = (
                        (exit_price - entry) / risk
                        if direction == "LONG"
                        else (entry - exit_price) / risk
                    )
                    exit_i = k
                    exit_reason = "gap_breakeven" if breakeven_active else "gap_stop"
                    break

                # Conservative tie-break: if stop and target hit in one candle,
                # assume the active stop was hit first.
                if hit_sl:
                    exit_price = active_sl
                    exit_r = 0.0 if breakeven_active else -1.0
                    exit_i = k
                    exit_reason = "breakeven" if breakeven_active else "stop"
                    break
                if hit_tp:
                    exit_price = tp
                    exit_r, exit_i, exit_reason = rr_target, k, "target"
                    break
                # Arm breakeven only after a completed candle closes beyond the
                # predeclared threshold. The entry-price stop becomes active on
                # the next candle; no same-candle high/low sequencing is assumed.
                if breakeven_after_r and not breakeven_active:
                    threshold = (
                        entry + float(breakeven_after_r) * risk
                        if direction == "LONG"
                        else entry - float(breakeven_after_r) * risk
                    )
                    reached_threshold = (
                        c["c"] >= threshold if direction == "LONG"
                        else c["c"] <= threshold
                    )
                    if reached_threshold:
                        breakeven_active = True
                # Optional causal regime-invalidation exit. The regime is known
                # only after candle k closes, so execution is at candle k+1 open.
                expected_regime = "TREND_UP" if direction == "LONG" else "TREND_DOWN"
                regime_flipped = (
                    cfg.get("exit_on_local_regime_flip")
                    and regimes is not None
                    and regimes[k] != expected_regime
                )
                market_regime_flipped = (
                    cfg.get("exit_on_market_regime_flip")
                    and market_regimes is not None
                    and market_regimes[k] != expected_regime
                )
                if regime_flipped or market_regime_flipped:
                    next_i = k + 1
                    if next_i < end_idx:
                        exit_price = candles[next_i]["o"]
                        exit_r = (
                            (exit_price - entry) / risk
                            if direction == "LONG"
                            else (entry - exit_price) / risk
                        )
                        exit_i, exit_reason = next_i, "regime_flip"
                    break
                max_hold_bars = cfg.get("max_hold_bars")
                bars_held = k - (i + 1) + 1
                if max_hold_bars and bars_held >= int(max_hold_bars):
                    # A time-stop decision is known only after candle k closes;
                    # execute at the next candle open. If that open lies beyond
                    # this evaluation window, censor the trade rather than leak.
                    next_i = k + 1
                    if next_i < end_idx:
                        exit_price = candles[next_i]["o"]
                        exit_r = (
                            (exit_price - entry) / risk
                            if direction == "LONG"
                            else (entry - exit_price) / risk
                        )
                        exit_i, exit_reason = next_i, "time_stop"
                    break

            censored = exit_r is None
            if censored:
                exit_i, exit_reason = end_idx - 1, "censored_window_end"
                trade_r = None
                exit_price = None
            else:
                exit_r -= bot.BT_FEE_R
                trade_r = round(exit_r, 4)
            interval_ms = {"1h": 3600000, "2h": 7200000, "4h": 14400000}[cfg["interval"]]
            exposure_end_time = int(candles[exit_i]["t"])
            if exit_reason in {"stop", "target", "breakeven", "censored_window_end"}:
                exposure_end_time += interval_ms
            trades.append({
                "direction": direction, "entry_i": i + 1, "exit_i": exit_i,
                "entry_time": candles[i + 1].get("t"), "exit_time": candles[exit_i].get("t"),
                "exposure_end_time": exposure_end_time,
                "entry_price": round(entry, 12), "risk_distance": round(risk, 12),
                "risk_pct": round(100 * risk / entry, 6) if entry else None,
                "exit_price": round(exit_price, 12) if exit_price is not None else None,
                "r": trade_r, "exit_reason": exit_reason, "regime": regime,
                "market_regime": market_regime,
                "breakout_market_regime": triggered.get("breakout_market_regime"),
                "bars_held": max(1, exit_i - (i + 1) + (0 if exit_reason in {"time_stop", "regime_flip"} else 1)) if exit_i is not None else None,
                "censored": censored,
            })
            pending = []
            if censored:
                break
            # Time-stop and regime-flip exits fill at the next bar open, so that
            # bar can still close and form a new signal; stop/target resume after exit bar.
            i = exit_i if exit_reason in {"time_stop", "regime_flip"} else exit_i + 1
            continue

        resistance = bot.find_pivot_level(candles, i, bot.BT_ZONE_LOOKBACK, "high")
        support = bot.find_pivot_level(candles, i, bot.BT_ZONE_LOOKBACK, "low")
        vols = [c["v"] for c in candles[max(0, i - 10):i]]
        avg_vol = sum(vols) / len(vols) if vols else 0
        vol_ok = avg_vol == 0 or sig["v"] >= avg_vol * cfg["volume"]
        if vol_ok and resistance and sig["c"] > resistance * (1 + cfg["margin"]):
            if not any(p["dir"] == "LONG" and p["level"] == resistance for p in pending):
                pending.append({"dir": "LONG", "level": resistance, "breakout_i": i,
                                "breakout_regime": regime, "breakout_market_regime": market_regime,
                                "breakout_market_regime_age": market_regime_age[i] if market_regime_age is not None else 0})
        if vol_ok and support and sig["c"] < support * (1 - cfg["margin"]):
            if not any(p["dir"] == "SHORT" and p["level"] == support for p in pending):
                pending.append({"dir": "SHORT", "level": support, "breakout_i": i,
                                "breakout_regime": regime, "breakout_market_regime": market_regime,
                                "breakout_market_regime_age": market_regime_age[i] if market_regime_age is not None else 0})
        i += 1
    return trades


def simulate_portfolio_cap(trades, max_positions):
    """Apply a true event-ordered portfolio slot cap to independent coin trade streams.

    All signals sharing an entry timestamp are treated as one group. If the entire
    group does not fit, every signal in that group is skipped. This avoids arbitrary
    coin-name or direction priority when simultaneous signals compete for capacity.
    A position is released at its conservative exposure_end_time; intrabar exits are
    already extended to the end of their exit candle by run_window().
    """
    max_positions = int(max_positions)
    if max_positions < 1:
        raise ValueError("max_positions must be at least one")

    groups = {}
    for trade in trades:
        start = trade.get("entry_time")
        if start is None:
            continue
        start = int(start)
        end = trade.get("exposure_end_time", trade.get("exit_time", start))
        if end is None:
            end = start
        end = int(end)
        if end < start:
            continue
        groups.setdefault(start, []).append((trade, end))

    active = []
    accepted = []
    skipped = 0
    peak_open = 0
    for timestamp in sorted(groups):
        # An exit at this timestamp is effective at the open; intrabar exits have
        # a later exposure_end_time (the following candle open).
        active = [position for position in active if position["end"] > timestamp]
        group = groups[timestamp]
        available = max_positions - len(active)
        if len(group) > available:
            skipped += len(group)
            continue
        for trade, end in group:
            accepted.append(trade)
            active.append({"end": end})
        peak_open = max(peak_open, len(active))

    return accepted, skipped, peak_open


def validate_portfolio_cap():
    """Deterministic tests for simultaneous entries, release times and hard caps."""
    sample = [
        {"coin": "BTC", "direction": "LONG", "entry_time": 0, "exposure_end_time": 10, "r": 1.0},
        {"coin": "ETH", "direction": "SHORT", "entry_time": 0, "exposure_end_time": 10, "r": -1.0},
        {"coin": "SOL", "direction": "LONG", "entry_time": 0, "exposure_end_time": 10, "r": 1.0},
        {"coin": "XRP", "direction": "SHORT", "entry_time": 5, "exposure_end_time": 15, "r": -1.0},
        {"coin": "BNB", "direction": "LONG", "entry_time": 10, "exposure_end_time": 20, "r": 1.0},
    ]
    accepted, skipped, peak = simulate_portfolio_cap(sample, 2)
    if (len(accepted), skipped, peak) != (2, 3, 2):
        raise RuntimeError(
            f"Portfolio cap tie/release check failed: accepted={len(accepted)}, "
            f"skipped={skipped}, peak={peak}"
        )
    accepted, skipped, peak = simulate_portfolio_cap(sample, 3)
    if (len(accepted), skipped, peak) != (4, 1, 3):
        raise RuntimeError(
            f"Portfolio cap hard-limit check failed: accepted={len(accepted)}, "
            f"skipped={skipped}, peak={peak}"
        )


def concurrent_exposure_metrics(trades, days):
    """Conservative portfolio overlap diagnostics using entry-to-exposure-end intervals.

    Intrabar stop/target exits are held through the end of their candle because the
    exact fill time is unknown. Same-timestamp entries are processed before exits,
    so peak concurrency does not understate boundary overlap. Censored trades remain
    open through the final candle for exposure accounting, but never enter PnL.
    """
    events = []
    for trade in trades:
        start = trade.get("entry_time")
        end = trade.get("exposure_end_time", trade.get("exit_time"))
        if start is None or end is None:
            continue
        start, end = int(start), int(end)
        if end < start:
            continue
        direction = trade.get("direction")
        events.append((start, 1, direction))
        events.append((end, -1, direction))

    # Entries before exits at equal timestamps is intentionally conservative.
    events.sort(key=lambda event: (event[0], -event[1]))
    open_total = open_longs = open_shorts = 0
    peak_total = peak_longs = peak_shorts = 0
    occupied_ms = 0
    previous_time = None

    for timestamp, delta, direction in events:
        if previous_time is not None and timestamp > previous_time:
            occupied_ms += open_total * (timestamp - previous_time)
        if delta > 0:
            open_total += 1
            if direction == "LONG":
                open_longs += 1
            elif direction == "SHORT":
                open_shorts += 1
        else:
            open_total = max(0, open_total - 1)
            if direction == "LONG":
                open_longs = max(0, open_longs - 1)
            elif direction == "SHORT":
                open_shorts = max(0, open_shorts - 1)
        peak_total = max(peak_total, open_total)
        peak_longs = max(peak_longs, open_longs)
        peak_shorts = max(peak_shorts, open_shorts)
        previous_time = timestamp

    period_ms = max(0.0, float(days)) * 86400000
    return {
        "max_concurrent_positions": peak_total,
        "max_concurrent_longs": peak_longs,
        "max_concurrent_shorts": peak_shorts,
        "avg_concurrent_positions": round(occupied_ms / period_ms, 3) if period_ms > 0 else 0.0,
        "position_hours": round(occupied_ms / 3600000, 3),
    }


def validate_concurrency_metrics():
    """Small deterministic check for overlap, same-time ties and direction counts."""
    hour_ms = 3600000
    sample = [
        {"entry_time": 0, "exit_time": 10 * hour_ms, "direction": "LONG"},
        {"entry_time": 5 * hour_ms, "exit_time": 15 * hour_ms, "direction": "SHORT"},
        {"entry_time": 10 * hour_ms, "exit_time": 20 * hour_ms, "direction": "LONG"},
    ]
    result = concurrent_exposure_metrics(sample, days=1)
    if (
        result["max_concurrent_positions"] != 3
        or result["max_concurrent_longs"] != 2
        or result["max_concurrent_shorts"] != 1
        or result["position_hours"] <= 0
    ):
        raise RuntimeError(f"Concurrent exposure self-check failed: {result}")


def execution_diagnostics(trades):
    """Count realized exit mechanisms without changing performance calculations."""
    reasons = {}
    gap_adverse_slippage_r = 0.0
    completed_gap_exits = 0
    for trade in trades:
        reason = str(trade.get("exit_reason") or "unknown")
        reasons[reason] = reasons.get(reason, 0) + 1
        if reason not in {"gap_stop", "gap_breakeven", "target_gap"}:
            continue
        if trade.get("r") is None or trade.get("censored", False):
            continue
        completed_gap_exits += 1
        if reason == "gap_stop":
            reference_r = -1.0 - float(bot.BT_FEE_R)
            gap_adverse_slippage_r += max(0.0, reference_r - float(trade["r"]))
        elif reason == "gap_breakeven":
            reference_r = -float(bot.BT_FEE_R)
            gap_adverse_slippage_r += max(0.0, reference_r - float(trade["r"]))
    gap_stop = reasons.get("gap_stop", 0)
    gap_breakeven = reasons.get("gap_breakeven", 0)
    target_gap = reasons.get("target_gap", 0)
    return {
        "exit_reason_counts": dict(sorted(reasons.items())),
        "gap_stop_count": gap_stop,
        "gap_breakeven_count": gap_breakeven,
        "target_gap_count": target_gap,
        "gap_related_exit_count": gap_stop + gap_breakeven + target_gap,
        "completed_gap_related_exit_count": completed_gap_exits,
        "gap_adverse_slippage_R": round(gap_adverse_slippage_r, 6),
    }


def validate_execution_diagnostics():
    """Deterministic check for gap-exit accounting and adverse stop slippage."""
    sample = [
        {"exit_reason": "gap_stop", "r": -3.0, "censored": False},
        {"exit_reason": "gap_breakeven", "r": -0.10, "censored": False},
        {"exit_reason": "target_gap", "r": 2.0, "censored": False},
        {"exit_reason": "stop", "r": -1.0, "censored": False},
        {"exit_reason": "censored_window_end", "r": None, "censored": True},
    ]
    result = execution_diagnostics(sample)
    expected_gap_events = 3
    if (
        result["gap_stop_count"] != 1
        or result["gap_breakeven_count"] != 1
        or result["target_gap_count"] != 1
        or result["gap_related_exit_count"] != expected_gap_events
        or result["completed_gap_related_exit_count"] != expected_gap_events
        or result["gap_adverse_slippage_R"] <= 0
    ):
        raise RuntimeError(f"Gap-execution diagnostics self-check failed: {result}")


def compare_gap_execution(trades_cache, base_config, gap_config, period):
    """Compare matched entries for a baseline and its gap-aware execution twin."""
    baseline, gap_aware = [], []
    for coin in COINS:
        baseline.extend(
            (coin, trade) for trade in trades_cache.get((base_config, coin, period), [])
        )
        gap_aware.extend(
            (coin, trade) for trade in trades_cache.get((gap_config, coin, period), [])
        )

    def key(item):
        coin, trade = item
        price = trade.get("entry_price")
        return (
            coin,
            trade.get("entry_time"),
            trade.get("direction"),
            round(float(price), 12) if price is not None else None,
        )

    def grouped(items):
        result = {}
        for item in items:
            result.setdefault(key(item), []).append(item[1])
        for values in result.values():
            values.sort(key=lambda trade: (trade.get("exit_time") or 0, trade.get("exit_reason") or ""))
        return result

    base_groups, gap_groups = grouped(baseline), grouped(gap_aware)
    matched = 0
    changed_exit = 0
    changed_realized_r = 0
    matched_delta_r = 0.0
    matched_base_net = 0.0
    matched_gap_net = 0.0
    for trade_key in set(base_groups) & set(gap_groups):
        base_rows, gap_rows = base_groups[trade_key], gap_groups[trade_key]
        for base_trade, gap_trade in zip(base_rows, gap_rows):
            matched += 1
            if base_trade.get("exit_reason") != gap_trade.get("exit_reason"):
                changed_exit += 1
            base_r, gap_r = base_trade.get("r"), gap_trade.get("r")
            if base_r is not None and not base_trade.get("censored", False):
                matched_base_net += float(base_r)
            if gap_r is not None and not gap_trade.get("censored", False):
                matched_gap_net += float(gap_r)
            if (
                base_r is not None and gap_r is not None
                and not base_trade.get("censored", False)
                and not gap_trade.get("censored", False)
            ):
                delta = float(gap_r) - float(base_r)
                matched_delta_r += delta
                if abs(delta) > 1e-6:
                    changed_realized_r += 1

    base_net = sum(
        float(trade["r"]) for _, trade in baseline
        if trade.get("r") is not None and not trade.get("censored", False)
    )
    gap_net = sum(
        float(trade["r"]) for _, trade in gap_aware
        if trade.get("r") is not None and not trade.get("censored", False)
    )
    base_diag = execution_diagnostics([trade for _, trade in baseline])
    gap_diag = execution_diagnostics([trade for _, trade in gap_aware])
    matched_count = sum(
        min(len(base_groups[k]), len(gap_groups[k]))
        for k in set(base_groups) & set(gap_groups)
    )
    return {
        "baseline_config": base_config,
        "gap_aware_config": gap_config,
        "period": period,
        "baseline_trade_count": len(baseline),
        "gap_aware_trade_count": len(gap_aware),
        "matched_entry_count": matched_count,
        "unmatched_baseline_trade_count": len(baseline) - matched_count,
        "unmatched_gap_aware_trade_count": len(gap_aware) - matched_count,
        "changed_exit_reason_count_on_matched_entries": changed_exit,
        "changed_realized_R_count_on_matched_entries": changed_realized_r,
        "matched_baseline_net_R": round(matched_base_net, 6),
        "matched_gap_aware_net_R": round(matched_gap_net, 6),
        "matched_net_R_delta": round(matched_delta_r, 6),
        "baseline_total_net_R": round(base_net, 6),
        "gap_aware_total_net_R": round(gap_net, 6),
        "total_net_R_delta": round(gap_net - base_net, 6),
        "baseline_exit_diagnostics": base_diag,
        "gap_aware_exit_diagnostics": gap_diag,
    }



def validate_gap_execution_comparison():
    """Deterministic check for matched, unmatched and censored gap-variant trades."""
    coin = COINS[0]
    baseline_matched = {
        "entry_time": 100, "direction": "long", "entry_price": 100.0,
        "exit_time": 200, "exit_reason": "stop", "r": -1.0, "censored": False,
    }
    gap_matched = {
        "entry_time": 100, "direction": "long", "entry_price": 100.0,
        "exit_time": 190, "exit_reason": "gap_stop", "r": -1.5, "censored": False,
    }
    baseline_censored = {
        "entry_time": 110, "direction": "short", "entry_price": 101.0,
        "exit_time": 210, "exit_reason": "censored_window_end", "r": None, "censored": True,
    }
    gap_censored = {
        "entry_time": 110, "direction": "short", "entry_price": 101.0,
        "exit_time": 215, "exit_reason": "censored_window_end", "r": None, "censored": True,
    }
    baseline_unmatched = {
        "entry_time": 300, "direction": "long", "entry_price": 103.0,
        "exit_time": 400, "exit_reason": "target", "r": 0.5, "censored": False,
    }
    gap_unmatched = {
        "entry_time": 500, "direction": "long", "entry_price": 104.0,
        "exit_time": 600, "exit_reason": "target", "r": 0.25, "censored": False,
    }
    cache = {
        ("baseline", coin, "holdout"): [
            baseline_matched, baseline_censored, baseline_unmatched,
        ],
        ("gap-aware", coin, "holdout"): [
            gap_matched, gap_censored, gap_unmatched,
        ],
    }
    result = compare_gap_execution(cache, "baseline", "gap-aware", "holdout")
    expected = {
        "matched_entry_count": 2,
        "unmatched_baseline_trade_count": 1,
        "unmatched_gap_aware_trade_count": 1,
        "changed_exit_reason_count_on_matched_entries": 1,
        "changed_realized_R_count_on_matched_entries": 1,
        "matched_baseline_net_R": -1.0,
        "matched_gap_aware_net_R": -1.5,
        "matched_net_R_delta": -0.5,
        "baseline_total_net_R": -0.5,
        "gap_aware_total_net_R": -1.25,
        "total_net_R_delta": -0.75,
    }
    for key, value in expected.items():
        observed = result.get(key)
        if isinstance(value, float):
            if observed is None or abs(float(observed) - value) > 1e-9:
                raise RuntimeError(
                    f"Gap comparison self-check failed for {key}: {observed} != {value}"
                )
        elif observed != value:
            raise RuntimeError(
                f"Gap comparison self-check failed for {key}: {observed} != {value}"
            )
    if result["gap_aware_exit_diagnostics"]["gap_stop_count"] != 1:
        raise RuntimeError(f"Gap comparison missed the gap stop: {result}")
    if result["gap_aware_exit_diagnostics"]["gap_adverse_slippage_R"] <= 0:
        raise RuntimeError(f"Gap comparison missed adverse stop slippage: {result}")


def nested_fold_is_eligible(row, minimum_trades):
    """Require each selection fold to survive both mandatory cost stresses."""
    if row is None or int(row.get("trades", 0)) < minimum_trades:
        return False
    return (
        float(row.get("net_R_after_extra_0.15R", 0.0)) > 0
        and float(row.get("PF_after_extra_0.15R", 0.0)) > 1.0
        and float(row.get("net_R_after_extra_0.20R", 0.0)) > 0
        and float(row.get("PF_after_extra_0.20R", 0.0)) > 1.0
    )


def nested_stats_is_eligible(stats):
    """Require the combined prior-fold sample to survive both cost stresses."""
    return (
        int(stats.get("trades", 0)) >= 30
        and float(stats.get("net_R_after_extra_0.15R", 0.0)) > 0
        and float(stats.get("PF_after_extra_0.15R", 0.0)) > 1.0
        and float(stats.get("net_R_after_extra_0.20R", 0.0)) > 0
        and float(stats.get("PF_after_extra_0.20R", 0.0)) > 1.0
    )


def nested_selection_rank(stats):
    """Rank by worst mandatory stressed Net R, then +0.20R PF and drawdown."""
    return (
        float(stats["worst_stressed_net_R"]),
        float(stats["PF_after_extra_0.20R"]),
        -float(stats["max_fold_drawdown_R"]),
    )


def validate_nested_selection_rules():
    """Guard against dense selection reverting to the easier +0.15R-only rule."""
    fragile_fold = {
        "trades": 12,
        "net_R_after_extra_0.15R": 3.0,
        "PF_after_extra_0.15R": 1.2,
        "net_R_after_extra_0.20R": -0.2,
        "PF_after_extra_0.20R": 0.98,
    }
    robust_fold = {
        "trades": 12,
        "net_R_after_extra_0.15R": 2.0,
        "PF_after_extra_0.15R": 1.15,
        "net_R_after_extra_0.20R": 1.0,
        "PF_after_extra_0.20R": 1.08,
    }
    if nested_fold_is_eligible(fragile_fold, 8):
        raise RuntimeError("Nested selection accepted a fold that fails +0.20R")
    if not nested_fold_is_eligible(robust_fold, 8):
        raise RuntimeError("Nested selection rejected a fold that passes both costs")
    if nested_fold_is_eligible(robust_fold, 13):
        raise RuntimeError("Nested selection ignored its per-fold minimum trade count")
    robust_aggregate = {
        "trades": 40,
        "net_R_after_extra_0.15R": 8.0,
        "PF_after_extra_0.15R": 1.2,
        "net_R_after_extra_0.20R": 5.0,
        "PF_after_extra_0.20R": 1.1,
        "worst_stressed_net_R": 5.0,
        "max_fold_drawdown_R": 6.0,
    }
    weaker_aggregate = {
        "trades": 40,
        "net_R_after_extra_0.15R": 12.0,
        "PF_after_extra_0.15R": 1.4,
        "net_R_after_extra_0.20R": 3.0,
        "PF_after_extra_0.20R": 1.05,
        "worst_stressed_net_R": 3.0,
        "max_fold_drawdown_R": 3.0,
    }
    if not nested_stats_is_eligible(robust_aggregate):
        raise RuntimeError("Nested selection rejected a sample that passes both mandatory costs")
    if nested_stats_is_eligible({**robust_aggregate, "net_R_after_extra_0.20R": -1.0}):
        raise RuntimeError("Nested selection accepted aggregate negative Net R at +0.20R")
    if nested_selection_rank(robust_aggregate) <= nested_selection_rank(weaker_aggregate):
        raise RuntimeError("Nested selection ranking did not prioritize worst stressed Net R")


def metrics(trades, days, extra_cost_r=0.0):
    # Only fully resolved trades belong in performance statistics.
    completed = [
        t for t in trades
        if t.get("r") is not None and not t.get("censored", False)
    ]
    rs = [(t, float(t["r"]) - extra_cost_r) for t in completed]
    wins = sum(r > 0 for _, r in rs)
    gross_wins = sum(r for _, r in rs if r > 0)
    gross_losses = -sum(r for _, r in rs if r < 0)

    # Realized equity changes at exit time, not entry time. Group simultaneous
    # exits to avoid arbitrary ordering between assets that close on one candle.
    by_exit_time = {}
    for trade, r in rs:
        key = trade.get("exit_time") or trade.get("entry_time") or 0
        by_exit_time[key] = by_exit_time.get(key, 0.0) + r
    equity = peak = max_dd = 0.0
    for key in sorted(by_exit_time):
        equity += by_exit_time[key]
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)

    return {
        "trades": len(rs),
        "censored_trades": sum(bool(t.get("censored")) for t in trades),
        "wins": wins,
        "win_rate_pct": round(100 * wins / len(rs), 2) if rs else 0,
        "profit_factor": round(gross_wins / gross_losses, 3) if gross_losses else (999 if gross_wins else 0),
        "net_R": round(sum(r for _, r in rs), 3),
        "gross_profit_R": round(gross_wins, 6),
        "gross_loss_R": round(gross_losses, 6),
        "avg_R": round(sum(r for _, r in rs) / len(rs), 4) if rs else 0,
        "avg_holding_bars": round(
            sum(int(t["bars_held"]) for t, _ in rs if t.get("bars_held") is not None)
            / max(1, sum(t.get("bars_held") is not None for t, _ in rs)), 2
        ),
        "max_holding_bars": max(
            (int(t["bars_held"]) for t, _ in rs if t.get("bars_held") is not None),
            default=0,
        ),
        "max_drawdown_R": round(max_dd, 3),
        "signals_per_day": round(len(rs) / days, 3) if days > 0 else 0,
        **concurrent_exposure_metrics(trades, days),
    }


def validate_cost_stress_step(base, stressed, extra_cost_r, previous=None, context=""):
    expected_net = round(float(base["net_R"]) - extra_cost_r * int(base["trades"]), 3)
    # Both aggregates are rounded to 0.001R independently; allow two ticks for rounding drift.
    if abs(float(stressed["net_R"]) - expected_net) > 0.002:
        raise RuntimeError(
            f"{context}: net_R stress mismatch at +{extra_cost_r:.2f}R; "
            f"expected {expected_net}, got {stressed['net_R']}"
        )
    if previous is not None:
        if float(stressed["net_R"]) > float(previous["net_R"]) + 0.001:
            raise RuntimeError(f"{context}: net_R improved when costs increased")
        if float(stressed["profit_factor"]) > float(previous["profit_factor"]) + 0.001:
            raise RuntimeError(f"{context}: PF improved when costs increased")
        if float(stressed["win_rate_pct"]) > float(previous["win_rate_pct"]) + 0.001:
            raise RuntimeError(f"{context}: win rate improved when costs increased")


def add_cost_stress(row, trades, days):
    previous = row
    for extra_cost_r in (0.05, 0.10, 0.15, 0.20, 0.25):
        stressed = metrics(trades, days, extra_cost_r=extra_cost_r)
        validate_cost_stress_step(
            row, stressed, extra_cost_r, previous=previous,
            context=f"{row.get('config', 'unknown')} fold={row.get('fold', 'n/a')}",
        )
        suffix = f"{extra_cost_r:.2f}R"
        row[f"net_R_after_extra_{suffix}"] = stressed["net_R"]
        row[f"PF_after_extra_{suffix}"] = stressed["profit_factor"]
        row[f"win_rate_pct_after_extra_{suffix}"] = stressed["win_rate_pct"]
        row[f"max_drawdown_R_after_extra_{suffix}"] = stressed["max_drawdown_R"]
        row[f"gross_profit_R_after_extra_{suffix}"] = stressed["gross_profit_R"]
        row[f"gross_loss_R_after_extra_{suffix}"] = stressed["gross_loss_R"]
        previous = stressed
    return row


def weekly_block_bootstrap(trades, extra_cost_r, seed, n_boot=1000, block_weeks=4):
    """Circular four-week block bootstrap over weekly portfolio returns.

    Trades from all coins are pooled by exit week before resampling, preserving
    cross-asset clustering and short-range time dependence better than IID
    trade resampling. This is a diagnostic, not a guarantee or a formal proof
    of stationarity.
    """
    completed = [
        t for t in trades
        if t.get("r") is not None and not t.get("censored", False)
        and (t.get("exit_time") is not None or t.get("entry_time") is not None)
    ]
    if len(completed) < 20:
        return {
            "completed_trades": len(completed), "weeks": 0,
            "observed_net_R": None, "observed_mean_R_per_trade": None,
            "mean_R_ci95_low": None, "mean_R_ci95_high": None,
            "bootstrap_probability_mean_R_positive": None,
            "net_R_ci95_low": None, "net_R_ci95_high": None,
            "bootstrap_probability_net_R_positive": None,
            "status": "fewer than 20 completed trades",
        }

    week_ms = 7 * 24 * 60 * 60 * 1000
    weekly = {}
    for trade in completed:
        timestamp = trade.get("exit_time") or trade.get("entry_time")
        week = int(timestamp // week_ms)
        weekly.setdefault(week, []).append(float(trade["r"]))

    first_week, last_week = min(weekly), max(weekly)
    series = []
    for week in range(first_week, last_week + 1):
        rs = weekly.get(week, [])
        series.append((sum(rs) - extra_cost_r * len(rs), len(rs)))

    observed_count = sum(count for _, count in series)
    observed_net = sum(net for net, _ in series)
    if not observed_count:
        return {
            "completed_trades": 0, "weeks": len(series),
            "observed_net_R": 0.0, "observed_mean_R_per_trade": None,
            "mean_R_ci95_low": None, "mean_R_ci95_high": None,
            "bootstrap_probability_mean_R_positive": None,
            "net_R_ci95_low": None, "net_R_ci95_high": None,
            "bootstrap_probability_net_R_positive": None,
            "status": "no completed trades",
        }

    rng = random.Random(seed)
    means, nets = [], []
    n_weeks = len(series)
    for _ in range(n_boot):
        sampled_net = 0.0
        sampled_count = 0
        drawn = 0
        while drawn < n_weeks:
            start = rng.randrange(n_weeks)
            take = min(block_weeks, n_weeks - drawn)
            for offset in range(take):
                net, count = series[(start + offset) % n_weeks]
                sampled_net += net
                sampled_count += count
            drawn += take
        nets.append(sampled_net)
        if sampled_count:
            means.append(sampled_net / sampled_count)

    means.sort()
    nets.sort()
    def percentile(values, p):
        if not values:
            return None
        position = (len(values) - 1) * p
        lower = int(position)
        upper = min(lower + 1, len(values) - 1)
        weight = position - lower
        return values[lower] * (1 - weight) + values[upper] * weight

    return {
        "completed_trades": observed_count,
        "weeks": n_weeks,
        "observed_net_R": round(observed_net, 3),
        "observed_mean_R_per_trade": round(observed_net / observed_count, 5),
        "mean_R_ci95_low": round(percentile(means, 0.025), 5) if means else None,
        "mean_R_ci95_high": round(percentile(means, 0.975), 5) if means else None,
        "bootstrap_probability_mean_R_positive": round(sum(x > 0 for x in means) / len(means), 4) if means else None,
        "net_R_ci95_low": round(percentile(nets, 0.025), 3),
        "net_R_ci95_high": round(percentile(nets, 0.975), 3),
        "bootstrap_probability_net_R_positive": round(sum(x > 0 for x in nets) / len(nets), 4),
        "status": "diagnostic; weekly circular block bootstrap",
    }


async def fetch_research_historical_klines(session, symbol, interval, target, page_size=500):
    """Research-only backward pagination; production bot.py remains untouched."""
    if target <= 0:
        return []

    all_by_time = {}
    end_time = None
    max_pages = (target + page_size - 1) // page_size + 4
    url = f"{bot.BINGX_BASE}/openApi/swap/v2/quote/klines"

    for page_no in range(max_pages):
        params = {"symbol": symbol, "interval": interval, "limit": page_size}
        if end_time is not None:
            params["endTime"] = end_time

        payload = None
        for attempt in range(4):
            try:
                async with session.get(
                    url, params=params, timeout=aiohttp.ClientTimeout(total=20)
                ) as response:
                    if response.status in (418, 429, 500, 502, 503, 504):
                        retry_after = response.headers.get("Retry-After", "0")
                        try:
                            wait_s = max(float(retry_after), 0.5 * (2 ** attempt))
                        except (TypeError, ValueError):
                            wait_s = 0.5 * (2 ** attempt)
                        await asyncio.sleep(wait_s)
                        continue
                    if response.status != 200:
                        logging.warning(
                            "Research kline pagination stopped for %s %s: HTTP %s",
                            symbol, interval, response.status,
                        )
                        break
                    payload = await response.json(content_type=None)
                    break
            except Exception as exc:
                if attempt == 3:
                    logging.warning(
                        "Research kline request failed for %s %s page %s: %r",
                        symbol, interval, page_no + 1, exc,
                    )
                else:
                    await asyncio.sleep(0.5 * (2 ** attempt))

        raw = payload.get("data") if isinstance(payload, dict) else None
        if not raw:
            break

        batch_by_time = {}
        for item in raw:
            try:
                if isinstance(item, dict):
                    t = int(item.get("time"))
                    o, h, l, c = (
                        float(item.get("open")), float(item.get("high")),
                        float(item.get("low")), float(item.get("close")),
                    )
                    v = float(item.get("volume", 0) or 0)
                elif isinstance(item, (list, tuple)) and len(item) >= 6:
                    t = int(item[0])
                    o, h, l, c, v = (
                        float(item[1]), float(item[2]), float(item[3]),
                        float(item[4]), float(item[5]),
                    )
                else:
                    continue
                prices = (o, h, l, c)
                if (
                    t <= 0
                    or not all(math.isfinite(value) and value > 0 for value in prices)
                    or not math.isfinite(v)
                    or v < 0
                    or l > min(o, c)
                    or h < max(o, c)
                    or l > h
                ):
                    continue
                batch_by_time[t] = {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}
            except (TypeError, ValueError, OverflowError):
                continue

        if not batch_by_time:
            break
        batch = sorted(batch_by_time.values(), key=lambda candle: candle["t"])
        existing_min_t = min(all_by_time) if all_by_time else None
        if existing_min_t is not None:
            batch = [candle for candle in batch if candle["t"] < existing_min_t]
        if not batch:
            break

        for candle in batch:
            all_by_time[candle["t"]] = candle
        if len(all_by_time) >= target:
            break

        next_end_time = batch[0]["t"] - 1
        if end_time is not None and next_end_time >= end_time:
            logging.warning(
                "Research kline pagination did not move backwards for %s %s",
                symbol, interval,
            )
            break
        end_time = next_end_time
        await asyncio.sleep(0.05)

    candles = sorted(all_by_time.values(), key=lambda candle: candle["t"])
    if len(candles) < target:
        logging.warning(
            "Research history shortfall for %s %s: requested %s, received %s",
            symbol, interval, target, len(candles),
        )
    return candles[-target:]


async def load(session, coin, interval):
    candles = await fetch_research_historical_klines(
        session, f"{coin}-USDT", interval, TARGETS[interval]
    )
    interval_ms = {"1h": 60, "2h": 120, "4h": 240}[interval] * 60 * 1000
    now_ms = int(__import__("time").time() * 1000)
    return [c for c in candles if c.get("t") and now_ms - c["t"] >= interval_ms]



def fast_regimes(candles, period=14):
    """Linear-time equivalent of bot.classify_regime for research backtests."""
    n = len(candles)
    out = ["UNKNOWN"] * n
    if n < 2:
        return out

    trs, plus_dm, minus_dm = [], [], []
    for i in range(1, n):
        h, l = candles[i]["h"], candles[i]["l"]
        ph, pl, pc = candles[i - 1]["h"], candles[i - 1]["l"], candles[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        up, down = h - ph, pl - l
        plus_dm.append(up if (up > down and up > 0) else 0.0)
        minus_dm.append(down if (down > up and down > 0) else 0.0)

    atr = None
    adx = None
    atr_sum = plus_sum = minus_sum = None
    dx_values = []
    closes = []

    for idx, candle in enumerate(candles):
        closes.append(candle["c"])
        if idx == 0:
            continue
        j = idx - 1
        tr = trs[j]
        if j == period - 1:
            atr = sum(trs[:period]) / period
            atr_sum = sum(trs[:period])
            plus_sum = sum(plus_dm[:period])
            minus_sum = sum(minus_dm[:period])
        elif j >= period:
            atr = (atr * (period - 1) + tr) / period
            atr_sum = atr_sum - atr_sum / period + tr
            plus_sum = plus_sum - plus_sum / period + plus_dm[j]
            minus_sum = minus_sum - minus_sum / period + minus_dm[j]

        if j >= period - 1:
            denom = plus_sum + minus_sum
            dx_values.append(100 * abs(plus_sum - minus_sum) / denom if denom else 0.0)
            if len(dx_values) == period:
                adx = sum(dx_values[:period]) / period
            elif len(dx_values) > period:
                adx = (adx * (period - 1) + dx_values[-1]) / period

        if idx < 29:
            continue
        # bot.compute_adx returns None until 2*period candles.
        # Its DX series has period-valid values beginning at candle index 2*period.
        if idx < period * 2:
            adx_value = None
        else:
            adx_value = adx
        price = candle["c"]
        atr_pct = (atr / price * 100) if (atr and price) else 0.0
        if atr_pct > bot.ATR_VOLATILE_PCT:
            out[idx] = "VOLATILE"
        elif adx_value is None:
            out[idx] = "UNKNOWN"
        elif adx_value < bot.ADX_TREND_THRESHOLD:
            out[idx] = "RANGE"
        else:
            sma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else None
            sma50 = sum(closes[-50:]) / 50 if len(closes) >= 50 else None
            if sma20 and sma50:
                out[idx] = "TREND_UP" if sma20 > sma50 else "TREND_DOWN"
            else:
                out[idx] = "UNKNOWN"
    return out


def validated_fast_regimes(candles):
    """Cross-check the optimized regime calculation against production logic."""
    fast = fast_regimes(candles)
    if len(candles) < 30:
        return fast
    # Deterministic spread of checks, including early and late history.
    checks = sorted(set([29, 30, 55, len(candles) // 4, len(candles) // 2,
                         (3 * len(candles)) // 4, len(candles) - 1]))
    for idx in checks:
        if idx >= 0 and idx < len(candles):
            expected = bot.classify_regime(candles, idx)
            if fast[idx] != expected:
                raise RuntimeError(
                    f"fast regime mismatch at idx={idx}: {fast[idx]} != {expected}"
                )
    return fast


async def main():
    validate_concurrency_metrics()
    validate_portfolio_cap()
    validate_execution_diagnostics()
    validate_gap_execution_comparison()
    validate_nested_selection_rules()
    errors, results, all_rows = [], [], []
    regimes_cache = {}
    htf_cache = {}
    market_regimes_cache = {}
    market_regime_age_cache = {}
    trades_cache = {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        cache = {}
        intervals_needed = sorted(
            {cfg["interval"] for cfg in CONFIGS}
            | {cfg["htf"] for cfg in CONFIGS if cfg.get("htf")}
            | {cfg["market_htf"] for cfg in CONFIGS if cfg.get("market_htf")}
        )
        interval_ms_map = {"1h": 3600000, "2h": 7200000, "4h": 14400000}
        # Preload all histories first so every coin in an interval uses the same
        # UTC calendar boundaries rather than a coin-specific fraction of its data.
        for interval in intervals_needed:
            for coin in COINS:
                key = (coin, interval)
                if key not in cache:
                    try:
                        cache[key] = await load(session, coin, interval)
                    except Exception:
                        cache[key] = []

        interval_bounds = {}
        warmup_bars = bot.BT_ZONE_LOOKBACK + bot.BT_PIVOT_WINDOW + 2
        for interval in intervals_needed:
            histories = [cache.get((coin, interval), []) for coin in COINS]
            if not histories or any(len(history) < 500 for history in histories):
                continue
            common_start = max(history[0]["t"] for history in histories)
            common_end = min(history[-1]["t"] for history in histories)
            evaluation_start = common_start + warmup_bars * interval_ms_map[interval]
            if common_end <= evaluation_start:
                errors.append({
                    "interval": interval,
                    "error": "insufficient common UTC history after indicator warm-up",
                })
                continue
            interval_bounds[interval] = (common_start, evaluation_start, common_end)

        # Optional apples-to-apples sensitivity: reuse evaluation dates from the
        # 11-coin reference run when rerunning the 10-coin universe without ZEC.
        # This isolates universe composition from the longer history unlocked by
        # removing ZEC. A separate unanchored run measures the longer-history effect.
        bounds_reference = os.getenv("BT_BOUNDS_REFERENCE")
        if bounds_reference:
            reference_path = Path(bounds_reference)
            try:
                reference_windows = json.loads(reference_path.read_text()).get("calendar_windows", {})
            except Exception as exc:
                reference_windows = {}
                errors.append({
                    "bounds_reference": bounds_reference,
                    "error": f"could not read reference calendar windows: {exc}",
                })
            for interval, (common_start, _, _) in list(interval_bounds.items()):
                reference = reference_windows.get(interval)
                if not reference:
                    errors.append({
                        "interval": interval,
                        "error": "reference run is missing calendar bounds for interval",
                        "bounds_reference": bounds_reference,
                    })
                    continue
                reference_start = int(reference["evaluation_start_utc"])
                reference_end = int(reference["evaluation_end_utc"])
                histories = [cache.get((coin, interval), []) for coin in COINS]
                uncovered = [
                    coin for coin, history in zip(COINS, histories)
                    if not history or history[0]["t"] > reference_start or history[-1]["t"] < reference_end
                ]
                if uncovered:
                    errors.append({
                        "interval": interval,
                        "error": "one or more histories do not cover the reference evaluation window",
                        "coins": uncovered,
                        "reference_start_utc": reference_start,
                        "reference_end_utc": reference_end,
                    })
                    continue
                if reference_end <= reference_start:
                    errors.append({
                        "interval": interval,
                        "error": "invalid reference calendar bounds",
                        "reference_start_utc": reference_start,
                        "reference_end_utc": reference_end,
                    })
                    continue
                interval_bounds[interval] = (common_start, reference_start, reference_end)

        for cfg in CONFIGS:
            interval = cfg["interval"]
            for coin in COINS:
                try:
                    key = (coin, interval)
                    if key not in cache:
                        cache[key] = await load(session, coin, interval)
                    candles = cache[key]
                    if len(candles) < 500:
                        errors.append({"coin": coin, "interval": interval,
                                       "error": f"only {len(candles)} closed candles"})
                        continue
                    if interval not in interval_bounds:
                        errors.append({"coin": coin, "interval": interval,
                                       "error": "common UTC calendar bounds unavailable"})
                        continue
                    common_start, evaluation_start, common_end = interval_bounds[interval]
                    candle_times = [c["t"] for c in candles]
                    evaluation_start_idx = bisect.bisect_left(candle_times, evaluation_start)
                    split_time = int(evaluation_start + (common_end - evaluation_start) * TRAIN_FRACTION)
                    split = bisect.bisect_left(candle_times, split_time)
                    evaluation_end_idx = bisect.bisect_right(candle_times, common_end)
                    if split <= evaluation_start_idx or evaluation_end_idx <= split:
                        errors.append({"coin": coin, "interval": interval,
                                       "error": "invalid train/holdout boundaries"})
                        continue
                    regime_key = (coin, interval)
                    if regime_key not in regimes_cache:
                        regimes_cache[regime_key] = validated_fast_regimes(candles)
                    regimes = regimes_cache[regime_key]
                    htf_regimes = None
                    if cfg.get("htf"):
                        htf_key = (coin, cfg["htf"])
                        if htf_key not in cache:
                            cache[htf_key] = await load(session, coin, cfg["htf"])
                        high_candles = cache[htf_key]
                        if htf_key not in regimes_cache:
                            regimes_cache[htf_key] = validated_fast_regimes(high_candles)
                        high_regimes = regimes_cache[htf_key]
                        high_times = [c["t"] for c in high_candles]
                        lower_ms = {"1h": 3600000, "2h": 7200000, "4h": 14400000}[interval]
                        high_ms = {"1h": 3600000, "2h": 7200000, "4h": 14400000}[cfg["htf"]]
                        htf_regimes = []
                        for candle in candles:
                            cutoff = candle["t"] + lower_ms - high_ms
                            hi = bisect.bisect_right(high_times, cutoff) - 1
                            htf_regimes.append(high_regimes[hi] if hi >= 0 else "UNKNOWN")
                        htf_cache[regime_key] = htf_regimes
                    market_regimes = None
                    market_regime_age = None
                    if cfg.get("market_htf"):
                        market_key = (coin, interval, cfg["market_htf"])
                        if market_key not in market_regimes_cache:
                            benchmark_key = ("BTC", cfg["market_htf"])
                            benchmark_candles = cache.get(benchmark_key, [])
                            if benchmark_candles:
                                if benchmark_key not in regimes_cache:
                                    regimes_cache[benchmark_key] = validated_fast_regimes(benchmark_candles)
                                benchmark_regimes = regimes_cache[benchmark_key]
                                benchmark_times = [c["t"] for c in benchmark_candles]
                                regime_ages = []
                                current_regime, current_age = None, 0
                                for benchmark_regime in benchmark_regimes:
                                    if benchmark_regime == current_regime:
                                        current_age += 1
                                    else:
                                        current_regime, current_age = benchmark_regime, 1
                                    regime_ages.append(current_age)
                                lower_ms = interval_ms_map[interval]
                                higher_ms = interval_ms_map[cfg["market_htf"]]
                                aligned, aligned_ages = [], []
                                for candle in candles:
                                    cutoff = candle["t"] + lower_ms - higher_ms
                                    hi = bisect.bisect_right(benchmark_times, cutoff) - 1
                                    aligned.append(benchmark_regimes[hi] if hi >= 0 else "UNKNOWN")
                                    aligned_ages.append(regime_ages[hi] if hi >= 0 else 0)
                                market_regimes_cache[market_key] = aligned
                                market_regime_age_cache[market_key] = aligned_ages
                            else:
                                errors.append({"coin": "BTC", "interval": cfg["market_htf"],
                                               "error": "BTC benchmark history unavailable"})
                                market_regimes_cache[market_key] = ["UNKNOWN"] * len(candles)
                                market_regime_age_cache[market_key] = [0] * len(candles)
                        market_regimes = market_regimes_cache[market_key]
                        market_regime_age = market_regime_age_cache[market_key]
                    # Train and holdout are independent evaluation windows. Historical
                    # candles remain available for causal indicator/pivot warm-up, but
                    # pending setups and open positions do not cross the boundary.
                    train_trades = run_window(
                        candles, cfg, regimes, htf_regimes,
                        start_idx=evaluation_start_idx, end_idx=split, market_regimes=market_regimes,
                        market_regime_age=market_regime_age
                    )
                    test_trades = run_window(
                        candles, cfg, regimes, htf_regimes,
                        start_idx=split, end_idx=evaluation_end_idx, market_regimes=market_regimes,
                        market_regime_age=market_regime_age
                    )
                    trades_cache[(cfg["name"], coin, "train")] = train_trades
                    trades_cache[(cfg["name"], coin, "holdout")] = test_trades
                    train_days = max(1, (split_time - evaluation_start) / 86400000)
                    test_days = max(1, (common_end - split_time) / 86400000)
                    for period, trades, days in (
                        ("train", train_trades, train_days), ("holdout", test_trades, test_days)
                    ):
                        row = {
                            "config": cfg["name"], "coin": coin, "period": period,
                            "candles": len(candles),
                            "evaluation_start_utc": evaluation_start,
                            "split_utc": split_time, "evaluation_end_utc": common_end,
                            **metrics(trades, days),
                            **execution_diagnostics(trades),
                        }
                        all_rows.append(row)
                    print(f"{cfg['name']} {coin}: train={len(train_trades)}, holdout={len(test_trades)}")
                except Exception as exc:
                    errors.append({"coin": coin, "interval": interval, "error": repr(exc)})

    summaries = []
    cost_stress = []
    portfolio_risk_caps = []
    for cfg in CONFIGS:
        for period in ("train", "holdout"):
            rows = [r for r in all_rows if r["config"] == cfg["name"] and r["period"] == period]
            trades = []
            for coin in COINS:
                trades.extend(
                    {**trade, "coin": coin}
                    for trade in trades_cache.get((cfg["name"], coin, period), [])
                )
            _, evaluation_start, common_end = interval_bounds[cfg["interval"]]
            split_time = int(evaluation_start + (common_end - evaluation_start) * TRAIN_FRACTION)
            days = (
                max(1, (split_time - evaluation_start) / 86400000)
                if period == "train"
                else max(1, (common_end - split_time) / 86400000)
            )
            summary = {"config": cfg["name"], "period": period,
                       **metrics(trades, days),
                       **execution_diagnostics(trades)}
            summaries.append(summary)

            # True portfolio slot-cap simulation. This skips entries at the time
            # they would have been opened, rather than merely reporting overlap.
            for max_positions in (1, 2, 3, 5):
                accepted, skipped, peak_open = simulate_portfolio_cap(trades, max_positions)
                cap_base = metrics(accepted, days)
                cap_row = {
                    "config": cfg["name"], "period": period,
                    "max_open_positions": max_positions,
                    "accepted_trade_count": len(accepted),
                    "skipped_signal_count": skipped,
                    "simulated_peak_open_positions": peak_open,
                    **cap_base,
                }
                for extra_cost_r in (0.15, 0.20):
                    stressed = metrics(accepted, days, extra_cost_r=extra_cost_r)
                    suffix = f"{extra_cost_r:.2f}R"
                    cap_row[f"net_R_after_extra_{suffix}"] = stressed["net_R"]
                    cap_row[f"PF_after_extra_{suffix}"] = stressed["profit_factor"]
                portfolio_risk_caps.append(cap_row)
            base_stats = summary
            previous_stats = base_stats
            for extra_cost_r in (0.05, 0.10, 0.15, 0.20, 0.25):
                stressed_stats = metrics(trades, days, extra_cost_r=extra_cost_r)
                validate_cost_stress_step(
                    base_stats, stressed_stats, extra_cost_r,
                    previous=previous_stats,
                    context=f"{cfg['name']} {period}",
                )
                cost_stress.append({
                    "config": cfg["name"], "period": period,
                    "extra_cost_R_per_trade": extra_cost_r,
                    **stressed_stats,
                })
                previous_stats = stressed_stats

    # Five sequential out-of-sample windows. Each fold starts flat, uses
    # only past candles for warm-up, and censors positions that remain open at
    # the fold boundary. No fold can borrow a future exit from a later window.
    walk_forward = []
    shortlist = {
        "M7_2h_long_dual_breakout_retest_rr_2_0_regime_flip",
        "M8_2h_long_dual_breakout_retest_rr_2_0_time_stop_6",
        "A_4h_current_short_only",
        "G1_4h_short_confirmed_by_btc4h",
        "G2_4h_short_local_and_btc4h",
        "G3_4h_long_confirmed_by_btc4h",
        "G4_4h_long_local_and_btc4h",
        "H1_4h_short_time_stop_6",
        "H2_4h_short_time_stop_12",
        "H3_4h_short_dual_btc_time_stop_6",
        "H4_4h_long_dual_btc_time_stop_6",
        "I1_4h_both_directions_dual_btc",
        "I2_4h_both_directions_dual_btc_time_stop_6",
        "I3_4h_both_directions_dual_btc_time_stop_12",
        "J1_4h_short_btc_regime_flip_exit",
        "J2_4h_short_dual_regime_flip_exit",
        "J3_4h_long_dual_regime_flip_exit",
        "J4_4h_both_dual_regime_flip_exit",
        "K1_4h_short_breakeven_after_1R",
        "K2_4h_short_breakeven_after_0_75R",
        "K3_2h_long_rr_2_5_breakeven_after_1R",
        "K4_2h_long_rr_2_5_breakeven_after_0_75R",
        "B_1h_current_short_only",
        "B1_1h_long_only",
        "C_1h_balanced_both_directions",
        "D_1h_more_opportunities",
        "E_1h_volume_filter_removed",
        "F2_1h_long_confirmed_by_4h",
        "B2_2h_current_short_only",
        "B3_2h_long_only",
        "C2_2h_balanced_both_directions",
        "F_2h_long_confirmed_by_4h",
        "F3_2h_long_confirmed_by_4h_strict",
        "F4_2h_long_confirmed_by_4h_balanced",
        "F5_1h_short_confirmed_by_4h",
        "F6_1h_both_directions_confirmed_by_4h",
        "N1_1h_long_local_and_btc4h_rr_2_0_strict",
        "N2_1h_short_local_and_btc4h_rr_2_0_strict",
        "N3_1h_long_btc4h_persistence_2_rr_2_0",
        "N4_1h_short_btc4h_persistence_2_rr_2_0",
        "N5_1h_long_n1_regime_flip_exit_rr_2_0",
        "N6_1h_long_n1_time_stop_12_rr_2_0",
        "N7_1h_long_n1_breakeven_after_0_75R_rr_2_0",
        "N8_1h_long_n1_breakeven_after_1R_rr_2_0",
        "P1_1h_long_n1_gap_aware_stop_rr_2_0",
        "P2_1h_short_n2_gap_aware_stop_rr_2_0",
        "P3_1h_long_n3_persistence_gap_aware_stop_rr_2_0",
        "P4_1h_short_n4_persistence_gap_aware_stop_rr_2_0",
        "F7_2h_short_confirmed_by_4h",
        "F8_2h_long_confirmed_by_4h_rr_1_5",
        "F9_2h_long_confirmed_by_4h_rr_2_5",
        "F10_2h_long_confirmed_by_local_and_4h",
        "F11_2h_short_confirmed_by_local_and_4h",
        "F12_2h_long_dual_htf_strict",
        "F13_2h_short_dual_htf_strict",
        "F14_2h_long_confirmed_by_4h_rr_2_5_strict",
        "F15_2h_long_dual_htf_rr_2_5",
        "F16_2h_short_confirmed_by_4h_rr_2_5",
        "F17_2h_long_btc4h_rr_2_5_strict",
        "F18_2h_short_btc4h_rr_2_5_strict",
        "F19_2h_long_local_and_btc4h_rr_2_5_strict",
        "F20_2h_short_local_and_btc4h_rr_2_5_strict",
        "F21_2h_long_btc4h_rr_2_0_strict",
        "F22_2h_long_local_and_btc4h_rr_2_0_strict",
        "F23_2h_short_btc4h_rr_2_0_strict",
        "F24_2h_short_local_and_btc4h_rr_2_0_strict",
        "F25_2h_long_btc4h_rr_1_5_strict",
        "F26_2h_long_local_and_btc4h_rr_1_5_strict",
        "F27_2h_short_btc4h_rr_1_5_strict",
        "F28_2h_short_local_and_btc4h_rr_1_5_strict",
        "O1_2h_long_btc4h_persistence_2_rr_2_0",
        "O2_2h_long_local_and_btc4h_persistence_2_rr_2_0",
        "L1_4h_short_rr_1_5",
        "L2_4h_short_rr_2_5",
        "L3_4h_short_btc4h_rr_1_5",
        "L4_4h_short_btc4h_rr_2_5",
        "L5_4h_short_dual_btc_rr_1_5",
        "L6_4h_short_dual_btc_rr_2_5",
        "M1_4h_short_dual_breakout_retest_rr_2_0",
        "M2_4h_long_dual_breakout_retest_rr_2_0",
        "M3_2h_short_dual_btc_breakout_retest_rr_2_0_strict",
        "M4_2h_long_dual_btc_breakout_retest_rr_2_0_strict",
        "M5_2h_short_dual_btc_breakout_retest_rr_1_5_strict",
        "M6_2h_long_dual_btc_breakout_retest_rr_1_5_strict",
    }
    folds = [(0.20, 0.36), (0.36, 0.52), (0.52, 0.68), (0.68, 0.84), (0.84, 1.00)]
    for cfg in CONFIGS:
        if cfg["name"] not in shortlist:
            continue
        bounds = interval_bounds.get(cfg["interval"])
        if not bounds:
            continue
        _, evaluation_start, common_end = bounds
        calendar_span = common_end - evaluation_start
        for fold_no, (start_frac, end_frac) in enumerate(folds, start=1):
            fold_start_utc = int(evaluation_start + calendar_span * start_frac)
            fold_end_utc = int(evaluation_start + calendar_span * end_frac)
            fold_trades = []
            fold_coin_rows = []
            for coin in COINS:
                candles = cache.get((coin, cfg["interval"]), [])
                if len(candles) < 500:
                    continue
                candle_times = [c["t"] for c in candles]
                start_idx = bisect.bisect_left(candle_times, fold_start_utc)
                end_idx = bisect.bisect_left(candle_times, fold_end_utc)
                if end_idx <= start_idx + 30:
                    continue
                regime_key = (coin, cfg["interval"])
                regimes = regimes_cache[regime_key]
                htf_regimes = htf_cache.get(regime_key)
                market_regimes = (
                    market_regimes_cache.get((coin, cfg["interval"], cfg["market_htf"]))
                    if cfg.get("market_htf") else None
                )
                market_regime_age = (
                    market_regime_age_cache.get((coin, cfg["interval"], cfg["market_htf"]))
                    if cfg.get("market_htf") else None
                )
                selected = run_window(
                    candles, cfg, regimes, htf_regimes,
                    start_idx=start_idx, end_idx=end_idx, market_regimes=market_regimes,
                    market_regime_age=market_regime_age,
                )
                fold_trades.extend(selected)
                days = max(1, (fold_end_utc - fold_start_utc) / 86400000)
                coin_row = {
                    "config": cfg["name"], "fold": fold_no, "coin": coin,
                    "start_fraction": start_frac, "end_fraction": end_frac,
                    "start_utc": fold_start_utc, "end_utc": fold_end_utc,
                    **metrics(selected, days),
                    **execution_diagnostics(selected),
                }
                fold_coin_rows.append(add_cost_stress(coin_row, selected, days))
            fold_days = max(1, (fold_end_utc - fold_start_utc) / 86400000)
            fold_row = {
                "config": cfg["name"], "fold": fold_no,
                "start_fraction": start_frac, "end_fraction": end_frac,
                "start_utc": fold_start_utc, "end_utc": fold_end_utc,
                **metrics(fold_trades, fold_days),
                **execution_diagnostics(fold_trades),
            }
            walk_forward.append(add_cost_stress(fold_row, fold_trades, fold_days))
            walk_forward.extend(fold_coin_rows)

    # Additional denser walk-forward: retain the first 20% as initial history,
    # then evaluate seven smaller, contiguous, non-overlapping windows.
    walk_forward_dense = []
    dense_folds = [
        (0.20 + 0.80 * idx / 7, 0.20 + 0.80 * (idx + 1) / 7)
        for idx in range(7)
    ]
    for cfg in CONFIGS:
        if cfg["name"] not in shortlist:
            continue
        bounds = interval_bounds.get(cfg["interval"])
        if not bounds:
            continue
        _, evaluation_start, common_end = bounds
        calendar_span = common_end - evaluation_start
        for fold_no, (start_frac, end_frac) in enumerate(dense_folds, start=1):
            fold_start_utc = int(evaluation_start + calendar_span * start_frac)
            fold_end_utc = int(evaluation_start + calendar_span * end_frac)
            fold_trades = []
            for coin in COINS:
                candles = cache.get((coin, cfg["interval"]), [])
                if len(candles) < 500:
                    continue
                candle_times = [c["t"] for c in candles]
                start_idx = bisect.bisect_left(candle_times, fold_start_utc)
                end_idx = bisect.bisect_left(candle_times, fold_end_utc)
                if end_idx <= start_idx + 30:
                    continue
                regime_key = (coin, cfg["interval"])
                regimes = regimes_cache[regime_key]
                htf_regimes = htf_cache.get(regime_key)
                market_regimes = (
                    market_regimes_cache.get((coin, cfg["interval"], cfg["market_htf"]))
                    if cfg.get("market_htf") else None
                )
                market_regime_age = (
                    market_regime_age_cache.get((coin, cfg["interval"], cfg["market_htf"]))
                    if cfg.get("market_htf") else None
                )
                fold_trades.extend(run_window(
                    candles, cfg, regimes, htf_regimes,
                    start_idx=start_idx, end_idx=end_idx, market_regimes=market_regimes,
                    market_regime_age=market_regime_age,
                ))
            fold_days = max(1, (fold_end_utc - fold_start_utc) / 86400000)
            dense_row = {
                "config": cfg["name"], "fold": fold_no,
                "start_fraction": round(start_frac, 6), "end_fraction": round(end_frac, 6),
                "start_utc": fold_start_utc, "end_utc": fold_end_utc,
                **metrics(fold_trades, fold_days),
                **execution_diagnostics(fold_trades),
            }
            walk_forward_dense.append(add_cost_stress(dense_row, fold_trades, fold_days))

    # Additional 1h regime-stability check: fixed 6-week forward windows after
    # a 26-week initial history. Parameters are frozen; every window starts flat,
    # uses only earlier candles for indicator warm-up, and censors boundary trades.
    # These windows are diagnostic OOS slices, not a parameter-tuning surface.
    rolling_walk_forward = []
    rolling_initial_days = 182
    rolling_test_days = 42
    rolling_initial_ms = rolling_initial_days * 86400000
    rolling_test_ms = rolling_test_days * 86400000
    for cfg in CONFIGS:
        if cfg["interval"] != "1h":
            continue
        bounds = interval_bounds.get("1h")
        if not bounds:
            continue
        _, evaluation_start, common_end = bounds
        test_start_utc = evaluation_start + rolling_initial_ms
        fold_no = 1
        while test_start_utc + rolling_test_ms <= common_end:
            test_end_utc = test_start_utc + rolling_test_ms
            fold_trades = []
            for coin in COINS:
                candles = cache.get((coin, "1h"), [])
                if len(candles) < 500:
                    continue
                candle_times = [c["t"] for c in candles]
                start_idx = bisect.bisect_left(candle_times, test_start_utc)
                end_idx = bisect.bisect_left(candle_times, test_end_utc)
                if end_idx <= start_idx + 30:
                    continue
                regime_key = (coin, "1h")
                regimes = regimes_cache[regime_key]
                htf_regimes = htf_cache.get(regime_key)
                market_regimes = (
                    market_regimes_cache.get((coin, "1h", cfg["market_htf"]))
                    if cfg.get("market_htf") else None
                )
                market_regime_age = (
                    market_regime_age_cache.get((coin, "1h", cfg["market_htf"]))
                    if cfg.get("market_htf") else None
                )
                fold_trades.extend(run_window(
                    candles, cfg, regimes, htf_regimes,
                    start_idx=start_idx, end_idx=end_idx,
                    market_regimes=market_regimes,
                    market_regime_age=market_regime_age,
                ))
            fold_days = max(1, (test_end_utc - test_start_utc) / 86400000)
            rolling_row = {
                "config": cfg["name"],
                "fold": fold_no,
                "initial_history_days": rolling_initial_days,
                "test_window_days": rolling_test_days,
                "test_start_utc": test_start_utc,
                "test_end_utc": test_end_utc,
                **metrics(fold_trades, fold_days),
                **execution_diagnostics(fold_trades),
            }
            rolling_walk_forward.append(add_cost_stress(rolling_row, fold_trades, fold_days))
            test_start_utc = test_end_utc
            fold_no += 1

    # Additional shorter 21-day OOS windows detect short-lived regime dependence
    # that can be hidden by six-week aggregation. Parameters remain fixed and every
    # window starts flat after the same 182-day causal warm-up.
    rolling_21d_walk_forward = []
    rolling_21d_test_days = 21
    rolling_21d_test_ms = rolling_21d_test_days * 86400000
    for cfg in CONFIGS:
        if cfg["interval"] != "1h":
            continue
        bounds = interval_bounds.get("1h")
        if not bounds:
            continue
        _, evaluation_start, common_end = bounds
        test_start_utc = evaluation_start + rolling_initial_ms
        fold_no = 1
        while test_start_utc + rolling_21d_test_ms <= common_end:
            test_end_utc = test_start_utc + rolling_21d_test_ms
            fold_trades = []
            for coin in COINS:
                candles = cache.get((coin, "1h"), [])
                if len(candles) < 500:
                    continue
                candle_times = [c["t"] for c in candles]
                start_idx = bisect.bisect_left(candle_times, test_start_utc)
                end_idx = bisect.bisect_left(candle_times, test_end_utc)
                if end_idx <= start_idx + 30:
                    continue
                regime_key = (coin, "1h")
                regimes = regimes_cache[regime_key]
                htf_regimes = htf_cache.get(regime_key)
                market_regimes = (
                    market_regimes_cache.get((coin, "1h", cfg["market_htf"]))
                    if cfg.get("market_htf") else None
                )
                market_regime_age = (
                    market_regime_age_cache.get((coin, "1h", cfg["market_htf"]))
                    if cfg.get("market_htf") else None
                )
                fold_trades.extend(run_window(
                    candles, cfg, regimes, htf_regimes,
                    start_idx=start_idx, end_idx=end_idx,
                    market_regimes=market_regimes,
                    market_regime_age=market_regime_age,
                ))
            fold_days = max(1, (test_end_utc - test_start_utc) / 86400000)
            rolling_21d_row = {
                "config": cfg["name"], "fold": fold_no,
                "initial_history_days": rolling_initial_days,
                "test_window_days": rolling_21d_test_days,
                "test_start_utc": test_start_utc, "test_end_utc": test_end_utc,
                **metrics(fold_trades, fold_days),
                **execution_diagnostics(fold_trades),
            }
            rolling_21d_walk_forward.append(add_cost_stress(rolling_21d_row, fold_trades, fold_days))
            test_start_utc = test_end_utc
            fold_no += 1

    # Nested, chronological model-selection check. For each interval, choose a
    # predeclared candidate using only earlier walk-forward folds, then score it
    # on the next fold. This is stricter than selecting the best config after
    # inspecting all five folds. Ranking uses the worse of both mandatory cost stresses.
    aggregate_wf = [r for r in walk_forward if "coin" not in r]
    nested_walk_forward = []

    def combine_stressed_fold_rows(rows):
        total_trades = sum(int(r.get("trades", 0)) for r in rows)
        net = sum(float(r.get("net_R_after_extra_0.15R", 0.0)) for r in rows)
        gross_win = sum(float(r.get("gross_profit_R_after_extra_0.15R", 0.0)) for r in rows)
        gross_loss = sum(float(r.get("gross_loss_R_after_extra_0.15R", 0.0)) for r in rows)
        combined_pf = (
            round(gross_win / gross_loss, 3) if gross_loss > 0
            else (999 if gross_win > 0 else 0)
        )
        net_020 = sum(float(r.get("net_R_after_extra_0.20R", 0.0)) for r in rows)
        gross_win_020 = sum(float(r.get("gross_profit_R_after_extra_0.20R", 0.0)) for r in rows)
        gross_loss_020 = sum(float(r.get("gross_loss_R_after_extra_0.20R", 0.0)) for r in rows)
        pf_020 = (
            round(gross_win_020 / gross_loss_020, 3) if gross_loss_020 > 0
            else (999 if gross_win_020 > 0 else 0)
        )
        return {
            "trades": total_trades,
            "net_R_after_extra_0.15R": round(net, 3),
            "PF_after_extra_0.15R": combined_pf,
            "net_R_after_extra_0.20R": round(net_020, 3),
            "PF_after_extra_0.20R": pf_020,
            "worst_stressed_net_R": round(min(net, net_020), 3),
            "max_fold_drawdown_R": round(max(
                (float(r.get("max_drawdown_R_after_extra_0.15R", 0.0)) for r in rows), default=0.0
            ), 3),
        }

    for interval in sorted({cfg["interval"] for cfg in CONFIGS}):
        candidates = [
            cfg for cfg in CONFIGS
            if cfg["interval"] == interval and cfg["name"] in shortlist
        ]
        interval_folds = sorted({
            int(r["fold"]) for r in aggregate_wf
            if r["config"] in {cfg["name"] for cfg in candidates}
        })
        for test_fold in interval_folds:
            prior_folds = [fold for fold in interval_folds if fold < test_fold]
            if len(prior_folds) < 2:
                nested_walk_forward.append({
                    "interval": interval,
                    "test_fold": test_fold,
                    "selection_folds": prior_folds,
                    "selected_config": None,
                    "status": "insufficient prior folds; require at least 2",
                })
                continue
            ranked = []
            for cfg in candidates:
                prior_rows = [
                    r for r in aggregate_wf
                    if r["config"] == cfg["name"] and int(r["fold"]) in prior_folds
                ]
                prior_by_fold = {int(r["fold"]): r for r in prior_rows}
                # Avoid selecting on one aggregate winner: each prior fold must
                # have enough trades and remain profitable at both required cost levels.
                # Selection uses the worse of +0.15R/+0.20R to reduce cost-specific tuning.
                if any(
                    not nested_fold_is_eligible(prior_by_fold.get(fold), 10)
                    for fold in prior_folds
                ):
                    continue
                train_stats = combine_stressed_fold_rows(prior_rows)
                if nested_stats_is_eligible(train_stats):
                    ranked.append((train_stats, cfg))
            if not ranked:
                nested_walk_forward.append({
                    "interval": interval,
                    "test_fold": test_fold,
                    "selection_folds": prior_folds,
                    "selected_config": None,
                    "status": "no_candidate_met_prior-fold minimums",
                })
                continue
            train_stats, selected_cfg = max(
                ranked,
                key=lambda item: nested_selection_rank(item[0]),
            )
            test_rows = [
                r for r in aggregate_wf
                if r["config"] == selected_cfg["name"] and int(r["fold"]) == test_fold
            ]
            if not test_rows:
                nested_walk_forward.append({
                    "interval": interval,
                    "test_fold": test_fold,
                    "selection_folds": prior_folds,
                    "selected_config": selected_cfg["name"],
                    "status": "missing test-fold result",
                })
                continue
            test_row = test_rows[0]
            nested_walk_forward.append({
                "interval": interval,
                "test_fold": test_fold,
                "selection_folds": prior_folds,
                "selected_config": selected_cfg["name"],
                "selection_trades": train_stats["trades"],
                "selection_net_R_after_extra_0.15R": train_stats["net_R_after_extra_0.15R"],
                "selection_PF_after_extra_0.15R": train_stats["PF_after_extra_0.15R"],
                "test_trades": test_row["trades"],
                "test_win_rate_pct": test_row["win_rate_pct"],
                "test_profit_factor": test_row["profit_factor"],
                "test_net_R": test_row["net_R"],
                "test_net_R_after_extra_0.05R": test_row["net_R_after_extra_0.05R"],
                "test_PF_after_extra_0.05R": test_row["PF_after_extra_0.05R"],
                "test_net_R_after_extra_0.10R": test_row["net_R_after_extra_0.10R"],
                "test_PF_after_extra_0.10R": test_row["PF_after_extra_0.10R"],
                "test_net_R_after_extra_0.15R": test_row["net_R_after_extra_0.15R"],
                "test_PF_after_extra_0.15R": test_row["PF_after_extra_0.15R"],
                "test_net_R_after_extra_0.20R": test_row["net_R_after_extra_0.20R"],
                "test_PF_after_extra_0.20R": test_row["PF_after_extra_0.20R"],
                "test_net_R_after_extra_0.25R": test_row["net_R_after_extra_0.25R"],
                "test_PF_after_extra_0.25R": test_row["PF_after_extra_0.25R"],
                "test_max_drawdown_R": test_row["max_drawdown_R"],
                "test_max_concurrent_positions": test_row.get("max_concurrent_positions"),
                "test_avg_concurrent_positions": test_row.get("avg_concurrent_positions"),
                "status": "evaluated",
            })

    # Nested check over the seven denser folds. Require at least three prior
    # folds, >=8 trades in every prior fold, and positive PF/net R after both
    # mandatory cost stresses before a candidate can be selected.
    aggregate_dense_wf = walk_forward_dense
    nested_walk_forward_dense = []
    for interval in sorted({cfg["interval"] for cfg in CONFIGS}):
        candidates = [
            cfg for cfg in CONFIGS
            if cfg["interval"] == interval and cfg["name"] in shortlist
        ]
        candidate_names = {cfg["name"] for cfg in candidates}
        interval_folds = sorted({
            int(row["fold"]) for row in aggregate_dense_wf
            if row["config"] in candidate_names
        })
        for test_fold in interval_folds:
            prior_folds = [fold for fold in interval_folds if fold < test_fold]
            if len(prior_folds) < 3:
                nested_walk_forward_dense.append({
                    "interval": interval, "test_fold": test_fold,
                    "selection_folds": prior_folds, "selected_config": None,
                    "status": "insufficient prior folds; require at least 3",
                })
                continue
            ranked = []
            for cfg in candidates:
                prior_rows = [
                    row for row in aggregate_dense_wf
                    if row["config"] == cfg["name"] and int(row["fold"]) in prior_folds
                ]
                by_fold = {int(row["fold"]): row for row in prior_rows}
                if any(
                    not nested_fold_is_eligible(by_fold.get(fold), 8)
                    for fold in prior_folds
                ):
                    continue
                stats = combine_stressed_fold_rows(prior_rows)
                if nested_stats_is_eligible(stats):
                    ranked.append((stats, cfg))
            if not ranked:
                nested_walk_forward_dense.append({
                    "interval": interval, "test_fold": test_fold,
                    "selection_folds": prior_folds, "selected_config": None,
                    "status": "no candidate met prior-fold minimums",
                })
                continue
            train_stats, selected_cfg = max(
                ranked,
                key=lambda item: nested_selection_rank(item[0]),
            )
            test_rows = [
                row for row in aggregate_dense_wf
                if row["config"] == selected_cfg["name"] and int(row["fold"]) == test_fold
            ]
            if not test_rows:
                nested_walk_forward_dense.append({
                    "interval": interval, "test_fold": test_fold,
                    "selection_folds": prior_folds, "selected_config": selected_cfg["name"],
                    "status": "missing test-fold result",
                })
                continue
            test_row = test_rows[0]
            nested_walk_forward_dense.append({
                "interval": interval, "test_fold": test_fold,
                "selection_folds": prior_folds, "selected_config": selected_cfg["name"],
                "selection_trades": train_stats["trades"],
                "selection_net_R_after_extra_0.15R": train_stats["net_R_after_extra_0.15R"],
                "selection_PF_after_extra_0.15R": train_stats["PF_after_extra_0.15R"],
                "selection_net_R_after_extra_0.20R": train_stats["net_R_after_extra_0.20R"],
                "selection_PF_after_extra_0.20R": train_stats["PF_after_extra_0.20R"],
                "selection_worst_stressed_net_R": train_stats["worst_stressed_net_R"],
                "test_trades": test_row["trades"],
                "test_win_rate_pct": test_row["win_rate_pct"],
                "test_profit_factor": test_row["profit_factor"],
                "test_net_R": test_row["net_R"],
                "test_net_R_after_extra_0.05R": test_row["net_R_after_extra_0.05R"],
                "test_PF_after_extra_0.05R": test_row["PF_after_extra_0.05R"],
                "test_net_R_after_extra_0.10R": test_row["net_R_after_extra_0.10R"],
                "test_PF_after_extra_0.10R": test_row["PF_after_extra_0.10R"],
                "test_net_R_after_extra_0.15R": test_row["net_R_after_extra_0.15R"],
                "test_PF_after_extra_0.15R": test_row["PF_after_extra_0.15R"],
                "test_net_R_after_extra_0.20R": test_row["net_R_after_extra_0.20R"],
                "test_PF_after_extra_0.20R": test_row["PF_after_extra_0.20R"],
                "test_net_R_after_extra_0.25R": test_row["net_R_after_extra_0.25R"],
                "test_PF_after_extra_0.25R": test_row["PF_after_extra_0.25R"],
                "test_max_drawdown_R": test_row["max_drawdown_R"],
                "test_max_concurrent_positions": test_row.get("max_concurrent_positions"),
                "test_avg_concurrent_positions": test_row.get("avg_concurrent_positions"),
                "status": "evaluated",
            })

    # Leave-one-coin-out robustness for the baseline and the most informative
    # LONG/SHORT candidates. This checks whether aggregate performance depends
    # on a single asset; all costs are applied trade-by-trade before PF/DD.
    robustness_names = {
        "J1_4h_short_btc_regime_flip_exit",
        "J2_4h_short_dual_regime_flip_exit",
        "J3_4h_long_dual_regime_flip_exit",
        "J4_4h_both_dual_regime_flip_exit",
        "M7_2h_long_dual_breakout_retest_rr_2_0_regime_flip",
        "M8_2h_long_dual_breakout_retest_rr_2_0_time_stop_6",
        "A_4h_current_short_only",
        "G1_4h_short_confirmed_by_btc4h",
        "G2_4h_short_local_and_btc4h",
        "G3_4h_long_confirmed_by_btc4h",
        "G4_4h_long_local_and_btc4h",
        "H1_4h_short_time_stop_6",
        "H2_4h_short_time_stop_12",
        "H3_4h_short_dual_btc_time_stop_6",
        "H4_4h_long_dual_btc_time_stop_6",
        "I1_4h_both_directions_dual_btc",
        "I2_4h_both_directions_dual_btc_time_stop_6",
        "I3_4h_both_directions_dual_btc_time_stop_12",
        "K1_4h_short_breakeven_after_1R",
        "K2_4h_short_breakeven_after_0_75R",
        "K3_2h_long_rr_2_5_breakeven_after_1R",
        "K4_2h_long_rr_2_5_breakeven_after_0_75R",
        "F_2h_long_confirmed_by_4h",
        "F3_2h_long_confirmed_by_4h_strict",
        "F8_2h_long_confirmed_by_4h_rr_1_5",
        "F9_2h_long_confirmed_by_4h_rr_2_5",
        "F10_2h_long_confirmed_by_local_and_4h",
        "F11_2h_short_confirmed_by_local_and_4h",
        "F12_2h_long_dual_htf_strict",
        "F13_2h_short_dual_htf_strict",
        "F14_2h_long_confirmed_by_4h_rr_2_5_strict",
        "F15_2h_long_dual_htf_rr_2_5",
        "F16_2h_short_confirmed_by_4h_rr_2_5",
        "F17_2h_long_btc4h_rr_2_5_strict",
        "F18_2h_short_btc4h_rr_2_5_strict",
        "F19_2h_long_local_and_btc4h_rr_2_5_strict",
        "F20_2h_short_local_and_btc4h_rr_2_5_strict",
        "F21_2h_long_btc4h_rr_2_0_strict",
        "F22_2h_long_local_and_btc4h_rr_2_0_strict",
        "F23_2h_short_btc4h_rr_2_0_strict",
        "F24_2h_short_local_and_btc4h_rr_2_0_strict",
        "F25_2h_long_btc4h_rr_1_5_strict",
        "F26_2h_long_local_and_btc4h_rr_1_5_strict",
        "F27_2h_short_btc4h_rr_1_5_strict",
        "F28_2h_short_local_and_btc4h_rr_1_5_strict",
        "O1_2h_long_btc4h_persistence_2_rr_2_0",
        "O2_2h_long_local_and_btc4h_persistence_2_rr_2_0",
        "L1_4h_short_rr_1_5",
        "L2_4h_short_rr_2_5",
        "L3_4h_short_btc4h_rr_1_5",
        "L4_4h_short_btc4h_rr_2_5",
        "L5_4h_short_dual_btc_rr_1_5",
        "L6_4h_short_dual_btc_rr_2_5",
        "M1_4h_short_dual_breakout_retest_rr_2_0",
        "M2_4h_long_dual_breakout_retest_rr_2_0",
        "M3_2h_short_dual_btc_breakout_retest_rr_2_0_strict",
        "M4_2h_long_dual_btc_breakout_retest_rr_2_0_strict",
        "M5_2h_short_dual_btc_breakout_retest_rr_1_5_strict",
        "M6_2h_long_dual_btc_breakout_retest_rr_1_5_strict",
        "B_1h_current_short_only",
        "F5_1h_short_confirmed_by_4h",
        "N1_1h_long_local_and_btc4h_rr_2_0_strict",
        "N2_1h_short_local_and_btc4h_rr_2_0_strict",
        "N3_1h_long_btc4h_persistence_2_rr_2_0",
        "N4_1h_short_btc4h_persistence_2_rr_2_0",
        "P1_1h_long_n1_gap_aware_stop_rr_2_0",
        "P2_1h_short_n2_gap_aware_stop_rr_2_0",
        "P3_1h_long_n3_persistence_gap_aware_stop_rr_2_0",
        "P4_1h_short_n4_persistence_gap_aware_stop_rr_2_0",
        "N5_1h_long_n1_regime_flip_exit_rr_2_0",
        "N6_1h_long_n1_time_stop_12_rr_2_0",
        "N7_1h_long_n1_breakeven_after_0_75R_rr_2_0",
        "N8_1h_long_n1_breakeven_after_1R_rr_2_0",
    }
    leave_one_coin_out = []
    for cfg in CONFIGS:
        if cfg["name"] not in robustness_names:
            continue
        bounds = interval_bounds.get(cfg["interval"])
        if not bounds:
            continue
        _, evaluation_start, common_end = bounds
        split_time = int(evaluation_start + (common_end - evaluation_start) * TRAIN_FRACTION)
        period_days = {
            "train": max(1, (split_time - evaluation_start) / 86400000),
            "holdout": max(1, (common_end - split_time) / 86400000),
        }
        for period in ("train", "holdout"):
            for excluded_coin in [None, *COINS]:
                combined = []
                for coin in COINS:
                    if excluded_coin is not None and coin == excluded_coin:
                        continue
                    combined.extend(trades_cache.get((cfg["name"], coin, period), []))
                base_stats = metrics(combined, period_days[period])
                stressed_010 = metrics(combined, period_days[period], extra_cost_r=0.10)
                stressed_015 = metrics(combined, period_days[period], extra_cost_r=0.15)
                stressed_020 = metrics(combined, period_days[period], extra_cost_r=0.20)
                stressed_025 = metrics(combined, period_days[period], extra_cost_r=0.25)
                leave_one_coin_out.append({
                    "config": cfg["name"],
                    "period": period,
                    "excluded_coin": excluded_coin or "NONE",
                    "trades": base_stats["trades"],
                    "win_rate_pct": base_stats["win_rate_pct"],
                    "profit_factor": base_stats["profit_factor"],
                    "net_R": base_stats["net_R"],
                    "max_drawdown_R": base_stats["max_drawdown_R"],
                    "net_R_after_extra_0.10R": stressed_010["net_R"],
                    "PF_after_extra_0.10R": stressed_010["profit_factor"],
                    "max_drawdown_R_after_extra_0.10R": stressed_010["max_drawdown_R"],
                    "net_R_after_extra_0.15R": stressed_015["net_R"],
                    "PF_after_extra_0.15R": stressed_015["profit_factor"],
                    "max_drawdown_R_after_extra_0.15R": stressed_015["max_drawdown_R"],
                    "net_R_after_extra_0.20R": stressed_020["net_R"],
                    "PF_after_extra_0.20R": stressed_020["profit_factor"],
                    "max_drawdown_R_after_extra_0.20R": stressed_020["max_drawdown_R"],
                    "net_R_after_extra_0.25R": stressed_025["net_R"],
                    "PF_after_extra_0.25R": stressed_025["profit_factor"],
                    "max_drawdown_R_after_extra_0.25R": stressed_025["max_drawdown_R"],
                })

    # Weekly block-bootstrap uncertainty for a fixed, predeclared shortlist.
    # This is reported separately from candidate selection to reduce winner's-curse
    # risk; it must not be used to tune thresholds against the holdout.
    bootstrap_names = {
        "H3_4h_short_dual_btc_time_stop_6",
        "H4_4h_long_dual_btc_time_stop_6",
        "J3_4h_long_dual_regime_flip_exit",
        "J4_4h_both_dual_regime_flip_exit",
        "M7_2h_long_dual_breakout_retest_rr_2_0_regime_flip",
        "M8_2h_long_dual_breakout_retest_rr_2_0_time_stop_6",
        "A_4h_current_short_only",
        "G1_4h_short_confirmed_by_btc4h",
        "G2_4h_short_local_and_btc4h",
        "J1_4h_short_btc_regime_flip_exit",
        "J2_4h_short_dual_regime_flip_exit",
        "K1_4h_short_breakeven_after_1R",
        "K2_4h_short_breakeven_after_0_75R",
        "K3_2h_long_rr_2_5_breakeven_after_1R",
        "K4_2h_long_rr_2_5_breakeven_after_0_75R",
        "F14_2h_long_confirmed_by_4h_rr_2_5_strict",
        "F19_2h_long_local_and_btc4h_rr_2_5_strict",
        "F20_2h_short_local_and_btc4h_rr_2_5_strict",
        "F21_2h_long_btc4h_rr_2_0_strict",
        "F22_2h_long_local_and_btc4h_rr_2_0_strict",
        "F23_2h_short_btc4h_rr_2_0_strict",
        "F24_2h_short_local_and_btc4h_rr_2_0_strict",
        "F25_2h_long_btc4h_rr_1_5_strict",
        "F26_2h_long_local_and_btc4h_rr_1_5_strict",
        "F27_2h_short_btc4h_rr_1_5_strict",
        "F28_2h_short_local_and_btc4h_rr_1_5_strict",
        "O1_2h_long_btc4h_persistence_2_rr_2_0",
        "O2_2h_long_local_and_btc4h_persistence_2_rr_2_0",
        "L1_4h_short_rr_1_5",
        "L2_4h_short_rr_2_5",
        "L3_4h_short_btc4h_rr_1_5",
        "L4_4h_short_btc4h_rr_2_5",
        "L5_4h_short_dual_btc_rr_1_5",
        "L6_4h_short_dual_btc_rr_2_5",
        "M1_4h_short_dual_breakout_retest_rr_2_0",
        "M2_4h_long_dual_breakout_retest_rr_2_0",
        "M3_2h_short_dual_btc_breakout_retest_rr_2_0_strict",
        "M4_2h_long_dual_btc_breakout_retest_rr_2_0_strict",
        "M5_2h_short_dual_btc_breakout_retest_rr_1_5_strict",
        "M6_2h_long_dual_btc_breakout_retest_rr_1_5_strict",
        "B_1h_current_short_only",
        "F5_1h_short_confirmed_by_4h",
        "N1_1h_long_local_and_btc4h_rr_2_0_strict",
        "N2_1h_short_local_and_btc4h_rr_2_0_strict",
        "N3_1h_long_btc4h_persistence_2_rr_2_0",
        "N4_1h_short_btc4h_persistence_2_rr_2_0",
        "P1_1h_long_n1_gap_aware_stop_rr_2_0",
        "P2_1h_short_n2_gap_aware_stop_rr_2_0",
        "P3_1h_long_n3_persistence_gap_aware_stop_rr_2_0",
        "P4_1h_short_n4_persistence_gap_aware_stop_rr_2_0",
        "N5_1h_long_n1_regime_flip_exit_rr_2_0",
        "N6_1h_long_n1_time_stop_12_rr_2_0",
        "N7_1h_long_n1_breakeven_after_0_75R_rr_2_0",
        "N8_1h_long_n1_breakeven_after_1R_rr_2_0",
    }
    bootstrap_uncertainty = []
    for cfg in CONFIGS:
        if cfg["name"] not in bootstrap_names:
            continue
        for period in ("train", "holdout"):
            combined_trades = []
            for coin in COINS:
                combined_trades.extend(trades_cache.get((cfg["name"], coin, period), []))
            for extra_cost_r in (0.0, 0.05, 0.10, 0.15, 0.20, 0.25):
                for block_weeks in (2, 4, 8):
                    stable_seed = (
                        sum((idx + 1) * ord(ch) for idx, ch in enumerate(cfg["name"]))
                        + (10000 if period == "holdout" else 0)
                        + int(extra_cost_r * 1000)
                        + len(COINS) * 100000
                        + block_weeks * 1000003
                    )
                    uncertainty = weekly_block_bootstrap(
                        combined_trades,
                        extra_cost_r=extra_cost_r,
                        seed=stable_seed,
                        n_boot=2000,
                        block_weeks=block_weeks,
                    )
                    bootstrap_uncertainty.append({
                        "config": cfg["name"], "period": period,
                        "extra_cost_R_per_trade": extra_cost_r,
                        "bootstrap_block_weeks": block_weeks,
                        "bootstrap_replicates": 2000,
                        **uncertainty,
                    })

    gap_pairs = [
        ("N1_1h_long_local_and_btc4h_rr_2_0_strict", "P1_1h_long_n1_gap_aware_stop_rr_2_0"),
        ("N2_1h_short_local_and_btc4h_rr_2_0_strict", "P2_1h_short_n2_gap_aware_stop_rr_2_0"),
        ("N3_1h_long_btc4h_persistence_2_rr_2_0", "P3_1h_long_n3_persistence_gap_aware_stop_rr_2_0"),
        ("N4_1h_short_btc4h_persistence_2_rr_2_0", "P4_1h_short_n4_persistence_gap_aware_stop_rr_2_0"),
    ]
    gap_execution_comparison = [
        compare_gap_execution(trades_cache, base_name, gap_name, period)
        for base_name, gap_name in gap_pairs
        for period in ("train", "holdout")
    ]

    with (OUT / "per_coin.csv").open("w", newline="") as f:
        fields = list(all_rows[0].keys()) if all_rows else ["config", "coin", "period"]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(all_rows)
    with (OUT / "portfolio_risk_caps.csv").open("w", newline="") as f:
        fields = list(portfolio_risk_caps[0].keys()) if portfolio_risk_caps else [
            "config", "period", "max_open_positions", "accepted_trade_count", "skipped_signal_count"
        ]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(portfolio_risk_caps)
    calendar_windows = {}
    for interval, (common_start, evaluation_start, common_end) in interval_bounds.items():
        split_time = int(evaluation_start + (common_end - evaluation_start) * TRAIN_FRACTION)
        calendar_windows[interval] = {
            "common_history_start_utc": common_start,
            "evaluation_start_utc": evaluation_start,
            "train_holdout_split_utc": split_time,
            "evaluation_end_utc": common_end,
        }
    report = {
        "purpose": "Compare signal frequency and trade quality on closed candles; research only.",
        "coin_universe": COINS,
        "excluded_coins": sorted(_EXCLUDED_COINS),
        "calendar_bounds_reference": os.getenv("BT_BOUNDS_REFERENCE"),
        "requested_history_candles_per_interval": TARGETS,
        "actual_history_candles_per_coin": {
            interval: {
                coin: len(cache.get((coin, interval), []))
                for coin in COINS
            }
            for interval in intervals_needed
        },
        "configs": CONFIGS, "calendar_windows": calendar_windows,
        "summary": summaries, "cost_stress": cost_stress,
        "portfolio_risk_caps": portfolio_risk_caps,
        "portfolio_risk_cap_method": {
            "caps_tested": [1, 2, 3, 5],
            "entry_order": "chronological entry timestamps; simultaneous entries are accepted only if the entire group fits, otherwise the entire tied group is skipped",
            "position_release": "at conservative exposure_end_time; intrabar stop/target exits remain open through the exit candle close",
            "risk_unit": "one R per open position; the cap is a maximum simultaneous open-risk-unit count",
            "cost_stress_R_per_trade": [0.15, 0.20],
            "note": "This is a research simulation only; it does not change production position sizing or signal generation.",
        },
        "walk_forward": walk_forward, "nested_walk_forward": nested_walk_forward,
        "walk_forward_dense": walk_forward_dense,
        "rolling_walk_forward": rolling_walk_forward,
        "rolling_walk_forward_method": {
            "initial_history_days": rolling_initial_days,
            "forward_test_window_days": rolling_test_days,
            "applies_to": "all predeclared 1h configurations",
            "execution": "flat at each window start; earlier candles used only for causal indicator warm-up; unresolved boundary trades censored",
            "cost_stress_R_per_trade": [0.05, 0.10, 0.15, 0.20, 0.25],
        },
        "rolling_21d_walk_forward": rolling_21d_walk_forward,
        "rolling_21d_walk_forward_method": {
            "initial_history_days": rolling_initial_days,
            "forward_test_window_days": rolling_21d_test_days,
            "applies_to": "all predeclared 1h configurations",
            "execution": "flat at each window start; earlier candles used only for causal indicator warm-up; unresolved boundary trades censored",
            "cost_stress_R_per_trade": [0.05, 0.10, 0.15, 0.20, 0.25],
        },
        "nested_walk_forward_dense": nested_walk_forward_dense,
        "bootstrap_uncertainty": bootstrap_uncertainty,
        "execution_diagnostics_method": {
            "counts": ["gap_stop", "gap_breakeven", "target_gap", "all exit reasons"],
            "gap_adverse_slippage_R": "Extra loss versus a stop-price or breakeven-price fill, after the existing per-trade fee; target gaps remain limit-filled at the target.",
            "gap_variant_comparison": "Matched by coin, entry timestamp, direction and entry price for N1/P1 through N4/P4; unmatched entries are reported separately.",
            "note": "Diagnostics only; no entry, exit, fill or cost-stress rules are changed by this instrumentation.",
        },
        "gap_execution_comparison": gap_execution_comparison,
        "concurrent_exposure_method": {
            "position_interval": "entry_time to exposure_end_time",
            "intrabar_stop_target_exit": "conservatively held through the exit candle close",
            "censored_trade": "counted as open through the final candle for exposure only",
            "same_timestamp_tie": "entries processed before exits to avoid understating peak overlap",
            "metrics": ["max_concurrent_positions", "max_concurrent_longs", "max_concurrent_shorts", "avg_concurrent_positions", "position_hours"],
            "note": "Exposure diagnostics are not a position-sizing recommendation and do not alter trade PnL.",
        },
        "bootstrap_method": {
            "resampling_unit": "weekly portfolio returns pooled across coins",
            "block_lengths_weeks": [2, 4, 8],
            "cost_stress_R_per_trade": [0.0, 0.05, 0.10, 0.15, 0.20, 0.25],
            "replicates_per_block_length": 2000,
            "confidence_level": 0.95,
            "note": "Block-length sensitivity is diagnostic; it does not establish stationarity or future profitability.",
        },
        "leave_one_coin_out": leave_one_coin_out, "per_coin": all_rows, "errors": errors,
        "warning": "Research only. The 1h interval uses a research-only backward paginator and can request up to 20,000 candles; 2h/4h retain their configured targets. Actual per-coin candle counts are recorded above. Train/holdout and five walk-forward folds use common UTC calendar boundaries per interval. Cost stress is checked through +0.25R per trade with monotonicity assertions. When BT_BOUNDS_REFERENCE is set, evaluation_start and evaluation_end are anchored to that reference run for an apples-to-apples universe comparison; an unanchored no-ZEC run separately measures the longer-history effect. Fold positions are reset and unresolved trades are censored. Nested selection uses only prior folds and ranks candidates after +0.15R/trade stress using trade-level gross profit/loss aggregation. An additional seven-window sequential walk-forward and nested selection require positive stressed results in every prior selection window. All 1h configurations also receive fixed-parameter rolling 42-day and 21-day OOS windows after a 182-day initial history. Gap-aware variants fill stop-market gaps at the next candle open and do not assume stop-price fills through gaps. Break-even variants activate only after a candle close and use the next candle onward. Additional +0.15R stress and leave-one-coin-out checks are included. Signals/day is across the tested coin-universe, not a promise. No production settings were changed.",
    }
    (OUT / "summary.json").write_text(json.dumps(report, indent=2))
    print(json.dumps({"summary": summaries, "errors": errors}, indent=2))
    if errors:
        raise SystemExit("Some coin histories were incomplete; do not treat run as fully validated.")


if __name__ == "__main__":
    asyncio.run(main())
