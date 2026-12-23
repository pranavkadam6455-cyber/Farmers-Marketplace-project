import uuid
from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from db import get_connection, db_transaction
from razorpay_service import (
    create_razorpay_checkout_session,
    is_live_razorpay,
    sign_order_payment,
    verify_order_signature,
    verify_payment_link_signature,
)
from routes.helpers import current_user, login_required, fetch_orders_enriched, query_marketplace_products
from ds_pipeline.operations_engine import evaluate_bargain_offer, select_optimal_delivery_partner

user_bp = Blueprint("user", __name__, url_prefix="/user")


def _get_cart():
    return session.get("cart", {})


def _save_cart(cart):
    session["cart"] = cart
    session.modified = True


@user_bp.route("/dashboard")
@login_required(["user"])
def dashboard():
    user = current_user()
    orders = fetch_orders_enriched("WHERE o.user_id = ?", (user["id"],))
    conn = get_connection()
    try:
        neg_count = conn.execute(
            "SELECT COUNT(*) AS c FROM negotiations WHERE buyer_id = ? AND status IN ('pending', 'countered', 'accepted')",
            (user["id"],),
        ).fetchone()["c"]
        notifications = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 6",
                (user["id"],),
            ).fetchall()
        ]
    finally:
        conn.close()

    total_spent = sum(o["total_price"] for o in orders if o["delivery_status"] != "cancelled")
    return render_template(
        "user/dashboard.html",
        orders=orders[:5],
        total_orders=len(orders),
        total_spent=total_spent,
        neg_count=neg_count,
        notifications=notifications,
    )


@user_bp.route("/browse")
@login_required(["user"])
def browse():
    data = query_marketplace_products(request.args)
    return render_template("user/browse.html", **data)


@user_bp.route("/product/<int:product_id>")
@login_required(["user"])
def product_detail(product_id):
    conn = get_connection()
    try:
        product = conn.execute(
            """
            SELECT p.*, u.name AS farmer_name, u.contact AS farmer_contact, u.state AS farmer_state
            FROM products p
            JOIN users u ON p.owner_id = u.id
            WHERE p.id = ?
            """,
            (product_id,),
        ).fetchone()
        if not product:
            flash("Product not found.", "error")
            return redirect(url_for("user.browse"))
        reviews = [
            dict(r)
            for r in conn.execute(
                """
                SELECT r.*, u.name AS reviewer_name
                FROM reviews r
                JOIN users u ON r.user_id = u.id
                WHERE r.product_id = ?
                ORDER BY r.id DESC
                """,
                (product_id,),
            ).fetchall()
        ]
    finally:
        conn.close()

    avg_rating = round(sum(r["rating"] for r in reviews) / len(reviews), 1) if reviews else 0
    return render_template(
        "user/product_detail.html",
        product=dict(product),
        reviews=reviews,
        avg_rating=avg_rating,
    )


@user_bp.route("/product/<int:product_id>/review", methods=["POST"])
@login_required(["user"])
def add_review(product_id):
    user = current_user()
    try:
        rating = int(request.form.get("rating", 5))
    except (TypeError, ValueError):
        rating = 0
    comment = request.form.get("comment", "").strip()
    if not comment or rating < 1 or rating > 5:
        flash("Please provide a rating (1-5) and a review comment.", "error")
        return redirect(url_for("user.product_detail", product_id=product_id))

    with db_transaction() as conn:
        conn.execute(
            """
            INSERT INTO reviews (user_id, product_id, rating, comment)
            VALUES (?, ?, ?, ?)
            """,
            (user["id"], product_id, rating, comment),
        )
    flash("Review submitted! Thank you for your feedback.", "success")
    return redirect(url_for("user.product_detail", product_id=product_id))


