import logging
import os

from flask import Flask, jsonify, request

from aws_utils import download_model_from_s3, get_s3_status
from config import Config
from db import get_sql_dialect, init_db
from ds_pipeline.dataset_importer import import_bundled_apmc_dataset
from ds_pipeline.sql_analytics import (
    get_model_runs_sql,
    get_top_commodities_sql,
    get_top_states_sql,
    get_warehouse_overview,
)
from ml_engine import log_prediction_to_sql
from r_engine import predict_price_combined
from routes.admin import admin_bp
from routes.auth import auth_bp
from routes.datascience import ds_bp
from routes.delivery import delivery_bp
from routes.farmer import farmer_bp
from routes.helpers import current_user, login_required
from routes.user import user_bp

logger = logging.getLogger(__name__)


def create_app(db_path=None):
    if db_path:
        Config.DATABASE_PATH = db_path
        Config.SQL_DIALECT = "sql"

    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config.from_object(Config)

    # Pre-warm AWS S3 model artifact only if configured
    if Config.USE_AWS_S3:
        s3_model = download_model_from_s3(Config.S3_MARKET_MODEL_KEY)
        if s3_model is not None:
            logger.info("AWS S3 market model reachable")
        else:
            logger.warning("AWS S3 model not available; falling back to local artifacts")

    target_db = db_path if db_path else None
    try:
        init_db(target_db)
    except Exception as exc:
        if db_path is None and Config.SQL_DIALECT == "mysql":
            logger.warning(
                "Could not connect to MySQL at %s:%s (%s). Falling back to SQLite (%s).",
                Config.MYSQL_HOST,
                Config.MYSQL_PORT,
                exc,
                Config.DATABASE_PATH,
            )
            Config.SQL_DIALECT = "sql"
            init_db(None)
        else:
            raise

    # Automatically ingest the bundled APMC CSV into SQL on real startup (skip for ephemeral test DBs)
    if db_path is None:
        try:
            import_bundled_apmc_dataset(db_path=None, force=False)
        except Exception as exc:
            logger.warning("Auto-import of bundled APMC dataset skipped: %s", exc)

    app.register_blueprint(auth_bp)
    app.register_blueprint(user_bp)
    app.register_blueprint(farmer_bp)
    app.register_blueprint(delivery_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(ds_bp)

    @app.context_processor
    def inject_globals():
        user = current_user()
        from flask import session
        cart = session.get("cart", {})
        cart_count = int(sum(float(v) for v in cart.values()))
        return {"current_user": user, "cart_count": cart_count, "cart_map": cart}

    @app.route("/health")
    def health():
        overview = get_warehouse_overview(target_db)
        market_pkl = os.path.exists(os.path.join(Config.DS_ARTIFACTS_DIR, "best_market_model.pkl"))
        band_pkl = os.path.exists(os.path.join(Config.DS_ARTIFACTS_DIR, "best_band_model.pkl"))
        return jsonify(
            {
                "status": "healthy",
                "stack": "python-flask-sql-aws-r",
                "model_version": Config.MODEL_VERSION,
                "sql_dialect": get_sql_dialect(target_db),
                "market_prices_rows": overview["market_prices_total"],
                "datasets_registered": overview["datasets_count"],
                "models_ready": {"market_model": market_pkl, "band_model": band_pkl},
                "aws_s3_enabled": overview["s3_status"]["enabled"],
                "boto3_installed": overview["s3_status"]["boto3_installed"],
            }
        )

    @app.route("/api/predict-price", methods=["POST"])
    def api_predict_price():
        data = request.get_json(silent=True) or {}
        commodity = str(data.get("Commodity") or "").strip()
        state = str(data.get("State") or "").strip()
        min_p_raw = data.get("minPrice", data.get("Min Price"))
        max_p_raw = data.get("maxPrice", data.get("Max Price"))
        if not commodity or not state or min_p_raw is None or max_p_raw is None:
            return jsonify({"success": False, "error": "Missing Commodity, State, minPrice, or maxPrice"}), 400
        try:
            min_p = float(min_p_raw)
            max_p = float(max_p_raw)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "minPrice and maxPrice must be numeric"}), 400
        if min_p < 0 or max_p < 0 or min_p > max_p:
            return jsonify({"success": False, "error": "Require 0 <= minPrice <= maxPrice"}), 400

        unit = data.get("unit", "quintal")
        if unit == "kg":
            min_kg, max_kg = min_p, max_p
            res = predict_price_combined(commodity, state, min_kg, max_kg)
            log_prediction_to_sql(
                source="api",
                commodity=commodity,
                state=state,
                district="Other",
                grade="FAQ",
                min_price_kg=min_kg,
                max_price_kg=max_kg,
                predicted_quintal=res["python_price_quintal"],
                predicted_kg=res["suggested_price_kg"],
                model_engine=res["python_engine"],
            )
            return jsonify({"success": True, **res})

        min_kg, max_kg = min_p / 100.0, max_p / 100.0
        res = predict_price_combined(commodity, state, min_kg, max_kg)
        log_prediction_to_sql(
            source="api",
            commodity=commodity,
            state=state,
            district="Other",
            grade="FAQ",
            min_price_kg=min_kg,
            max_price_kg=max_kg,
            predicted_quintal=res["python_price_quintal"],
            predicted_kg=res["suggested_price_kg"],
            model_engine=res["python_engine"],
        )
        return jsonify({"success": True, "predicted_price": res["python_price_quintal"], **res})

    @app.route("/api/datasets")
    @login_required(["admin"])
    def api_datasets():
        overview = get_warehouse_overview(target_db)
        return jsonify(
            {
                "success": True,
                "sql_dialect": overview["sql_dialect"],
                "market_prices_total": overview["market_prices_total"],
                "datasets": [
                    {
                        "id": d["id"],
                        "name": d["name"],
                        "source_type": d["source_type"],
                        "target_table": d["target_table"],
                        "row_count": d["row_count"],
                        "clean_row_count": d["clean_row_count"],
                        "col_count": d["col_count"],
                        "null_total": d["null_total"],
                        "duplicate_count": d["duplicate_count"],
                        "s3_key": d["s3_key"],
                        "imported_at": d["imported_at"],
                    }
                    for d in overview["datasets"]
                ],
            }
        )

    @app.route("/api/model-runs")
    @login_required(["admin"])
    def api_model_runs():
        runs = get_model_runs_sql(limit=30, db_path=target_db)
        return jsonify({"success": True, "runs": runs})

    @app.route("/api/sql-summary")
    @login_required(["admin"])
    def api_sql_summary():
        return jsonify(
            {
                "success": True,
                "top_states": get_top_states_sql(limit=10, db_path=target_db),
                "top_commodities": get_top_commodities_sql(limit=10, db_path=target_db),
            }
        )

    @app.route("/api/aws-status")
    @login_required(["admin"])
    def api_aws_status():
        return jsonify({"success": True, "aws_s3": get_s3_status()})

    return app


app = create_app()
application = app  # Alias expected by AWS Elastic Beanstalk / standard WSGI servers

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", 5000))
    app.run(host=host, port=port, debug=False)
