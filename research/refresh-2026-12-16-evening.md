# Research refresh — 2026-12-16 evening UTC

Research-only rerun of the existing pre-registered 1h/2h/4h strategy candidate matrix using the latest available closed BingX candles.

Required checks remain unchanged:
- Three dataset views: main 11-coin universe, matched-calendar 10-coin universe without ZEC, and extended-history 10-coin universe without ZEC.
- Chronological walk-forward and nested walk-forward model selection.
- +0.15R and +0.20R additional adverse-cost stress, plus +0.25R sensitivity.
- 42-day and 21-day rolling holdouts for 1h candidates.
- Block bootstrap uncertainty, leave-one-coin-out, and portfolio concurrency / exposure checks.
- No production code, Render service, or live trading settings may be modified.

A zero-candidate result is acceptable. No parameter tuning against the new holdout and no production promotion.
