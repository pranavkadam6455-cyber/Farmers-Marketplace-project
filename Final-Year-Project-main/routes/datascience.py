import csv
import io
import logging
import os
import shutil
import subprocess
import time

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename

from aws_utils import sync_artifacts_to_s3
from config import Config
from db import db_transaction, get_connection
from ds_pipeline.dataset_importer import import_bundled_apmc_dataset, import_csv_dataset
from ds_pipeline.operations_engine import run_operations_intelligence
from ds_pipeline.run_pipeline import predict_pure_market_price, run_full_ds_pipeline
from ds_pipeline.sql_analytics import (
    get_model_runs_sql,
    get_pipeline_runs_sql,
    get_recent_predictions_sql,
    get_top_commodities_sql,
    get_top_states_sql,
    get_warehouse_overview,
    record_pipeline_run,
)
from ml_engine import log_prediction_to_sql
from routes.helpers import fetch_orders_enriched, login_required

logger = logging.getLogger(__name__)
ds_bp = Blueprint("ds", __name__, url_prefix="/data-science")


@ds_bp.route("/", methods=["GET", "POST"])
@login_required(["admin"])
def lab():
    prediction = None
    selected = {
        "commodity": "Potato",
        "state": "Gujarat",
        "district": "Other",
        "grade": "FAQ",
    }

    if request.method == "POST":
        action = request.form.get("action", "predict")

        if action == "rerun":
            run_full_ds_pipeline(force=True, upload_to_aws=Config.USE_AWS_S3)
            r_cmd = shutil.which("Rscript")
            r_ds_script = os.path.join(Config.R_DIR, "ds_eda_and_stats.R")
            if r_cmd and os.path.exists(r_ds_script):
                subprocess.run([r_cmd, r_ds_script], cwd=Config.R_DIR, capture_output=True, text=True, timeout=60)
            flash("Models retrained and saved to SQL.", "success")
            return redirect(url_for("ds.lab"))

        if action == "import_bundled":
            try:
                res = import_bundled_apmc_dataset(force=True)
                if res:
                    flash(
                        f"Imported bundled APMC dataset into SQL `market_prices`: {res['rows_processed']} rows processed ({res['clean_rows']} valid).",
                        "success",
                    )
                else:
                    flash("Bundled APMC CSV file was not found.", "error")
            except Exception as exc:
                flash(f"Dataset import failed: {exc}", "error")
            return redirect(url_for("ds.lab"))

        if action == "import_dataset":
            uploaded = request.files.get("dataset_file")
            ds_name = request.form.get("dataset_name", "").strip()
            if not uploaded or not uploaded.filename:
                flash("Please select a CSV file to import.", "error")
                return redirect(url_for("ds.lab"))
            if not uploaded.filename.lower().endswith(".csv"):
                flash("Only .csv dataset files are supported.", "error")
                return redirect(url_for("ds.lab"))

            os.makedirs(Config.DATASET_IMPORT_DIR, exist_ok=True)
            safe_name = f"{int(time.time())}_{secure_filename(uploaded.filename)}"
            save_path = os.path.join(Config.DATASET_IMPORT_DIR, safe_name)
            uploaded.save(save_path)
            try:
                res = import_csv_dataset(
                    csv_path=save_path,
                    dataset_name=ds_name or os.path.splitext(uploaded.filename)[0],
                    source_type="ui_upload",
                    upload_to_s3=Config.USE_AWS_S3,
                )
                mode = "APMC market_prices warehouse" if res["is_apmc_schema"] else f"SQL table {res['target_table']}"
                s3_note = f" | Synced to {res['s3_key']}" if res["s3_synced"] else ""
                flash(
                    f"Dataset '{res['name']}' imported into {mode}: {res['rows_processed']} rows ({res['clean_rows']} valid){s3_note}.",
                    "success",
                )
            except Exception as exc:
                flash(f"CSV import failed: {exc}", "error")
            return redirect(url_for("ds.lab"))

        if action == "sync_s3":
            t0 = time.perf_counter()
            sync_res = sync_artifacts_to_s3()
            record_pipeline_run(
                stage="aws_s3_sync",
                status="success" if sync_res["synced"] else "skipped",
                rows_processed=len(sync_res["uploaded"]),
                duration_sec=time.perf_counter() - t0,
                s3_synced=sync_res["synced"],
                notes=sync_res["reason"],
            )
            flash(sync_res["reason"], "success" if sync_res["synced"] else "error")
            return redirect(url_for("ds.lab"))

        if action == "log_anomalies":
            conn = get_connection()
            try:
                products = [dict(r) for r in conn.execute("SELECT * FROM products ORDER BY id ASC").fetchall()]
            finally:
                conn.close()
            orders = fetch_orders_enriched()
            ops = run_operations_intelligence(products, orders)
            logged = 0
            with db_transaction() as conn:
                for anom in ops["anomalies"]["live_anomalies"]:
                    desc = f"[ML Anomaly] {anom['entity']}: {anom['detail']}"
                    exists = conn.execute("SELECT id FROM fraud_alerts WHERE description = ?", (desc,)).fetchone()
                    if not exists:
                        conn.execute(
                            "INSERT INTO fraud_alerts (type, description, severity) VALUES (?, ?, ?)",
                            (anom["type"], desc, anom["severity"]),
                        )
                        logged += 1
            flash(f"ML Anomaly Scan complete: logged {logged} new alerts.", "success")
            return redirect(url_for("ds.lab"))

        # Default POST action: predict pure market price
        selected["commodity"] = request.form.get("commodity", "Potato").strip() or "Potato"
        selected["state"] = request.form.get("state", "Gujarat").strip() or "Gujarat"
        selected["district"] = request.form.get("district", "Other").strip() or "Other"
        selected["grade"] = request.form.get("grade", "FAQ").strip() or "FAQ"
        prediction = predict_pure_market_price(
            commodity=selected["commodity"],
            state=selected["state"],
            district=selected["district"],
            grade=selected["grade"],
        )
        log_prediction_to_sql(
            source="ds_lab",
            commodity=selected["commodity"],
            state=selected["state"],
            district=selected["district"],
            grade=selected["grade"],
            min_price_kg=0,
            max_price_kg=0,
            predicted_quintal=prediction["predicted_quintal"],
            predicted_kg=prediction["predicted_kg"],
            model_engine=f"ds_pipeline_market_{Config.MODEL_VERSION}",
        )

    report = run_full_ds_pipeline(force=False, upload_to_aws=False)
    conn = get_connection()
    try:
        products = [dict(r) for r in conn.execute("SELECT * FROM products ORDER BY id ASC").fetchall()]
    finally:
        conn.close()
    orders = fetch_orders_enriched()
    ops = run_operations_intelligence(products, orders)

    warehouse = get_warehouse_overview()
    top_states_sql = get_top_states_sql(limit=8)
    top_commodities_sql = get_top_commodities_sql(limit=8)
    model_runs = get_model_runs_sql(limit=16)
    recent_predictions = get_recent_predictions_sql(limit=10)
    pipeline_runs = get_pipeline_runs_sql(limit=10)

    return render_template(
        "datascience/lab.html",
        report=report,
        ops=ops,
        prediction=prediction,
        selected=selected,
        warehouse=warehouse,
        top_states_sql=top_states_sql,
        top_commodities_sql=top_commodities_sql,
        model_runs=model_runs,
        recent_predictions=recent_predictions,
        pipeline_runs=pipeline_runs,
        r_installed=shutil.which("Rscript") is not None,
    )


