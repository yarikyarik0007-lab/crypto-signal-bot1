"""Conservative cross-universe acceptance gate for research-only strategy artifacts.

This script never changes trading code or production settings. It reads the three
completed research outputs and writes a reproducible candidate-gate report.
A zero-candidate result is a valid research outcome and exits successfully.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

DATASETS = {
    "main_11": Path("frequency-results/summary.json"),
    "matched_10": Path("frequency-results-no-zec-matched/summary.json"),
    "extended_10": Path("frequency-results-no-zec-extended/summary.json"),
}
REQUIRED_COSTS = (0.15, 0.20, 0.25)
MIN_PERIOD_TRADES = 30
MIN_FOLD_TRADES = 8
BOOTSTRAP_BLOCKS = (2, 4, 8)
BOOTSTRAP_MIN_POSITIVE_SHARE = 0.95
BOOTSTRAP_COST = 0.15
ROLLING_INITIAL_DAYS = 182
ROLLING_TEST_DAYS = 42
MIN_ROLLING_TEST_TRADES = 8
ROLLING_21D_TEST_DAYS = 21