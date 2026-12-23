import os
import tempfile
import unittest

os.environ["SQL_DIALECT"] = "sql"
os.environ["USE_AWS_S3"] = "false"

from app import create_app


class FimsEndToEndTest(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.app = create_app(db_path=self.db_path)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def login_as(self, email, password, role):
        return self.client.post(
            "/login",
            data={"email": email, "password": password, "role": role},
            follow_redirects=True,
        )

    def test_public_pages_have_no_js(self):
        for route in ("/", "/marketplace", "/about", "/how-to-use", "/login", "/signup"):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertNotIn("<script", html.lower())
            self.assertNotIn("AgriFood FIMS", html)

    def test_unique_images_and_all_required_categories(self):
        from db import get_connection
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute("SELECT name, category, image_url FROM products").fetchall()
        finally:
            conn.close()
        self.assertGreaterEqual(len(rows), 200)
        urls = [r["image_url"] for r in rows]
        self.assertEqual(len(urls), len(set(urls)), "Every product must have a unique image_url")
        categories = {r["category"] for r in rows}
        for required_cat in ("Fruit", "Vegetable", "Dairy Product", "Pulses", "Cereals", "Grains"):
            self.assertIn(required_cat, categories)

    def test_health_and_predict_api(self):
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["status"], "healthy")

        pred = self.client.post(
            "/api/predict-price",
            json={"Commodity": "Potato", "State": "Gujarat", "minPrice": 25, "maxPrice": 35, "unit": "kg"},
        )
        self.assertEqual(pred.status_code, 200)
        payload = pred.get_json()
        self.assertTrue(payload["success"])
        self.assertGreater(payload["suggested_price_kg"], 0)

    def test_farmer_price_helper_and_product_lifecycle(self):
        res = self.login_as("farmer@example.com", "farmer123", "farmer")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"Farmer Dashboard", res.data)

        pred_res = self.client.post(
            "/farmer/add-product",
            data={
                "action": "predict",
                "commodity": "Potato",
                "state": "Gujarat",
                "min_price": "20",
                "max_price": "30",
                "unit": "kg",
            },
        )
        self.assertEqual(pred_res.status_code, 200)
        self.assertIn(b"Blended Suggested Retail Price", pred_res.data)
        self.assertNotIn("<script", pred_res.get_data(as_text=True).lower())

        create_res = self.client.post(
            "/farmer/add-product",
            data={
                "action": "create",
                "name": "Test Farm Onions",
                "category": "Vegetable",
                "price": "35",
                "unit": "kg",
                "stock": "50",
                "low_stock_threshold": "10",
                "description": "Crisp red onions from Gujarat.",
                "is_organic": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(create_res.status_code, 200)
        self.assertIn(b"Test Farm Onions", create_res.data)

    def test_end_to_end_order_delivery_and_admin_analytics(self):
        res = self.login_as("buyer@example.com", "buyer123", "user")
        self.assertEqual(res.status_code, 200)

        browse = self.client.get("/user/browse?q=Potatoes")
        self.assertEqual(browse.status_code, 200)
        self.assertIn(b"Fresh Farm Potatoes", browse.data)

        all_browse = self.client.get("/user/browse?page=2")
        self.assertEqual(all_browse.status_code, 200)
        self.assertIn(b"Farm Marketplace (", all_browse.data)
        self.assertIn(b"Page 2 of", all_browse.data)

        # Add same product multiple times and use + / - quantity toggles
        self.client.post("/user/cart/add/1", data={"quantity": "3"}, follow_redirects=True)
        self.client.post("/user/cart/add/1", data={"quantity": "2"}, follow_redirects=True)
        step_up = self.client.post("/user/cart/step/1", data={"delta": "1"}, follow_redirects=True)
        self.assertEqual(step_up.status_code, 200)
        self.assertIn(b"to 6", step_up.data)
        cart_dec = self.client.post("/user/cart", data={"action": "dec", "product_id": "1"}, follow_redirects=True)
        self.assertEqual(cart_dec.status_code, 200)
        self.assertIn(b"Cart (5)", cart_dec.data)
        order_res = self.client.post(
            "/user/checkout",
            data={
                "delivery_name": "Anita Sharma",
                "delivery_phone": "9123456780",
                "delivery_address": "22 Lakeview Residency",
                "delivery_district": "Ahmedabad",
                "delivery_state": "Gujarat",
                "delivery_pincode": "380015",
                "payment_method": "cod",
            },
            follow_redirects=True,
        )
        self.assertEqual(order_res.status_code, 200)
        self.assertIn(b"Order #1", order_res.data)

        self.client.get("/logout")
        self.login_as("delivery@example.com", "delivery123", "delivery")
        deliv_res = self.client.post(
            "/delivery/deliveries/1/status",
            data={"delivery_status": "delivered"},
            follow_redirects=True,
        )
        self.assertEqual(deliv_res.status_code, 200)

        self.client.get("/logout")
        bad_login = self.client.post("/login", data={"email": "buyer@example.com", "password": "buyer123", "role": "admin"})
        self.assertEqual(bad_login.status_code, 403)

        self.login_as("admin@example.com", "admin123", "admin")
        analytics = self.client.get("/admin/analytics")
        self.assertEqual(analytics.status_code, 200)
        self.assertIn(b"Products &amp; Sales", analytics.data)
        self.assertNotIn("<script", analytics.get_data(as_text=True).lower())

        csv_export = self.client.get("/admin/analytics/export/intelligence.csv")
        self.assertEqual(csv_export.status_code, 200)
        self.assertIn(b"Product Name,Category,Current Stock", csv_export.data)

        # Update admin profile & password and verify login with new credentials
        prof = self.client.post(
            "/admin/profile",
            data={
                "name": "Lead Admin",
                "email": "leadadmin@example.com",
                "contact": "9888877777",
                "new_password": "newadminpassword",
            },
            follow_redirects=True,
        )
        self.assertEqual(prof.status_code, 200)
        self.assertIn(b"Admin profile updated successfully", prof.data)
        self.client.get("/logout")
        relogin = self.login_as("leadadmin@example.com", "newadminpassword", "admin")
        self.assertEqual(relogin.status_code, 200)
        self.assertIn(b"Admin Control Center", relogin.data)

    def test_data_science_workbench_no_js(self):
        # Unauthenticated users must be blocked and redirected to login
        anon = self.client.get("/data-science/", follow_redirects=False)
        self.assertEqual(anon.status_code, 302)
        self.assertIn("/login", anon.headers["Location"])

        # Non-admin users (e.g. buyer) must be blocked
        self.login_as("buyer@example.com", "buyer123", "user")
        buyer_res = self.client.get("/data-science/", follow_redirects=False)
        self.assertEqual(buyer_res.status_code, 302)
        self.client.get("/logout")

        # Admin has full access
        self.login_as("admin@example.com", "admin123", "admin")
        res = self.client.get("/data-science/")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("History Analysis", html)
        self.assertIn("HistGradientBoosting", html)
        self.assertIn("7-Day Market Modal Forecast", html)
        self.assertIn("Isolation Forest", html)
        self.assertIn("Inventory Operations Optimization (EOQ", html)
        self.assertNotIn("<script", html.lower())

        pred = self.client.post(
            "/data-science/",
            data={"action": "predict", "commodity": "Potato", "state": "Gujarat", "grade": "FAQ"},
        )
        self.assertEqual(pred.status_code, 200)
        self.assertIn(b"Predicted Market Rate", pred.data)
        self.assertNotIn("<script", pred.get_data(as_text=True).lower())

        anom = self.client.post(
            "/data-science/",
            data={"action": "log_anomalies"},
            follow_redirects=True,
        )
        self.assertEqual(anom.status_code, 200)
        self.assertIn(b"ML Anomaly Scan complete", anom.data)

    def test_automated_bargain_decision_engine(self):
        self.login_as("buyer@example.com", "buyer123", "user")
        self.client.post(
            "/user/negotiations/create/1",
            data={"quantity": "5", "offered_price": "30"},
            follow_redirects=True,
        )
        self.client.get("/logout")
        self.login_as("farmer@example.com", "farmer123", "farmer")
        negs = self.client.get("/farmer/negotiations")
        self.assertEqual(negs.status_code, 200)
        self.assertIn(b"Automate All Pending Offers", negs.data)

        auto_res = self.client.post("/farmer/negotiations/auto-process", follow_redirects=True)
        self.assertEqual(auto_res.status_code, 200)
        self.assertIn(b"Automated 1 offers", auto_res.data)

    def test_razorpay_checkout_and_signature_verification(self):
        self.login_as("buyer@example.com", "buyer123", "user")
        self.client.post("/user/cart/add/1", data={"quantity": "2"}, follow_redirects=True)

        # Start Razorpay checkout
        rzp_init = self.client.post(
            "/user/checkout",
            data={
                "delivery_name": "Anita Sharma",
                "delivery_phone": "9123456780",
                "delivery_address": "22 Lakeview Residency",
                "delivery_district": "Ahmedabad",
                "delivery_state": "Gujarat",
                "delivery_pincode": "380015",
                "payment_method": "razorpay",
            },
            follow_redirects=True,
        )
        self.assertEqual(rzp_init.status_code, 200)
        self.assertIn(b"Razorpay Secure Gateway", rzp_init.data)
        self.assertNotIn("<script", rzp_init.get_data(as_text=True).lower())

        with self.client.session_transaction() as sess:
            rzp_order_id = sess["pending_rzp_checkout"]["rzp_order_id"]

        # Verify payment with valid HMAC signature
        verify = self.client.post(
            "/user/razorpay/verify",
            data={"razorpay_order_id": rzp_order_id, "instrument": "upi", "payer_ref": "anita@upi"},
            follow_redirects=True,
        )
        self.assertEqual(verify.status_code, 200)
        self.assertIn(b"Razorpay payment verified", verify.data)
        self.assertIn(b"RAZORPAY: completed", verify.data)

    def test_negotiation_and_order_cancellation(self):
        # Buyer makes bargain offer
        self.login_as("buyer@example.com", "buyer123", "user")
        neg = self.client.post(
            "/user/negotiations/create/2",
            data={"quantity": "5", "offered_price": "40"},
            follow_redirects=True,
        )
        self.assertEqual(neg.status_code, 200)
        self.assertIn(b"Bargain offer sent", neg.data)

        # Farmer accepts bargain
        self.client.get("/logout")
        self.login_as("farmer@example.com", "farmer123", "farmer")
        acc = self.client.post(
            "/farmer/negotiations/1/respond",
            data={"decision": "accepted"},
            follow_redirects=True,
        )
        self.assertEqual(acc.status_code, 200)

        # Buyer checks out bargain, then cancels order and verifies stock restoration
        self.client.get("/logout")
        self.login_as("buyer@example.com", "buyer123", "user")
        chk = self.client.post(
            "/user/checkout",
            data={
                "negotiation_id": "1",
                "delivery_name": "Anita Sharma",
                "delivery_phone": "9123456780",
                "delivery_address": "22 Lakeview Residency",
                "delivery_district": "Ahmedabad",
                "delivery_state": "Gujarat",
                "delivery_pincode": "380015",
                "payment_method": "cod",
            },
            follow_redirects=True,
        )
        self.assertEqual(chk.status_code, 200)
        cancel = self.client.post("/user/orders/1/cancel", follow_redirects=True)
        self.assertEqual(cancel.status_code, 200)
        self.assertIn(b"Order cancelled and stock restored", cancel.data)

    def test_dataset_importer_apmc_and_generic_csv(self):
        from db import get_connection
        from ds_pipeline.dataset_importer import import_csv_dataset

        # 1. APMC-schema CSV with variant headers merges into market_prices idempotently
        fd_apmc, apmc_path = tempfile.mkstemp(suffix=".csv")
        os.close(fd_apmc)
        fd_gen, gen_path = tempfile.mkstemp(suffix=".csv")
        os.close(fd_gen)
        try:
            with open(apmc_path, "w", encoding="utf-8") as f:
                f.write("State,District,Market,Commodity,Variety,Grade,Arrival_Date,Min_Price,Max_Price,Modal_Price\n")
                f.write("Gujarat,Anand,Anand,Potato,Local,FAQ,01-08-2023,1200,1800,1500\n")
                f.write("Gujarat,Anand,Anand,Onion,Red,FAQ,01-08-2023,2000,1500,1700\n")  # invalid min > max

            r1 = import_csv_dataset(apmc_path, dataset_name="UnitTest APMC", db_path=self.db_path, upload_to_s3=False)
            r2 = import_csv_dataset(apmc_path, dataset_name="UnitTest APMC", db_path=self.db_path, upload_to_s3=False)
            self.assertTrue(r1["is_apmc_schema"])
            self.assertEqual(r1["clean_rows"], 1)
            self.assertEqual(r1["invalid_rows"], 1)
            self.assertEqual(r2["rows_processed"], 2)

            # 2. Generic CSV creates ext_* SQL table and registers schema/profile
            with open(gen_path, "w", encoding="utf-8") as f:
                f.write("region,rainfall_mm,yield_tonnes\n")
                f.write("Gujarat,820,4.5\n")
                f.write("Punjab,650,5.2\n")

            rg = import_csv_dataset(gen_path, dataset_name="Crop Rainfall Sample", db_path=self.db_path, upload_to_s3=False)
            self.assertFalse(rg["is_apmc_schema"])
            self.assertTrue(rg["target_table"].startswith("ext_"))
            self.assertEqual(rg["rows_processed"], 2)

            conn = get_connection(self.db_path)
            try:
                mp_count = conn.execute("SELECT COUNT(*) AS c FROM market_prices").fetchone()["c"]
                self.assertEqual(mp_count, 2, "Idempotent re-import must not duplicate rows")
                state_view = conn.execute("SELECT * FROM v_state_market_summary").fetchall()
                self.assertEqual(len(state_view), 1)
                self.assertEqual(state_view[0]["observations"], 1)
                ext_cnt = conn.execute(f'SELECT COUNT(*) AS c FROM "{rg["target_table"]}"').fetchone()["c"]
                self.assertEqual(ext_cnt, 2)
                reg_cnt = conn.execute("SELECT COUNT(*) AS c FROM datasets_registry").fetchone()["c"]
                self.assertEqual(reg_cnt, 2)
            finally:
                conn.close()
        finally:
            for p in (apmc_path, gen_path):
                if os.path.exists(p):
                    os.remove(p)

    def test_ml_engine_and_api_validation_and_ds_endpoints(self):
        from ml_engine import get_market_options

        opts = get_market_options()
        self.assertIn("commodities", opts)
        self.assertGreater(len(opts["commodities"]), 0)

        # Invalid API payloads return 400 instead of 500
        bad_type = self.client.post(
            "/api/predict-price",
            json={"Commodity": "Potato", "State": "Gujarat", "minPrice": "abc", "maxPrice": 35},
        )
        self.assertEqual(bad_type.status_code, 400)

        inverted = self.client.post(
            "/api/predict-price",
            json={"Commodity": "Potato", "State": "Gujarat", "minPrice": 50, "maxPrice": 20, "unit": "kg"},
        )
        self.assertEqual(inverted.status_code, 400)

        # Enriched /health check
        health = self.client.get("/health").get_json()
        self.assertEqual(health["status"], "healthy")
        self.assertIn("sql_dialect", health)
        self.assertIn("models_ready", health)
        self.assertIn("aws_s3_enabled", health)

        # Admin-protected DS API endpoints
        self.assertEqual(self.client.get("/api/datasets").status_code, 302)
        self.login_as("admin@example.com", "admin123", "admin")
        for ep in ("/api/datasets", "/api/model-runs", "/api/sql-summary", "/api/aws-status"):
            resp = self.client.get(ep)
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.get_json()["success"])

        # CSV exports on DS workbench
        for kind in ("datasets.csv", "model_runs.csv", "market_summary.csv", "predictions.csv"):
            exp = self.client.get(f"/data-science/export/{kind}")
            self.assertEqual(exp.status_code, 200)

    def test_aws_s3_binary_report_upload_and_failure_handling(self):
        import io
        from unittest.mock import MagicMock
        from aws_utils import AWSS3Manager

        mgr = AWSS3Manager()
        mock_client = MagicMock()
        mgr._client = mock_client
        mgr._initialized = True
        mgr._bucket = "test-bucket"

        ok = mgr.upload_report({"mae": 100.5}, "reports/ds_report.json")
        self.assertTrue(ok)
        args, kwargs = mock_client.upload_fileobj.call_args
        self.assertIsInstance(args[0], io.BytesIO, "upload_report must pass binary BytesIO to boto3")
        self.assertEqual(args[1], "test-bucket")
        self.assertEqual(args[2], "reports/ds_report.json")

        # Download failure must return None instead of crashing on empty stream
        mock_client.download_fileobj.side_effect = RuntimeError("NoSuchKey")
        self.assertIsNone(mgr.download_model("models/missing.pkl"))
        self.assertIsNone(mgr.download_report("reports/missing.json"))

    def test_bugfix_regressions_state_guards_and_input_validation(self):
        from unittest.mock import patch

        # 1. Non-numeric cart / review / negotiation inputs do not 500
        self.login_as("buyer@example.com", "buyer123", "user")
        r_cart = self.client.post("/user/cart/add/1", data={"quantity": "notanumber"}, follow_redirects=True)
        self.assertEqual(r_cart.status_code, 200)
        r_neg = self.client.post("/user/negotiations/create/1", data={"quantity": "x", "offered_price": "y"}, follow_redirects=True)
        self.assertEqual(r_neg.status_code, 200)
        r_rev = self.client.post("/user/product/1/review", data={"rating": "bad", "comment": "nice"}, follow_redirects=True)
        self.assertEqual(r_rev.status_code, 200)

        # 2. DS rerun action triggers run_full_ds_pipeline(force=True) only once
        self.client.get("/logout")
        self.login_as("admin@example.com", "admin123", "admin")
        with patch("routes.datascience.run_full_ds_pipeline", return_value={"eda": {}}) as mock_run:
            resp = self.client.post("/data-science/", data={"action": "rerun"}, follow_redirects=False)
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(mock_run.call_count, 1, "rerun must not execute the full DS pipeline twice")

        # 3. Admin rejects non-numeric partner_id
        bad_assign = self.client.post("/admin/assign-delivery/1", data={"partner_id": "invalid"}, follow_redirects=True)
        self.assertEqual(bad_assign.status_code, 200)
        self.assertIn(b"valid delivery partner", bad_assign.data)

    def test_analytics_charts_generated_without_legacy_folder(self):
        from config import Config
        from r_engine import run_analytics_pipeline

        products = [{"id": 1, "name": "Test Potato", "category": "Vegetable", "price": 30, "stock": 50, "low_stock_threshold": 10, "unit": "kg"}]
        orders = []
        run_analytics_pipeline(products, orders)
        for fname in ("price_distribution.png", "top_crops.png", "min_max_relation.png", "category_sales.png", "stock_vs_demand.png"):
            self.assertTrue(os.path.exists(os.path.join(Config.GRAPHS_FOLDER, fname)), f"Missing chart: {fname}")


if __name__ == "__main__":
    unittest.main()
