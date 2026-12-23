import os
import time
from flask import Blueprint, render_template, request, redirect, url_for, flash
from werkzeug.utils import secure_filename
from config import Config
from db import get_connection, db_transaction
from ml_engine import get_market_options
from r_engine import predict_price_combined
from ds_pipeline.operations_engine import evaluate_bargain_offer
from routes.helpers import current_user, login_required, fetch_orders_enriched, allowed_image_file

farmer_bp = Blueprint("farmer", __name__, url_prefix="/farmer")


@farmer_bp.route("/dashboard")
@login_required(["farmer"])
def dashboard():
    user = current_user()
    conn = get_connection()
    try:
        products = [
            dict(r)
            for r in conn.execute("SELECT * FROM products WHERE owner_id = ? ORDER BY id DESC", (user["id"],)).fetchall()
        ]
        notifications = [
            dict(r)
            for r in conn.execute("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 6", (user["id"],)).fetchall()
        ]
        pending_negs = conn.execute(
            "SELECT COUNT(*) AS c FROM negotiations WHERE farmer_id = ? AND status = 'pending'",
            (user["id"],),
        ).fetchone()["c"]
    finally:
        conn.close()

    orders = fetch_orders_enriched("WHERE o.farmer_id = ?", (user["id"],))
    low_stock = [p for p in products if float(p["stock"]) <= float(p["low_stock_threshold"])]
    total_revenue = sum(o["total_price"] for o in orders if o["delivery_status"] != "cancelled")
    pending_orders = [o for o in orders if o["delivery_status"] not in ("delivered", "cancelled")]

    return render_template(
        "farmer/dashboard.html",
        products=products,
        low_stock=low_stock,
        orders=orders[:5],
        pending_orders_count=len(pending_orders),
        total_revenue=total_revenue,
        pending_negs=pending_negs,
        notifications=notifications,
    )


@farmer_bp.route("/products")
@login_required(["farmer"])
def products():
    user = current_user()
    conn = get_connection()
    try:
        rows = [
            dict(r)
            for r in conn.execute("SELECT * FROM products WHERE owner_id = ? ORDER BY id DESC", (user["id"],)).fetchall()
        ]
    finally:
        conn.close()
    return render_template("farmer/products.html", products=rows)


