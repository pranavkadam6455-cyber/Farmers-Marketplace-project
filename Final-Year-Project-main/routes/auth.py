from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash
from db import get_connection, db_transaction
from routes.helpers import current_user, query_marketplace_products

auth_bp = Blueprint("auth", __name__)


def _dashboard_for_role(role: str) -> str:
    return {
        "admin": "admin.dashboard",
        "farmer": "farmer.dashboard",
        "delivery": "delivery.dashboard",
        "user": "user.dashboard",
    }.get(role, "auth.home")


@auth_bp.route("/")
def home():
    conn = get_connection()
    try:
        featured = [
            dict(r)
            for r in conn.execute(
                """
                SELECT p.*, u.name AS farmer_name
                FROM products p
                JOIN users u ON p.owner_id = u.id
                WHERE p.stock > 0
                ORDER BY p.id DESC
                LIMIT 8
                """
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("home.html", featured=featured)


@auth_bp.route("/marketplace")
def marketplace():
    data = query_marketplace_products(request.args)
    return render_template("user/browse.html", **data)


@auth_bp.route("/about")
def about():
    return render_template("about.html")


@auth_bp.route("/how-to-use")
def how_to_use():
    return render_template("how_to_use.html")


@auth_bp.route("/dashboard")
def role_home():
    user = current_user()
    if not user:
        return redirect(url_for("auth.login"))
    return redirect(url_for(_dashboard_for_role(user["role"])))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if current_user():
            return redirect(url_for("auth.role_home"))
        return render_template("auth/login.html")

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    role = request.form.get("role", "user").strip()

    if not email or not password or not role:
        flash("Please fill in email, password, and role.", "error")
        return render_template("auth/login.html", email=email, role=role), 400

    conn = get_connection()
    try:
        user = conn.execute("SELECT * FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
    finally:
        conn.close()

    if not user:
        flash("No account found with that email.", "error")
        return render_template("auth/login.html", email=email, role=role), 404

    if user["role"] != role:
        with db_transaction() as conn:
            conn.execute(
                """
                INSERT INTO fraud_alerts (user_id, type, description, severity)
                VALUES (?, 'LOGIN_ANOMALY', ?, 'high')
                """,
                (user["id"], f"Role mismatch on login: requested '{role}', actual '{user['role']}'."),
            )
        flash("Invalid role selected for this account.", "error")
        return render_template("auth/login.html", email=email, role=role), 403

    if not check_password_hash(user["password_hash"], password):
        with db_transaction() as conn:
            conn.execute(
                """
                INSERT INTO fraud_alerts (user_id, type, description, severity)
                VALUES (?, 'LOGIN_ANOMALY', ?, 'medium')
                """,
                (user["id"], f"Failed password login attempt for {email} ({role})."),
            )
        flash("Invalid credentials.", "error")
        return render_template("auth/login.html", email=email, role=role), 401

    if user["role"] in ("farmer", "delivery") and not user["is_approved"]:
        flash("Your account is pending Admin approval. Please check back later.", "error")
        return render_template("auth/login.html", email=email, role=role), 403

    session.clear()
    session["user_id"] = user["id"]
    session["role"] = user["role"]
    flash(f"Welcome back, {user['name']}!", "success")
    return redirect(url_for(_dashboard_for_role(user["role"])))


@auth_bp.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "GET":
        return render_template("auth/signup.html")

    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    contact = request.form.get("contact", "").strip()
    password = request.form.get("password", "")
    role = request.form.get("role", "user").strip()
    address = request.form.get("address", "").strip()
    district = request.form.get("district", "").strip()
    state = request.form.get("state", "").strip()
    pincode = request.form.get("pincode", "").strip()
    vehicle_type = request.form.get("vehicle_type", "bike").strip()

    if role not in ("user", "farmer", "delivery"):
        role = "user"

    if not name or not email or not contact or not password:
        flash("All required fields must be filled.", "error")
        return render_template("auth/signup.html"), 400

    if len(password) < 8:
        flash("Password must be at least 8 characters long.", "error")
        return render_template("auth/signup.html"), 400

    is_approved = 1 if role == "user" else 0

    try:
        with db_transaction() as conn:
            existing = conn.execute("SELECT id FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
            if existing:
                conn.execute(
                    """
                    INSERT INTO fraud_alerts (user_id, type, description, severity)
                    VALUES (?, 'DUPLICATE_ACCOUNT', ?, 'low')
                    """,
                    (existing["id"], f"Duplicate signup attempt detected for {email}."),
                )
                flash("An account with this email already exists.", "error")
                return render_template("auth/signup.html"), 400

            conn.execute(
                """
                INSERT INTO users (
                    name, email, contact, address, district, state, pincode,
                    password_hash, role, is_approved, is_email_verified, vehicle_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    name,
                    email,
                    contact,
                    address if role != "delivery" else "",
                    district if role != "delivery" else "",
                    state if role != "delivery" else "",
                    pincode if role != "delivery" else "",
                    generate_password_hash(password),
                    role,
                    is_approved,
                    vehicle_type if role == "delivery" else "bike",
                ),
            )
    except Exception as exc:
        flash(f"Could not create account: {exc}", "error")
        return render_template("auth/signup.html"), 500

    if role in ("farmer", "delivery"):
        flash("Registration successful! Please wait for Admin approval before logging in.", "success")
    else:
        flash("Account created successfully! You can log in now.", "success")
    return redirect(url_for("auth.login"))


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "GET":
        return render_template("auth/forgot_password.html")

    email = request.form.get("email", "").strip().lower()
    new_password = request.form.get("new_password", "")
    if not email or len(new_password) < 8:
        flash("Provide a valid email and a new password (min 8 characters).", "error")
        return render_template("auth/forgot_password.html"), 400

    with db_transaction() as conn:
        user = conn.execute("SELECT id FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
        if not user:
            flash("No account found with that email.", "error")
            return render_template("auth/forgot_password.html"), 404
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (generate_password_hash(new_password), user["id"]),
        )
    flash("Password updated successfully. Please log in.", "success")
    return redirect(url_for("auth.login"))


@auth_bp.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("auth.home"))
