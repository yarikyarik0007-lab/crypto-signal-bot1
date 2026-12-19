# Funding spread hurdle (research only)

Fixed, predeclared filter on the PR54 funding carry hypothesis: only enter when the average funding-rate spread between the two short legs and two long legs at the start settlement is at least 24 basis points. With 0.5x exposure per side this corresponds to 12bp expected funding edge before price movement, matching the lowest 12bp round-trip cost scenario. No threshold sweep or holdout tuning.

All settlement periods are retained in the equity curve; no-trade periods have zero return. Chronological 60/20/20 split; early/late train and validation are scored; final 20% remains untouched. Costs 0.12%, 0.18%, 0.24%. Research-only; price proxies and funding archive have limitations documented in the report.
