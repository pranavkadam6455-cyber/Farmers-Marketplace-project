"""
CSV importer for the SQL analytics tables.

Profiles uploaded CSVs (column types, missing values, duplicates, basic numeric
stats, and IQR outliers). APMC-style market files merge into `market_prices`
using a SHA-256 row hash to avoid duplicates; other CSVs are loaded into their
own `ext_<slug>` table. Every import is recorded in `datasets_registry` and
`pipeline_runs`, and optionally backed up to S3 when USE_AWS_S3=true.
"""

import argparse
import hashlib
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from aws_utils import upload_file_to_s3, upload_report_to_s3
from config import Config
from db import db_transaction, get_connection, init_db, is_mysql_active

logger = logging.getLogger(__name__)

# Maps normalized header names -> canonical APMC columns
APMC_HEADER_ALIASES = {
    "state": "State",
    "district": "District",
    "market": "Market",
    "commodity": "Commodity",
    "variety": "Variety",
    "grade": "Grade",
    "arrival_date": "Arrival_Date",
    "arrivaldate": "Arrival_Date",
    "date": "Arrival_Date",
    "min_price": "Min Price",
    "minprice": "Min Price",
    "min_x0020_price": "Min Price",
    "max_price": "Max Price",
    "maxprice": "Max Price",
    "max_x0020_price": "Max Price",
    "modal_price": "Modal Price",
    "modalprice": "Modal Price",
    "modal_x0020_price": "Modal Price",
}

REQUIRED_APMC_COLS = {"State", "Commodity", "Min Price", "Max Price", "Modal Price"}


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sanitize_ident(name: str, prefix: str = "col") -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")
    if not slug:
        slug = prefix
    if slug[0].isdigit():
        slug = f"{prefix}_{slug}"
    return slug[:48]


def _normalize_apmc_columns(df: pd.DataFrame) -> Tuple[pd.DataFrame, bool]:
    rename_map = {}
    for col in df.columns:
        key = re.sub(r"[^a-z0-9]+", "_", str(col).strip().lower()).strip("_")
        compact = key.replace("_", "")
        if key in APMC_HEADER_ALIASES:
            rename_map[col] = APMC_HEADER_ALIASES[key]
        elif compact in APMC_HEADER_ALIASES:
            rename_map[col] = APMC_HEADER_ALIASES[compact]
    mapped = df.rename(columns=rename_map).copy()
    is_apmc = REQUIRED_APMC_COLS.issubset(set(mapped.columns))
    if is_apmc:
        if "District" not in mapped.columns:
            mapped["District"] = "Other"
        if "Market" not in mapped.columns:
            mapped["Market"] = "General"
        if "Variety" not in mapped.columns:
            mapped["Variety"] = "Other"
        if "Grade" not in mapped.columns:
            mapped["Grade"] = "FAQ"
        if "Arrival_Date" not in mapped.columns:
            mapped["Arrival_Date"] = time.strftime("%d-%m-%Y")
    return mapped, is_apmc


def profile_dataframe(df: pd.DataFrame) -> Dict[str, Any]:
    """Compute schema, missingness, duplicate count, and numeric summary stats."""
    schema = {str(col): str(dtype) for col, dtype in df.dtypes.items()}
    null_counts = {str(col): int(df[col].isna().sum()) for col in df.columns}
    dup_count = int(df.duplicated().sum())

    numeric_summary = {}
    for col in df.select_dtypes(include=[np.number]).columns:
        s = df[col].dropna()
        if len(s) == 0:
            continue
        q1 = float(s.quantile(0.25))
        q3 = float(s.quantile(0.75))
        iqr = q3 - q1
        upper = q3 + 1.5 * iqr
        numeric_summary[str(col)] = {
            "min": round(float(s.min()), 2),
            "median": round(float(s.median()), 2),
            "mean": round(float(s.mean()), 2),
            "max": round(float(s.max()), 2),
            "std": round(float(s.std()), 2) if len(s) > 1 else 0.0,
            "iqr_upper_fence": round(upper, 2),
            "outliers_above_fence": int((s > upper).sum()),
        }

    return {
        "schema": schema,
        "null_counts": null_counts,
        "null_total": int(sum(null_counts.values())),
        "duplicate_count": dup_count,
        "row_count": int(len(df)),
        "col_count": int(len(df.columns)),
        "numeric_summary": numeric_summary,
    }


