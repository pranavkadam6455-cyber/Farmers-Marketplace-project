-- Farmers Market Place — Standard MySQL 8.0 / ANSI SQL Schema
-- To initialize in MySQL Workbench / CLI:
--   CREATE DATABASE IF NOT EXISTS farmers_marketplace;
--   USE farmers_marketplace;
--   SOURCE schema.sql;

CREATE TABLE IF NOT EXISTS users (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(150) NOT NULL,
    email VARCHAR(190) NOT NULL UNIQUE,
    contact VARCHAR(40) NOT NULL,
    profile_image VARCHAR(255) DEFAULT '',
    address VARCHAR(255) DEFAULT '',
    district VARCHAR(120) DEFAULT '',
    state VARCHAR(120) DEFAULT '',
    pincode VARCHAR(20) DEFAULT '',
    password_hash VARCHAR(255) NOT NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'farmer', 'user', 'delivery')),
    is_approved TINYINT(1) NOT NULL DEFAULT 1,
    is_email_verified TINYINT(1) NOT NULL DEFAULT 1,
    vehicle_type VARCHAR(30) DEFAULT 'bike',
    is_available TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS products (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(180) NOT NULL,
    description TEXT NOT NULL,
    price DECIMAL(10, 2) NOT NULL,
    image_url VARCHAR(255) NOT NULL,
    category VARCHAR(60) NOT NULL,
    stock DECIMAL(10, 2) NOT NULL DEFAULT 0,
    owner_id INT NOT NULL,
    harvest_date VARCHAR(30) DEFAULT '',
    expiry_date VARCHAR(30) DEFAULT '',
    is_organic TINYINT(1) NOT NULL DEFAULT 0,
    low_stock_threshold DECIMAL(10, 2) NOT NULL DEFAULT 10,
    unit VARCHAR(30) NOT NULL DEFAULT 'kg',
    suggested_price DECIMAL(10, 2) NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS orders (
    id INT AUTO_INCREMENT PRIMARY KEY,
    user_id INT NOT NULL,
    farmer_id INT NOT NULL,
    total_price DECIMAL(10, 2) NOT NULL,
    payment_status VARCHAR(20) NOT NULL DEFAULT 'pending' CHECK (payment_status IN ('pending', 'completed', 'failed')),
    delivery_status VARCHAR(30) NOT NULL DEFAULT 'pending' CHECK (delivery_status IN ('pending', 'assigned', 'ready_for_pickup', 'picked', 'in_transit', 'delivered', 'cancelled')),
    refund_status VARCHAR(20) NOT NULL DEFAULT 'none' CHECK (refund_status IN ('none', 'requested', 'processed', 'rejected')),
    delivery_partner_id INT NULL,
    delivery_name VARCHAR(150) NOT NULL,
    delivery_phone VARCHAR(40) NOT NULL,
    delivery_address VARCHAR(255) NOT NULL,
    delivery_district VARCHAR(120) NOT NULL,
    delivery_state VARCHAR(120) NOT NULL,
    delivery_pincode VARCHAR(20) NOT NULL,
    payment_method VARCHAR(20) NOT NULL DEFAULT 'cod' CHECK (payment_method IN ('online', 'cod', 'razorpay')),
    razorpay_order_id VARCHAR(120) DEFAULT '',
    razorpay_payment_id VARCHAR(120) DEFAULT '',
    razorpay_signature VARCHAR(255) DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (farmer_id) REFERENCES users(id),
    FOREIGN KEY (delivery_partner_id) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS order_items (
    id INT AUTO_INCREMENT PRIMARY KEY,
    order_id INT NOT NULL,
    product_id INT NOT NULL,
    quantity DECIMAL(10, 2) NOT NULL,
    unit_price DECIMAL(10, 2) NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE,
    FOREIGN KEY (product_id) REFERENCES products(id)
);

CREATE TABLE IF NOT EXISTS negotiations (
    id INT AUTO_INCREMENT PRIMARY KEY,
    buyer_id INT NOT NULL,
    farmer_id INT NOT NULL,
    product_id INT NOT NULL,
    quantity DECIMAL(10, 2) NOT NULL,
    original_price DECIMAL(10, 2) NOT NULL,
    offered_price DECIMAL(10, 2) NOT NULL,
    counter_price DECIMAL(10, 2) NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'declined', 'countered', 'purchased')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (buyer_id) REFERENCES users(id),
    FOREIGN KEY (farmer_id) REFERENCES users(id),
    FOREIGN KEY (product_id) REFERENCES products(id)
);

CREATE TABLE IF NOT EXISTS inventory_logs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    product_id INT NOT NULL,
    farmer_id INT NOT NULL,
    type VARCHAR(30) NOT NULL CHECK (type IN ('STOCK_ADDED', 'STOCK_REDUCED', 'STOCK_RESTORED', 'ORDER_PLACED', 'ORDER_CANCELLED')),
    quantity DECIMAL(10, 2) NOT NULL,
    previous_stock DECIMAL(10, 2) NOT NULL,
    new_stock DECIMAL(10, 2) NOT NULL,
    order_id INT NULL,
    reason VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
    FOREIGN KEY (farmer_id) REFERENCES users(id),
    FOREIGN KEY (order_id) REFERENCES orders(id)
);

