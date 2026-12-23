"""
Forecasting, bargain-reply suggestions, outlier checks, and simple ops helpers:
  - 7-day trend forecast with rough 95% bounds on daily APMC modal averages
  - Fair-price suggestion for buyer bargain offers using market benchmark + stock
  - Isolation Forest and Modified Z-Score checks for unusual quotes and orders
  - Basic EOQ / safety stock / reorder point estimates and delivery partner picking
"""
import math
import os
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from scipy import stats
from sklearn.ensemble import IsolationForest

from config import Config
from ds_pipeline.run_pipeline import load_and_clean_dataset, predict_pure_market_price


def forecast_market_trends(df: pd.DataFrame, horizon_days: int = 7) -> dict:
    """
    Fits linear trend + exponential smoothing on daily APMC modal prices
    and projects 7-day expected price with 95% confidence bounds.
    """
    daily = (
        df.dropna(subset=["Arrival_Date_dt"])
        .groupby("Arrival_Date_dt")
        .agg(avg_modal=("Modal Price", "mean"), arrivals=("Modal Price", "count"))
        .sort_index()
    )
    if len(daily) < 2:
        return {"slope_per_day": 0.0, "direction": "Stable", "forecasts": []}

    x = np.arange(len(daily), dtype=float)
    y = daily["avg_modal"].values.astype(float)
    reg = stats.linregress(x, y)
    resid_std = float(np.std(y - (reg.intercept + reg.slope * x), ddof=1)) if len(y) > 2 else float(np.std(y))

    # Exponential smoothing level
    alpha = 0.45
    level = y[0]
    for val in y[1:]:
        level = alpha * val + (1 - alpha) * level

    last_date = daily.index[-1]
    forecasts = []
    for step in range(1, horizon_days + 1):
        fut_x = len(daily) - 1 + step
        trend_pred = reg.intercept + reg.slope * fut_x
        blended = round(float(0.5 * trend_pred + 0.5 * (level + reg.slope * step)), 2)
        margin = round(1.96 * resid_std * math.sqrt(1 + step / max(1, len(daily))), 2)
        forecasts.append(
            {
                "date": str((last_date + pd.Timedelta(days=step)).date()),
                "predicted_modal": max(100.0, blended),
                "ci_low": max(100.0, round(blended - margin, 2)),
                "ci_high": round(blended + margin, 2),
            }
        )

    direction = "Rising" if reg.slope > 25 else ("Falling" if reg.slope < -25 else "Stable")
    return {
        "slope_per_day": round(float(reg.slope), 2),
        "r_value": round(float(reg.rvalue), 4),
        "direction": direction,
        "forecasts": forecasts,
    }


def evaluate_bargain_offer(product_name: str, category: str, listed_price: float, offered_price: float, stock: float, low_thresh: float) -> dict:
    """
    Automated Decision Engine for buyer bargain offers.
    Uses ML fair-market prediction (when available) + inventory pressure ratio.
    """
    clean_comm = product_name.replace("Farm Fresh ", "").strip()
    try:
        ml_est = predict_pure_market_price(commodity=clean_comm, state="Gujarat", grade="FAQ")
        fair_price_kg = float(ml_est["predicted_kg"])
        # Blend listed anchor and APMC ML benchmark
        anchor = 0.65 * float(listed_price) + 0.35 * fair_price_kg
    except Exception:
        fair_price_kg = float(listed_price)
        anchor = float(listed_price)

    stock_ratio = float(stock) / max(1.0, float(low_thresh or 10.0))
    # Higher stock allows slightly more flexible discount tolerance
    accept_floor = anchor * (0.88 if stock_ratio >= 4.0 else 0.93)
    counter_floor = anchor * 0.72

    if float(offered_price) >= accept_floor:
        decision = "AUTO_ACCEPT"
        rec_price = round(float(offered_price), 2)
        reason = f"Offer ≥ 88-93% of ML-adjusted fair value (₹{anchor:.2f}) with healthy stock ({stock_ratio:.1f}x threshold)."
    elif float(offered_price) >= counter_floor:
        decision = "AUTO_COUNTER"
        rec_price = round((anchor + float(offered_price)) / 2.0, 2)
        reason = f"Offer below floor (₹{accept_floor:.2f}); optimal midpoint counter is ₹{rec_price:.2f}."
    else:
        decision = "RECOMMEND_DECLINE"
        rec_price = round(accept_floor, 2)
        reason = f"Offer is >28% below fair market anchor (₹{anchor:.2f}); protect margin."

    return {
        "decision": decision,
        "fair_anchor": round(anchor, 2),
        "ml_benchmark_kg": round(fair_price_kg, 2),
        "recommended_price": rec_price,
        "reason": reason,
    }