def _row_hash(state: str, district: str, market: str, commodity: str, variety: str, grade: str, arrival_date: str, min_p: float, max_p: float, modal_p: float) -> str:
    raw = f"{state}|{district}|{market}|{commodity}|{variety}|{grade}|{arrival_date}|{min_p:.2f}|{max_p:.2f}|{modal_p:.2f}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _parse_date_iso(raw_val: str) -> Tuple[str, str]:
    s = str(raw_val or "").strip()
    if not s:
        return "", "Unknown"
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            dt = pd.to_datetime(s, format=fmt)
            return dt.strftime("%Y-%m-%d"), dt.day_name()
        except Exception:
            continue
    dt = pd.to_datetime(s, errors="coerce")
    if pd.isna(dt):
        return "", "Unknown"
    return dt.strftime("%Y-%m-%d"), dt.day_name()


def _upsert_dataset_registry(
    conn,
    name: str,
    source_type: str,
    target_table: str,
    file_path: str,
    s3_key: str,
    sha256: str,
    profile: Dict[str, Any],
    clean_row_count: int,
) -> int:
    existing = conn.execute("SELECT id FROM datasets_registry WHERE name = ?", (name,)).fetchone()
    schema_json = json.dumps(profile["schema"])
    profile_json = json.dumps(profile)
    if existing:
        conn.execute(
            """
            UPDATE datasets_registry
            SET source_type = ?, target_table = ?, file_path = ?, s3_key = ?, sha256 = ?,
                row_count = ?, clean_row_count = ?, col_count = ?, duplicate_count = ?,
                null_total = ?, schema_json = ?, profile_json = ?, is_active = 1,
                imported_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                source_type,
                target_table,
                file_path,
                s3_key,
                sha256,
                profile["row_count"],
                clean_row_count,
                profile["col_count"],
                profile["duplicate_count"],
                profile["null_total"],
                schema_json,
                profile_json,
                existing["id"],
            ),
        )
        return int(existing["id"])

    cur = conn.execute(
        """
        INSERT INTO datasets_registry (
            name, source_type, target_table, file_path, s3_key, sha256,
            row_count, clean_row_count, col_count, duplicate_count, null_total,
            schema_json, profile_json, is_active
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        """,
        (
            name,
            source_type,
            target_table,
            file_path,
            s3_key,
            sha256,
            profile["row_count"],
            clean_row_count,
            profile["col_count"],
            profile["duplicate_count"],
            profile["null_total"],
            schema_json,
            profile_json,
        ),
    )
    return int(cur.lastrowid)


def _insert_market_prices_batch(conn, rows: List[Tuple], db_path=None):
    sql_sqlite = """
        INSERT OR IGNORE INTO market_prices (
            dataset_id, state, district, market, commodity, variety, grade,
            arrival_date, arrival_date_iso, day_of_week,
            min_price, max_price, modal_price, price_spread, mid_price, volatility_pct,
            is_valid, row_hash
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    sql_mysql = """
        INSERT IGNORE INTO market_prices (
            dataset_id, state, district, market, commodity, variety, grade,
            arrival_date, arrival_date_iso, day_of_week,
            min_price, max_price, modal_price, price_spread, mid_price, volatility_pct,
            is_valid, row_hash
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    sql = sql_mysql if is_mysql_active(db_path) else sql_sqlite
    chunk_size = 1000
    for i in range(0, len(rows), chunk_size):
        conn.executemany(sql, rows[i : i + chunk_size])


def _import_generic_table(conn, df: pd.DataFrame, table_name: str, db_path=None) -> int:
    safe_cols = []
    seen = set()
    for idx, col in enumerate(df.columns):
        base = _sanitize_ident(col, prefix=f"col_{idx}")
        cand = base
        suffix = 1
        while cand in seen:
            cand = f"{base}_{suffix}"
            suffix += 1
        seen.add(cand)
        safe_cols.append(cand)

    col_defs = []
    for orig_col, safe_col in zip(df.columns, safe_cols):
        if pd.api.types.is_numeric_dtype(df[orig_col]):
            col_defs.append(f"`{safe_col}` DOUBLE" if is_mysql_active(db_path) else f'"{safe_col}" REAL')
        else:
            col_defs.append(f"`{safe_col}` TEXT" if is_mysql_active(db_path) else f'"{safe_col}" TEXT')

    quote = "`" if is_mysql_active(db_path) else '"'
    conn.execute(f"DROP TABLE IF EXISTS {quote}{table_name}{quote}")
    conn.execute(f"CREATE TABLE {quote}{table_name}{quote} ({', '.join(col_defs)})")

    placeholders = ", ".join("?" for _ in safe_cols)
    quoted_cols = ", ".join(f"{quote}{c}{quote}" for c in safe_cols)
    insert_sql = f"INSERT INTO {quote}{table_name}{quote} ({quoted_cols}) VALUES ({placeholders})"

    records = []
    for row in df.itertuples(index=False, name=None):
        cleaned = []
        for orig_col, val in zip(df.columns, row):
            if pd.isna(val):
                cleaned.append(None)
            elif pd.api.types.is_numeric_dtype(df[orig_col]):
                cleaned.append(float(val))
            else:
                cleaned.append(str(val))
        records.append(tuple(cleaned))

    chunk_size = 500
    for i in range(0, len(records), chunk_size):
        conn.executemany(insert_sql, records[i : i + chunk_size])
    return len(records)


def import_csv_dataset(
    csv_path: str,
    dataset_name: Optional[str] = None,
    source_type: str = "uploaded_csv",
    db_path: Optional[str] = None,
    upload_to_s3: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Validate, profile, and load a CSV file into the SQL warehouse.
    APMC-schema CSVs merge idempotently into `market_prices`; any other CSV loads into `ext_<slug>`.
    """
    t0 = time.perf_counter()
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"Dataset CSV not found: {csv_path}")

    if upload_to_s3 is None:
        upload_to_s3 = Config.USE_AWS_S3

    name = (dataset_name or os.path.splitext(os.path.basename(csv_path))[0]).strip()
    sha256 = _sha256_file(csv_path)
    raw_df = pd.read_csv(csv_path)
    if raw_df.empty:
        raise ValueError("Uploaded CSV contains no rows.")

    norm_df, is_apmc = _normalize_apmc_columns(raw_df)
    profile = profile_dataframe(norm_df if is_apmc else raw_df)
    target_table = "market_prices" if is_apmc else f"ext_{_sanitize_ident(name, prefix='dataset')}"

    s3_key = ""
    s3_synced = False
    if upload_to_s3:
        candidate_key = f"{Config.S3_DATASETS_PREFIX}{_sanitize_ident(name)}.csv"
        if upload_file_to_s3(csv_path, candidate_key, content_type="text/csv"):
            s3_key = f"s3://{Config.S3_BUCKET_NAME}/{candidate_key}"
            upload_report_to_s3(profile, f"{Config.S3_DATASETS_PREFIX}profiles/{_sanitize_ident(name)}_profile.json")
            s3_synced = True

    clean_rows = 0
    invalid_rows = 0

    with db_transaction(db_path) as conn:
        if is_apmc:
            for col in ("Min Price", "Max Price", "Modal Price"):
                norm_df[col] = pd.to_numeric(norm_df[col], errors="coerce")
            norm_df = norm_df.dropna(subset=["State", "Commodity", "Min Price", "Max Price", "Modal Price"])

            # Precompute ISO date & day_of_week vectorized per unique date string
            date_cache: Dict[str, Tuple[str, str]] = {}
            for dval in norm_df["Arrival_Date"].astype(str).unique():
                date_cache[dval] = _parse_date_iso(dval)

            dataset_id = _upsert_dataset_registry(
                conn,
                name=name,
                source_type=source_type,
                target_table=target_table,
                file_path=csv_path,
                s3_key=s3_key,
                sha256=sha256,
                profile=profile,
                clean_row_count=0,
            )

            batch = []
            seen_hashes = set()
            cols = list(norm_df.columns)
            for row in norm_df.itertuples(index=False, name=None):
                rd = dict(zip(cols, row))
                state = str(rd["State"]).strip()
                district = str(rd.get("District") or "Other").strip() or "Other"
                market = str(rd.get("Market") or "General").strip() or "General"
                commodity = str(rd["Commodity"]).strip()
                variety = str(rd.get("Variety") or "Other").strip() or "Other"
                grade = str(rd.get("Grade") or "FAQ").strip() or "FAQ"
                arr_date = str(rd.get("Arrival_Date") or "").strip()
                arr_iso, dow = date_cache.get(arr_date, ("", "Unknown"))
                min_p = float(rd["Min Price"])
                max_p = float(rd["Max Price"])
                modal_p = float(rd["Modal Price"])

                is_valid = 1 if (min_p >= 0 and max_p >= min_p and modal_p > 0) else 0
                if is_valid:
                    clean_rows += 1
                else:
                    invalid_rows += 1

                spread = round(max_p - min_p, 2)
                mid_p = round((min_p + max_p) / 2.0, 2)
                vol_pct = round((spread / modal_p) * 100.0, 4) if modal_p > 0 else 0.0
                rhash = _row_hash(state, district, market, commodity, variety, grade, arr_date, min_p, max_p, modal_p)
                if rhash in seen_hashes:
                    continue
                seen_hashes.add(rhash)
                batch.append(
                    (
                        dataset_id,
                        state,
                        district,
                        market,
                        commodity,
                        variety,
                        grade,
                        arr_date,
                        arr_iso,
                        dow,
                        min_p,
                        max_p,
                        modal_p,
                        spread,
                        mid_p,
                        vol_pct,
                        is_valid,
                        rhash,
                    )
                )

            _insert_market_prices_batch(conn, batch, db_path=db_path)
            conn.execute(
                "UPDATE datasets_registry SET clean_row_count = ? WHERE id = ?",
                (clean_rows, dataset_id),
            )
            processed = len(batch)
        else:
            processed = _import_generic_table(conn, raw_df, target_table, db_path=db_path)
            clean_rows = processed
            dataset_id = _upsert_dataset_registry(
                conn,
                name=name,
                source_type=source_type,
                target_table=target_table,
                file_path=csv_path,
                s3_key=s3_key,
                sha256=sha256,
                profile=profile,
                clean_row_count=clean_rows,
            )

        duration = round(time.perf_counter() - t0, 4)
        notes = (
            f"Imported '{name}' ({'APMC' if is_apmc else 'generic'}) into SQL table '{target_table}': "
            f"{processed} rows loaded, {clean_rows} valid, {invalid_rows} domain-invalid."
        )
        conn.execute(
            """
            INSERT INTO pipeline_runs (stage, status, rows_processed, duration_sec, s3_synced, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("dataset_import", "success", processed, duration, 1 if s3_synced else 0, notes),
        )

    # Invalidate cached dropdown metadata so newly imported commodities/states appear immediately
    try:
        from ml_engine import invalidate_caches
        invalidate_caches()
    except Exception:
        pass

    return {
        "dataset_id": dataset_id,
        "name": name,
        "target_table": target_table,
        "is_apmc_schema": is_apmc,
        "rows_raw": profile["row_count"],
        "rows_processed": processed,
        "clean_rows": clean_rows,
        "invalid_rows": invalid_rows,
        "columns": profile["col_count"],
        "null_total": profile["null_total"],
        "duplicate_count": profile["duplicate_count"],
        "sha256": sha256[:16],
        "s3_key": s3_key,
        "s3_synced": s3_synced,
        "duration_sec": round(time.perf_counter() - t0, 4),
    }


def import_bundled_apmc_dataset(db_path: Optional[str] = None, force: bool = False) -> Optional[Dict[str, Any]]:
    """Ensure the bundled APMC weekly CSV dataset is imported into SQL `market_prices`."""
    if not force:
        conn = get_connection(db_path)
        try:
            cnt = conn.execute("SELECT COUNT(*) AS c FROM market_prices").fetchone()["c"]
            if cnt > 0:
                return {"skipped": True, "existing_rows": int(cnt)}
        except Exception:
            pass
        finally:
            conn.close()

    csv_path = Config.DATA_CSV_PATH
    if not os.path.exists(csv_path):
        logger.warning("Bundled APMC CSV not found at %s", csv_path)
        return None

    return import_csv_dataset(
        csv_path=csv_path,
        dataset_name="APMC Agricultural Commodity Prices (Weekly)",
        source_type="bundled_csv",
        db_path=db_path,
    )


def main():
    parser = argparse.ArgumentParser(description="Import CSV datasets into Farmers Market Place SQL warehouse.")
    parser.add_argument("--csv", dest="csv_path", help="Path to a CSV dataset to import")
    parser.add_argument("--name", dest="name", help="Human-readable dataset name")
    parser.add_argument("--force", action="store_true", help="Re-import bundled APMC dataset even if populated")
    parser.add_argument("--s3", action="store_true", help="Upload dataset and profile to AWS S3")
    args = parser.parse_args()

    init_db(Config.DATABASE_PATH)
    if args.csv_path:
        result = import_csv_dataset(
            csv_path=args.csv_path,
            dataset_name=args.name,
            source_type="cli_import",
            upload_to_s3=True if args.s3 else None,
        )
    else:
        result = import_bundled_apmc_dataset(force=args.force)

    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
