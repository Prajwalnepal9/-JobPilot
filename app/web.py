"""Shared web helpers: templates, sessions, CSRF, flash messages."""
import hmac, secrets
from pathlib import Path
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from .config import settings
from .db import get_db
from .models import User
from .plans import PLANS, plan_key
from .security import limiter

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


class LoginRequired(Exception):
    pass


def csrf_token(request: Request) -> str:
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(24)
    return request.session["csrf"]


async def csrf(request: Request):
    form = await request.form()
    sent = str(form.get("csrf") or request.headers.get("x-csrf-token") or "")
    if not sent or not hmac.compare_digest(sent.encode(), str(request.session.get("csrf", "")).encode()):
        raise HTTPException(403, "Your form expired. Reload the page and try again.")


def optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if user and user.session_version == request.session.get("sv"):
        return user
    return None


def current_user(user: User | None = Depends(optional_user)) -> User:
    if not user:
        raise LoginRequired()
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if not is_admin(user):
        raise HTTPException(404, "Not found")
    return user


def is_admin(user: User | None) -> bool:
    return bool(user and user.email in settings.ADMIN_EMAILS and (user.verified or not settings.production))


def throttle(request: Request, name: str, limit: int, window: int = 60, key: str = ""):
    ident = key or (request.client.host if request.client else "?")
    if not limiter.allow(f"{name}:{ident}", limit, window):
        raise HTTPException(429, "Too many attempts. Please wait a little and try again.")


def flash(request: Request, message: str, kind: str = "ok"):
    request.session["flash"] = [kind, message[:300]]


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def render(request: Request, name: str, user: User | None = None, http_status: int = 200, **ctx):
    ctx.update(user=user, s=settings, PLANS=PLANS, plan=plan_key(user) if user else None,
               admin=is_admin(user), csrf=csrf_token(request), flash=request.session.pop("flash", None))
    return templates.TemplateResponse(request, name, ctx, status_code=http_status)
