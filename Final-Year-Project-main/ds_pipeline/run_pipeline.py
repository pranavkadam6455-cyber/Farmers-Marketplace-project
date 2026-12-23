import json
import logging
import os
import time
import uuid
import joblib
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from scipy import stats
from sklearn.cluster import KMeans
from sklearn.compose import ColumnTransformer
from sklearn.decomposition import PCA
from sklearn.dummy import DummyRegressor
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score, silhouette_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, OrdinalEncoder, StandardScaler

from config import Config
from aws_utils import (
    download_model_from_s3,
    download_report_from_s3,
    upload_model_to_s3,
    upload_report_to_s3,
)

logger = logging.getLogger(__name__)

ARTIFACTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artifacts")
REPORT_PATH = os.path.join(ARTIFACTS_DIR, "ds_report.json")
MARKET_MODEL_PATH = os.path.join(ARTIFACTS_DIR, "best_market_model.pkl")
BAND_MODEL_PATH = os.path.join(ARTIFACTS_DIR, "best_band_model.pkl")


def _bootstrap_mae_ci(y_true, y_pred, n_boot=300, seed=42):
    rng = np.random.default_rng(seed)
    errors = np.abs(np.asarray(y_true) - np.asarray(y_pred))
    n = len(errors)
    if n == 0:
        return 0.0, 0.0
    means = np.empty(n_boot, dtype=float)
    for i in range(n_boot):
        idx = rng.integers(0, n, size=n)
        means[i] = errors[idx].mean()
    low, high = np.percentile(means, [2.5, 97.5])
    return round(float(low), 2), round(float(high), 2)


def _evaluate_regression(y_true, y_pred):
    mae = float(mean_absolute_error(y_true, y_pred))
    rmse = float(np.sqrt(mean_squared_error(y_true, y_pred)))
    r2 = float(r2_score(y_true, y_pred))
    ci_low, ci_high = _bootstrap_mae_ci(y_true, y_pred)
    return {
        "mae": round(mae, 2),
        "rmse": round(rmse, 2),
        "r2": round(r2, 4),
        "mae_ci_95": [ci_low, ci_high],
    }


