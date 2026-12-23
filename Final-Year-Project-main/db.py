import csv
import os
import sqlite3
import statistics
from contextlib import contextmanager
from werkzeug.security import generate_password_hash
from config import Config
from generate_product_images import ensure_unique_product_image

try:
    import pymysql
    import pymysql.cursors
except ImportError:
    pymysql = None


class _MySQLConnectionWrapper:
    """Adapts a PyMySQL connection to support standard '?' SQL placeholders and .execute()."""

    def __init__(self, raw_conn):
        self._conn = raw_conn

    def execute(self, sql: str, params=()):
        cur = self._conn.cursor()
        adapted = sql.replace("?", "%s")
        cur.execute(adapted, params or ())
        return cur

    def executescript(self, script: str):
        cur = self._conn.cursor()
        cleaned_lines = [
            line for line in script.splitlines()
            if not line.strip().startswith("--")
        ]
        cleaned = "\n".join(cleaned_lines)
        for stmt in cleaned.split(";"):
            s = stmt.strip()
            if s:
                cur.execute(s)

    def executemany(self, sql: str, seq_of_params):
        cur = self._conn.cursor()
        adapted = sql.replace("?", "%s")
        cur.executemany(adapted, seq_of_params)
        return cur

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def _use_mysql(db_path=None) -> bool:
    return bool(
        db_path is None
        and Config.SQL_DIALECT == "mysql"
        and Config.MYSQL_PASSWORD
        and pymysql is not None
    )


def is_mysql_active(db_path=None) -> bool:
    return _use_mysql(db_path)


def get_sql_dialect(db_path=None) -> str:
    return "mysql" if _use_mysql(db_path) else "sqlite"