@farmer_bp.route("/products/<int:product_id>/restock", methods=["POST"])
@login_required(["farmer"])
def restock_product(product_id):
    user = current_user()
    try:
        delta = float(request.form.get("delta", 0) or 0)
    except (TypeError, ValueError):
        flash("Enter a valid numeric quantity.", "error")
        return redirect(url_for("farmer.products"))
    reason = request.form.get("reason", "Manual stock update").strip() or "Manual stock update"
    if delta == 0:
        flash("Enter a non-zero quantity to adjust stock.", "error")
        return redirect(url_for("farmer.products"))

    with db_transaction() as conn:
        product = conn.execute("SELECT * FROM products WHERE id = ? AND owner_id = ?", (product_id, user["id"])).fetchone()
        if not product:
            flash("Product not found.", "error")
            return redirect(url_for("farmer.products"))

        prev_stock = float(product["stock"])
        new_stock = max(0.0, round(prev_stock + delta, 2))
        log_type = "STOCK_ADDED" if delta > 0 else "STOCK_REDUCED"
        conn.execute("UPDATE products SET stock = ? WHERE id = ?", (new_stock, product_id))
        conn.execute(
            """
            INSERT INTO inventory_logs (product_id, farmer_id, type, quantity, previous_stock, new_stock, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (product_id, user["id"], log_type, abs(delta), prev_stock, new_stock, reason),
        )
    flash(f"Updated stock for {product['name']} to {new_stock} {product['unit']}.", "success")
    return redirect(url_for("farmer.products"))


@farmer_bp.route("/products/<int:product_id>/delete", methods=["POST"])
@login_required(["farmer"])
def delete_product(product_id):
    user = current_user()
    with db_transaction() as conn:
        conn.execute("DELETE FROM products WHERE id = ? AND owner_id = ?", (product_id, user["id"]))
    flash("Product removed.", "success")
    return redirect(url_for("farmer.products"))


@farmer_bp.route("/add-product", methods=["GET", "POST"])
@login_required(["farmer"])
def add_product():
    user = current_user()
    options = get_market_options()
    form_data = {
        "commodity": "",
        "state": "",
        "min_price": "",
        "max_price": "",
        "name": "",
        "category": "",
        "unit": "kg",
        "price": "",
        "stock": "",
        "low_stock_threshold": "10",
        "harvest_date": "",
        "expiry_date": "",
        "is_organic": False,
        "description": "",
        "suggested_price": 0,
    }
    prediction_result = None

    if request.method == "POST":
        action = request.form.get("action", "create")
        form_data.update(
            {
                "commodity": request.form.get("commodity", "").strip(),
                "state": request.form.get("state", "").strip(),
                "min_price": request.form.get("min_price", "").strip(),
                "max_price": request.form.get("max_price", "").strip(),
                "name": request.form.get("name", "").strip(),
                "category": request.form.get("category", "").strip(),
                "unit": request.form.get("unit", "kg").strip(),
                "price": request.form.get("price", "").strip(),
                "stock": request.form.get("stock", "").strip(),
                "low_stock_threshold": request.form.get("low_stock_threshold", "10").strip(),
                "harvest_date": request.form.get("harvest_date", "").strip(),
                "expiry_date": request.form.get("expiry_date", "").strip(),
                "is_organic": request.form.get("is_organic") == "1",
                "description": request.form.get("description", "").strip(),
                "suggested_price": float(request.form.get("suggested_price", 0) or 0),
            }
        )

        if action == "predict":
            try:
                min_p = float(form_data["min_price"] or 0)
                max_p = float(form_data["max_price"] or 0)
                if not form_data["commodity"] or not form_data["state"] or min_p <= 0 or max_p <= 0:
                    flash("Enter Commodity, State, Min Price, and Max Price to compute R + Python prediction.", "error")
                else:
                    prediction_result = predict_price_combined(form_data["commodity"], form_data["state"], min_p, max_p)
                    form_data["suggested_price"] = prediction_result["suggested_price_kg"]
                    if not form_data["price"]:
                        form_data["price"] = str(prediction_result["suggested_price_kg"])
                    flash("Price prediction computed using Python RandomForest + R Statistical Model!", "success")
            except ValueError:
                flash("Min and Max prices must be valid numbers.", "error")
            return render_template("farmer/add_product.html", form_data=form_data, prediction=prediction_result, options=options)

        # Action == create product
        if not form_data["name"] or not form_data["category"] or not form_data["price"] or not form_data["stock"] or not form_data["description"]:
            flash("Please complete all required product details.", "error")
            return render_template("farmer/add_product.html", form_data=form_data, prediction=prediction_result, options=options), 400

        image_url = "/static/products/Wheat.jpg"
        default_by_cat = {
            "Vegetable": "/static/products/1782547451259-Tomato.jpg",
            "Fruit": "/static/products/fresh_Apple.jpg",
            "Cereals": "/static/products/Wheat.jpg",
            "Grains": "/static/products/1782548605078-Roasted-Soyabean.jpg",
            "Pulses": "/static/products/1782548378704-tur-dal.jpg",
            "Dairy Product": "/static/products/1782548115841-green-coconut.jpg",
            "Spice & Herbs": "/static/products/1782548445159-Green-Chilli.jpg",
        }
        image_url = default_by_cat.get(form_data["category"], image_url)

        file = request.files.get("image")
        if file and file.filename:
            if not allowed_image_file(file.filename):
                flash("Unsupported image format. Use PNG, JPG, WEBP, or GIF.", "error")
                return render_template("farmer/add_product.html", form_data=form_data, prediction=prediction_result, options=options), 400
            safe_name = f"{int(time.time())}_{secure_filename(file.filename)}"
            save_path = os.path.join(Config.UPLOAD_FOLDER, safe_name)
            file.save(save_path)
            image_url = f"/static/uploads/{safe_name}"

        try:
            price_val = float(form_data["price"])
            stock_val = float(form_data["stock"])
            low_thresh = float(form_data["low_stock_threshold"] or 10)
            suggested_val = float(form_data["suggested_price"] or 0)
        except (TypeError, ValueError):
            flash("Price, stock, and threshold must be valid numbers.", "error")
            return render_template("farmer/add_product.html", form_data=form_data, prediction=prediction_result, options=options), 400
        if price_val <= 0 or stock_val < 0 or low_thresh < 0:
            flash("Price must be greater than 0 and stock/threshold cannot be negative.", "error")
            return render_template("farmer/add_product.html", form_data=form_data, prediction=prediction_result, options=options), 400

        with db_transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO products (
                    name, description, price, image_url, category, stock, owner_id,
                    harvest_date, expiry_date, is_organic, low_stock_threshold, unit, suggested_price
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    form_data["name"],
                    form_data["description"],
                    price_val,
                    image_url,
                    form_data["category"],
                    stock_val,
                    user["id"],
                    form_data["harvest_date"],
                    form_data["expiry_date"],
                    1 if form_data["is_organic"] else 0,
                    low_thresh,
                    form_data["unit"],
                    suggested_val,
                ),
            )
            pid = cur.lastrowid
            conn.execute(
                """
                INSERT INTO inventory_logs (product_id, farmer_id, type, quantity, previous_stock, new_stock, reason)
                VALUES (?, ?, 'STOCK_ADDED', ?, 0, ?, 'New product listed')
                """,
                (pid, user["id"], stock_val, stock_val),
            )

        flash("Product listed successfully!", "success")
        return redirect(url_for("farmer.products"))

    return render_template("farmer/add_product.html", form_data=form_data, prediction=prediction_result, options=options)


@farmer_bp.route("/orders")
@login_required(["farmer"])
def orders():
    user = current_user()
    order_list = fetch_orders_enriched("WHERE o.farmer_id = ?", (user["id"],))
    return render_template("farmer/orders.html", orders=order_list)


@farmer_bp.route("/orders/<int:order_id>/status", methods=["POST"])
@login_required(["farmer"])
def update_order_status(order_id):
    user = current_user()
    new_status = request.form.get("delivery_status", "")
    if new_status not in ("pending", "assigned", "ready_for_pickup"):
        flash("Farmers can only mark orders up to 'ready_for_pickup'.", "error")
        return redirect(url_for("farmer.orders"))

    with db_transaction() as conn:
        order = conn.execute("SELECT id, delivery_status FROM orders WHERE id = ? AND farmer_id = ?", (order_id, user["id"])).fetchone()
        if not order:
            flash("Order not found.", "error")
            return redirect(url_for("farmer.orders"))
        if order["delivery_status"] in ("picked", "in_transit", "delivered", "cancelled"):
            flash(f"Cannot modify order already in '{order['delivery_status']}' state.", "error")
            return redirect(url_for("farmer.orders"))
        conn.execute("UPDATE orders SET delivery_status = ? WHERE id = ?", (new_status, order_id))
    flash(f"Order #{order_id} marked as {new_status.replace('_', ' ')}.", "success")
    return redirect(url_for("farmer.orders"))


@farmer_bp.route("/inventory-logs")
@login_required(["farmer"])
def inventory_logs():
    user = current_user()
    conn = get_connection()
    try:
        logs = [
            dict(r)
            for r in conn.execute(
                """
                SELECT l.*, p.name AS product_name, p.unit
                FROM inventory_logs l
                JOIN products p ON l.product_id = p.id
                WHERE l.farmer_id = ?
                ORDER BY l.id DESC
                LIMIT 100
                """,
                (user["id"],),
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("farmer/inventory_logs.html", logs=logs)


@farmer_bp.route("/negotiations")
@login_required(["farmer"])
def negotiations():
    user = current_user()
    conn = get_connection()
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT n.*, p.name AS product_name, p.category, p.image_url, p.unit, p.stock, p.low_stock_threshold, b.name AS buyer_name, b.contact AS buyer_contact
                FROM negotiations n
                JOIN products p ON n.product_id = p.id
                JOIN users b ON n.buyer_id = b.id
                WHERE n.farmer_id = ?
                ORDER BY n.id DESC
                """,
                (user["id"],),
            ).fetchall()
        ]
    finally:
        conn.close()

    for r in rows:
        if r["status"] == "pending":
            r["auto_eval"] = evaluate_bargain_offer(
                product_name=r["product_name"],
                category=r["category"],
                listed_price=r["original_price"],
                offered_price=r["offered_price"],
                stock=r["stock"],
                low_thresh=r["low_stock_threshold"],
            )
    return render_template("farmer/negotiations.html", negotiations=rows)