def load_and_clean_dataset(csv_path=None, db_path=None):
    data_source = "csv"
    df = None

    if csv_path is None:
        try:
            from db import get_connection
            conn = get_connection(db_path)
            try:
                cnt = conn.execute("SELECT COUNT(*) AS c FROM market_prices").fetchone()["c"]
                if cnt > 0:
                    rows = conn.execute(
                        """
                        SELECT state AS State, district AS District, market AS Market,
                               commodity AS Commodity, variety AS Variety, grade AS Grade,
                               arrival_date AS Arrival_Date, min_price AS 'Min Price',
                               max_price AS 'Max Price', modal_price AS 'Modal Price'
                        FROM market_prices
                        """
                    ).fetchall()
                    df = pd.DataFrame([dict(r) for r in rows])
                    data_source = "sql_market_prices"
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("SQL market_prices load skipped, falling back to CSV: %s", exc)

    if df is None:
        path = csv_path or Config.DATA_CSV_PATH
        if not os.path.exists(path):
            path = os.path.join(Config.ML_DIR, "data.csv")
        df = pd.read_csv(path)
        data_source = os.path.basename(path)

    raw_rows = int(len(df))
    null_counts = {col: int(df[col].isna().sum()) for col in df.columns}
    duplicate_rows = int(df.duplicated().sum())

    # Standardize numeric columns and drop rows missing essential target
    for col in ("Min Price", "Max Price", "Modal Price"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["State", "District", "Market", "Commodity", "Min Price", "Max Price", "Modal Price"]).copy()

    # Domain validity checks
    invalid_order = int(((df["Min Price"] > df["Max Price"]) | (df["Modal Price"] < 0)).sum())
    df = df[(df["Min Price"] <= df["Max Price"]) & (df["Modal Price"] > 0)].copy()

    df["Arrival_Date_dt"] = pd.to_datetime(df["Arrival_Date"], format="%d-%m-%Y", errors="coerce")
    df["DayOfWeek"] = df["Arrival_Date_dt"].dt.day_name().fillna("Unknown")
    df["Price_Spread"] = df["Max Price"] - df["Min Price"]
    df["Mid_Price"] = (df["Min Price"] + df["Max Price"]) / 2.0
    df["Volatility_Pct"] = np.where(df["Modal Price"] > 0, (df["Price_Spread"] / df["Modal Price"]) * 100.0, 0.0)

    # Outlier detection (IQR on Modal Price)
    q1 = float(df["Modal Price"].quantile(0.25))
    q3 = float(df["Modal Price"].quantile(0.75))
    iqr = q3 - q1
    upper_fence = q3 + 1.5 * iqr
    outliers = df[df["Modal Price"] > upper_fence]

    top_outlier_commodities = (
        outliers["Commodity"].value_counts().head(5).to_dict() if len(outliers) > 0 else {}
    )

    # Statistical hypothesis tests
    top_5_states = df["State"].value_counts().head(5).index.tolist()
    state_groups = [df.loc[df["State"] == st, "Modal Price"].values for st in top_5_states]
    f_stat, anova_p = stats.f_oneway(*state_groups)
    kw_stat, kw_p = stats.kruskal(*state_groups)
    pearson_r, pearson_p = stats.pearsonr(df["Min Price"], df["Max Price"])
    spearman_r, _ = stats.spearmanr(df["Price_Spread"], df["Modal Price"])

    eda_summary = {
        "data_source": data_source,
        "raw_rows": raw_rows,
        "clean_rows": int(len(df)),
        "duplicate_rows": duplicate_rows,
        "invalid_domain_rows": invalid_order,
        "null_counts": null_counts,
        "states_count": int(df["State"].nunique()),
        "districts_count": int(df["District"].nunique()),
        "markets_count": int(df["Market"].nunique()),
        "commodities_count": int(df["Commodity"].nunique()),
        "date_min": str(df["Arrival_Date_dt"].min().date()) if df["Arrival_Date_dt"].notna().any() else "",
        "date_max": str(df["Arrival_Date_dt"].max().date()) if df["Arrival_Date_dt"].notna().any() else "",
        "modal_mean": round(float(df["Modal Price"].mean()), 2),
        "modal_median": round(float(df["Modal Price"].median()), 2),
        "modal_std": round(float(df["Modal Price"].std()), 2),
        "modal_q1": round(q1, 2),
        "modal_q3": round(q3, 2),
        "iqr_upper_fence": round(upper_fence, 2),
        "outlier_count": int(len(outliers)),
        "outlier_pct": round((len(outliers) / len(df)) * 100.0, 2),
        "top_outlier_commodities": top_outlier_commodities,
        "anova_state_f": round(float(f_stat), 2),
        "anova_state_p": float(anova_p),
        "kruskal_state_h": round(float(kw_stat), 2),
        "kruskal_state_p": float(kw_p),
        "min_max_pearson_r": round(float(pearson_r), 4),
        "min_max_pearson_p": float(pearson_p),
        "spread_modal_spearman": round(float(spearman_r), 4),
    }
    return df, eda_summary