CREATE TABLE IF NOT EXISTS fraud_alerts (
    id INT AUTO_INCREMENT PRIMARY KEY,
    user_id INT NULL,
    type VARCHAR(60) NOT NULL,
    description TEXT NOT NULL,
    severity VARCHAR(20) NOT NULL DEFAULT 'medium' CHECK (severity IN ('low', 'medium', 'high')),
    status VARCHAR(20) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'resolved')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INT AUTO_INCREMENT PRIMARY KEY,
    user_id INT NOT NULL,
    message TEXT NOT NULL,
    is_read TINYINT(1) NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS reviews (
    id INT AUTO_INCREMENT PRIMARY KEY,
    user_id INT NOT NULL,
    product_id INT NOT NULL,
    rating INT NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment TEXT NOT NULL,
    seller_feedback TEXT DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
);

-- Analytics, dataset registry, and model tracking tables (MySQL 8.0 / ANSI)

CREATE TABLE IF NOT EXISTS datasets_registry (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(180) NOT NULL UNIQUE,
    source_type VARCHAR(40) NOT NULL DEFAULT 'bundled_csv',
    target_table VARCHAR(120) NOT NULL DEFAULT 'market_prices',
    file_path VARCHAR(255) DEFAULT '',
    s3_key VARCHAR(255) DEFAULT '',
    sha256 VARCHAR(64) DEFAULT '',
    row_count INT NOT NULL DEFAULT 0,
    clean_row_count INT NOT NULL DEFAULT 0,
    col_count INT NOT NULL DEFAULT 0,
    duplicate_count INT NOT NULL DEFAULT 0,
    null_total INT NOT NULL DEFAULT 0,
    schema_json TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    imported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS market_prices (
    id INT AUTO_INCREMENT PRIMARY KEY,
    dataset_id INT NULL,
    state VARCHAR(120) NOT NULL,
    district VARCHAR(120) NOT NULL,
    market VARCHAR(160) NOT NULL,
    commodity VARCHAR(160) NOT NULL,
    variety VARCHAR(160) NOT NULL DEFAULT 'Other',
    grade VARCHAR(60) NOT NULL DEFAULT 'FAQ',
    arrival_date VARCHAR(20) NOT NULL,
    arrival_date_iso VARCHAR(20) DEFAULT '',
    day_of_week VARCHAR(20) DEFAULT 'Unknown',
    min_price DECIMAL(12, 2) NOT NULL,
    max_price DECIMAL(12, 2) NOT NULL,
    modal_price DECIMAL(12, 2) NOT NULL,
    price_spread DECIMAL(12, 2) NOT NULL DEFAULT 0,
    mid_price DECIMAL(12, 2) NOT NULL DEFAULT 0,
    volatility_pct DECIMAL(10, 4) NOT NULL DEFAULT 0,
    is_valid TINYINT(1) NOT NULL DEFAULT 1,
    row_hash VARCHAR(64) NOT NULL UNIQUE,
    ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (dataset_id) REFERENCES datasets_registry(id) ON DELETE SET NULL,
    INDEX idx_mp_commodity (commodity),
    INDEX idx_mp_state (state),
    INDEX idx_mp_date (arrival_date_iso)
);

CREATE TABLE IF NOT EXISTS model_runs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    run_id VARCHAR(64) NOT NULL,
    task VARCHAR(60) NOT NULL,
    model_name VARCHAR(120) NOT NULL,
    dataset_rows INT NOT NULL DEFAULT 0,
    train_seconds DECIMAL(10, 4) NOT NULL DEFAULT 0,
    infer_ms_per_row DECIMAL(12, 6) NOT NULL DEFAULT 0,
    val_mae DECIMAL(12, 2) NULL,
    val_rmse DECIMAL(12, 2) NULL,
    val_r2 DECIMAL(10, 4) NULL,
    test_mae DECIMAL(12, 2) NOT NULL,
    test_rmse DECIMAL(12, 2) NOT NULL,
    test_r2 DECIMAL(10, 4) NOT NULL,
    ci_low DECIMAL(12, 2) NULL,
    ci_high DECIMAL(12, 2) NULL,
    artifact_path VARCHAR(255) DEFAULT '',
    s3_key VARCHAR(255) DEFAULT '',
    is_champion TINYINT(1) NOT NULL DEFAULT 0,
    params_json TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_mr_task (task),
    INDEX idx_mr_run (run_id)
);

