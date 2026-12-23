from functools import wraps
from flask import session, redirect, url_for, flash
from db import get_connection

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}


def allowed_image_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    conn = get_connection()
    try:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        return dict(user) if user else None
    finally:
        conn.close()


def login_required(roles=None):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                flash("Please log in to continue.", "error")
                return redirect(url_for("auth.login"))
            if roles and user["role"] not in roles:
                flash("You do not have permission to access that section.", "error")
                return redirect(url_for("auth.role_home"))
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def fetch_orders_enriched(where_clause="", params=()):
    conn = get_connection()
    try:
        sql = f"""
            SELECT o.*,
                   u.name AS buyer_name, u.email AS buyer_email, u.contact AS buyer_contact,
                   f.name AS farmer_name, f.email AS farmer_email, f.contact AS farmer_contact,
                   d.name AS delivery_partner_name, d.contact AS delivery_partner_contact, d.vehicle_type AS delivery_vehicle
            FROM orders o
            JOIN users u ON o.user_id = u.id
            JOIN users f ON o.farmer_id = f.id
            LEFT JOIN users d ON o.delivery_partner_id = d.id
            {where_clause}
            ORDER BY o.created_at DESC, o.id DESC
        """
        orders = [dict(r) for r in conn.execute(sql, params).fetchall()]
        if not orders:
            return []

        order_ids = [o["id"] for o in orders]
        placeholders = ",".join("?" for _ in order_ids)
        items_sql = f"""
            SELECT oi.*, p.name AS product_name, p.category, p.image_url, p.unit
            FROM order_items oi
            JOIN products p ON oi.product_id = p.id
            WHERE oi.order_id IN ({placeholders})
        """
        items_by_order = {}
        for row in conn.execute(items_sql, order_ids).fetchall():
            item = dict(row)
            items_by_order.setdefault(item["order_id"], []).append(item)

        for o in orders:
            o["items"] = items_by_order.get(o["id"], [])
        return orders
    finally:
        conn.close()


def query_marketplace_products(args, per_page=24):
    q = args.get("q", "").strip()
    category = args.get("category", "").strip()
    organic_only = args.get("organic", "") == "1"
    try:
        page = max(1, int(args.get("page", 1) or 1))
    except (TypeError, ValueError):
        page = 1

    where_sql = " WHERE 1=1"
    params = []
    if q:
        where_sql += " AND (LOWER(p.name) LIKE ? OR LOWER(p.description) LIKE ?)"
        like_q = f"%{q.lower()}%"
        params.extend([like_q, like_q])
    if category:
        where_sql += " AND p.category = ?"
        params.append(category)
    if organic_only:
        where_sql += " AND p.is_organic = 1"

    conn = get_connection()
    try:
        total_count = conn.execute(f"SELECT COUNT(*) AS c FROM products p {where_sql}", params).fetchone()["c"]
        total_pages = max(1, (total_count + per_page - 1) // per_page)
        page = min(page, total_pages)
        offset = (page - 1) * per_page

        sql = f"""
            SELECT p.*, u.name AS farmer_name, u.district AS farmer_district, u.state AS farmer_state
            FROM products p
            JOIN users u ON p.owner_id = u.id
            {where_sql}
            ORDER BY p.id ASC
            LIMIT ? OFFSET ?
        """
        products = [dict(r) for r in conn.execute(sql, params + [per_page, offset]).fetchall()]
    finally:
        conn.close()

    return {
        "products": products,
        "q": q,
        "category": category,
        "organic_only": organic_only,
        "page": page,
        "total_pages": total_pages,
        "total_count": total_count,
    }