def run_market_model_comparison(df):
    """
    Task 1: Pure Market Price Forecasting (NO Min/Max Price leakage).
    Predicts Modal Price from State, District, Commodity, Variety, Grade, DayOfWeek.
    """
    feature_cols = ["State", "District", "Commodity", "Variety", "Grade", "DayOfWeek"]
    X = df[feature_cols].astype(str)
    y = df["Modal Price"].astype(float)

    # Strict train / val / test split BEFORE fitting any encoder
    X_train_full, X_test, y_train_full, y_test = train_test_split(X, y, test_size=0.15, random_state=42)
    X_train, X_val, y_train, y_val = train_test_split(X_train_full, y_train_full, test_size=0.1765, random_state=42)

    ohe_prep = ColumnTransformer(
        transformers=[
            ("cat", OneHotEncoder(handle_unknown="ignore", min_frequency=10), feature_cols),
        ]
    )
    ord_prep = ColumnTransformer(
        transformers=[
            (
                "cat",
                OrdinalEncoder(
                    handle_unknown="use_encoded_value",
                    unknown_value=-1,
                    encoded_missing_value=-2,
                    max_categories=150,
                ),
                feature_cols,
            ),
        ]
    )

    candidates = [
        (
            "Median Baseline",
            Pipeline([("prep", ohe_prep), ("model", DummyRegressor(strategy="median"))]),
        ),
        (
            "Ridge Regression",
            Pipeline([("prep", ohe_prep), ("model", Ridge(alpha=5.0))]),
        ),
        (
            "Random Forest",
            Pipeline(
                [
                    ("prep", ohe_prep),
                    ("model", RandomForestRegressor(n_estimators=60, max_depth=22, min_samples_leaf=3, random_state=42, n_jobs=-1)),
                ]
            ),
        ),
        (
            "HistGradientBoosting",
            Pipeline(
                [
                    ("prep", ord_prep),
                    (
                        "model",
                        HistGradientBoostingRegressor(
                            max_iter=180,
                            learning_rate=0.08,
                            max_depth=10,
                            categorical_features=list(range(len(feature_cols))),
                            random_state=42,
                        ),
                    ),
                ]
            ),
        ),
    ]

    results = []
    best_pipe = None
    best_val_mae = float("inf")
    best_test_preds = None

    for name, pipe in candidates:
        t0 = time.perf_counter()
        pipe.fit(X_train, y_train)
        train_sec = round(time.perf_counter() - t0, 3)

        val_preds = pipe.predict(X_val)
        t1 = time.perf_counter()
        test_preds = pipe.predict(X_test)
        infer_ms = round(((time.perf_counter() - t1) / len(X_test)) * 1000.0, 4)

        val_metrics = _evaluate_regression(y_val, val_preds)
        test_metrics = _evaluate_regression(y_test, test_preds)

        results.append(
            {
                "model": name,
                "train_seconds": train_sec,
                "infer_ms_per_row": infer_ms,
                "val": val_metrics,
                "test": test_metrics,
            }
        )

        if val_metrics["mae"] < best_val_mae:
            best_val_mae = val_metrics["mae"]
            best_pipe = pipe
            best_test_preds = test_preds

    # Slice-based error analysis on test set for top 5 states
    test_eval_df = X_test.copy()
    test_eval_df["actual"] = y_test.values
    test_eval_df["pred"] = best_test_preds
    test_eval_df["abs_err"] = np.abs(test_eval_df["actual"] - test_eval_df["pred"])

    top_states = test_eval_df["State"].value_counts().head(5).index.tolist()
    slice_by_state = []
    for st in top_states:
        sub = test_eval_df[test_eval_df["State"] == st]
        slice_by_state.append(
            {
                "state": st,
                "samples": int(len(sub)),
                "avg_actual": round(float(sub["actual"].mean()), 2),
                "mae": round(float(sub["abs_err"].mean()), 2),
            }
        )

    # Retrain best model on train+val for production deployment
    best_pipe.fit(X_train_full, y_train_full)
    joblib.dump(best_pipe, MARKET_MODEL_PATH)

    return results, slice_by_state, y_test.values, best_test_preds


def run_price_band_comparison(df):
    """
    Task 2: Price-Band Modal Refinement (uses Min Price & Max Price quotes).
    """
    cat_cols = ["Commodity", "State"]
    num_cols = ["Min Price", "Max Price", "Price_Spread"]
    X = df[cat_cols + num_cols].copy()
    y = df["Modal Price"].astype(float)

    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42)

    prep = ColumnTransformer(
        transformers=[
            ("cat", OneHotEncoder(handle_unknown="ignore", min_frequency=5), cat_cols),
            ("num", StandardScaler(), num_cols),
        ]
    )

    models = [
        ("Linear Regression", Pipeline([("prep", prep), ("model", LinearRegression())])),
        ("Ridge Regression", Pipeline([("prep", prep), ("model", Ridge(alpha=1.0))])),
        (
            "Random Forest",
            Pipeline([("prep", prep), ("model", RandomForestRegressor(n_estimators=50, max_depth=18, random_state=42, n_jobs=-1))]),
        ),
    ]

    band_results = []
    best_pipe = None
    best_mae = float("inf")
    for name, pipe in models:
        pipe.fit(X_train, y_train)
        preds = pipe.predict(X_test)
        metrics = _evaluate_regression(y_test, preds)
        band_results.append({"model": name, "test": metrics})
        if metrics["mae"] < best_mae:
            best_mae = metrics["mae"]
            best_pipe = pipe

    joblib.dump(best_pipe, BAND_MODEL_PATH)
    return band_results


