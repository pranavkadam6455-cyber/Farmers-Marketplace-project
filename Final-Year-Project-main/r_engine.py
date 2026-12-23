import csv
import json
import os
import shutil
import subprocess
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from config import Config
from ml_engine import predict_python_ml


def is_r_available():
    return shutil.which("Rscript") is not None


def predict_price_combined(commodity: str, state: str, min_price_kg: float, max_price_kg: float):
    """
    Runs R statistical prediction if Rscript is installed, and also runs Python RandomForest ML.
    Inputs are in INR/kg; APMC dataset uses INR/quintal (100 kg).
    """
    min_q = float(min_price_kg) * 100.0
    max_q = float(max_price_kg) * 100.0

    py_quintal, py_engine = predict_python_ml(commodity, state, min_q, max_q)
    py_kg = round(py_quintal / 100.0, 2)

    r_kg = None
    r_quintal = None
    r_engine = "r_not_installed_using_python_lm_fallback"

    r_script = os.path.join(Config.R_DIR, "predict_price.R")
    r_cmd = shutil.which("Rscript")
    if r_cmd and os.path.exists(r_script):
        try:
            proc = subprocess.run(
                [r_cmd, r_script, commodity, state, str(min_q), str(max_q)],
                cwd=Config.R_DIR,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                payload = json.loads(proc.stdout.strip().splitlines()[-1])
                if payload.get("success"):
                    r_quintal = round(float(payload["predicted_price"]), 2)
                    r_kg = round(r_quintal / 100.0, 2)
                    r_engine = payload.get("engine", "r_linear_model")
        except Exception:
            pass

    if r_kg is None:
        # Weighted statistical blend matching R lm formulation (0.42 * min + 0.58 * max)
        r_quintal = round(0.42 * min_q + 0.58 * max_q, 2)
        r_kg = round(r_quintal / 100.0, 2)

    blended_kg = round((py_kg + r_kg) / 2.0, 2)
    return {
        "suggested_price_kg": blended_kg,
        "python_price_kg": py_kg,
        "python_price_quintal": py_quintal,
        "python_engine": py_engine,
        "r_price_kg": r_kg,
        "r_price_quintal": r_quintal,
        "r_engine": r_engine,
        "r_installed": is_r_available(),
    }


def export_db_snapshots_for_r(products, orders):
    os.makedirs(Config.R_DIR, exist_ok=True)
    prod_csv = os.path.join(Config.R_DIR, "snapshot_products.csv")
    ord_csv = os.path.join(Config.R_DIR, "snapshot_orders.csv")

    with open(prod_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "name", "category", "price", "stock", "low_stock_threshold", "unit"])
        for p in products:
            writer.writerow([p["id"], p["name"], p["category"], p["price"], p["stock"], p["low_stock_threshold"], p["unit"]])

    with open(ord_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["order_id", "product_id", "category", "quantity", "unit_price", "line_total", "payment_status", "delivery_status", "payment_method"])
        for o in orders:
            for item in o.get("items", []):
                writer.writerow([
                    o["id"],
                    item["product_id"],
                    item.get("category", "Other"),
                    item["quantity"],
                    item["unit_price"],
                    item["quantity"] * item["unit_price"],
                    o["payment_status"],
                    o["delivery_status"],
                    o["payment_method"],
                ])
    return prod_csv, ord_csv


