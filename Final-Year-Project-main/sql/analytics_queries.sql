-- Farmers Market Place — sample SQL queries for market and sales analysis
-- Works on MySQL 8.0+ and SQLite 3.25+

-- 1. Top 10 States by Market Coverage and Price Volatility
SELECT
    state,
    observations,
    commodities_count,
    markets_count,
    avg_modal_price,
    avg_spread,
    avg_volatility_pct
FROM v_state_market_summary
ORDER BY observations DESC
LIMIT 10;

-- 2. Rank Top Commodities Within Each State (Window Function)
WITH ranked_commodities AS (
    SELECT
        state,
        commodity,
        COUNT(*) AS obs,
        ROUND(AVG(modal_price), 2) AS avg_modal,
        ROW_NUMBER() OVER (PARTITION BY state ORDER BY AVG(modal_price) DESC) AS price_rank
    FROM market_prices
    WHERE is_valid = 1
    GROUP BY state, commodity
    HAVING COUNT(*) >= 5
)
SELECT state, commodity, obs, avg_modal, price_rank
FROM ranked_commodities
WHERE price_rank <= 3
ORDER BY state, price_rank;

-- 3. Daily Price Trend with Day-over-Day Change & 3-Day Moving Average
SELECT
    arrival_date_iso,
    day_of_week,
    arrivals,
    avg_modal_price,
    ROUND(avg_modal_price - LAG(avg_modal_price) OVER (ORDER BY arrival_date_iso), 2) AS dod_change,
    ROUND(AVG(avg_modal_price) OVER (ORDER BY arrival_date_iso ROWS BETWEEN 2 PRECEDING AND CURRENT ROW), 2) AS ma_3d
FROM v_daily_market_trend
ORDER BY arrival_date_iso;

-- 4. High-Spread / Potential Anomaly Quotes (Spread > 50% of Modal Price)
SELECT
    state,
    district,
    market,
    commodity,
    arrival_date_iso,
    min_price,
    max_price,
    modal_price,
    volatility_pct
FROM market_prices
WHERE is_valid = 1 AND volatility_pct > 50
ORDER BY volatility_pct DESC
LIMIT 25;

-- 5. Champion Model Experiment History
SELECT
    run_id,
    task,
    model_name,
    dataset_rows,
    test_mae,
    test_rmse,
    test_r2,
    ci_low,
    ci_high,
    s3_key,
    created_at
FROM model_runs
WHERE is_champion = 1
ORDER BY created_at DESC;

-- 6. Product Revenue Contribution & Low-Stock Risk
SELECT
    product_id,
    product_name,
    category,
    stock,
    low_stock_threshold,
    units_sold,
    gross_revenue,
    CASE
        WHEN stock <= low_stock_threshold THEN 'URGENT_REORDER'
        WHEN stock <= low_stock_threshold * 2 THEN 'MONITOR'
        ELSE 'HEALTHY'
    END AS stock_health
FROM v_product_sales_summary
ORDER BY gross_revenue DESC, stock ASC
LIMIT 25;

-- 7. Data Quality Audit Across All Imported Datasets
SELECT
    name,
    source_type,
    target_table,
    row_count,
    clean_row_count,
    ROUND(100.0 * clean_row_count / NULLIF(row_count, 0), 2) AS valid_pct,
    null_total,
    duplicate_count,
    s3_key,
    imported_at
FROM datasets_registry
ORDER BY imported_at DESC;