def run_commodity_clustering(df):
    """
    Task 3: Unsupervised K-Means Clustering + PCA on commodity behavior.
    """
    agg = (
        df.groupby("Commodity")
        .agg(
            mean_modal=("Modal Price", "mean"),
            median_modal=("Modal Price", "median"),
            mean_spread=("Price_Spread", "mean"),
            volatility_pct=("Volatility_Pct", "mean"),
            observations=("Modal Price", "count"),
        )
        .reset_index()
    )
    # Focus on commodities with at least 10 observations for stable statistics
    agg_filtered = agg[agg["observations"] >= 10].copy()
    if len(agg_filtered) < 10:
        agg_filtered = agg.copy()

    feat_cols = ["mean_modal", "mean_spread", "volatility_pct", "observations"]
    X_scaled = StandardScaler().fit_transform(agg_filtered[feat_cols])

    sil_scores = {}
    best_k = 3
    best_sil = -1.0
    for k in range(2, 8):
        if k >= len(agg_filtered):
            break
        km = KMeans(n_clusters=k, random_state=42, n_init=10)
        labels = km.fit_predict(X_scaled)
        score = float(silhouette_score(X_scaled, labels))
        sil_scores[str(k)] = round(score, 4)
        if score > best_sil:
            best_sil = score
            best_k = k

    final_km = KMeans(n_clusters=best_k, random_state=42, n_init=10)
    agg_filtered["cluster"] = final_km.fit_predict(X_scaled)

    pca = PCA(n_components=2, random_state=42)
    coords = pca.fit_transform(X_scaled)
    agg_filtered["pca_1"] = coords[:, 0]
    agg_filtered["pca_2"] = coords[:, 1]

    cluster_profiles = []
    for cid, grp in agg_filtered.groupby("cluster"):
        mean_p = float(grp["mean_modal"].mean())
        vol = float(grp["volatility_pct"].mean())
        label = (
            "Premium / High-Value Crops"
            if mean_p > agg_filtered["mean_modal"].quantile(0.75)
            else ("High-Volatility Produce" if vol > agg_filtered["volatility_pct"].median() else "Core Staples & Produce")
        )
        cluster_profiles.append(
            {
                "cluster_id": int(cid),
                "label": label,
                "commodities_count": int(len(grp)),
                "avg_modal_price": round(mean_p, 2),
                "avg_spread": round(float(grp["mean_spread"].mean()), 2),
                "avg_volatility_pct": round(vol, 2),
                "sample_commodities": grp.sort_values("observations", ascending=False)["Commodity"].head(5).tolist(),
            }
        )

    return {
        "optimal_k": int(best_k),
        "best_silhouette": round(best_sil, 4),
        "silhouette_sweep": sil_scores,
        "pca_explained_variance": [round(float(v), 4) for v in pca.explained_variance_ratio_],
        "profiles": sorted(cluster_profiles, key=lambda x: x["avg_modal_price"], reverse=True),
    }, agg_filtered