@user_bp.route("/cart/add/<int:product_id>", methods=["POST"])
@login_required(["user"])
def add_to_cart(product_id):
    try:
        qty = max(1.0, float(request.form.get("quantity", 1) or 1))
    except (TypeError, ValueError):
        flash("Quantity must be a valid number.", "error")
        return redirect(url_for("user.browse"))
    buy_now = request.form.get("buy_now") == "1"

    conn = get_connection()
    try:
        product = conn.execute("SELECT id, stock, name FROM products WHERE id = ?", (product_id,)).fetchone()
    finally:
        conn.close()

    if not product or product["stock"] <= 0:
        flash("Product is currently out of stock.", "error")
        return redirect(url_for("user.browse"))

    cart = {} if buy_now else _get_cart()
    key = str(product_id)
    new_qty = min(float(product["stock"]), (float(cart.get(key, 0)) + qty) if not buy_now else qty)
    cart[key] = new_qty
    _save_cart(cart)

    if buy_now:
        return redirect(url_for("user.checkout"))
    qty_disp = int(qty) if qty.is_integer() else qty
    tot_disp = int(new_qty) if float(new_qty).is_integer() else new_qty
    flash(f"Added {qty_disp} × {product['name']} to your cart (in cart: {tot_disp}).", "success")
    return redirect(request.referrer or url_for("user.browse"))


@user_bp.route("/cart/step/<int:product_id>", methods=["POST"])
@login_required(["user"])
def step_cart(product_id):
    try:
        delta = float(request.form.get("delta", 1) or 1)
    except (TypeError, ValueError):
        flash("Invalid quantity step.", "error")
        return redirect(request.referrer or url_for("user.browse"))
    conn = get_connection()
    try:
        product = conn.execute("SELECT id, stock, name FROM products WHERE id = ?", (product_id,)).fetchone()
    finally:
        conn.close()

    if not product or product["stock"] <= 0:
        flash("Product is out of stock.", "error")
        return redirect(request.referrer or url_for("user.browse"))

    cart = _get_cart()
    key = str(product_id)
    current_qty = float(cart.get(key, 0))
    new_qty = min(float(product["stock"]), current_qty + delta)

    if new_qty <= 0:
        cart.pop(key, None)
        flash(f"Removed {product['name']} from cart.", "success")
    else:
        cart[key] = new_qty
        tot_disp = int(new_qty) if float(new_qty).is_integer() else new_qty
        flash(f"Updated {product['name']} quantity in cart to {tot_disp}.", "success")
    _save_cart(cart)
    return redirect(request.referrer or url_for("user.browse"))


@user_bp.route("/cart", methods=["GET", "POST"])
@login_required(["user"])
def cart():
    cart_dict = _get_cart()
    if request.method == "POST":
        action = request.form.get("action")
        pid = request.form.get("product_id")
        if action == "clear":
            _save_cart({})
            flash("Cart cleared.", "success")
        elif action == "remove" and pid in cart_dict:
            cart_dict.pop(pid, None)
            _save_cart(cart_dict)
            flash("Item removed from cart.", "success")
        elif action in ("inc", "dec") and pid:
            delta = 1.0 if action == "inc" else -1.0
            conn = get_connection()
            try:
                p_row = conn.execute("SELECT stock FROM products WHERE id = ?", (int(pid),)).fetchone()
            finally:
                conn.close()
            max_stock = float(p_row["stock"]) if p_row else 9999.0
            new_qty = min(max_stock, float(cart_dict.get(pid, 1)) + delta)
            if new_qty <= 0:
                cart_dict.pop(pid, None)
            else:
                cart_dict[pid] = new_qty
            _save_cart(cart_dict)
            flash("Cart quantity updated.", "success")
        elif action == "update" and pid:
            try:
                qty = float(request.form.get("quantity", 1) or 1)
            except (TypeError, ValueError):
                flash("Quantity must be a valid number.", "error")
                return redirect(url_for("user.cart"))
            if qty <= 0:
                cart_dict.pop(pid, None)
            elif pid.isdigit():
                conn = get_connection()
                try:
                    p_row = conn.execute("SELECT stock FROM products WHERE id = ?", (int(pid),)).fetchone()
                finally:
                    conn.close()
                max_stock = float(p_row["stock"]) if p_row else qty
                if max_stock <= 0:
                    cart_dict.pop(pid, None)
                else:
                    cart_dict[pid] = min(max_stock, qty)
            _save_cart(cart_dict)
            flash("Cart updated.", "success")
        return redirect(url_for("user.cart"))

    items, subtotal = _load_cart_items(cart_dict)
    return render_template("user/cart.html", items=items, subtotal=subtotal)


