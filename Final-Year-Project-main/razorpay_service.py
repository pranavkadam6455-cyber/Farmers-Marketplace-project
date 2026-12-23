import base64
import hashlib
import hmac
import json
import urllib.request
import uuid
from config import Config


def is_live_razorpay() -> bool:
    return bool(Config.RAZORPAY_KEY_ID and Config.RAZORPAY_KEY_SECRET)


def _get_secret() -> str:
    return Config.RAZORPAY_KEY_SECRET or Config.RAZORPAY_SANDBOX_SECRET


def create_razorpay_checkout_session(
    amount_inr: float,
    customer_name: str,
    customer_email: str,
    customer_contact: str,
    callback_url: str,
):
    amount_paise = max(100, int(round(float(amount_inr) * 100)))
    reference_id = f"fmp_ref_{uuid.uuid4().hex[:12]}"

    if is_live_razorpay():
        payload = {
            "amount": amount_paise,
            "currency": "INR",
            "accept_partial": False,
            "reference_id": reference_id,
            "description": "Farmers Market Place Produce Order",
            "customer": {
                "name": customer_name,
                "email": customer_email,
                "contact": customer_contact,
            },
            "notify": {"sms": False, "email": False},
            "callback_url": callback_url,
            "callback_method": "get",
        }
        token = base64.b64encode(
            f"{Config.RAZORPAY_KEY_ID}:{Config.RAZORPAY_KEY_SECRET}".encode("utf-8")
        ).decode("ascii")
        req = urllib.request.Request(
            "https://api.razorpay.com/v1/payment_links",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Basic {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return {
            "mode": "live",
            "order_id": data.get("id", reference_id),
            "reference_id": reference_id,
            "amount_paise": amount_paise,
            "short_url": data["short_url"],
        }

    # Sandbox / Local Zero-JS Razorpay Gateway
    order_id = f"order_rzp_{uuid.uuid4().hex[:14]}"
    return {
        "mode": "sandbox",
        "order_id": order_id,
        "reference_id": reference_id,
        "amount_paise": amount_paise,
        "short_url": "",
    }


def sign_order_payment(razorpay_order_id: str, razorpay_payment_id: str) -> str:
    secret = _get_secret().encode("utf-8")
    msg = f"{razorpay_order_id}|{razorpay_payment_id}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def verify_order_signature(razorpay_order_id: str, razorpay_payment_id: str, signature: str) -> bool:
    expected = sign_order_payment(razorpay_order_id, razorpay_payment_id)
    return hmac.compare_digest(expected, signature or "")


def verify_payment_link_signature(
    payment_link_id: str,
    payment_link_reference_id: str,
    payment_link_status: str,
    razorpay_payment_id: str,
    signature: str,
) -> bool:
    secret = _get_secret().encode("utf-8")
    msg = f"{payment_link_id}|{payment_link_reference_id}|{payment_link_status}|{razorpay_payment_id}".encode("utf-8")
    expected = hmac.new(secret, msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")