def generate_ds_plots(df, eda, market_results, y_test, best_preds, cluster_info, cluster_df):
    os.makedirs(Config.GRAPHS_FOLDER, exist_ok=True)

    # 1. EDA: Modal Price Distribution + Top 10 Highest-Priced Commodities
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.6))
    trimmed = df.loc[df["Modal Price"] <= df["Modal Price"].quantile(0.97), "Modal Price"]
    axes[0].hist(trimmed, bins=40, color="#1b8a3e", edgecolor="white", alpha=0.9)
    axes[0].axvline(eda["modal_mean"], color="#d97706", linestyle="--", linewidth=2, label=f"Mean: {eda['modal_mean']}")
    axes[0].axvline(eda["iqr_upper_fence"], color="#dc2626", linestyle=":", linewidth=2, label=f"IQR Fence: {eda['iqr_upper_fence']}")
    axes[0].set_title("Modal Price Distribution (<=97th Pct)")
    axes[0].set_xlabel("Modal Price (INR / Quintal)")
    axes[0].set_ylabel("Records")
    axes[0].legend()

    top_comm = (
        df.groupby("Commodity")["Modal Price"]
        .agg(["count", "mean"])
        .query("count >= 25")
        .sort_values("mean", ascending=False)
        .head(10)
    )
    axes[1].barh(top_comm.index[::-1], top_comm["mean"].values[::-1], color="#40bf6a")
    axes[1].set_title("Top 10 Highest-Mean Commodities (n >= 25)")
    axes[1].set_xlabel("Mean Modal Price (INR / Quintal)")
    plt.tight_layout()
    plt.savefig(os.path.join(Config.GRAPHS_FOLDER, "ds_eda_outliers.png"), dpi=130)
    plt.close()

    # 2. Model Comparison & Actual vs Predicted
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.6))
    m_names = [r["model"] for r in market_results]
    test_maes = [r["test"]["mae"] for r in market_results]
    test_r2s = [r["test"]["r2"] for r in market_results]

    bars = axes[0].bar(m_names, test_maes, color=["#94a3b8", "#3b82f6", "#1b8a3e", "#d97706"])
    axes[0].set_title("Pure-Market Forecasting Test MAE (Lower = Better)")
    axes[0].set_ylabel("MAE (INR / Quintal)")
    axes[0].tick_params(axis="x", rotation=15)
    for bar, r2v in zip(bars, test_r2s):
        axes[0].text(bar.get_x() + bar.get_width() / 2, bar.get_height(), f"R²={r2v:.2f}", ha="center", va="bottom", fontsize=8.5)

    sample_n = min(1500, len(y_test))
    cap = float(np.quantile(y_test, 0.96))
    mask = (y_test[:sample_n] <= cap) & (best_preds[:sample_n] <= cap)
    axes[1].scatter(y_test[:sample_n][mask], best_preds[:sample_n][mask], alpha=0.35, s=14, color="#1b8a3e")
    axes[1].plot([0, cap], [0, cap], color="#dc2626", linestyle="--", linewidth=1.8, label="Ideal Fit")
    axes[1].set_title("Winning Model: Actual vs Predicted (Test Set)")
    axes[1].set_xlabel("Actual Modal Price")
    axes[1].set_ylabel("Predicted Modal Price")
    axes[1].legend()
    plt.tight_layout()
    plt.savefig(os.path.join(Config.GRAPHS_FOLDER, "ds_model_comparison.png"), dpi=130)
    plt.close()

    # 3. Clustering: Silhouette Sweep + 2D PCA Projection
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.6))
    ks = [int(k) for k in cluster_info["silhouette_sweep"].keys()]
    sils = list(cluster_info["silhouette_sweep"].values())
    axes[0].plot(ks, sils, marker="o", color="#1b8a3e", linewidth=2)
    axes[0].set_title("K-Means Selection by Silhouette Score")
    axes[0].set_xlabel("Number of Clusters (k)")
    axes[0].set_ylabel("Silhouette Score")
    axes[0].grid(alpha=0.25)

    scatter = axes[1].scatter(cluster_df["pca_1"], cluster_df["pca_2"], c=cluster_df["cluster"], cmap="viridis", alpha=0.8, s=45)
    axes[1].set_title("Commodity Segments Projected via 2D PCA")
    axes[1].set_xlabel(f"PC1 ({cluster_info['pca_explained_variance'][0]*100:.1f}% var)")
    axes[1].set_ylabel(f"PC2 ({cluster_info['pca_explained_variance'][1]*100:.1f}% var)")
    plt.colorbar(scatter, ax=axes[1], label="Cluster ID")
    plt.tight_layout()
    plt.savefig(os.path.join(Config.GRAPHS_FOLDER, "ds_clusters_pca.png"), dpi=130)
    plt.close()

    # 4. Time-Series Arrival Trend
    daily = (
        df.dropna(subset=["Arrival_Date_dt"])
        .groupby("Arrival_Date_dt")
        .agg(avg_modal=("Modal Price", "mean"), arrivals=("Modal Price", "count"))
        .sort_index()
    )
    if len(daily) > 0:
        fig, ax1 = plt.subplots(figsize=(10, 4.0))
        ax1.plot(daily.index, daily["avg_modal"], marker="o", color="#1b8a3e", linewidth=2, label="Avg Modal Price")
        ax1.set_ylabel("Avg Modal Price (INR / Quintal)", color="#1b8a3e")
        ax1.set_title("Daily APMC Market Modal Price & Arrival Volume")
        ax1.tick_params(axis="x", rotation=20)
        ax2 = ax1.twinx()
        ax2.bar(daily.index, daily["arrivals"], alpha=0.22, color="#3b82f6", width=0.5, label="Market Records")
        ax2.set_ylabel("Daily Market Observations", color="#2563eb")
        plt.tight_layout()
        plt.savefig(os.path.join(Config.GRAPHS_FOLDER, "ds_time_trend.png"), dpi=130)
        plt.close()