CREATE TABLE IF NOT EXISTS price_predictions (
    id INT AUTO_INCREMENT PRIMARY KEY,
    source VARCHAR(40) NOT NULL DEFAULT 'api',
    commodity VARCHAR(160) NOT NULL,
    state VARCHAR(120) NOT NULL,
    district VARCHAR(120) DEFAULT 'Other',
    grade VARCHAR(60) DEFAULT 'FAQ',
    min_price_kg DECIMAL(10, 2) DEFAULT 0,
    max_price_kg DECIMAL(10, 2) DEFAULT 0,
    predicted_quintal DECIMAL(12, 2) NOT NULL,
    predicted_kg DECIMAL(10, 2) NOT NULL,
    model_engine VARCHAR(120) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_pp_commodity (commodity)
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    stage VARCHAR(60) NOT NULL,
    status VARCHAR(20) NOT NULL,
    rows_processed INT NOT NULL DEFAULT 0,
    duration_sec DECIMAL(10, 4) NOT NULL DEFAULT 0,
    s3_synced TINYINT(1) NOT NULL DEFAULT 0,
    notes TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Analytical SQL views

CREATE OR REPLACE VIEW v_state_market_summary AS
SELECT
    state,
    COUNT(*) AS observations,
    COUNT(DISTINCT commodity) AS commodities_count,
    COUNT(DISTINCT market) AS markets_count,
    ROUND(AVG(modal_price), 2) AS avg_modal_price,
    ROUND(MIN(modal_price), 2) AS min_modal_price,
    ROUND(MAX(modal_price), 2) AS max_modal_price,
    ROUND(AVG(price_spread), 2) AS avg_spread,
    ROUND(AVG(volatility_pct), 2) AS avg_volatility_pct
FROM market_prices
WHERE is_valid = 1
GROUP BY state;

CREATE OR REPLACE VIEW v_commodity_price_stats AS
SELECT
    commodity,
    COUNT(*) AS observations,
    COUNT(DISTINCT state) AS states_count,
    ROUND(AVG(modal_price), 2) AS avg_modal_price,
    ROUND(MIN(min_price), 2) AS min_price_observed,
    ROUND(MAX(max_price), 2) AS max_price_observed,
    ROUND(AVG(price_spread), 2) AS avg_spread,
    ROUND(AVG(volatility_pct), 2) AS avg_volatility_pct
FROM market_prices
WHERE is_valid = 1
GROUP BY commodity;

CREATE OR REPLACE VIEW v_daily_market_trend AS
SELECT
    arrival_date_iso,
    day_of_week,
    COUNT(*) AS arrivals,
    ROUND(AVG(modal_price), 2) AS avg_modal_price,
    ROUND(AVG(price_spread), 2) AS avg_spread
FROM market_prices
WHERE is_valid = 1 AND arrival_date_iso <> ''
GROUP BY arrival_date_iso, day_of_week;

CREATE OR REPLACE VIEW v_product_sales_summary AS
SELECT
    p.id AS product_id,
    p.name AS product_name,
    p.category,
    p.price AS listed_price,
    p.stock,
    p.low_stock_threshold,
    COALESCE(SUM(CASE WHEN o.delivery_status <> 'cancelled' THEN oi.quantity ELSE 0 END), 0) AS units_sold,
    COALESCE(SUM(CASE WHEN o.delivery_status <> 'cancelled' THEN oi.quantity * oi.unit_price ELSE 0 END), 0) AS gross_revenue
FROM products p
LEFT JOIN order_items oi ON oi.product_id = p.id
LEFT JOIN orders o ON o.id = oi.order_id
GROUP BY p.id, p.name, p.category, p.price, p.stock, p.low_stock_threshold;
