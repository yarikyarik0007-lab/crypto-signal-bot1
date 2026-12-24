-- Read-only export for CRYPTO DESK v1.1 audit.
-- Run against the existing database; this query does not modify any rows.
SELECT
    id,
    coin,
    direction,
    score,
    created_at AS entry_time,
    entry_price,
    stop_loss AS sl,
    take_profit AS tp,
    closed_at AS exit_time,
    exit_price,
    exit_reason,
    CASE WHEN exit_reason = 'STOP_LOSS' THEN -1.0 WHEN exit_reason = 'TAKE_PROFIT' THEN 2.0 ELSE NULL END AS R_gross,
    NULL::double precision AS fees_R,
    NULL::double precision AS slip_R,
    result_r AS R_net,
    regime AS trend_H1,
    NULL::double precision AS ADX_H1,
    NULL::double precision AS ATR_M15,
    NULL::double precision AS volume_ratio,
    NULL::integer AS zone_touches,
    NULL::integer AS zone_age_bars,
    NULL::double precision AS fib_level,
    NULL::double precision AS distance_to_zone_ATR,
    1::integer AS holding_bars,
    CASE WHEN entry_price IS NOT NULL AND stop_loss IS NOT NULL AND abs(entry_price-stop_loss)>0 THEN 0.0012*entry_price/abs(entry_price-stop_loss) ELSE NULL END AS costs_R_all_in
FROM signals
WHERE source='backtest' AND strategy_version='v1.1-scalp15m-sr'
ORDER BY created_at,coin,id;