def run_analytics_pipeline(products, orders):
    """
    Exports live SQLite snapshots, runs R analytics scripts if Rscript is installed,
    and ensures market + inventory charts & intelligence data are ready.
    """
    os.makedirs(Config.GRAPHS_FOLDER, exist_ok=True)
    export_db_snapshots_for_r(products, orders)

    r_executed = False
    r_message = "Rscript binary not detected on PATH; generated analytics via Python fallback."
    r_cmd = shutil.which("Rscript")

    if r_cmd:
        train_r = os.path.join(Config.R_DIR, "train_and_analyze.R")
        inv_r = os.path.join(Config.R_DIR, "inventory_analytics.R")
        outputs = []
        try:
            if os.path.exists(train_r):
                p1 = subprocess.run([r_cmd, train_r], cwd=Config.R_DIR, capture_output=True, text=True, timeout=60)
                outputs.append(f"train_and_analyze.R (rc={p1.returncode})")
            if os.path.exists(inv_r):
                p2 = subprocess.run([r_cmd, inv_r], cwd=Config.R_DIR, capture_output=True, text=True, timeout=60)
                outputs.append(f"inventory_analytics.R (rc={p2.returncode})")
            r_executed = True
            r_message = "Executed native R analytics: " + ", ".join(outputs)
        except Exception as exc:
            r_message = f"R execution warning: {exc}"

    # Always compute clean structured intelligence in Python (and read R summary JSON if present)
    intelligence = []
    sold_by_product = {}
    category_sales = {
        "Fruit": 0.0,
        "Vegetable": 0.0,
        "Dairy Product": 0.0,
        "Pulses": 0.0,
        "Cereals": 0.0,
        "Grains": 0.0,
        "Spice & Herbs": 0.0,
    }

    for o in orders:
        if o["delivery_status"] == "cancelled":
            continue
        for item in o.get("items", []):
            pid = item["product_id"]
            qty = float(item["quantity"])
            sold_by_product[pid] = sold_by_product.get(pid, 0.0) + qty
            cat = item.get("category", "")
            if cat in category_sales:
                category_sales[cat] += qty * float(item["unit_price"])

    for p in products:
        units_sold = sold_by_product.get(p["id"], 0.0)
        low_thresh = float(p["low_stock_threshold"] or 10)
        predicted_demand = round(units_sold * 1.25 + low_thresh * 0.5 + 5)

        if float(p["stock"]) <= low_thresh:
            rec = "URGENT REORDER"
            rec_qty = round(max(predicted_demand * 1.5, low_thresh * 2))
        elif float(p["stock"]) <= predicted_demand:
            rec = "RESTOCK SOON"
            rec_qty = predicted_demand
        else:
            rec = "STOCK ADEQUATE"
            rec_qty = 0

        intelligence.append(
            {
                "id": p["id"],
                "name": p["name"],
                "category": p["category"],
                "stock": p["stock"],
                "unit": p["unit"],
                "units_sold": round(units_sold, 2),
                "predicted_demand": predicted_demand,
                "recommendation": rec,
                "rec_qty": rec_qty,
            }
        )

    # Ensure charts exist in static/graphs/ (if R didn't generate them yet, generate via matplotlib)
    _ensure_charts(products, intelligence, category_sales)

    market_stats = _load_or_compute_market_stats()

    return {
        "r_executed": r_executed,
        "r_installed": is_r_available(),
        "r_message": r_message,
        "intelligence": intelligence,
        "category_sales": category_sales,
        "market_stats": market_stats,
    }


def _load_market_df_for_charts():
    try:
        from db import get_connection
        conn = get_connection()
        try:
            cnt = conn.execute("SELECT COUNT(*) AS c FROM market_prices WHERE is_valid = 1").fetchone()["c"]
            if cnt > 0:
                rows = conn.execute(
                    "SELECT state AS State, commodity AS Commodity, min_price AS 'Min Price', "
                    "max_price AS 'Max Price', modal_price AS 'Modal Price' "
                    "FROM market_prices WHERE is_valid = 1"
                ).fetchall()
                return pd.DataFrame([dict(r) for r in rows])
        finally:
            conn.close()
    except Exception:
        pass

    csv_path = Config.DATA_CSV_PATH
    if not os.path.exists(csv_path):
        csv_path = os.path.join(Config.ML_DIR, "data.csv")
    if not os.path.exists(csv_path):
        return pd.DataFrame()
    return pd.read_csv(csv_path, usecols=["State", "Commodity", "Min Price", "Max Price", "Modal Price"]).dropna()