@farmer_bp.route("/negotiations/auto-process", methods=["POST"])
@login_required(["farmer"])
def auto_process_negotiations():
    user = current_user()
    conn = get_connection()
    try:
        pending = [
            dict(r)
            for r in conn.execute(
                """
                SELECT n.*, p.name AS product_name, p.category, p.stock, p.low_stock_threshold
                FROM negotiations n
                JOIN products p ON n.product_id = p.id
                WHERE n.farmer_id = ? AND n.status = 'pending'
                """,
                (user["id"],),
            ).fetchall()
        ]
    finally:
        conn.close()

    if not pending:
        flash("No pending bargain offers to automate.", "error")
        return redirect(url_for("farmer.negotiations"))

    counts = {"accepted": 0, "countered": 0, "declined": 0}
    with db_transaction() as conn:
        for n in pending:
            ev = evaluate_bargain_offer(
                n["product_name"], n["category"], n["original_price"], n["offered_price"], n["stock"], n["low_stock_threshold"]
            )
            if ev["decision"] == "AUTO_ACCEPT":
                conn.execute("UPDATE negotiations SET status = 'accepted' WHERE id = ?", (n["id"],))
                msg = f"Auto-Decision: Your offer of ₹{n['offered_price']} for {n['product_name']} was accepted!"
                counts["accepted"] += 1
            elif ev["decision"] == "AUTO_COUNTER":
                cp = ev["recommended_price"]
                conn.execute("UPDATE negotiations SET status = 'countered', counter_price = ? WHERE id = ?", (cp, n["id"]))
                msg = f"Auto-Decision: Farmer countered your offer on {n['product_name']} with ₹{cp}."
                counts["countered"] += 1
            else:
                conn.execute("UPDATE negotiations SET status = 'declined' WHERE id = ?", (n["id"],))
                msg = f"Auto-Decision: Your offer on {n['product_name']} was declined (below market floor)."
                counts["declined"] += 1
            conn.execute("INSERT INTO notifications (user_id, message) VALUES (?, ?)", (n["buyer_id"], msg))

    flash(
        f"Automated {len(pending)} offers: {counts['accepted']} accepted, {counts['countered']} countered, {counts['declined']} declined.",
        "success",
    )
    return redirect(url_for("farmer.negotiations"))


