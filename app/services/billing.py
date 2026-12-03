"""Paddle Billing: webhook verification, subscription state and customer portal."""
import hashlib, hmac, time
from datetime import datetime, timedelta
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..config import settings
from ..models import BillingEvent, User
from ..security import sign, unsign


def verify_signature(body: bytes, header: str, secret: str, tolerance: int = 300) -> bool:
    if not secret or not header:
        return False
    ts, sigs = "", []
    for part in header.split(";"):
        k, _, v = part.partition("=")
        if k == "ts":
            ts = v
        elif k == "h1":
            sigs.append(v)
    if not ts.isdigit() or abs(time.time() - int(ts)) > tolerance:
        return False
    expected = hmac.new(secret.encode(), ts.encode() + b":" + body, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected.encode(), s.encode()) for s in sigs)


def checkout_ref(user: User) -> str:
    """Signed user reference passed through checkout, so a buyer cannot assign a purchase to someone else."""
    return sign({"uid": user.id}, "checkout")


def price_plan(price_id: str) -> str | None:
    mapping = {settings.PADDLE_PRICE_PRO: "pro", settings.PADDLE_PRICE_PREMIUM: "premium"}
    mapping.pop("", None)
    return mapping.get(price_id)


def _date(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None) if value else None


def handle_event(db: Session, event: dict) -> str:
    event_id, kind = event.get("event_id"), event.get("event_type", "")
    if not event_id:
        return "ignored"
    if db.get(BillingEvent, event_id):
        return "duplicate"
    db.add(BillingEvent(event_id=event_id, event_type=kind[:80]))
    data = event.get("data") or {}
    result = "ignored"
    if kind.startswith("subscription."):
        sub_id = data.get("id", "")
        user = db.scalar(select(User).where(User.paddle_subscription_id == sub_id)) if sub_id else None
        if not user:
            ref = unsign((data.get("custom_data") or {}).get("ref", ""), "checkout", 60 * 60 * 24 * 3650)
            user = db.get(User, ref["uid"]) if ref else None
        occurred = event.get("occurred_at", "")
        if user and occurred >= user.billing_event_at:  # ignore out-of-order deliveries
            status = data.get("status")
            plan = next((p for i in data.get("items", [])
                         if (p := price_plan((i.get("price") or {}).get("id", "")))), None)
            current = user.paddle_subscription_id
            if status in ("active", "trialing", "past_due") and plan:
                end = _date((data.get("current_billing_period") or {}).get("ends_at"))
                user.plan, user.plan_expires = plan, end + timedelta(days=3) if end else None
                user.paddle_subscription_id = sub_id
                user.paddle_customer_id = data.get("customer_id", "")
                user.billing_event_at = occurred
                result = "updated"
            elif status in ("canceled", "paused") and current == sub_id:
                user.plan, user.plan_expires = "free", None
                user.billing_event_at = occurred
                result = "updated"
    db.commit()
    return result


def portal_url(user: User) -> str | None:
    if not (settings.PADDLE_API_KEY and user.paddle_customer_id):
        return None
    base = "https://api.paddle.com" if settings.PADDLE_ENV == "production" else "https://sandbox-api.paddle.com"
    try:
        r = httpx.post(f"{base}/customers/{user.paddle_customer_id}/portal-sessions",
                       headers={"Authorization": f"Bearer {settings.PADDLE_API_KEY}"}, json={}, timeout=20)
        r.raise_for_status()
        return r.json()["data"]["urls"]["general"]["overview"]
    except (httpx.HTTPError, KeyError, ValueError):
        return None