def _load_or_compute_market_stats():
    r_json = os.path.join(Config.R_DIR, "market_summary.json")
    if os.path.exists(r_json):
        try:
            with open(r_json, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    df = _load_market_df_for_charts()
    if df.empty:
        return {"rows": 0, "avg_modal": 0, "median_modal": 0, "top_states": []}

    top_states = (
        df.groupby("State")["Modal Price"]
        .agg(["count", "mean"])
        .sort_values("count", ascending=False)
        .head(6)
        .reset_index()
    )
    return {
        "rows": int(len(df)),
        "commodities_count": int(df["Commodity"].nunique()),
        "states_count": int(df["State"].nunique()),
        "avg_modal": round(float(df["Modal Price"].mean()), 2),
        "median_modal": round(float(df["Modal Price"].median()), 2),
        "min_max_corr": round(float(df["Min Price"].corr(df["Max Price"])), 4),
        "top_states": [
            {"state": row["State"], "records": int(row["count"]), "avg_price": round(float(row["mean"]), 2)}
            for _, row in top_states.iterrows()
        ],
    }


def _ensure_charts(products, intelligence, category_sales):
    # Copy existing ML graphs if present, otherwise generate them directly from SQL/CSV
    ml_graphs = os.path.join(Config.ML_DIR, "graphs")
    needed = ("price_distribution.png", "top_crops.png", "min_max_relation.png")
    for fname in needed:
        dest = os.path.join(Config.GRAPHS_FOLDER, fname)
        src = os.path.join(ml_graphs, fname)
        if not os.path.exists(dest) and os.path.exists(src):
            shutil.copy2(src, dest)

    if any(not os.path.exists(os.path.join(Config.GRAPHS_FOLDER, f)) for f in needed):
        df = _load_market_df_for_charts()
        if not df.empty:
            dist_path = os.path.join(Config.GRAPHS_FOLDER, "price_distribution.png")
            if not os.path.exists(dist_path):
                cap = float(df["Modal Price"].quantile(0.97))
                plt.figure(figsize=(6.8, 4.2))
                plt.hist(df.loc[df["Modal Price"] <= cap, "Modal Price"], bins=40, color="#0d9488", edgecolor="white", alpha=0.9)
                plt.title("Distribution of Modal Prices (<=97th Pct)")
                plt.xlabel("Modal Price (INR / Quintal)")
                plt.ylabel("Frequency")
                plt.grid(axis="y", alpha=0.25)
                plt.tight_layout()
                plt.savefig(dist_path, dpi=120)
                plt.close()

            crops_path = os.path.join(Config.GRAPHS_FOLDER, "top_crops.png")
            if not os.path.exists(crops_path):
                top_crops = df["Commodity"].value_counts().head(10)
                plt.figure(figsize=(6.8, 4.2))
                plt.barh(top_crops.index[::-1], top_crops.values[::-1], color="#1b8a3e")
                plt.title("Top 10 Commodities by Observation Count")
                plt.xlabel("Records")
                plt.grid(axis="x", alpha=0.25)
                plt.tight_layout()
                plt.savefig(crops_path, dpi=120)
                plt.close()

            rel_path = os.path.join(Config.GRAPHS_FOLDER, "min_max_relation.png")
            if not os.path.exists(rel_path):
                sample = df.sample(n=min(3000, len(df)), random_state=42)
                plt.figure(figsize=(6.8, 4.2))
                plt.scatter(sample["Min Price"], sample["Max Price"], alpha=0.35, s=12, color="#f59e0b")
                plt.title("Min Price vs Max Price Relation")
                plt.xlabel("Min Price (INR / Quintal)")
                plt.ylabel("Max Price (INR / Quintal)")
                plt.grid(alpha=0.25)
                plt.tight_layout()
                plt.savefig(rel_path, dpi=120)
                plt.close()

    # Category revenue bar chart
    cat_chart = os.path.join(Config.GRAPHS_FOLDER, "category_sales.png")
    plt.figure(figsize=(6.5, 4))
    cats = list(category_sales.keys())
    vals = [category_sales[c] for c in cats]
    colors = ["#e11d48", "#1b8a3e", "#0284c7", "#d97706", "#ca8a04", "#65a30d", "#dc2626"][:len(cats)]
    plt.bar(cats, vals, color=colors)
    plt.xticks(rotation=15, ha="right")
    plt.title("Revenue by Product Category (INR)")
    plt.ylabel("Revenue (INR)")
    plt.grid(axis="y", alpha=0.25)
    plt.tight_layout()
    plt.savefig(cat_chart, dpi=120)
    plt.close()

    # Stock vs Predicted Demand chart
    stock_chart = os.path.join(Config.GRAPHS_FOLDER, "stock_vs_demand.png")
    if intelligence:
        top_items = intelligence[:8]
        names = [item["name"][:14] for item in top_items]
        stocks = [item["stock"] for item in top_items]
        demands = [item["predicted_demand"] for item in top_items]
        x = range(len(names))
        plt.figure(figsize=(7.5, 4.2))
        plt.bar([i - 0.18 for i in x], stocks, width=0.36, label="Current Stock", color="#1b8a3e")
        plt.bar([i + 0.18 for i in x], demands, width=0.36, label="Predicted Demand", color="#f59e0b")
        plt.xticks(list(x), names, rotation=20, ha="right")
        plt.title("Current Stock vs Predicted Demand")
        plt.legend()
        plt.grid(axis="y", alpha=0.25)
        plt.tight_layout()
        plt.savefig(stock_chart, dpi=120)
        plt.close()