def get_connection(db_path=None):
    if _use_mysql(db_path):
        raw = pymysql.connect(
            host=Config.MYSQL_HOST,
            port=Config.MYSQL_PORT,
            user=Config.MYSQL_USER,
            password=Config.MYSQL_PASSWORD,
            database=Config.MYSQL_DB,
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
            connect_timeout=5,
        )
        return _MySQLConnectionWrapper(raw)

    path = db_path or Config.DATABASE_PATH
    conn = sqlite3.connect(path, timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def db_transaction(db_path=None):
    conn = get_connection(db_path)
    if isinstance(conn, _MySQLConnectionWrapper):
        try:
            conn._conn.begin()
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return

    try:
        conn.execute("BEGIN IMMEDIATE;")
        yield conn
        if conn.in_transaction:
            conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def init_db(db_path=None):
    os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)
    os.makedirs(Config.GRAPHS_FOLDER, exist_ok=True)
    os.makedirs(Config.DATASET_IMPORT_DIR, exist_ok=True)
    os.makedirs(Config.DS_ARTIFACTS_DIR, exist_ok=True)

    if _use_mysql(db_path):
        raw = pymysql.connect(
            host=Config.MYSQL_HOST,
            port=Config.MYSQL_PORT,
            user=Config.MYSQL_USER,
            password=Config.MYSQL_PASSWORD,
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
            connect_timeout=5,
        )
        try:
            with raw.cursor() as cur:
                cur.execute(f"CREATE DATABASE IF NOT EXISTS `{Config.MYSQL_DB}`")
        finally:
            raw.close()

        conn = get_connection(db_path)
        try:
            with open(Config.SCHEMA_SQL_PATH, "r", encoding="utf-8") as f:
                conn.executescript(f.read())
        finally:
            conn.close()

        with db_transaction(db_path) as conn:
            _seed_initial_data(conn)
        return

    conn = get_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                contact TEXT NOT NULL,
                profile_image TEXT DEFAULT '',
                address TEXT DEFAULT '',
                district TEXT DEFAULT '',
                state TEXT DEFAULT '',
                pincode TEXT DEFAULT '',
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'farmer', 'user', 'delivery')) DEFAULT 'user',
                is_approved INTEGER NOT NULL DEFAULT 1,
                is_email_verified INTEGER NOT NULL DEFAULT 1,
                vehicle_type TEXT DEFAULT 'bike',
                is_available INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT NOT NULL,
                price REAL NOT NULL,
                image_url TEXT NOT NULL,
                category TEXT NOT NULL,
                stock REAL NOT NULL DEFAULT 0,
                owner_id INTEGER NOT NULL,
                harvest_date TEXT DEFAULT '',
                expiry_date TEXT DEFAULT '',
                is_organic INTEGER NOT NULL DEFAULT 0,
                low_stock_threshold REAL NOT NULL DEFAULT 10,
                unit TEXT NOT NULL DEFAULT 'kg',
                suggested_price REAL NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                farmer_id INTEGER NOT NULL,
                total_price REAL NOT NULL,
                payment_status TEXT NOT NULL CHECK(payment_status IN ('pending', 'completed', 'failed')) DEFAULT 'pending',
                delivery_status TEXT NOT NULL CHECK(delivery_status IN ('pending', 'assigned', 'ready_for_pickup', 'picked', 'in_transit', 'delivered', 'cancelled')) DEFAULT 'pending',
                refund_status TEXT NOT NULL CHECK(refund_status IN ('none', 'requested', 'processed', 'rejected')) DEFAULT 'none',
                delivery_partner_id INTEGER,
                delivery_name TEXT NOT NULL,
                delivery_phone TEXT NOT NULL,
                delivery_address TEXT NOT NULL,
                delivery_district TEXT NOT NULL,
                delivery_state TEXT NOT NULL,
                delivery_pincode TEXT NOT NULL,
                payment_method TEXT NOT NULL CHECK(payment_method IN ('online', 'cod', 'razorpay')) DEFAULT 'cod',
                razorpay_order_id TEXT DEFAULT '',
                razorpay_payment_id TEXT DEFAULT '',
                razorpay_signature TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id),
                FOREIGN KEY (farmer_id) REFERENCES users(id),
                FOREIGN KEY (delivery_partner_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                quantity REAL NOT NULL,
                unit_price REAL NOT NULL,
                FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE,
                FOREIGN KEY (product_id) REFERENCES products(id)
            );

            CREATE TABLE IF NOT EXISTS negotiations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                buyer_id INTEGER NOT NULL,
                farmer_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                quantity REAL NOT NULL,
                original_price REAL NOT NULL,
                offered_price REAL NOT NULL,
                counter_price REAL,
                status TEXT NOT NULL CHECK(status IN ('pending', 'accepted', 'declined', 'countered', 'purchased')) DEFAULT 'pending',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (buyer_id) REFERENCES users(id),
                FOREIGN KEY (farmer_id) REFERENCES users(id),
                FOREIGN KEY (product_id) REFERENCES products(id)
            );

            CREATE TABLE IF NOT EXISTS inventory_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL,
                farmer_id INTEGER NOT NULL,
                type TEXT NOT NULL CHECK(type IN ('STOCK_ADDED', 'STOCK_REDUCED', 'STOCK_RESTORED', 'ORDER_PLACED', 'ORDER_CANCELLED')),
                quantity REAL NOT NULL,
                previous_stock REAL NOT NULL,
                new_stock REAL NOT NULL,
                order_id INTEGER,
                reason TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
                FOREIGN KEY (farmer_id) REFERENCES users(id),
                FOREIGN KEY (order_id) REFERENCES orders(id)
            );

            CREATE TABLE IF NOT EXISTS fraud_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                type TEXT NOT NULL,
                description TEXT NOT NULL,
                severity TEXT NOT NULL CHECK(severity IN ('low', 'medium', 'high')) DEFAULT 'medium',
                status TEXT NOT NULL CHECK(status IN ('active', 'resolved')) DEFAULT 'active',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                message TEXT NOT NULL,
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
                comment TEXT NOT NULL,
                seller_feedback TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id),
                FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS datasets_registry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                source_type TEXT NOT NULL DEFAULT 'bundled_csv',
                target_table TEXT NOT NULL DEFAULT 'market_prices',
                file_path TEXT DEFAULT '',
                s3_key TEXT DEFAULT '',
                sha256 TEXT DEFAULT '',
                row_count INTEGER NOT NULL DEFAULT 0,
                clean_row_count INTEGER NOT NULL DEFAULT 0,
                col_count INTEGER NOT NULL DEFAULT 0,
                duplicate_count INTEGER NOT NULL DEFAULT 0,
                null_total INTEGER NOT NULL DEFAULT 0,
                schema_json TEXT NOT NULL,
                profile_json TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                imported_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS market_prices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dataset_id INTEGER,
                state TEXT NOT NULL,
                district TEXT NOT NULL,
                market TEXT NOT NULL,
                commodity TEXT NOT NULL,
                variety TEXT NOT NULL DEFAULT 'Other',
                grade TEXT NOT NULL DEFAULT 'FAQ',
                arrival_date TEXT NOT NULL,
                arrival_date_iso TEXT DEFAULT '',
                day_of_week TEXT DEFAULT 'Unknown',
                min_price REAL NOT NULL,
                max_price REAL NOT NULL,
                modal_price REAL NOT NULL,
                price_spread REAL NOT NULL DEFAULT 0,
                mid_price REAL NOT NULL DEFAULT 0,
                volatility_pct REAL NOT NULL DEFAULT 0,
                is_valid INTEGER NOT NULL DEFAULT 1,
                row_hash TEXT NOT NULL UNIQUE,
                ingested_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (dataset_id) REFERENCES datasets_registry(id) ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_mp_commodity ON market_prices(commodity);
            CREATE INDEX IF NOT EXISTS idx_mp_state ON market_prices(state);
            CREATE INDEX IF NOT EXISTS idx_mp_date ON market_prices(arrival_date_iso);

            CREATE TABLE IF NOT EXISTS model_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                task TEXT NOT NULL,
                model_name TEXT NOT NULL,
                dataset_rows INTEGER NOT NULL DEFAULT 0,
                train_seconds REAL NOT NULL DEFAULT 0,
                infer_ms_per_row REAL NOT NULL DEFAULT 0,
                val_mae REAL,
                val_rmse REAL,
                val_r2 REAL,
                test_mae REAL NOT NULL,
                test_rmse REAL NOT NULL,
                test_r2 REAL NOT NULL,
                ci_low REAL,
                ci_high REAL,
                artifact_path TEXT DEFAULT '',
                s3_key TEXT DEFAULT '',
                is_champion INTEGER NOT NULL DEFAULT 0,
                params_json TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_mr_task ON model_runs(task);
            CREATE INDEX IF NOT EXISTS idx_mr_run ON model_runs(run_id);

            CREATE TABLE IF NOT EXISTS price_predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL DEFAULT 'api',
                commodity TEXT NOT NULL,
                state TEXT NOT NULL,
                district TEXT DEFAULT 'Other',
                grade TEXT DEFAULT 'FAQ',
                min_price_kg REAL DEFAULT 0,
                max_price_kg REAL DEFAULT 0,
                predicted_quintal REAL NOT NULL,
                predicted_kg REAL NOT NULL,
                model_engine TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_pp_commodity ON price_predictions(commodity);

            CREATE TABLE IF NOT EXISTS pipeline_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                stage TEXT NOT NULL,
                status TEXT NOT NULL,
                rows_processed INTEGER NOT NULL DEFAULT 0,
                duration_sec REAL NOT NULL DEFAULT 0,
                s3_synced INTEGER NOT NULL DEFAULT 0,
                notes TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE VIEW IF NOT EXISTS v_state_market_summary AS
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

            CREATE VIEW IF NOT EXISTS v_commodity_price_stats AS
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

            CREATE VIEW IF NOT EXISTS v_daily_market_trend AS
            SELECT
                arrival_date_iso,
                day_of_week,
                COUNT(*) AS arrivals,
                ROUND(AVG(modal_price), 2) AS avg_modal_price,
                ROUND(AVG(price_spread), 2) AS avg_spread
            FROM market_prices
            WHERE is_valid = 1 AND arrival_date_iso <> ''
            GROUP BY arrival_date_iso, day_of_week;

            CREATE VIEW IF NOT EXISTS v_product_sales_summary AS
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
            """
        )
    finally:
        conn.close()

    _migrate_orders_for_razorpay(db_path)

    with db_transaction(db_path) as conn:
        _seed_initial_data(conn)


def _migrate_orders_for_razorpay(db_path=None):
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='orders'").fetchone()
        if not row or ("razorpay_order_id" in row["sql"] and "'razorpay'" in row["sql"]):
            return
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.executescript(
            """
            CREATE TABLE orders_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                farmer_id INTEGER NOT NULL,
                total_price REAL NOT NULL,
                payment_status TEXT NOT NULL CHECK(payment_status IN ('pending', 'completed', 'failed')) DEFAULT 'pending',
                delivery_status TEXT NOT NULL CHECK(delivery_status IN ('pending', 'assigned', 'ready_for_pickup', 'picked', 'in_transit', 'delivered', 'cancelled')) DEFAULT 'pending',
                refund_status TEXT NOT NULL CHECK(refund_status IN ('none', 'requested', 'processed', 'rejected')) DEFAULT 'none',
                delivery_partner_id INTEGER,
                delivery_name TEXT NOT NULL,
                delivery_phone TEXT NOT NULL,
                delivery_address TEXT NOT NULL,
                delivery_district TEXT NOT NULL,
                delivery_state TEXT NOT NULL,
                delivery_pincode TEXT NOT NULL,
                payment_method TEXT NOT NULL CHECK(payment_method IN ('online', 'cod', 'razorpay')) DEFAULT 'cod',
                razorpay_order_id TEXT DEFAULT '',
                razorpay_payment_id TEXT DEFAULT '',
                razorpay_signature TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id),
                FOREIGN KEY (farmer_id) REFERENCES users(id),
                FOREIGN KEY (delivery_partner_id) REFERENCES users(id)
            );
            INSERT INTO orders_new (
                id, user_id, farmer_id, total_price, payment_status, delivery_status, refund_status,
                delivery_partner_id, delivery_name, delivery_phone, delivery_address,
                delivery_district, delivery_state, delivery_pincode, payment_method, created_at
            )
            SELECT
                id, user_id, farmer_id, total_price, payment_status, delivery_status, refund_status,
                delivery_partner_id, delivery_name, delivery_phone, delivery_address,
                delivery_district, delivery_state, delivery_pincode, payment_method, created_at
            FROM orders;
            DROP TABLE orders;
            ALTER TABLE orders_new RENAME TO orders;
            """
        )
        conn.execute("PRAGMA foreign_keys = ON;")
    finally:
        conn.close()


def _ensure_farmer(conn, name, email, contact, address, district, state, pincode, password):
    row = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        """
        INSERT INTO users (name, email, contact, address, district, state, pincode, password_hash, role, is_approved, is_email_verified)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'farmer', 1, 1)
        """,
        (name, email, contact, address, district, state, pincode, generate_password_hash(password)),
    )
    return cur.lastrowid


def _classify_commodity_category(name: str) -> str:
    n = name.lower()
    if any(k in n for k in ("ghee", "milk", "butter", "cheese", "paneer", "curd", "dahi", "khoya", "chaas")):
        return "Dairy Product"
    if any(k in n for k in ("apple", "banana", "mango", "orange", "grapes", "papaya", "pineapple", "guava", "lemon", "lime", "litchi", "melon", "cherry", "peach", "pear", "plum", "pomegranate", "sapota", "chikoo", "custard", "jack", "jamun", "coconut", "amla", "tamarind", "seetapal", "mousambi")):
        return "Fruit"
    if any(k in n for k in ("dal", "gram", "lentil", "masur", "moong", "arhar", "urd", "kabuli", "chana", "mataki", "kulthi", "moath", "cowpea", "field pea", "white peas", "alasande", "pegeon pea", "rajma")):
        return "Pulses"
    if any(k in n for k in ("wheat", "rice", "paddy", "maize", "jowar", "bajra", "ragi", "barley", "millet", "cumbu", "sabu", "rajgir", "thinai", "same/savi")):
        return "Cereals"
    if any(k in n for k in ("soyabean", "groundnut", "linseed", "safflower", "sunflower", "castor", "niger", "taramira", "guar seed", "mustard", "sesamum", "mahua seed", "neem seed")):
        return "Grains"
    if any(k in n for k in ("turmeric", "chilli", "chili", "pepper", "ginger", "garlic", "cloves", "cinamon", "cardamom", "nutmeg", "jeera", "cummin", "ajwan", "soanf", "suva", "methi", "coriander", "corriander", "mint", "pudina", "betal", "isabgul", "coffee", "cocoa")):
        return "Spice & Herbs"
    return "Vegetable"


def get_catalog_seed_items(farmer1_id, farmer2_id, farmer3_id=None, farmer4_id=None):
    import json
    manifest_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "products", "web", "manifest.json")
    web_manifest = {}
    if os.path.exists(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as mf:
                web_manifest = json.load(mf)
        except Exception:
            web_manifest = {}

    def _pick_img(name, fallback_img):
        url = web_manifest.get(name)
        if url:
            disk_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), url.lstrip("/"))
            if os.path.exists(disk_path):
                return url
        return fallback_img

    # 16 flagship products + 8 dedicated Dairy Products
    base_items = [
        ("Fresh Farm Potatoes", "Locally harvested grade-A potatoes from Gujarat.", 32.0, _pick_img("Fresh Farm Potatoes", "/static/products/1777356803233-potato.jpg"), "Vegetable", 180, farmer1_id, "2026-11-20", "2026-12-20", 1, 20, "kg", 30.0),
        ("Organic Red Carrots", "Sweet, crisp organic carrots freshly pulled.", 48.0, _pick_img("Organic Red Carrots", "/static/products/Carrot.jpg"), "Vegetable", 95, farmer1_id, "2026-11-22", "2026-12-05", 1, 15, "kg", 45.0),
        ("Vine-Ripened Tomatoes", "Juicy farm tomatoes ideal for daily cooking.", 40.0, _pick_img("Vine-Ripened Tomatoes", "/static/products/1782547451259-Tomato.jpg"), "Vegetable", 140, farmer1_id, "2026-11-24", "2026-12-02", 0, 20, "kg", 38.0),
        ("Himachal Fresh Apples", "Crisp orchard apples packed directly from harvest.", 125.0, _pick_img("Himachal Fresh Apples", "/static/products/fresh_Apple.jpg"), "Fruit", 75, farmer2_id, "2026-11-18", "2026-12-18", 1, 15, "kg", 120.0),
        ("Golden Wheat Grain", "Cleaned whole wheat grain rich in fiber.", 36.0, _pick_img("Golden Wheat Grain", "/static/products/Wheat.jpg"), "Cereals", 320, farmer1_id, "2026-11-10", "2027-05-10", 0, 40, "kg", 35.0),
        ("Premium Basmati Rice", "Aged aromatic rice direct from farm mill.", 78.0, _pick_img("Premium Basmati Rice", "/static/products/Rice.jpg"), "Cereals", 210, farmer2_id, "2026-11-05", "2027-06-05", 0, 30, "kg", 75.0),
        ("Sweet Golden Pineapple", "Naturally ripened tropical pineapple rich in vitamin C.", 65.0, _pick_img("Sweet Golden Pineapple", "/static/products/1781944144109-pineapple.jpg"), "Fruit", 85, farmer2_id, "2026-11-23", "2026-12-04", 1, 12, "pieces", 62.0),
        ("Fresh Green Cabbage (Kobi)", "Tightly packed crisp cabbage heads harvested at dawn.", 28.0, _pick_img("Fresh Green Cabbage (Kobi)", "/static/products/1781947404206-Kobi.jpg"), "Vegetable", 150, farmer1_id, "2026-11-24", "2026-12-06", 0, 20, "kg", 27.0),
        ("Tender Bottle Gourd (Lauki)", "Young, soft-seeded bottle gourds ideal for curries and juice.", 30.0, _pick_img("Tender Bottle Gourd (Lauki)", "/static/products/1782547811176-Lauki.jpg"), "Vegetable", 110, farmer1_id, "2026-11-25", "2026-12-03", 1, 15, "kg", 29.0),
        ("Tender Green Coconut", "Sweet hydrating tender coconuts straight from coastal groves.", 45.0, _pick_img("Tender Green Coconut", "/static/products/1782548115841-green-coconut.jpg"), "Fruit", 160, farmer2_id, "2026-11-25", "2026-12-08", 1, 25, "pieces", 44.0),
        ("Sweet Farm Green Peas", "Freshly shelled tender green peas with natural sweetness.", 72.0, _pick_img("Sweet Farm Green Peas", "/static/products/1782548295118-Green-Peas.jpg"), "Vegetable", 90, farmer1_id, "2026-11-24", "2026-12-01", 1, 15, "kg", 70.0),
        ("Unpolished Arhar Tur Dal", "Protein-rich farm-processed split pigeon peas without polish.", 135.0, _pick_img("Unpolished Arhar Tur Dal", "/static/products/1782548378704-tur-dal.jpg"), "Pulses", 200, farmer1_id, "2026-11-08", "2027-06-30", 1, 25, "kg", 132.0),
        ("Spicy Fresh Green Chilli", "Pungent G4 variety green chillies picked fresh daily.", 58.0, _pick_img("Spicy Fresh Green Chilli", "/static/products/1782548445159-Green-Chilli.jpg"), "Spice & Herbs", 70, farmer2_id, "2026-11-25", "2026-12-02", 0, 10, "kg", 55.0),
        ("Farm Roasted Soyabean", "Crunchy slow-roasted high-protein yellow soyabean.", 92.0, _pick_img("Farm Roasted Soyabean", "/static/products/1782548605078-Roasted-Soyabean.jpg"), "Grains", 125, farmer1_id, "2026-11-12", "2027-04-15", 0, 20, "kg", 90.0),
        ("Sharbati Whole Wheat", "Stone-cleaned Madhya Pradesh style Sharbati wheat grain.", 42.0, _pick_img("Sharbati Whole Wheat", "/static/products/1781947640468-wheat-grain.jpg"), "Cereals", 260, farmer2_id, "2026-11-09", "2027-05-30", 1, 30, "kg", 40.0),
        ("Baby Sweet Carrots", "Tender early-harvest mini carrots suited for salads and roasting.", 55.0, _pick_img("Baby Sweet Carrots", "/static/products/1777723207018-carrots.jpg"), "Vegetable", 80, farmer2_id, "2026-11-23", "2026-12-04", 1, 12, "kg", 52.0),
    ]

    dairy_specs = [
        ("Fresh A2 Gir Cow Milk", "Unprocessed morning-milked A2 Gir cow milk from Anand.", 75.0, "Dairy Product", 120, farmer1_id, "Gujarat", "liters"),
        ("Pure Bilona Desi Ghee", "Hand-churned cultured A2 cow ghee made in earthen pots.", 680.0, "Dairy Product", 45, farmer1_id, "Gujarat", "kg"),
        ("Farm Fresh Malai Paneer", "Soft, rich cottage cheese curdled fresh daily without preservatives.", 360.0, "Dairy Product", 60, farmer4_id or farmer1_id, "Punjab", "kg"),
        ("Traditional Matka Curd (Dahi)", "Thick creamy probiotic farm curd set in clay pots.", 85.0, "Dairy Product", 90, farmer3_id or farmer1_id, "Maharashtra", "kg"),
        ("Cultured White Farm Butter", "Churned unsalted farm makkhan with natural aroma.", 480.0, "Dairy Product", 50, farmer4_id or farmer1_id, "Punjab", "kg"),
        ("Spiced Farm Chaas (Buttermilk)", "Refreshing churned buttermilk seasoned with roasted jeera.", 40.0, "Dairy Product", 140, farmer1_id, "Gujarat", "liters"),
        ("Fresh Farm Khoya (Mawa)", "Slow-simmered pure milk solids ideal for traditional sweets.", 340.0, "Dairy Product", 55, farmer3_id or farmer1_id, "Maharashtra", "kg"),
        ("Organic Buffalo Whole Milk", "Rich creamy full-fat organic buffalo milk.", 70.0, "Dairy Product", 110, farmer4_id or farmer1_id, "Punjab", "liters"),
    ]
    for name, desc, price, cat, stock, owner_id, st, unit in dairy_specs:
        img = _pick_img(name, ensure_unique_product_image(name, cat, state=st, price=price))
        base_items.append((name, desc, price, img, cat, float(stock), owner_id, "2026-11-25", "2026-12-05", 1, 10.0, unit, price))

    csv_path = Config.DATA_CSV_PATH
    if not os.path.exists(csv_path):
        csv_path = os.path.join(Config.ML_DIR, "data.csv")
    if not os.path.exists(csv_path):
        return base_items

    non_food = {
        "Bull", "Calf", "Cow", "He Buffalo", "She Buffalo", "Ox", "Goat", "Sheep",
        "Cock", "Duck", "Firewood", "Wood", "Tobacco", "Dry Fodder", "Green Fodder",
        "Broomstick(Flower Broom)", "Rubber", "Resinwood", "Jute", "Cotton",
    }
    by_comm = {}
    with open(csv_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            comm = (row.get("Commodity") or "").strip()
            if not comm or comm in non_food:
                continue
            try:
                modal = float(row["Modal Price"])
            except (ValueError, KeyError, TypeError):
                continue
            if modal <= 0:
                continue
            entry = by_comm.setdefault(
                comm,
                {
                    "prices": [],
                    "state": row.get("State", "India"),
                    "variety": row.get("Variety", "Local"),
                    "grade": row.get("Grade", "FAQ"),
                },
            )
            entry["prices"].append(modal)

    owners = [o for o in (farmer1_id, farmer2_id, farmer3_id, farmer4_id) if o is not None]
    existing_names = {item[0] for item in base_items}

    for idx, (comm, info) in enumerate(sorted(by_comm.items())):
        display_name = f"Farm Fresh {comm}"
        if display_name in existing_names:
            continue
        med_quintal = statistics.median(info["prices"])
        retail_price = max(12.0, round(med_quintal / 100.0, 2))
        cat = _classify_commodity_category(comm)
        img = _pick_img(display_name, ensure_unique_product_image(display_name, cat, state=info["state"], price=retail_price))
        stock = 60 + ((idx * 17) % 240)
        organic = 1 if idx % 3 == 0 else 0
        owner_id = owners[idx % len(owners)]
        desc = f"APMC-sourced {comm} ({info['variety']}, {info['grade']}) harvested in {info['state']}."
        base_items.append(
            (
                display_name,
                desc,
                retail_price,
                img,
                cat,
                float(stock),
                owner_id,
                "2026-11-20",
                "2026-12-25",
                organic,
                15.0,
                "kg",
                retail_price,
            )
        )
    return base_items


def refresh_catalog_products_and_unique_images(db_path=None):
    """
    Ensures every product in the catalog has a unique image and accurate category
    (Fruit, Vegetable, Dairy Product, Pulses, Cereals, Grains, Spice & Herbs) and inserts any missing items.
    """
    with db_transaction(db_path) as conn:
        farmer1_id = _ensure_farmer(
            conn, "Ramesh Patel", "farmer@example.com", "9876543210",
            "Green Valley Farm, Plot 14", "Anand", "Gujarat", "388001", "farmer123",
        )
        farmer2_id = _ensure_farmer(
            conn, "Meera Nair", "meera.farm@example.com", "9845011223",
            "Sahyadri Organic Orchards", "Thrissur", "Kerala", "680001", "farmer123",
        )
        farmer3_id = _ensure_farmer(
            conn, "Suresh Yadav", "suresh.farm@example.com", "9823044556",
            "Deccan Harvest Cooperative", "Nashik", "Maharashtra", "422001", "farmer123",
        )
        farmer4_id = _ensure_farmer(
            conn, "Gurpreet Singh", "gurpreet.farm@example.com", "9815077889",
            "Sutlej Grain Estates", "Ludhiana", "Punjab", "141001", "farmer123",
        )
        items = get_catalog_seed_items(farmer1_id, farmer2_id, farmer3_id, farmer4_id)
        added = 0
        updated = 0
        for name, desc, price, img, cat, stock, owner_id, hdate, edate, organic, low_thresh, unit, sug in items:
            row = conn.execute("SELECT id, image_url, category FROM products WHERE name = ?", (name,)).fetchone()
            if row:
                if row["image_url"] != img or row["category"] != cat:
                    conn.execute("UPDATE products SET image_url = ?, category = ? WHERE id = ?", (img, cat, row["id"]))
                    updated += 1
                continue
            cur = conn.execute(
                """
                INSERT INTO products (
                    name, description, price, image_url, category, stock, owner_id,
                    harvest_date, expiry_date, is_organic, low_stock_threshold, unit, suggested_price
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (name, desc, price, img, cat, stock, owner_id, hdate, edate, organic, low_thresh, unit, sug),
            )
            pid = cur.lastrowid
            conn.execute(
                """
                INSERT INTO inventory_logs (product_id, farmer_id, type, quantity, previous_stock, new_stock, reason)
                VALUES (?, ?, 'STOCK_ADDED', ?, 0, ?, 'Initial harvest inventory seeded')
                """,
                (pid, owner_id, stock, stock),
            )
            added += 1
        return added, updated