@farmer_bp.route("/negotiations/<int:neg_id>/respond", methods=["POST"])
@login_required(["farmer"])
def respond_negotiation(neg_id):
    user = current_user()
    decision = request.form.get("decision")
    counter_price = request.form.get("counter_price")

    with db_transaction() as conn:
        neg = conn.execute("SELECT * FROM negotiations WHERE id = ? AND farmer_id = ?", (neg_id, user["id"])).fetchone()
        if not neg:
            flash("Negotiation not found.", "error")
            return redirect(url_for("farmer.negotiations"))
        if neg["status"] not in ("pending", "countered"):
            flash(f"Cannot respond to negotiation already in '{neg['status']}' state.", "error")
            return redirect(url_for("farmer.negotiations"))

        if decision == "countered":
            try:
                cp = float(counter_price or 0)
            except (TypeError, ValueError):
                cp = 0.0
            if cp <= 0:
                flash("Valid counter price required.", "error")
                return redirect(url_for("farmer.negotiations"))
            conn.execute("UPDATE negotiations SET status = 'countered', counter_price = ? WHERE id = ?", (cp, neg_id))
            msg = f"Farmer countered your offer with ₹{cp}."
        elif decision in ("accepted", "declined"):
            conn.execute("UPDATE negotiations SET status = ? WHERE id = ?", (decision, neg_id))
            msg = f"Farmer {decision} your bargain offer."
        else:
            flash("Invalid decision.", "error")
            return redirect(url_for("farmer.negotiations"))

        conn.execute("INSERT INTO notifications (user_id, message) VALUES (?, ?)", (neg["buyer_id"], msg))

    flash(f"Offer updated to {decision}.", "success")
    return redirect(url_for("farmer.negotiations"))


@farmer_bp.route("/earnings")
@login_required(["farmer"])
def earnings():
    user = current_user()
    orders = fetch_orders_enriched("WHERE o.farmer_id = ?", (user["id"],))
    completed_rev = sum(o["total_price"] for o in orders if o["payment_status"] == "completed" and o["delivery_status"] != "cancelled")
    pending_rev = sum(o["total_price"] for o in orders if o["payment_status"] == "pending" and o["delivery_status"] != "cancelled")
    return render_template(
        "farmer/earnings.html",
        orders=orders,
        completed_rev=completed_rev,
        pending_rev=pending_rev,
    )
