from flask import Blueprint, render_template, request, redirect, url_for, flash
from db import db_transaction
from routes.helpers import current_user, login_required, fetch_orders_enriched

delivery_bp = Blueprint("delivery", __name__, url_prefix="/delivery")


@delivery_bp.route("/dashboard")
@login_required(["delivery"])
def dashboard():
    user = current_user()
    orders = fetch_orders_enriched("WHERE o.delivery_partner_id = ?", (user["id"],))
    active = [o for o in orders if o["delivery_status"] not in ("delivered", "cancelled")]
    completed = [o for o in orders if o["delivery_status"] == "delivered"]
    return render_template(
        "delivery/dashboard.html",
        active_orders=active[:5],
        active_count=len(active),
        completed_count=len(completed),
        estimated_earnings=len(completed) * 50,
    )


@delivery_bp.route("/toggle-availability", methods=["POST"])
@login_required(["delivery"])
def toggle_availability():
    user = current_user()
    new_state = 0 if user["is_available"] else 1
    with db_transaction() as conn:
        conn.execute("UPDATE users SET is_available = ? WHERE id = ?", (new_state, user["id"]))
    flash("Availability updated.", "success")
    return redirect(url_for("delivery.dashboard"))


@delivery_bp.route("/deliveries")
@login_required(["delivery"])
def deliveries():
    user = current_user()
    orders = fetch_orders_enriched(
        "WHERE o.delivery_partner_id = ? AND o.delivery_status NOT IN ('delivered', 'cancelled')",
        (user["id"],),
    )
    return render_template("delivery/deliveries.html", orders=orders)


@delivery_bp.route("/deliveries/<int:order_id>/status", methods=["POST"])
@login_required(["delivery"])
def update_status(order_id):
    user = current_user()
    next_status = request.form.get("delivery_status", "")
    if next_status not in ("picked", "in_transit", "delivered"):
        flash("Invalid delivery status transition.", "error")
        return redirect(url_for("delivery.deliveries"))

    with db_transaction() as conn:
        order = conn.execute(
            "SELECT * FROM orders WHERE id = ? AND delivery_partner_id = ?",
            (order_id, user["id"]),
        ).fetchone()
        if not order:
            flash("Assigned delivery not found.", "error")
            return redirect(url_for("delivery.deliveries"))

        if next_status == "delivered":
            conn.execute(
                "UPDATE orders SET delivery_status = 'delivered', payment_status = 'completed' WHERE id = ?",
                (order_id,),
            )
            conn.execute(
                "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
                (order["user_id"], f"Your order #{order_id} has been delivered!"),
            )
        else:
            conn.execute("UPDATE orders SET delivery_status = ? WHERE id = ?", (next_status, order_id))
    flash(f"Order #{order_id} updated to {next_status.replace('_', ' ')}.", "success")
    return redirect(url_for("delivery.deliveries"))


@delivery_bp.route("/completed")
@login_required(["delivery"])
def completed():
    user = current_user()
    orders = fetch_orders_enriched(
        "WHERE o.delivery_partner_id = ? AND o.delivery_status = 'delivered'",
        (user["id"],),
    )
    return render_template("delivery/completed.html", orders=orders)
