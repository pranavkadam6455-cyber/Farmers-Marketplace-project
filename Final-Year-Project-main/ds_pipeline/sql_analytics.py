"""
Helper queries for the analytics tables and views (works on SQLite and MySQL 8.0).
"""

import json
import logging
from typing import Any, Dict, List, Optional

from aws_utils import get_s3_status
from db import db_transaction, get_connection, get_sql_dialect

logger = logging.getLogger(__name__)


def get_warehouse_overview(db_path: Optional[str] = None) -> Dict[str, Any]:
    conn = get_connection(db_path)
    try:
        def _count(sql: str) -> int:
            try:
                return int(conn.execute(sql).fetchone()["c"])
            except Exception:
                return 0

        datasets = []
        try:
            rows = conn.execute(
                "SELECT * FROM datasets_registry ORDER BY imported_at DESC, id DESC"
            ).fetchall()
            for r in rows:
                d = dict(r)
                try:
                    d["profile"] = json.loads(d.get("profile_json") or "{}")
                except Exception:
                    d["profile"] = {}
                datasets.append(d)
        except Exception:
            pass

        return {
            "sql_dialect": get_sql_dialect(db_path),
            "market_prices_total": _count("SELECT COUNT(*) AS c FROM market_prices"),
            "market_prices_valid": _count("SELECT COUNT(*) AS c FROM market_prices WHERE is_valid = 1"),
            "market_prices_invalid": _count("SELECT COUNT(*) AS c FROM market_prices WHERE is_valid = 0"),
            "datasets_count": _count("SELECT COUNT(*) AS c FROM datasets_registry"),
            "model_runs_count": _count("SELECT COUNT(*) AS c FROM model_runs"),
            "predictions_count": _count("SELECT COUNT(*) AS c FROM price_predictions"),
            "pipeline_runs_count": _count("SELECT COUNT(*) AS c FROM pipeline_runs"),
            "products_count": _count("SELECT COUNT(*) AS c FROM products"),
            "orders_count": _count("SELECT COUNT(*) AS c FROM orders"),
            "datasets": datasets,
            "s3_status": get_s3_status(),
        }
    finally:
        conn.close()


def get_top_states_sql(limit: int = 10, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM v_state_market_summary ORDER BY observations DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_top_commodities_sql(limit: int = 10, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM v_commodity_price_stats ORDER BY observations DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_daily_trend_sql(db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM v_daily_market_trend ORDER BY arrival_date_iso ASC"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_product_sales_sql(limit: int = 15, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM v_product_sales_summary ORDER BY gross_revenue DESC, units_sold DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_model_runs_sql(limit: int = 24, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM model_runs ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_recent_predictions_sql(limit: int = 20, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM price_predictions ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_pipeline_runs_sql(limit: int = 20, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def record_model_runs(
    run_id: str,
    dataset_rows: int,
    market_results: List[Dict[str, Any]],
    band_results: List[Dict[str, Any]],
    market_artifact: str,
    band_artifact: str,
    market_s3_key: str = "",
    band_s3_key: str = "",
    db_path: Optional[str] = None,
):
    best_market = min(market_results, key=lambda r: r["val"]["mae"])["model"] if market_results else ""
    best_band = min(band_results, key=lambda r: r["test"]["mae"])["model"] if band_results else ""

    with db_transaction(db_path) as conn:
        for r in market_results:
            is_champ = 1 if r["model"] == best_market else 0
            ci = r["test"].get("mae_ci_95") or [None, None]
            conn.execute(
                """
                INSERT INTO model_runs (
                    run_id, task, model_name, dataset_rows, train_seconds, infer_ms_per_row,
                    val_mae, val_rmse, val_r2, test_mae, test_rmse, test_r2,
                    ci_low, ci_high, artifact_path, s3_key, is_champion, params_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    "pure_market_forecast",
                    r["model"],
                    int(dataset_rows),
                    float(r.get("train_seconds", 0)),
                    float(r.get("infer_ms_per_row", 0)),
                    float(r["val"]["mae"]),
                    float(r["val"]["rmse"]),
                    float(r["val"]["r2"]),
                    float(r["test"]["mae"]),
                    float(r["test"]["rmse"]),
                    float(r["test"]["r2"]),
                    float(ci[0]) if ci[0] is not None else None,
                    float(ci[1]) if ci[1] is not None else None,
                    market_artifact if is_champ else "",
                    market_s3_key if is_champ else "",
                    is_champ,
                    json.dumps({"leakage_free": True, "features": ["State", "District", "Commodity", "Variety", "Grade", "DayOfWeek"]}),
                ),
            )

        for r in band_results:
            is_champ = 1 if r["model"] == best_band else 0
            ci = r["test"].get("mae_ci_95") or [None, None]
            conn.execute(
                """
                INSERT INTO model_runs (
                    run_id, task, model_name, dataset_rows, train_seconds, infer_ms_per_row,
                    val_mae, val_rmse, val_r2, test_mae, test_rmse, test_r2,
                    ci_low, ci_high, artifact_path, s3_key, is_champion, params_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    "price_band_refinement",
                    r["model"],
                    int(dataset_rows),
                    0.0,
                    0.0,
                    None,
                    None,
                    None,
                    float(r["test"]["mae"]),
                    float(r["test"]["rmse"]),
                    float(r["test"]["r2"]),
                    float(ci[0]) if ci[0] is not None else None,
                    float(ci[1]) if ci[1] is not None else None,
                    band_artifact if is_champ else "",
                    band_s3_key if is_champ else "",
                    is_champ,
                    json.dumps({"features": ["Commodity", "State", "Min Price", "Max Price", "Price_Spread"]}),
                ),
            )


def record_pipeline_run(
    stage: str,
    status: str,
    rows_processed: int,
    duration_sec: float,
    s3_synced: bool,
    notes: str,
    db_path: Optional[str] = None,
):
    with db_transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO pipeline_runs (stage, status, rows_processed, duration_sec, s3_synced, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (stage, status, int(rows_processed), round(float(duration_sec), 4), 1 if s3_synced else 0, notes),
        )
