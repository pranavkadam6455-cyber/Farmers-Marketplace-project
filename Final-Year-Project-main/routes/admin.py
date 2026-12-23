import csv
import io
from flask import Blueprint, render_template, request, redirect, url_for, flash, Response
from werkzeug.security import generate_password_hash
from db import get_connection, db_transaction
from r_engine import run_analytics_pipeline
from routes.helpers import current_user, login_required, fetch_orders_enriched

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


@admin_bp.route("/dashboard")
@login_required(["admin"])
def dashboard():
    conn = get_connection()
    try:
        user_counts = conn.execute("SELECT role, COUNT(*) AS c FROM users GROUP BY role").fetchall()
        pending_approvals = conn.execute(
            "SELECT COUNT(*) AS c FROM users WHERE role IN ('farmer', 'delivery') AND is_approved = 0"
        ).fetchone()["c"]
        product_count = conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"]
        active_alerts = conn.execute("SELECT COUNT(*) AS c FROM fraud_alerts WHERE status = 'active'").fetchone()["c"]
    finally:
        conn.close()

    orders = fetch_orders_enriched()
    total_revenue = sum(o["total_price"] for o in orders if o["delivery_status"] != "cancelled")
    role_map = {r["role"]: r["c"] for r in user_counts}

    return render_template(
        "admin/dashboard.html",
        role_map=role_map,
        pending_approvals=pending_approvals,
        product_count=product_count,
        total_orders=len(orders),
        total_revenue=total_revenue,
        active_alerts=active_alerts,
        recent_orders=orders[:6],
    )


@admin_bp.route("/profile", methods=["GET", "POST"])
@login_required(["admin"])
def profile():
    user = current_user()
    if request.method == "GET":
        return render_template("admin/profile.html", admin_user=user)

    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    contact = request.form.get("contact", "").strip()
    address = request.form.get("address", "").strip()
    district = request.form.get("district", "").strip()
    state = request.form.get("state", "").strip()
    pincode = request.form.get("pincode", "").strip()
    new_password = request.form.get("new_password", "")

    if not name or not email or not contact:
        flash("Name, email, and contact are required.", "error")
        return render_template("admin/profile.html", admin_user=user), 400

    if new_password and len(new_password) < 8:
        flash("New password must be at least 8 characters long.", "error")
        return render_template("admin/profile.html", admin_user=user), 400

    with db_transaction() as conn:
        dup = conn.execute("SELECT id FROM users WHERE LOWER(email) = ? AND id != ?", (email, user["id"])).fetchone()
        if dup:
            flash("Another account already uses that email.", "error")
            return render_template("admin/profile.html", admin_user=user), 400

        if new_password:
            conn.execute(
                """
                UPDATE users
                SET name = ?, email = ?, contact = ?, address = ?, district = ?, state = ?, pincode = ?, password_hash = ?
                WHERE id = ?
                """,
                (name, email, contact, address, district, state, pincode, generate_password_hash(new_password), user["id"]),
            )
        else:
            conn.execute(
                """
                UPDATE users
                SET name = ?, email = ?, contact = ?, address = ?, district = ?, state = ?, pincode = ?
                WHERE id = ?
                """,
                (name, email, contact, address, district, state, pincode, user["id"]),
            )

    flash("Admin profile updated successfully!", "success")
    return redirect(url_for("admin.profile"))


@admin_bp.route("/manage-farmers")
@login_required(["admin"])
def manage_farmers():
    conn = get_connection()
    try:
        accounts = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM users WHERE role IN ('farmer', 'delivery') ORDER BY is_approved ASC, id DESC"
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("admin/manage_farmers.html", accounts=accounts)


@admin_bp.route("/approve-user/<int:user_id>", methods=["POST"])
@login_required(["admin"])
def approve_user(user_id):
    approved = 1 if request.form.get("approved") == "1" else 0
    with db_transaction() as conn:
        conn.execute(
            "UPDATE users SET is_approved = ?, is_email_verified = 1 WHERE id = ?",
            (approved, user_id),
        )
    flash("Account approval status updated.", "success")
    return redirect(url_for("admin.manage_farmers"))