def run_full_ds_pipeline(force=False, upload_to_aws: bool = None, db_path: str = None):
    """
    Runs the full training pipeline:
      1. Loads market rows from SQL `market_prices` (or falls back to CSV).
      2. Computes summary stats, IQR outlier counts, and basic hypothesis tests.
      3. Trains and compares pure-market models (train/val/test split) plus price-band models.
      4. Groups commodities with K-Means + PCA.
      5. Saves charts, JSON report, model files, SQL tracking rows, and syncs to S3 if enabled.
    """
    t0 = time.perf_counter()
    if upload_to_aws is None:
        upload_to_aws = Config.USE_AWS_S3

    os.makedirs(ARTIFACTS_DIR, exist_ok=True)
    if not force and os.path.exists(REPORT_PATH) and os.path.exists(MARKET_MODEL_PATH):
        if upload_to_aws:
            downloaded_report = download_report_from_s3(Config.S3_REPORT_KEY)
            if downloaded_report is not None:
                logger.info("Downloaded fresh report from AWS S3")
                return downloaded_report
        with open(REPORT_PATH, "r", encoding="utf-8") as f:
            return json.load(f)

    run_id = f"run_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    df, eda = load_and_clean_dataset(db_path=db_path)
    market_results, slice_by_state, y_test, best_preds = run_market_model_comparison(df)
    band_results = run_price_band_comparison(df)
    cluster_info, cluster_df = run_commodity_clustering(df)
    generate_ds_plots(df, eda, market_results, y_test, best_preds, cluster_info, cluster_df)

    # Refresh cached inference models inside ml_engine
    try:
        from ml_engine import invalidate_caches
        invalidate_caches()
    except Exception:
        pass

    s3_market_key = ""
    s3_band_key = ""
    s3_report_key = ""
    s3_synced = False

    if upload_to_aws:
        if os.path.exists(MARKET_MODEL_PATH):
            if upload_model_to_s3(joblib.load(MARKET_MODEL_PATH), Config.S3_MARKET_MODEL_KEY, model_name="best_market_model"):
                s3_market_key = f"s3://{Config.S3_BUCKET_NAME}/{Config.S3_MARKET_MODEL_KEY}"
                logger.info("Uploaded market model to %s", s3_market_key)

        if os.path.exists(BAND_MODEL_PATH):
            if upload_model_to_s3(joblib.load(BAND_MODEL_PATH), Config.S3_BAND_MODEL_KEY, model_name="best_band_model"):
                s3_band_key = f"s3://{Config.S3_BUCKET_NAME}/{Config.S3_BAND_MODEL_KEY}"
                logger.info("Uploaded band model to %s", s3_band_key)

    report = {
        "run_id": run_id,
        "model_version": Config.MODEL_VERSION,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "eda": eda,
        "market_models": market_results,
        "slice_by_state": slice_by_state,
        "band_models": band_results,
        "clustering": cluster_info,
        "aws_artifacts": {
            "s3_enabled": bool(upload_to_aws),
            "market_model_s3": s3_market_key,
            "band_model_s3": s3_band_key,
            "report_s3": s3_report_key,
        },
        "sample_options": {
            "commodities": sorted(df["Commodity"].astype(str).unique().tolist()),
            "states": sorted(df["State"].astype(str).unique().tolist()),
            "grades": sorted(df["Grade"].astype(str).unique().tolist()),
            "varieties": sorted(df["Variety"].astype(str).unique().tolist())[:80],
            "districts": sorted(df["District"].astype(str).unique().tolist())[:100],
        },
    }

    if upload_to_aws:
        if upload_report_to_s3(report, Config.S3_REPORT_KEY):
            s3_report_key = f"s3://{Config.S3_BUCKET_NAME}/{Config.S3_REPORT_KEY}"
            report["aws_artifacts"]["report_s3"] = s3_report_key
            logger.info("Uploaded DS report to %s", s3_report_key)
        s3_synced = bool(s3_market_key or s3_band_key or s3_report_key)

    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    duration = round(time.perf_counter() - t0, 4)
    try:
        from ds_pipeline.sql_analytics import record_model_runs, record_pipeline_run
        record_model_runs(
            run_id=run_id,
            dataset_rows=eda["clean_rows"],
            market_results=market_results,
            band_results=band_results,
            market_artifact=MARKET_MODEL_PATH,
            band_artifact=BAND_MODEL_PATH,
            market_s3_key=s3_market_key,
            band_s3_key=s3_band_key,
            db_path=db_path,
        )
        champ = min(market_results, key=lambda r: r["val"]["mae"])
        record_pipeline_run(
            stage="ml_training",
            status="success",
            rows_processed=eda["clean_rows"],
            duration_sec=duration,
            s3_synced=s3_synced,
            notes=f"Run {run_id}: source={eda['data_source']}, champion={champ['model']} (Test MAE={champ['test']['mae']}, R2={champ['test']['r2']}).",
            db_path=db_path,
        )
    except Exception as exc:
        logger.debug("Skipped SQL model_runs logging: %s", exc)

    return report


