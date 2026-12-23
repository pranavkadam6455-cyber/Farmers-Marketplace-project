import logging
import os

import joblib
import pandas as pd

from aws_utils import download_model_from_s3
from config import Config

logger = logging.getLogger(__name__)

_model = None
_model_columns = None
_band_pipeline = None
_metadata_cache = None


def invalidate_caches():
    """Clear cached models and market metadata (call after importing new datasets or retraining)."""
    global _model, _model_columns, _band_pipeline, _metadata_cache
    _model = None
    _model_columns = None
    _band_pipeline = None
    _metadata_cache = None


def load_ml_artifacts():
    global _model, _model_columns
    if _model is None or _model_columns is None:
        if Config.USE_AWS_S3:
            s3_model = download_model_from_s3(Config.S3_MODEL_KEY)
            s3_cols = download_model_from_s3(Config.S3_COLUMNS_KEY)
            if s3_model is not None and s3_cols is not None:
                _model = s3_model
                _model_columns = s3_cols
                logger.info("Loaded legacy ML artifacts from AWS S3")
                return _model, _model_columns

        model_path = os.path.join(Config.ML_DIR, "models", "price_model.pkl")
        cols_path = os.path.join(Config.ML_DIR, "models", "columns.pkl")
        if os.path.exists(model_path) and os.path.exists(cols_path):
            _model = joblib.load(model_path)
            _model_columns = joblib.load(cols_path)
            logger.info("Loaded legacy ML artifacts from local filesystem")
    return _model, _model_columns


def load_band_pipeline():
    """Load the production scikit-learn ColumnTransformer price-band pipeline."""
    global _band_pipeline
    if _band_pipeline is not None:
        return _band_pipeline

    if Config.USE_AWS_S3:
        s3_pipe = download_model_from_s3(Config.S3_BAND_MODEL_KEY)
        if s3_pipe is not None:
            _band_pipeline = s3_pipe
            logger.info("Loaded price-band pipeline from AWS S3")
            return _band_pipeline

    band_path = os.path.join(Config.DS_ARTIFACTS_DIR, "best_band_model.pkl")
    if os.path.exists(band_path):
        _band_pipeline = joblib.load(band_path)
        logger.info("Loaded price-band pipeline from %s", band_path)
    return _band_pipeline


def get_market_options():
    global _metadata_cache
    if _metadata_cache is not None:
        return _metadata_cache

    # Prefer SQL market_prices table so newly imported datasets immediately appear
    try:
        from db import get_connection
        conn = get_connection()
        try:
            cnt = conn.execute("SELECT COUNT(*) AS c FROM market_prices WHERE is_valid = 1").fetchone()["c"]
            if cnt > 0:
                comms = [
                    r["commodity"]
                    for r in conn.execute(
                        "SELECT DISTINCT commodity FROM market_prices WHERE is_valid = 1 ORDER BY commodity ASC"
                    ).fetchall()
                ]
                states = [
                    r["state"]
                    for r in conn.execute(
                        "SELECT DISTINCT state FROM market_prices WHERE is_valid = 1 ORDER BY state ASC"
                    ).fetchall()
                ]
                _metadata_cache = {"commodities": comms, "states": states, "rows": int(cnt)}
                return _metadata_cache
        finally:
            conn.close()
    except Exception:
        pass

    csv_path = Config.DATA_CSV_PATH
    if not os.path.exists(csv_path):
        csv_path = os.path.join(Config.ML_DIR, "data.csv")

    if os.path.exists(csv_path):
        df = pd.read_csv(csv_path, usecols=["Commodity", "State", "Min Price", "Max Price", "Modal Price"]).dropna()
        _metadata_cache = {
            "commodities": sorted(df["Commodity"].astype(str).unique().tolist()),
            "states": sorted(df["State"].astype(str).unique().tolist()),
            "rows": int(len(df)),
        }
    else:
        _metadata_cache = {
            "commodities": ["Potato", "Tomato", "Onion", "Apple", "Wheat", "Rice"],
            "states": ["Gujarat", "Maharashtra", "Punjab", "Delhi", "Haryana"],
            "rows": 0,
        }
    return _metadata_cache


def log_prediction_to_sql(
    source: str,
    commodity: str,
    state: str,
    district: str,
    grade: str,
    min_price_kg: float,
    max_price_kg: float,
    predicted_quintal: float,
    predicted_kg: float,
    model_engine: str,
):
    """Persist inference telemetry into SQL price_predictions table (best-effort)."""
    try:
        from db import db_transaction
        with db_transaction() as conn:
            conn.execute(
                """
                INSERT INTO price_predictions (
                    source, commodity, state, district, grade,
                    min_price_kg, max_price_kg, predicted_quintal, predicted_kg, model_engine
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source,
                    commodity,
                    state,
                    district or "Other",
                    grade or "FAQ",
                    float(min_price_kg or 0),
                    float(max_price_kg or 0),
                    float(predicted_quintal),
                    float(predicted_kg),
                    model_engine,
                ),
            )
    except Exception as exc:
        logger.debug("Skipped SQL prediction log: %s", exc)


def predict_python_ml(commodity: str, state: str, min_price_quintal: float, max_price_quintal: float):
    # 1. Prefer the leak-checked ds_pipeline price-band pipeline
    band_pipe = load_band_pipeline()
    if band_pipe is not None:
        min_q = float(min_price_quintal)
        max_q = float(max_price_quintal)
        input_df = pd.DataFrame(
            [
                {
                    "Commodity": commodity,
                    "State": state,
                    "Min Price": min_q,
                    "Max Price": max_q,
                    "Price_Spread": max(0.0, max_q - min_q),
                }
            ]
        )
        pred = max(0.0, float(band_pipe.predict(input_df)[0]))
        return round(pred, 2), f"ds_pipeline_band_model_{Config.MODEL_VERSION}"

    # 2. Fall back to legacy RandomForest pickle if present
    model, model_columns = load_ml_artifacts()
    if model is not None and model_columns is not None:
        input_df = pd.DataFrame(
            [
                {
                    "Commodity": commodity,
                    "State": state,
                    "Min Price": float(min_price_quintal),
                    "Max Price": float(max_price_quintal),
                }
            ]
        )
        input_df = pd.get_dummies(input_df, columns=["Commodity", "State"])
        input_df = input_df.reindex(columns=model_columns, fill_value=0)
        pred = max(0.0, float(model.predict(input_df)[0]))
        return round(pred, 2), "python_random_forest"

    # 3. Statistical midpoint fallback when no model artifact exists yet
    midpoint = (float(min_price_quintal) + float(max_price_quintal)) / 2.0
    return round(midpoint, 2), "statistical_midpoint_fallback"
