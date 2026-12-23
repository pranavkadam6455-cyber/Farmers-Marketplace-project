import os

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except ImportError:
    pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

_PLACEHOLDERS = {
    "your_mysql_password_here",
    "your_aws_access_key_id",
    "your_aws_secret_access_key",
    "your_razorpay_key_id",
    "your_razorpay_key_secret",
}


def _env_clean(key: str, default: str = "") -> str:
    val = os.environ.get(key, default)
    if val is None:
        return default
    stripped = str(val).strip()
    return "" if stripped in _PLACEHOLDERS else stripped


class Config:
    APP_ENV = os.environ.get("APP_ENV", "development")
    MODEL_VERSION = os.environ.get("MODEL_VERSION", "v1.0.0")
    SECRET_KEY = os.environ.get("SECRET_KEY", "farmers-marketplace-secret-key-2026")
    # Standard SQL Configuration (MySQL 8.0 when MYSQL_PASSWORD is set, else local SQLite)
    MYSQL_HOST = os.environ.get("MYSQL_HOST", "localhost")
    MYSQL_PORT = int(os.environ.get("MYSQL_PORT", "3306"))
    MYSQL_USER = os.environ.get("MYSQL_USER", "root")
    MYSQL_PASSWORD = _env_clean("MYSQL_PASSWORD", "")
    MYSQL_DB = os.environ.get("MYSQL_DB", "farmers_marketplace")
    SQL_DIALECT = os.environ.get("SQL_DIALECT", "mysql" if MYSQL_PASSWORD else "sql").strip().lower()
    DATABASE_PATH = os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "farmers_marketplace.db"))
    SCHEMA_SQL_PATH = os.path.join(BASE_DIR, "schema.sql")
    UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")
    GRAPHS_FOLDER = os.path.join(BASE_DIR, "static", "graphs")
    DATA_DIR = os.path.join(BASE_DIR, "data")
    DATASET_IMPORT_DIR = os.path.join(BASE_DIR, "data", "imported")
    DATA_CSV_PATH = os.path.join(BASE_DIR, "data", "Price_Agriculture_commodities_Week.csv")
    ML_DIR = os.path.join(BASE_DIR, "backend", "ml")
    R_DIR = os.path.join(BASE_DIR, "backend", "r_analytics")
    DS_ARTIFACTS_DIR = os.path.join(BASE_DIR, "ds_pipeline", "artifacts")

    # AWS Cloud Configuration (supports explicit keys OR IAM role / default credential chain)
    AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
    AWS_ACCESS_KEY_ID = _env_clean("AWS_ACCESS_KEY_ID", "")
    AWS_SECRET_ACCESS_KEY = _env_clean("AWS_SECRET_ACCESS_KEY", "")
    AWS_SESSION_TOKEN = _env_clean("AWS_SESSION_TOKEN", "")
    AWS_ENDPOINT_URL = _env_clean("AWS_ENDPOINT_URL", "")
    S3_BUCKET_NAME = os.environ.get("S3_BUCKET_NAME", "farmers-marketplace-data")
    S3_MODEL_KEY = os.environ.get("S3_MODEL_KEY", "models/price_model.pkl")
    S3_MARKET_MODEL_KEY = os.environ.get("S3_MARKET_MODEL_KEY", "models/best_market_model.pkl")
    S3_BAND_MODEL_KEY = os.environ.get("S3_BAND_MODEL_KEY", "models/best_band_model.pkl")
    S3_COLUMNS_KEY = os.environ.get("S3_COLUMNS_KEY", "models/columns.pkl")
    S3_REPORT_KEY = os.environ.get("S3_REPORT_KEY", "reports/ds_report.json")
    S3_DATASETS_PREFIX = os.environ.get("S3_DATASETS_PREFIX", "datasets/")
    USE_AWS_S3 = os.environ.get("USE_AWS_S3", "false").lower() == "true"

    ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@example.com")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin123")
    RAZORPAY_KEY_ID = _env_clean("RAZORPAY_KEY_ID", "")
    RAZORPAY_KEY_SECRET = _env_clean("RAZORPAY_KEY_SECRET", "")
    RAZORPAY_SANDBOX_SECRET = os.environ.get("RAZORPAY_SANDBOX_SECRET", "fims_rzp_sandbox_secret_2026")
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16 MB uploads (images & CSV datasets)