def _load_cart_items(cart_dict):
    if not cart_dict:
        return [], 0.0
    ids = [int(k) for k in cart_dict.keys() if k.isdigit()]
    if not ids:
        return [], 0.0
    placeholders = ",".join("?" for _ in ids)
    conn = get_connection()
    try:
        rows = conn.execute(
            f"""
            SELECT p.*, u.name AS farmer_name
            FROM products p
            JOIN users u ON p.owner_id = u.id
            WHERE p.id IN ({placeholders})
            """,
            ids,
        ).fetchall()
    finally:
        conn.close()

    items = []
    subtotal = 0.0
    for r in rows:
        p = dict(r)
        qty = min(float(cart_dict.get(str(p["id"]), 1)), float(p["stock"]))
        if qty <= 0:
            continue
        line_total = round(qty * float(p["price"]), 2)
        subtotal += line_total
        items.append({"product": p, "quantity": qty, "line_total": line_total})
    return items, round(subtotal, 2)


@user_bp.route("/checkout", methods=["GET", "POST"])
@login_required(["user"])
def checkout():
    user = current_user()
    neg_id = request.args.get("negotiation_id") or request.form.get("negotiation_id")
    negotiation = None
    items = []
    total = 0.0

    if neg_id:
        conn = get_connection()
        try:
            row = conn.execute(
                """
                SELECT n.*, p.name AS product_name, p.image_url, p.unit, p.stock, p.owner_id, u.name AS farmer_name
                FROM negotiations n
                JOIN products p ON n.product_id = p.id
                JOIN users u ON n.farmer_id = u.id
                WHERE n.id = ? AND n.buyer_id = ? AND n.status = 'accepted'
                """,
                (neg_id, user["id"]),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            flash("Accepted negotiation not found.", "error")
            return redirect(url_for("user.negotiations"))
        negotiation = dict(row)
        unit_price = negotiation["counter_price"] or negotiation["offered_price"]
        line_total = round(unit_price * negotiation["quantity"], 2)
        items = [
            {
                "product": {
                    "id": negotiation["product_id"],
                    "name": negotiation["product_name"],
                    "price": unit_price,
                    "image_url": negotiation["image_url"],
                    "unit": negotiation["unit"],
                    "stock": negotiation["stock"],
                    "owner_id": negotiation["owner_id"],
                    "farmer_name": negotiation["farmer_name"],
                },
                "quantity": negotiation["quantity"],
                "line_total": line_total,
            }
        ]
        total = line_total
    else:
        items, total = _load_cart_items(_get_cart())

    if request.method == "GET":
        if not items:
            flash("Your cart is empty.", "error")
            return redirect(url_for("user.browse"))
        return render_template("user/checkout.html", items=items, total=total, negotiation=negotiation, user=user)

    # POST: Place Order atomically in SQLite or start Razorpay checkout
    d_name = request.form.get("delivery_name", "").strip()
    d_phone = request.form.get("delivery_phone", "").strip()
    d_addr = request.form.get("delivery_address", "").strip()
    d_dist = request.form.get("delivery_district", "").strip()
    d_state = request.form.get("delivery_state", "").strip()
    d_pin = request.form.get("delivery_pincode", "").strip()
    payment_method = request.form.get("payment_method", "cod")
    if payment_method not in ("cod", "online", "razorpay"):
        payment_method = "cod"

    if not all([d_name, d_phone, d_addr, d_dist, d_state, d_pin]):
        flash("All delivery address fields are required.", "error")
        return render_template("user/checkout.html", items=items, total=total, negotiation=negotiation, user=user), 400

    if not items:
        flash("No items to place order.", "error")
        return redirect(url_for("user.browse"))

    delivery_info = {
        "name": d_name,
        "phone": d_phone,
        "address": d_addr,
        "district": d_dist,
        "state": d_state,
        "pincode": d_pin,
    }

    if payment_method == "razorpay":
        callback_url = url_for("user.razorpay_callback", _external=True)
        rzp_session = create_razorpay_checkout_session(
            amount_inr=total,
            customer_name=d_name,
            customer_email=user["email"],
            customer_contact=d_phone,
            callback_url=callback_url,
        )
        session["pending_rzp_checkout"] = {
            "rzp_order_id": rzp_session["order_id"],
            "reference_id": rzp_session["reference_id"],
            "amount_paise": rzp_session["amount_paise"],
            "total": total,
            "delivery": delivery_info,
            "negotiation_id": negotiation["id"] if negotiation else None,
            "items": [
                {
                    "product_id": i["product"]["id"],
                    "name": i["product"]["name"],
                    "price": float(i["product"]["price"]),
                    "owner_id": i["product"]["owner_id"],
                    "quantity": float(i["quantity"]),
                    "line_total": float(i["line_total"]),
                }
                for i in items
            ],
        }
        session.modified = True
        if rzp_session["mode"] == "live" and rzp_session.get("short_url"):
            return redirect(rzp_session["short_url"])
        return redirect(url_for("user.razorpay_checkout"))

    try:
        _create_orders_atomically(
            user=user,
            items=items,
            delivery_info=delivery_info,
            payment_method=payment_method,
            payment_status="completed" if payment_method == "online" else "pending",
            negotiation_id=negotiation["id"] if negotiation else None,
        )
    except ValueError as err:
        flash(str(err), "error")
        return redirect(url_for("user.cart"))

    if not negotiation:
        _save_cart({})
    flash("Order placed successfully!", "success")
    return redirect(url_for("user.orders"))


def _create_orders_atomically(
    user,
    items,
    delivery_info,
    payment_method,
    payment_status,
    negotiation_id=None,
    rzp_order_id="",
    rzp_payment_id="",
    rzp_signature="",
):
    grouped = {}
    for item in items:
        fid = item["product"]["owner_id"] if "product" in item else item["owner_id"]
        grouped.setdefault(fid, []).append(item)

    created_ids = []
    total_qty = sum(float(i["quantity"]) for i in items)
    with db_transaction() as conn:
        partner_id = select_optimal_delivery_partner(
            conn,
            delivery_info.get("district", ""),
            delivery_info.get("state", ""),
            total_weight_qty=total_qty,
        )

        for farmer_id, group_items in grouped.items():
            group_total = round(sum(float(i["line_total"]) for i in group_items), 2)
            delivery_status = "assigned" if partner_id else "pending"

            cur = conn.execute(
                """
                INSERT INTO orders (
                    user_id, farmer_id, total_price, payment_status, delivery_status,
                    delivery_partner_id, delivery_name, delivery_phone, delivery_address,
                    delivery_district, delivery_state, delivery_pincode, payment_method,
                    razorpay_order_id, razorpay_payment_id, razorpay_signature
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user["id"],
                    farmer_id,
                    group_total,
                    payment_status,
                    delivery_status,
                    partner_id,
                    delivery_info["name"],
                    delivery_info["phone"],
                    delivery_info["address"],
                    delivery_info["district"],
                    delivery_info["state"],
                    delivery_info["pincode"],
                    payment_method,
                    rzp_order_id,
                    rzp_payment_id,
                    rzp_signature,
                ),
            )
            order_id = cur.lastrowid
            created_ids.append(order_id)

            for item in group_items:
                pid = item["product"]["id"] if "product" in item else item["product_id"]
                unit_price = float(item["product"]["price"] if "product" in item else item["price"])
                pname = item["product"]["name"] if "product" in item else item["name"]
                qty = float(item["quantity"])

                p_row = conn.execute("SELECT stock, name, low_stock_threshold FROM products WHERE id = ?", (pid,)).fetchone()
                if not p_row or float(p_row["stock"]) < qty:
                    raise ValueError(f"Insufficient stock for {pname}")

                prev_stock = float(p_row["stock"])
                new_stock = round(prev_stock - qty, 2)
                conn.execute("UPDATE products SET stock = ? WHERE id = ?", (new_stock, pid))
                conn.execute(
                    "INSERT INTO order_items (order_id, product_id, quantity, unit_price) VALUES (?, ?, ?, ?)",
                    (order_id, pid, qty, unit_price),
                )
                conn.execute(
                    """
                    INSERT INTO inventory_logs (product_id, farmer_id, type, quantity, previous_stock, new_stock, order_id, reason)
                    VALUES (?, ?, 'ORDER_PLACED', ?, ?, ?, ?, ?)
                    """,
                    (pid, farmer_id, qty, prev_stock, new_stock, order_id, f"Order #{order_id} ({payment_method.upper()})"),
                )

                if new_stock <= float(p_row["low_stock_threshold"]):
                    conn.execute(
                        "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
                        (farmer_id, f"Low stock alert: {p_row['name']} is down to {new_stock} units."),
                    )

            conn.execute(
                "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
                (farmer_id, f"New order #{order_id} received for ₹{group_total:.2f}."),
            )
            if partner_id:
                conn.execute(
                    "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
                    (partner_id, f"New delivery #{order_id} assigned to you ({delivery_info['district']})."),
                )
            if group_total >= 25000:
                conn.execute(
                    """
                    INSERT INTO fraud_alerts (user_id, type, description, severity)
                    VALUES (?, 'SUSPICIOUS_ORDER', ?, 'medium')
                    """,
                    (user["id"], f"High-value order #{order_id} placed for ₹{group_total:.2f}."),
                )

        if negotiation_id:
            conn.execute("UPDATE negotiations SET status = 'purchased' WHERE id = ?", (negotiation_id,))
    return created_ids


@user_bp.route("/razorpay/checkout")
@login_required(["user"])
def razorpay_checkout():
    pending = session.get("pending_rzp_checkout")
    if not pending:
        flash("No pending Razorpay payment session found.", "error")
        return redirect(url_for("user.checkout"))
    return render_template("user/razorpay_gateway.html", pending=pending, is_live=is_live_razorpay())


@user_bp.route("/razorpay/verify", methods=["POST"])
@login_required(["user"])
def razorpay_verify():
    user = current_user()
    pending = session.get("pending_rzp_checkout")
    if not pending:
        flash("Payment session expired. Please retry checkout.", "error")
        return redirect(url_for("user.checkout"))

    rzp_order_id = request.form.get("razorpay_order_id", "")
    if rzp_order_id != pending["rzp_order_id"]:
        flash("Razorpay order mismatch.", "error")
        return redirect(url_for("user.checkout"))

    if is_live_razorpay():
        rzp_payment_id = request.form.get("razorpay_payment_id", "").strip()
        signature = request.form.get("razorpay_signature", "").strip()
        if not rzp_payment_id or not signature:
            flash("Missing live Razorpay payment ID or signature.", "error")
            return redirect(url_for("user.checkout"))
    else:
        rzp_payment_id = request.form.get("razorpay_payment_id") or f"pay_rzp_{uuid.uuid4().hex[:14]}"
        signature = request.form.get("razorpay_signature") or sign_order_payment(rzp_order_id, rzp_payment_id)

    if not verify_order_signature(rzp_order_id, rzp_payment_id, signature):
        flash("Payment signature verification failed.", "error")
        return redirect(url_for("user.checkout"))

    existing_order_id = pending.get("existing_order_id")
    if existing_order_id:
        with db_transaction() as conn:
            conn.execute(
                """
                UPDATE orders
                SET payment_method = 'razorpay', payment_status = 'completed',
                    razorpay_order_id = ?, razorpay_payment_id = ?, razorpay_signature = ?
                WHERE id = ? AND user_id = ?
                """,
                (rzp_order_id, rzp_payment_id, signature, existing_order_id, user["id"]),
            )
    else:
        try:
            _create_orders_atomically(
                user=user,
                items=pending["items"],
                delivery_info=pending["delivery"],
                payment_method="razorpay",
                payment_status="completed",
                negotiation_id=pending.get("negotiation_id"),
                rzp_order_id=rzp_order_id,
                rzp_payment_id=rzp_payment_id,
                rzp_signature=signature,
            )
        except ValueError as err:
            flash(str(err), "error")
            return redirect(url_for("user.cart"))
        if not pending.get("negotiation_id"):
            _save_cart({})

    session.pop("pending_rzp_checkout", None)
    flash(f"Razorpay payment verified! Payment ID: {rzp_payment_id}", "success")
    return redirect(url_for("user.orders"))


@user_bp.route("/razorpay/callback")
@login_required(["user"])
def razorpay_callback():
    user = current_user()
    pending = session.get("pending_rzp_checkout")
    if not pending:
        flash("Payment session not found.", "error")
        return redirect(url_for("user.orders"))

    payment_id = request.args.get("razorpay_payment_id", "")
    plink_id = request.args.get("razorpay_payment_link_id", "")
    ref_id = request.args.get("razorpay_payment_link_reference_id", "")
    status = request.args.get("razorpay_payment_link_status", "")
    signature = request.args.get("razorpay_signature", "")

    if status != "paid" or not verify_payment_link_signature(plink_id, ref_id, status, payment_id, signature):
        flash("Razorpay payment could not be verified.", "error")
        return redirect(url_for("user.checkout"))

    try:
        _create_orders_atomically(
            user=user,
            items=pending["items"],
            delivery_info=pending["delivery"],
            payment_method="razorpay",
            payment_status="completed",
            negotiation_id=pending.get("negotiation_id"),
            rzp_order_id=plink_id,
            rzp_payment_id=payment_id,
            rzp_signature=signature,
        )
    except ValueError as err:
        flash(str(err), "error")
        return redirect(url_for("user.cart"))

    if not pending.get("negotiation_id"):
        _save_cart({})
    session.pop("pending_rzp_checkout", None)
    flash(f"Razorpay payment confirmed! Payment ID: {payment_id}", "success")
    return redirect(url_for("user.orders"))


@user_bp.route("/orders/<int:order_id>/pay-razorpay", methods=["POST"])
@login_required(["user"])
def pay_order_razorpay(order_id):
    user = current_user()
    conn = get_connection()
    try:
        order = conn.execute(
            "SELECT * FROM orders WHERE id = ? AND user_id = ? AND payment_status = 'pending' AND delivery_status != 'cancelled'",
            (order_id, user["id"]),
        ).fetchone()
    finally:
        conn.close()

    if not order:
        flash("Unpaid active order not found.", "error")
        return redirect(url_for("user.orders"))

    rzp_session = create_razorpay_checkout_session(
        amount_inr=order["total_price"],
        customer_name=order["delivery_name"],
        customer_email=user["email"],
        customer_contact=order["delivery_phone"],
        callback_url=url_for("user.razorpay_callback", _external=True),
    )
    session["pending_rzp_checkout"] = {
        "existing_order_id": order["id"],
        "rzp_order_id": rzp_session["order_id"],
        "reference_id": rzp_session["reference_id"],
        "amount_paise": rzp_session["amount_paise"],
        "total": float(order["total_price"]),
    }
    session.modified = True
    if rzp_session["mode"] == "live" and rzp_session.get("short_url"):
        return redirect(rzp_session["short_url"])
    return redirect(url_for("user.razorpay_checkout"))


@user_bp.route("/orders")
@login_required(["user"])
def orders():
    user = current_user()
    order_list = fetch_orders_enriched("WHERE o.user_id = ?", (user["id"],))
    return render_template("user/orders.html", orders=order_list)


@user_bp.route("/orders/<int:order_id>/cancel", methods=["POST"])
@login_required(["user"])
def cancel_order(order_id):
    user = current_user()
    with db_transaction() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, user["id"])).fetchone()
        if not order:
            flash("Order not found.", "error")
            return redirect(url_for("user.orders"))
        if order["delivery_status"] in ("delivered", "in_transit", "picked", "cancelled"):
            flash(f"Cannot cancel order in '{order['delivery_status']}' state.", "error")
            return redirect(url_for("user.orders"))

        items = conn.execute("SELECT * FROM order_items WHERE order_id = ?", (order_id,)).fetchall()
        for item in items:
            p = conn.execute("SELECT stock FROM products WHERE id = ?", (item["product_id"],)).fetchone()
            if p:
                prev_stock = float(p["stock"])
                new_stock = round(prev_stock + float(item["quantity"]), 2)
                conn.execute("UPDATE products SET stock = ? WHERE id = ?", (new_stock, item["product_id"]))
                conn.execute(
                    """
                    INSERT INTO inventory_logs (product_id, farmer_id, type, quantity, previous_stock, new_stock, order_id, reason)
                    VALUES (?, ?, 'ORDER_CANCELLED', ?, ?, ?, ?, ?)
                    """,
                    (item["product_id"], order["farmer_id"], item["quantity"], prev_stock, new_stock, order_id, f"Order #{order_id} cancelled by buyer"),
                )

        refund_status = "requested" if order["payment_status"] == "completed" else "none"
        conn.execute(
            "UPDATE orders SET delivery_status = 'cancelled', refund_status = ? WHERE id = ?",
            (refund_status, order_id),
        )
    flash("Order cancelled and stock restored.", "success")
    return redirect(url_for("user.orders"))


@user_bp.route("/negotiations")
@login_required(["user"])
def negotiations():
    user = current_user()
    conn = get_connection()
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT n.*, p.name AS product_name, p.image_url, p.unit, p.stock, f.name AS farmer_name
                FROM negotiations n
                JOIN products p ON n.product_id = p.id
                JOIN users f ON n.farmer_id = f.id
                WHERE n.buyer_id = ?
                ORDER BY n.id DESC
                """,
                (user["id"],),
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("user/negotiations.html", negotiations=rows)


@user_bp.route("/negotiations/create/<int:product_id>", methods=["POST"])
@login_required(["user"])
def create_negotiation(product_id):
    user = current_user()
    try:
        qty = float(request.form.get("quantity", 1) or 1)
        offered = float(request.form.get("offered_price", 0) or 0)
    except (TypeError, ValueError):
        flash("Quantity and offer price must be valid numbers.", "error")
        return redirect(url_for("user.product_detail", product_id=product_id))

    conn = get_connection()
    try:
        product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    finally:
        conn.close()

    if not product:
        flash("Product not found.", "error")
        return redirect(url_for("user.browse"))
    if offered <= 0 or offered >= float(product["price"]):
        flash(f"Offer price must be greater than 0 and below ₹{product['price']}.", "error")
        return redirect(url_for("user.product_detail", product_id=product_id))
    if qty <= 0 or qty > float(product["stock"]):
        flash("Quantity must be within available stock.", "error")
        return redirect(url_for("user.product_detail", product_id=product_id))

    with db_transaction() as conn:
        existing = conn.execute(
            "SELECT id FROM negotiations WHERE buyer_id = ? AND product_id = ? AND status IN ('pending', 'countered', 'accepted')",
            (user["id"], product_id),
        ).fetchone()
        if existing:
            flash("You already have an active negotiation for this product.", "error")
            return redirect(url_for("user.negotiations"))

        conn.execute(
            """
            INSERT INTO negotiations (buyer_id, farmer_id, product_id, quantity, original_price, offered_price, status)
            VALUES (?, ?, ?, ?, ?, ?, 'pending')
            """,
            (user["id"], product["owner_id"], product_id, qty, product["price"], offered),
        )
        conn.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
            (product["owner_id"], f"New price bargain offer of ₹{offered} on {product['name']}."),
        )
    flash("Bargain offer sent to the farmer!", "success")
    return redirect(url_for("user.negotiations"))


@user_bp.route("/negotiations/<int:neg_id>/respond", methods=["POST"])
@login_required(["user"])
def respond_negotiation(neg_id):
    user = current_user()
    decision = request.form.get("decision")
    if decision not in ("accepted", "declined"):
        flash("Invalid action.", "error")
        return redirect(url_for("user.negotiations"))

    with db_transaction() as conn:
        neg = conn.execute("SELECT * FROM negotiations WHERE id = ? AND buyer_id = ?", (neg_id, user["id"])).fetchone()
        if not neg:
            flash("Negotiation not found.", "error")
            return redirect(url_for("user.negotiations"))
        if decision == "accepted" and neg["status"] != "countered":
            flash("Only countered offers can be accepted by the buyer.", "error")
            return redirect(url_for("user.negotiations"))
        if decision == "declined" and neg["status"] not in ("pending", "countered"):
            flash(f"Cannot decline negotiation in '{neg['status']}' state.", "error")
            return redirect(url_for("user.negotiations"))
        conn.execute("UPDATE negotiations SET status = ? WHERE id = ?", (decision, neg_id))
    flash(f"Negotiation {decision}.", "success")
    return redirect(url_for("user.negotiations"))