def _seed_initial_data(conn):
    admin = conn.execute("SELECT id FROM users WHERE email = ?", (Config.ADMIN_EMAIL,)).fetchone()
    if not admin:
        conn.execute(
            """
            INSERT INTO users (name, email, contact, password_hash, role, is_approved, is_email_verified)
            VALUES (?, ?, ?, ?, 'admin', 1, 1)
            """,
            ("Admin", Config.ADMIN_EMAIL, "9999999999", generate_password_hash(Config.ADMIN_PASSWORD)),
        )

    product_count = conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"]
    if product_count > 0:
        return

    farmer1_id = _ensure_farmer(
        conn, "Ramesh Patel", "farmer@example.com", "9876543210",
        "Green Valley Farm, Plot 14", "Anand", "Gujarat", "388001", "farmer123",
    )
    farmer2_id = _ensure_farmer(
        conn, "Meera Nair", "meera.farm@example.com", "9845011223",
        "Sahyadri Organic Orchards", "Thrissur", "Kerala", "680001", "farmer123",
    )
    farmer3_id = _ensure_farmer(
        conn, "Suresh Yadav", "suresh.farm@example.com", "9823044556",
        "Deccan Harvest Cooperative", "Nashik", "Maharashtra", "422001", "farmer123",
    )
    farmer4_id = _ensure_farmer(
        conn, "Gurpreet Singh", "gurpreet.farm@example.com", "9815077889",
        "Sutlej Grain Estates", "Ludhiana", "Punjab", "141001", "farmer123",
    )

    buyer = conn.execute("SELECT id FROM users WHERE email = 'buyer@example.com'").fetchone()
    if not buyer:
        conn.execute(
            """
            INSERT INTO users (name, email, contact, address, district, state, pincode, password_hash, role, is_approved, is_email_verified)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'user', 1, 1)
            """,
            (
                "Anita Sharma",
                "buyer@example.com",
                "9123456780",
                "22 Lakeview Residency",
                "Ahmedabad",
                "Gujarat",
                "380015",
                generate_password_hash("buyer123"),
            ),
        )

    delivery = conn.execute("SELECT id FROM users WHERE email = 'delivery@example.com'").fetchone()
    if not delivery:
        conn.execute(
            """
            INSERT INTO users (name, email, contact, password_hash, role, is_approved, is_email_verified, vehicle_type, is_available)
            VALUES (?, ?, ?, ?, 'delivery', 1, 1, 'van', 1)
            """,
            (
                "Vikram Singh",
                "delivery@example.com",
                "9001122334",
                generate_password_hash("delivery123"),
            ),
        )

    for name, desc, price, img, cat, stock, owner_id, hdate, edate, organic, low_thresh, unit, sug in get_catalog_seed_items(farmer1_id, farmer2_id, farmer3_id, farmer4_id):
        cur = conn.execute(
            """
            INSERT INTO products (
                name, description, price, image_url, category, stock, owner_id,
                harvest_date, expiry_date, is_organic, low_stock_threshold, unit, suggested_price
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (name, desc, price, img, cat, stock, owner_id, hdate, edate, organic, low_thresh, unit, sug),
        )
        pid = cur.lastrowid
        conn.execute(
            """
            INSERT INTO inventory_logs (product_id, farmer_id, type, quantity, previous_stock, new_stock, reason)
            VALUES (?, ?, 'STOCK_ADDED', ?, 0, ?, 'Initial harvest inventory seeded')
            """,
            (pid, owner_id, stock, stock),
        )