@ds_bp.route("/export/<kind>")
@login_required(["admin"])
def export_warehouse(kind):
    buf = io.StringIO()
    writer = csv.writer(buf)

    if kind == "datasets.csv":
        rows = get_warehouse_overview()["datasets"]
        writer.writerow(["ID", "Name", "Source Type", "SQL Table", "Rows", "Clean Rows", "Columns", "Nulls", "Duplicates", "S3 Key", "Imported At"])
        for d in rows:
            writer.writerow([d["id"], d["name"], d["source_type"], d["target_table"], d["row_count"], d["clean_row_count"], d["col_count"], d["null_total"], d["duplicate_count"], d["s3_key"], d["imported_at"]])
        fname = "warehouse_datasets.csv"
    elif kind == "model_runs.csv":
        rows = get_model_runs_sql(limit=200)
        writer.writerow(["Run ID", "Task", "Model", "Dataset Rows", "Train Sec", "Val MAE", "Test MAE", "Test RMSE", "Test R2", "Champion", "S3 Key", "Created At"])
        for r in rows:
            writer.writerow([r["run_id"], r["task"], r["model_name"], r["dataset_rows"], r["train_seconds"], r["val_mae"], r["test_mae"], r["test_rmse"], r["test_r2"], r["is_champion"], r["s3_key"], r["created_at"]])
        fname = "ml_model_runs.csv"
    elif kind == "market_summary.csv":
        rows = get_top_states_sql(limit=100)
        writer.writerow(["State", "Observations", "Commodities", "Markets", "Avg Modal Price", "Min Modal", "Max Modal", "Avg Spread", "Avg Volatility %"])
        for s in rows:
            writer.writerow([s["state"], s["observations"], s["commodities_count"], s["markets_count"], s["avg_modal_price"], s["min_modal_price"], s["max_modal_price"], s["avg_spread"], s["avg_volatility_pct"]])
        fname = "sql_state_market_summary.csv"
    elif kind == "predictions.csv":
        rows = get_recent_predictions_sql(limit=500)
        writer.writerow(["ID", "Source", "Commodity", "State", "District", "Grade", "Predicted Quintal", "Predicted Kg", "Engine", "Created At"])
        for p in rows:
            writer.writerow([p["id"], p["source"], p["commodity"], p["state"], p["district"], p["grade"], p["predicted_quintal"], p["predicted_kg"], p["model_engine"], p["created_at"]])
        fname = "inference_predictions_log.csv"
    else:
        flash("Unknown export type.", "error")
        return redirect(url_for("ds.lab"))

    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={fname}"},
    )
