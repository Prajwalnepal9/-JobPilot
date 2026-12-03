import secrets
from datetime import timedelta
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from ..db import get_db
from ..models import MailAccount, Rule, User, Job, now
from ..plans import PLANS, limits, plan_key
from ..security import encrypt, public_host, token_hash, verify_password
from ..services import applications as apps, matching, sources
from ..services.mailer import ALLOWED_PORTS
from ..web import admin_user, csrf, current_user, flash, redirect, render, throttle

router = APIRouter()
POST = [Depends(csrf)]


@router.get("/automation")
def automation(request: Request, user: User = Depends(current_user)):
    return render(request, "automation.html", user, r=user.rule, lim=limits(user))


@router.post("/automation", dependencies=POST)
def save_rule(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db),
              enabled: str = Form(""), auto_send: str = Form(""), remote_only: str = Form(""),
              consent: str = Form(""), min_score: int = Form(70), daily_limit: int = Form(5),
              include_keywords: str = Form(""), exclude_keywords: str = Form(""), action: str = Form("save")):
    if enabled and not limits(user)["automation"]:
        flash(request, "Automation is included in Pro and Premium.", "error")
        return redirect("/billing")
    r = user.rule or Rule(user_id=user.id)
    user.rule = r
    r.enabled, r.remote_only = bool(enabled), bool(remote_only)
    r.auto_send = bool(auto_send and consent)
    r.min_score = max(40, min(min_score, 100))
    r.daily_limit = max(1, min(daily_limit, limits(user)["daily"]))
    r.include_keywords, r.exclude_keywords = include_keywords[:500], exclude_keywords[:500]
    db.commit()
    if auto_send and not consent:
        flash(request, "Auto-send stays off until you tick the consent box.", "error")
    elif action == "run":
        throttle(request, "run", 3, 600, key=str(user.id))
        matching.refresh_matches(db, user)
        s = apps.run_rule(db, user)
        flash(request, f"Run finished: {s['drafted']} drafted, {s['sent']} sent.")
    else:
        flash(request, "Automation rules saved.")
    return redirect("/automation")


@router.get("/settings")
def settings_page(request: Request, user: User = Depends(current_user)):
    return render(request, "settings.html", user, mail=user.mail, new_token=None)


@router.post("/settings/mail", dependencies=POST)
def save_mail(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db),
              host: str = Form(""), port: int = Form(587), username: str = Form(""), password: str = Form("")):
    throttle(request, "mailcfg", 10, 600, key=str(user.id))
    host, username = host.strip().lower(), username.strip()
    try:
        if port not in ALLOWED_PORTS:
            raise ValueError("Port must be 465, 587 or 2525.")
        if "@" not in username or any(c.isspace() for c in username):
            raise ValueError("Username should be your email address.")
        public_host(host)
        if not password and not user.mail:
            raise ValueError("Enter an app password.")
    except ValueError as exc:
        flash(request, str(exc), "error")
        return redirect("/settings")
    acct = user.mail
    if acct and not password and (acct.host != host or acct.username != username):
        flash(request, "Re-enter the password when changing server or username.", "error")
        return redirect("/settings")
    if not acct:
        acct = MailAccount(user_id=user.id)
        user.mail = acct
    acct.host, acct.port, acct.username = host, port, username[:254]
    if password:
        acct.password_enc = encrypt(password)
    db.commit()
    flash(request, "Mailbox saved. The password is stored encrypted.")
    return redirect("/settings")


@router.post("/settings/mail/remove", dependencies=POST)
def remove_mail(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    user.mail = None
    db.commit()
    flash(request, "Mailbox disconnected.")
    return redirect("/settings")


@router.post("/settings/token", dependencies=POST)
def new_token(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    token = "jp_" + secrets.token_urlsafe(32)
    user.api_token_hash = token_hash(token)
    db.commit()
    return render(request, "settings.html", user, mail=user.mail, new_token=token)


@router.get("/settings/export")
def export(user: User = Depends(current_user)):
    p = user.profile
    data = {"account": {"name": user.name, "email": user.email, "plan": user.plan},
            "profile": {k: getattr(p, k) for k in ("headline", "phone", "location", "linkedin", "website",
                                                   "years", "skills", "titles", "cv_text")},
            "applications": [{"title": a.job.title, "company": a.job.company, "status": a.status,
                              "cover_letter": a.cover_letter, "created": a.created_at.isoformat()}
                             for a in user.applications]}
    return JSONResponse(data, headers={"Content-Disposition": "attachment; filename=my-data.json"})


@router.post("/settings/delete", dependencies=POST)
def delete_account(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db),
                   password: str = Form("")):
    throttle(request, "delete", 5, 600, key=str(user.id))
    if not verify_password(password[:200], user.password_hash):
        flash(request, "Password is incorrect.", "error")
        return redirect("/settings")
    if user.paddle_subscription_id and plan_key(user) != "free":
        flash(request, "Cancel your subscription on the Billing page before deleting the account.", "error")
        return redirect("/settings")
    db.delete(user)
    db.commit()
    request.session.clear()
    return redirect("/")


@router.get("/admin")
def admin(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    users = db.scalars(select(User).order_by(User.created_at.desc()).limit(100)).all()
    plans = dict(db.execute(select(User.plan, func.count()).where(User.paddle_subscription_id != "")
                            .group_by(User.plan)).all())
    mrr = sum(PLANS[p]["price"] * n for p, n in plans.items() if p in PLANS)
    stats = [("Users", db.scalar(select(func.count(User.id)))), ("Paying", sum(n for p, n in plans.items() if p != "free")),
             ("Estimated MRR", f"${mrr}"), ("Jobs indexed", db.scalar(select(func.count(Job.id))))]
    return render(request, "admin.html", user, users=users, stats=stats)


@router.post("/admin/plan", dependencies=POST)
def grant(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db),
          user_id: int = Form(...), new_plan: str = Form(...), days: int = Form(30)):
    target = db.get(User, user_id)
    if not target or new_plan not in PLANS:
        raise HTTPException(400, "Invalid request")
    target.plan = new_plan
    target.plan_expires = now() + timedelta(days=max(1, min(days, 400))) if new_plan != "free" else None
    db.commit()
    flash(request, f"{target.email} is now on {new_plan}.")
    return redirect("/admin")


@router.post("/admin/sync", dependencies=POST)
def sync(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    flash(request, f"Sync result: {sources.sync_all(db)}")
    return redirect("/admin")