def detect_ml_anomalies(df: pd.DataFrame, products: list, orders: list) -> dict:
    """
    Runs Isolation Forest on APMC market pricing features AND Modified Z-Score / rule checks
    on live SQL products and orders.
    """
    # 1. APMC Market Isolation Forest
    feats = df[["Min Price", "Max Price", "Modal Price", "Price_Spread", "Volatility_Pct"]].copy()
    sample = feats.sample(n=min(5000, len(feats)), random_state=42)
    iso = IsolationForest(contamination=0.03, random_state=42, n_jobs=-1)
    iso.fit(sample)
    scores = iso.decision_function(feats)
    preds = iso.predict(feats)
    df_anom = df[preds == -1].copy()
    df_anom["anomaly_score"] = scores[preds == -1]

    top_apmc_anomalies = []
    for _, r in df_anom.sort_values("anomaly_score").head(8).iterrows():
        top_apmc_anomalies.append(
            {
                "commodity": r["Commodity"],
                "state": r["State"],
                "market": r["Market"],
                "modal_price": round(float(r["Modal Price"]), 2),
                "spread": round(float(r["Price_Spread"]), 2),
                "score": round(float(r["anomaly_score"]), 4),
            }
        )

    # 2. Live Catalog Price Anomalies (Modified Z-Score within category + vs suggested_price)
    live_anomalies = []
    by_cat = {}
    for p in products:
        by_cat.setdefault(p["category"], []).append(float(p["price"]))

    for p in products:
        price = float(p["price"])
        sug = float(p.get("suggested_price") or 0)
        cat_prices = by_cat.get(p["category"], [price])
        med = float(np.median(cat_prices))
        mad = float(np.median(np.abs(np.array(cat_prices) - med))) or 1.0
        mod_z = 0.6745 * (price - med) / mad

        if sug > 0 and (price > sug * 2.5 or price < sug * 0.4):
            live_anomalies.append(
                {
                    "entity": f"Product #{p['id']}: {p['name']}",
                    "type": "PRICE_ANOMALY",
                    "detail": f"Listed ₹{price:.2f} vs ML/APMC reference ₹{sug:.2f} (Mod-Z={mod_z:.2f})",
                    "severity": "high",
                }
            )
        elif abs(mod_z) > 4.5:
            live_anomalies.append(
                {
                    "entity": f"Product #{p['id']}: {p['name']}",
                    "type": "CATEGORY_OUTLIER",
                    "detail": f"Price ₹{price:.2f} deviates sharply from {p['category']} median ₹{med:.2f} (Mod-Z={mod_z:.2f})",
                    "severity": "medium",
                }
            )

    # 3. Order Value Isolation / Z-Score Anomaly
    active_totals = [float(o["total_price"]) for o in orders if o["delivery_status"] != "cancelled"]
    if len(active_totals) >= 3:
        o_mean = float(np.mean(active_totals))
        o_std = float(np.std(active_totals, ddof=1)) or 1.0
        for o in orders:
            if o["delivery_status"] == "cancelled":
                continue
            z = (float(o["total_price"]) - o_mean) / o_std
            if z > 2.5 or float(o["total_price"]) >= 25000:
                live_anomalies.append(
                    {
                        "entity": f"Order #{o['id']}",
                        "type": "ORDER_SPIKE",
                        "detail": f"Order total ₹{o['total_price']:.2f} (Z-score={z:.2f})",
                        "severity": "high" if float(o["total_price"]) >= 25000 else "medium",
                    }
                )

    return {
        "apmc_anomaly_count": int(len(df_anom)),
        "apmc_anomaly_pct": round((len(df_anom) / max(1, len(df))) * 100.0, 2),
        "top_apmc_anomalies": top_apmc_anomalies,
        "live_anomalies": live_anomalies[:15],
        "scores_sample": scores[:1500],
    }


def optimize_inventory_eoq(products: list, orders: list, ordering_cost: float = 150.0, holding_rate: float = 0.18, lead_time_days: float = 3.0) -> list:
    """
    Computes Economic Order Quantity (EOQ), Safety Stock (95% service level Z=1.645),
    and Reorder Point (ROP) per product.
    """
    sold_by_prod = {}
    for o in orders:
        if o["delivery_status"] == "cancelled":
            continue
        for item in o.get("items", []):
            pid = item["product_id"]
            sold_by_prod[pid] = sold_by_prod.get(pid, 0.0) + float(item["quantity"])

    plan = []
    for p in products:
        pid = p["id"]
        price = max(1.0, float(p["price"]))
        stock = float(p["stock"])
        low_t = float(p["low_stock_threshold"] or 10.0)
        sold = sold_by_prod.get(pid, 0.0)

        # Estimate monthly demand from observed orders + baseline turnover
        monthly_demand = max(low_t * 2.0, sold * 4.0 + low_t)
        annual_demand = monthly_demand * 12.0
        daily_demand = annual_demand / 365.0
        holding_cost = max(1.0, price * holding_rate)

        eoq = round(math.sqrt((2.0 * annual_demand * ordering_cost) / holding_cost), 1)
        demand_std = max(1.0, daily_demand * 0.35)
        safety_stock = round(1.645 * demand_std * math.sqrt(lead_time_days), 1)
        rop = round(daily_demand * lead_time_days + safety_stock, 1)

        action = "REORDER_NOW" if stock <= rop else ("MONITOR" if stock <= rop * 1.4 else "OPTIMAL")
        plan.append(
            {
                "id": pid,
                "name": p["name"],
                "category": p["category"],
                "stock": stock,
                "unit": p["unit"],
                "daily_demand": round(daily_demand, 2),
                "safety_stock": safety_stock,
                "rop": rop,
                "eoq": eoq,
                "action": action,
            }
        )
    return sorted(plan, key=lambda x: (0 if x["action"] == "REORDER_NOW" else 1, x["stock"] - x["rop"]))