def predict_pure_market_price(commodity: str, state: str, district: str = "Other", variety: str = "Other", grade: str = "FAQ"):
    if not os.path.exists(MARKET_MODEL_PATH):
        if Config.USE_AWS_S3:
            s3_pipe = download_model_from_s3(Config.S3_MARKET_MODEL_KEY)
            if s3_pipe is not None:
                os.makedirs(ARTIFACTS_DIR, exist_ok=True)
                joblib.dump(s3_pipe, MARKET_MODEL_PATH)
        if not os.path.exists(MARKET_MODEL_PATH):
            run_full_ds_pipeline(force=True)
    pipe = joblib.load(MARKET_MODEL_PATH)
    row = pd.DataFrame(
        [
            {
                "State": state,
                "District": district or "Other",
                "Commodity": commodity,
                "Variety": variety or "Other",
                "Grade": grade or "FAQ",
                "DayOfWeek": "Thursday",
            }
        ]
    )
    quintal = max(100.0, float(pipe.predict(row)[0]))
    return {
        "predicted_quintal": round(quintal, 2),
        "predicted_kg": round(quintal / 100.0, 2),
    }


if __name__ == "__main__":
    from db import init_db
    init_db(Config.DATABASE_PATH)
    out = run_full_ds_pipeline(force=True)
    print("Data Science Pipeline completed. Run ID:", out.get("run_id"))
    print("Source:", out["eda"].get("data_source"), "| Clean rows:", out["eda"]["clean_rows"], "| Outliers:", out["eda"]["outlier_count"])
    for m in out["market_models"]:
        print(f"  {m['model']}: Test MAE={m['test']['mae']}, RMSE={m['test']['rmse']}, R2={m['test']['r2']}")
    print("Optimal clusters k =", out["clustering"]["optimal_k"], "| Silhouette =", out["clustering"]["best_silhouette"])
