# Cross-sectional funding carry research (research only)

Rank the 11 USD-M perpetual contracts by the funding rate observed at a settlement. Long the two lowest-rate contracts and short the two highest-rate contracts, equal-weighted, 0.5x gross per side. Hold to the next shared settlement.

The signal uses only the rate observed at the interval start. Price proxies use the last fully closed M15 close before each settlement; realized funding cashflow uses the next settlement rate. Chronological split: 60% train (split into early/late), 20% validation, final 20% holdout untouched. Costs: 0.12%, 0.18%, 0.24% per 1.0x gross rebalance.

Not deployable: excludes executable bid/ask, spread, depth, market impact, partial fills, exact funding mark-price reconstruction, leverage/margin, liquidation, and account-level capital constraints. No production code or services are changed.
