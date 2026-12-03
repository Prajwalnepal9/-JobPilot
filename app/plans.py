from datetime import timedelta
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from .models import Usage, User, now

PLANS = {
    "free": {"name": "Free", "price": 0, "letters": 5, "analyses": 10, "reviews": 2, "sends": 5,
             "daily": 2, "automation": False},
    "pro": {"name": "Pro", "price": 12, "letters": 150, "analyses": 300, "reviews": 20, "sends": 150,
            "daily": 10, "automation": True},
    "premium": {"name": "Premium", "price": 29, "letters": 500, "analyses": 1000, "reviews": 60, "sends": 500,
                "daily": 25, "automation": True},
}


def plan_key(user: User) -> str:
    if user.plan != "free" and user.plan_expires and user.plan_expires < now():
        return "free"
    return user.plan if user.plan in PLANS else "free"


def limits(user: User) -> dict:
    return PLANS[plan_key(user)]


def used(db: Session, user: User, kind: str, days: int = 30) -> int:
    since = now() - timedelta(days=days)
    return db.scalar(select(func.count(Usage.id)).where(
        Usage.user_id == user.id, Usage.kind == kind, Usage.created_at >= since)) or 0


class QuotaError(Exception):
    pass


def require_quota(db: Session, user: User, kind: str) -> None:
    allowed = limits(user)[kind]
    if used(db, user, kind) >= allowed:
        raise QuotaError(f"You have used all {allowed} {kind} in your 30-day allowance. Upgrade to continue.")


def record(db: Session, user: User, kind: str) -> None:
    db.add(Usage(user_id=user.id, kind=kind))
    db.flush()