@admin_bp.route("/products")
@login_required(["admin"])
def products():
    conn = get_connection()
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT p.*, u.name AS farmer_name
                FROM products p
                JOIN users u ON p.owner_id = u.id
                ORDER BY p.id DESC
                """
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("admin/products.html", products=rows)


@admin_bp.route("/manage-deliveries")
@login_required(["admin"])
def manage_deliveries():
    orders = fetch_orders_enriched("WHERE o.delivery_status != 'cancelled'")
    conn = get_connection()
    try:
        partners = [
            dict(r)
            for r in conn.execute(
                "SELECT id, name, contact, vehicle_type, is_available FROM users WHERE role = 'delivery' AND is_approved = 1"
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("admin/manage_deliveries.html", orders=orders, partners=partners)


@admin_bp.route("/assign-delivery/<int:order_id>", methods=["POST"])
@login_required(["admin"])
def assign_delivery(order_id):
    raw_partner = request.form.get("partner_id", "").strip()
    try:
        partner_id = int(raw_partner)
    except (TypeError, ValueError):
        flash("Please choose a valid delivery partner.", "error")
        return redirect(url_for("admin.manage_deliveries"))

    with db_transaction() as conn:
        order = conn.execute("SELECT id, delivery_status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not order:
            flash("Order not found.", "error")
            return redirect(url_for("admin.manage_deliveries"))
        if order["delivery_status"] in ("delivered", "cancelled"):
            flash(f"Cannot reassign order in '{order['delivery_status']}' state.", "error")
            return redirect(url_for("admin.manage_deliveries"))
        partner = conn.execute(
            "SELECT id FROM users WHERE id = ? AND role = 'delivery' AND is_approved = 1",
            (partner_id,),
        ).fetchone()
        if not partner:
            flash("Selected delivery partner is not approved or does not exist.", "error")
            return redirect(url_for("admin.manage_deliveries"))
        conn.execute(
            "UPDATE orders SET delivery_partner_id = ?, delivery_status = 'assigned' WHERE id = ?",
            (partner_id, order_id),
        )
        conn.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
            (partner_id, f"Admin assigned order #{order_id} to you."),
        )
    flash(f"Order #{order_id} assigned to delivery partner.", "success")
    return redirect(url_for("admin.manage_deliveries"))


@admin_bp.route("/analytics")
@login_required(["admin"])
def analytics():
    tab = request.args.get("tab", "sales")
    conn = get_connection()
    try:
        products = [dict(r) for r in conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()]
        alerts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT f.*, u.name AS user_name, u.email AS user_email
                FROM fraud_alerts f
                LEFT JOIN users u ON f.user_id = u.id
                ORDER BY f.id DESC
                """
            ).fetchall()
        ]
    finally:
        conn.close()

    orders = fetch_orders_enriched()
    report = run_analytics_pipeline(products, orders)

    active_orders = [o for o in orders if o["delivery_status"] != "cancelled"]
    total_sales = sum(o["total_price"] for o in active_orders)
    completed_orders = sum(1 for o in orders if o["delivery_status"] == "delivered")
    avg_order_val = round(total_sales / len(active_orders), 2) if active_orders else 0

    return render_template(
        "admin/analytics.html",
        tab=tab,
        orders=orders,
        alerts=alerts,
        report=report,
        total_sales=total_sales,
        completed_orders=completed_orders,
        avg_order_val=avg_order_val,
    )


@admin_bp.route("/analytics/resolve-alert/<int:alert_id>", methods=["POST"])
@login_required(["admin"])
def resolve_alert(alert_id):
    with db_transaction() as conn:
        conn.execute("UPDATE fraud_alerts SET status = 'resolved' WHERE id = ?", (alert_id,))
    flash("Security alert marked as resolved.", "success")
    return redirect(url_for("admin.analytics", tab="security"))


@admin_bp.route("/analytics/export/<fmt>")
@login_required(["admin"])
def export_intelligence(fmt):
    conn = get_connection()
    try:
        products = [dict(r) for r in conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()]
    finally:
        conn.close()
    orders = fetch_orders_enriched()
    report = run_analytics_pipeline(products, orders)
    intel = report["intelligence"]

    buf = io.StringIO()
    if fmt == "orders.csv":
        writer = csv.writer(buf)
        writer.writerow(["Order ID", "Customer", "Farmer", "Total Price", "Payment Method", "Payment Status", "Delivery Status", "Created At"])
        for o in orders:
            writer.writerow([o["id"], o["buyer_name"], o["farmer_name"], o["total_price"], o["payment_method"], o["payment_status"], o["delivery_status"], o["created_at"]])
        return Response(
            buf.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=FarmersMarketPlace_Orders_Report.csv"},
        )

    delimiter = "\t" if fmt == "intelligence.xls" else ","
    writer = csv.writer(buf, delimiter=delimiter)
    writer.writerow(["Product Name", "Category", "Current Stock", "Unit", "Units Sold", "Predicted Demand", "Recommendation", "Recommended Qty"])
    for item in intel:
        writer.writerow([item["name"], item["category"], item["stock"], item["unit"], item["units_sold"], item["predicted_demand"], item["recommendation"], item["rec_qty"]])

    mimetype = "application/vnd.ms-excel" if fmt == "intelligence.xls" else "text/csv"
    filename = "FarmersMarketPlace_Intelligence.xls" if fmt == "intelligence.xls" else "FarmersMarketPlace_Intelligence.csv"
    return Response(
        buf.getvalue(),
        mimetype=mimetype,
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
