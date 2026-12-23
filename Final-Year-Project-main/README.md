
# Farmers Market Place

A farm-to-consumer marketplace built with **Python (Flask)**, **SQL** (MySQL 8.0 or local SQLite), **scikit-learn**, and optional **AWS S3** storage. Buyers can browse produce, negotiate prices directly with farmers, and pay via Razorpay or cash on delivery. On the admin side, there's an analytics view backed by real Indian APMC mandi price data (23,093 weekly records) to check price trends, flag unusual listings, track model runs, and upload extra CSV datasets.

I kept the frontend pure HTML and CSS with no JavaScript so the whole app stays simple to run and easy to follow.

## What's Inside

- **Storefront & roles** (`routes/`): separate panels for consumers, farmers, delivery partners, and admins.
- **SQL storage** ([schema.sql](schema.sql), [db.py](db.py)): uses MySQL 8.0 if `MYSQL_PASSWORD` is set; otherwise creates a local SQLite file (`farmers_marketplace.db`) and seeds demo users and 238 products automatically.
  - Core app tables: `users`, `products`, `orders`, `order_items`, `negotiations`, `inventory_logs`, `fraud_alerts`, `notifications`, `reviews`.
  - Analytics tables: `datasets_registry`, `market_prices` (deduplicated with a SHA-256 `row_hash`), `model_runs`, `price_predictions`, `pipeline_runs`.
  - Views: `v_state_market_summary`, `v_commodity_price_stats`, `v_daily_market_trend`, `v_product_sales_summary`.
  - Standalone analysis queries: [sql/analytics_queries.sql](sql/analytics_queries.sql).
- **CSV dataset importer** ([ds_pipeline/dataset_importer.py](ds_pipeline/dataset_importer.py)): profiles uploaded CSVs (schema, missing values, duplicates, basic stats, IQR outliers). APMC-style market files merge into `market_prices`; any other CSV goes into its own `ext_<name>` SQL table.
- **Price modeling & ops helpers** ([ds_pipeline/run_pipeline.py](ds_pipeline/run_pipeline.py), [ds_pipeline/operations_engine.py](ds_pipeline/operations_engine.py)):
  - Compares `Median Baseline`, `Ridge`, `Random Forest`, and `HistGradientBoosting` on a train/validation/test split without feeding `Min Price`/`Max Price` into the pre-quote model.
  - Also trains a separate price-band model for when a farmer already knows a min/max quote range.
  - Runs K-Means + PCA commodity grouping, a simple 7-day trend forecast, Isolation Forest / Modified Z-Score checks for outliers, basic EOQ/reorder calculations, and delivery partner assignment based on active load and location.
- **AWS S3 backup** ([aws_utils.py](aws_utils.py), [deploy/aws_s3_policy.json](deploy/aws_s3_policy.json)): optional upload/download for datasets, trained `.pkl` files, and `ds_report.json`. Works with access keys, an IAM role, or a custom `AWS_ENDPOINT_URL` (e.g., LocalStack or MinIO).
- **Optional R scripts** (`backend/r_analytics/`): if `Rscript` is on your `PATH`, the app runs the R analytics scripts; otherwise it falls back to Python.

## Running Locally (Windows PowerShell)

```powershell
cd "farmers marketplace"
pip install -r requirements.txt
```

Everything works out of the box with SQLite and sandbox Razorpay payments. If you want MySQL, AWS S3, or live Razorpay keys, copy [.env.example](.env.example) to `.env` and fill in your values (it's loaded automatically).

Import the bundled APMC CSV into SQL (also happens automatically on app startup if `market_prices` is empty):

```powershell
python -m ds_pipeline.dataset_importer --force
```

To add another CSV from the command line (or upload it in the History Analysis page as admin):

```powershell
python -m ds_pipeline.dataset_importer --csv path\to\file.csv --name "Extra Dataset"
```

Train the models and regenerate the charts and report:

```powershell
python -m ds_pipeline.run_pipeline
```

Start the app:

```powershell
python app.py
```

- Site: `http://127.0.0.1:5000`
- Health check: `http://127.0.0.1:5000/health`
- Data analysis panel (admin only): `http://127.0.0.1:5000/data-science/`

Run the test suite:

```powershell
python -m unittest discover -s tests -v
```

## API Routes

| Route | Method | Access | What it returns |
| :--- | :--- | :--- | :--- |
| `/health` | `GET` | Public | App status, SQL backend, row count, model files, S3 status |
| `/api/predict-price` | `POST` | Public | Price estimate for a commodity/state/min/max quote (logged to SQL) |
| `/api/datasets` | `GET` | Admin | Imported dataset list and quality counts |
| `/api/model-runs` | `GET` | Admin | Logged training runs from `model_runs` |
| `/api/sql-summary` | `GET` | Admin | Top states and commodities from SQL views |
| `/api/aws-status` | `GET` | Admin | Current S3 bucket/config status (no secrets) |
| `/data-science/export/<kind>` | `GET` | Admin | CSV downloads (`datasets.csv`, `model_runs.csv`, `market_summary.csv`, `predictions.csv`) |

## Demo Accounts

| Role | Email | Password |
| :--- | :--- | :--- |
| Admin | `admin@example.com` | `admin123` |
| Farmer | `farmer@example.com` | `farmer123` |
| Consumer | `buyer@example.com` | `buyer123` |
| Delivery Partner | `delivery@example.com` | `delivery123` |

## Current Limits / Notes

- The bundled mandi dataset only covers one week (July 27 – August 2, 2023), so the 7-day trend forecast is a lightweight short-term projection rather than a seasonal model.
- `boto3` is needed only if you flip `USE_AWS_S3=true`.
- Local Razorpay mode runs an HMAC-signed sandbox flow; set `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` to hit live Razorpay payment links.
