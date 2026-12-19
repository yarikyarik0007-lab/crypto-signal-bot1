# Daily 20-day Donchian breakout (research only)

- Long when the daily close exceeds the previous 20 completed daily highs and is above the 100-day SMA.
- Short when close falls below the previous 20 completed daily lows and is below the 100-day SMA.
- Inverse-20-day-volatility position weights, normalized to 1.0x gross.
- Rebalance every five days; enter next UTC daily open and hold five days.
- Include historical funding and stress round-trip costs 0.12%, 0.18%, 0.24%.
- Chronological 60/20/20; train split early/late; final 20% holdout untouched.

Promotion requires >=20 active periods, PF >=1.05, positive mean calendar 5-day return and max DD <25% in each train/validation segment; stress must not reverse sign. Metrics include flat periods.

Limitations: 11 large-cap contracts; no order-book spread/depth, market impact, partial fills, survivorship audit, margin, liquidation or intraperiod MTM. Funding is archive settlement rate proxy. Research only; no production changes.