def select_optimal_delivery_partner(conn, delivery_district: str, delivery_state: str, total_weight_qty: float = 10.0):
    """
    Operations Research Dispatcher: scores all available approved delivery partners using
    current active workload, geographic match, and vehicle capacity cost, choosing minimum cost.
    """
    partners = conn.execute(
        "SELECT id, name, vehicle_type, district, state FROM users WHERE role = 'delivery' AND is_approved = 1 AND is_available = 1"
    ).fetchall()
    if not partners:
        return None

    active_rows = conn.execute(
        "SELECT delivery_partner_id, COUNT(*) AS cnt FROM orders WHERE delivery_partner_id IS NOT NULL AND delivery_status NOT IN ('delivered', 'cancelled') GROUP BY delivery_partner_id"
    ).fetchall()
    workload = {r["delivery_partner_id"]: r["cnt"] for r in active_rows}

    cap_map = {"truck": 500, "van": 200, "scooter": 40, "bike": 25, "other": 50}
    best_id = None
    best_cost = float("inf")

    for p in partners:
        pid = p["id"]
        load_cost = workload.get(pid, 0) * 10.0
        geo_penalty = 0.0
        if p["district"] and p["district"].lower() == (delivery_district or "").lower():
            geo_penalty -= 4.0
        elif p["state"] and p["state"].lower() == (delivery_state or "").lower():
            geo_penalty -= 1.5

        cap = cap_map.get((p["vehicle_type"] or "bike").lower(), 40)
        cap_penalty = 8.0 if total_weight_qty > cap else 0.0
        total_cost = load_cost + geo_penalty + cap_penalty
        if total_cost < best_cost:
            best_cost = total_cost
            best_id = pid
    return best_id


def run_operations_intelligence(products: list, orders: list) -> dict:
    df, _ = load_and_clean_dataset()
    forecast = forecast_market_trends(df, horizon_days=7)
    anomalies = detect_ml_anomalies(df, products, orders)
    eoq_plan = optimize_inventory_eoq(products, orders)

    # Plot operations intelligence chart
    os.makedirs(Config.GRAPHS_FOLDER, exist_ok=True)
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.4))

    # Subplot 1: 7-day Forecast with 95% CI
    if forecast["forecasts"]:
        dates = [f["date"][5:] for f in forecast["forecasts"]]
        preds = [f["predicted_modal"] for f in forecast["forecasts"]]
        lows = [f["ci_low"] for f in forecast["forecasts"]]
        highs = [f["ci_high"] for f in forecast["forecasts"]]
        axes[0].plot(dates, preds, marker="o", color="#1b8a3e", linewidth=2.2, label="7-Day Forecast")
        axes[0].fill_between(dates, lows, highs, color="#40bf6a", alpha=0.22, label="95% Prediction Interval")
        axes[0].set_title(f"7-Day Market Modal Forecast ({forecast['direction']})")
        axes[0].set_ylabel("INR / Quintal")
        axes[0].legend()
        axes[0].grid(alpha=0.25)

    # Subplot 2: Isolation Forest Anomaly Score Distribution
    scores = anomalies.pop("scores_sample", [])
    if len(scores) > 0:
        axes[1].hist(scores, bins=35, color="#2563eb", edgecolor="white", alpha=0.85)
        axes[1].axvline(0.0, color="#dc2626", linestyle="--", linewidth=2, label="Anomaly Boundary (< 0)")
        axes[1].set_title("Isolation Forest Anomaly Score Distribution")
        axes[1].set_xlabel("Decision Function Score (Lower = More Anomalous)")
        axes[1].legend()

    plt.tight_layout()
    plt.savefig(os.path.join(Config.GRAPHS_FOLDER, "ds_operations_opt.png"), dpi=130)
    plt.close()

    reorder_needed = sum(1 for item in eoq_plan if item["action"] == "REORDER_NOW")
    return {
        "forecast": forecast,
        "anomalies": anomalies,
        "eoq_top": eoq_plan[:15],
        "reorder_needed_count": reorder_needed,
    }
