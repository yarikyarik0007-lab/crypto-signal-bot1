# Derivatives OI + funding event study (research only)

This branch adds an isolated research pipeline inspired by public market-structure
research patterns. It does **not** copy third-party source code and does not
connect to production strategy, Telegram publishing, Render, exchange accounts,
or order execution.

## Data

- Binance USD-M public archive: M15 klines and fundingRate via the existing
  three-year snapshot builder.
- Binance USD-M metrics archive: \`sum_open_interest\` and
  \`sum_open_interest_value\`; monthly archive is preferred, daily archives are
  used only when a monthly partition is missing.
- OI is joined to each M15 bar only when its `create_time` observation label is
  at or before that bar's close and its age is no more than 20 minutes. Missing
  or stale OI rows are excluded. This is timestamp alignment, **not proof of
  real-time availability**.
- The daily metrics archive does not provide a verified historical publication
  timestamp or complete backfill lineage in this pipeline. Binance public-data
  discussions document open questions about metrics timestamp semantics and
  archive re-publication: [issue #509](https://github.com/binance/binance-public-data/issues/509)
  and [issue #558](https://github.com/binance/binance-public-data/issues/558).
  Therefore the study cannot claim strict point-in-time validity; observations
  may have been published or revised after the labelled time.
- Funding is only aligned after its archive calculation/settlement timestamp,
  but its own archive publication provenance is also not a complete real-time
  availability audit.

## Frozen event definitions

1. **OI flush + reclaim (LONG event study):** 4-bar price return <= -1.2%,
   4-bar OI-value change <= -1.5%, volume >= 1.5x prior-20 median, and close
   above the prior candle high.
2. **Crowded long unwind (SHORT event study):** positive funding at or above
   the trailing 96-bar 75th percentile and >= 0.01%, with 4-bar price return
   <= -1% and OI-value change <= -1%.
3. **OI compression breakout:** prior-24-bar OI-value range <= 1.2% of its
   median, 4-bar OI expansion >= 1%, volume >= 1.3x prior-20 median, and close
   outside the prior-20 price range. Direction follows the breakout.

Forward horizons are 1h, 4h and 12h. Net event returns subtract a fixed 0.12%
round-trip cost. A deterministic bootstrap produces percentile confidence
intervals for mean returns. Events are de-overlapped per coin and event family
with a 12-hour cooldown. Results are split chronologically 60/20/20 per coin;
any event whose 12-hour forward window crosses a split boundary is excluded
from that split, preventing forward-return leakage.

## Decision gate

All results remain \`research_only\`, \`production_eligible=false\`, and
\`promotion_decision=hold\`. Positive event averages alone are not sufficient:
events overlap, the sample is single-venue, and bootstrap intervals do not
correct for serial dependence or multiple testing. A later strategy proposal
must use a fresh untouched holdout, independent venue data, executable
portfolio simulation and demo forward validation before any production change.

## Data-provenance gate

The current OI archive has observation labels but no verified publication-time
field in this pipeline. The Binance public-data repository has open discussions
about historical `create_time` semantics, unit provenance and re-publication
of already-published daily metrics (#509 and #558). Until those questions are
resolved or an independently timestamped real-time feed is replayed, this
dataset is **not a strict point-in-time backtest input**. Results are useful
only as retrospective event associations and must not be used to claim a
tradable edge.

The workflow fails rather than promoting a partial dataset. Inspect per-symbol
coverage and archive fallback counts in the uploaded artifact before
interpreting any result.
