import re
from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from ..config import settings
from ..db import get_db
from ..models import Profile, Rule, User
from ..security import hash_password, sign, unsign, verify_password
from ..services.mailer import system_email
from ..web import csrf, current_user, flash, optional_user, redirect, render, throttle

router = APIRouter()
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DUMMY = hash_password("timing-equaliser")


def start_session(request: Request, user: User):
    request.session.clear()
    request.session.update(uid=user.id, sv=user.session_version)


def send_verification(tasks: BackgroundTasks, user: User):
    link = f"{settings.BASE_URL}/verify?token={sign({'uid': user.id}, 'verify')}"
    tasks.add_task(system_email, user.email, f"Verify your {settings.APP_NAME} account",
                   f"Hello {user.name},\n\nConfirm your email address:\n{link}\n\nThe link lasts 48 hours.")


@router.get("/signup")
def signup_page(request: Request, user=Depends(optional_user)):
    return redirect("/dashboard") if user else render(request, "auth.html", mode="signup")


@router.post("/signup", dependencies=[Depends(csrf)])
def signup(request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db), name: str = Form(""),
           email: str = Form(""), password: str = Form(""), terms: str = Form("")):
    throttle(request, "signup", 5, 600)
    email, name = email.strip().lower(), " ".join(name.split())[:120]
    error = None
    if not name or not EMAIL.match(email) or len(email) > 254:
        error = "Enter your name and a valid email address."
    elif not 10 <= len(password) <= 200:
        error = "Use a password of at least 10 characters."
    elif not terms:
        error = "Please accept the terms and privacy policy."
    if not error:
        user = User(email=email, name=name, password_hash=hash_password(password), profile=Profile(), rule=Rule())
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            error = "An account with this email cannot be created. Try logging in or resetting your password."
    if error:
        return render(request, "auth.html", mode="signup", error=error, http_status=400)
    start_session(request, user)
    send_verification(tasks, user)
    flash(request, "Welcome! Check your inbox to verify your email, then upload your CV."
          if settings.SMTP_HOST else
          "Development mode: your verification link is printed in the server console. "
          "Configure SMTP_* in .env to send it by email.")
    return redirect("/profile")


@router.get("/login")
def login_page(request: Request, user=Depends(optional_user)):
    return redirect("/dashboard") if user else render(request, "auth.html", mode="login")


@router.post("/login", dependencies=[Depends(csrf)])
def login(request: Request, db: Session = Depends(get_db), email: str = Form(""), password: str = Form("")):
    email = email.strip().lower()
    throttle(request, "login", 10, 300)
    throttle(request, "login-email", 10, 300, key=email)
    user = db.scalar(select(User).where(User.email == email))
    if not verify_password(password[:200], user.password_hash if user else DUMMY) or not user:
        return render(request, "auth.html", mode="login", error="Email or password is incorrect.", http_status=401)
    start_session(request, user)
    return redirect("/dashboard")


@router.post("/logout", dependencies=[Depends(csrf)])
def logout(request: Request):
    request.session.clear()
    return redirect("/")


@router.get("/verify")
def verify(request: Request, token: str = "", db: Session = Depends(get_db)):
    data = unsign(token, "verify", 60 * 60 * 48)
    user = db.get(User, data["uid"]) if data else None
    if not user:
        flash(request, "That verification link is invalid or expired.", "error")
    else:
        user.verified = True
        db.commit()
        flash(request, "Email verified.")
    return redirect("/dashboard")


@router.post("/verify/dev", dependencies=[Depends(csrf)])
def verify_dev(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if settings.ENV != "development" or settings.SMTP_HOST:
        raise HTTPException(404, "Not found")
    user.verified = True
    db.commit()
    flash(request, "Email verified for local development.")
    return redirect("/dashboard")


@router.post("/verify/resend", dependencies=[Depends(csrf)])
def resend(request: Request, tasks: BackgroundTasks, user=Depends(current_user)):
    throttle(request, "resend", 3, 900, key=str(user.id))
    send_verification(tasks, user)
    flash(request, "Verification email sent." if settings.SMTP_HOST else
          "Development mode: the verification link is printed in the server console.")
    return redirect("/dashboard")


@router.get("/forgot")
def forgot_page(request: Request):
    return render(request, "auth.html", mode="forgot")


@router.post("/forgot", dependencies=[Depends(csrf)])
def forgot(request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db), email: str = Form("")):
    throttle(request, "forgot", 4, 900)
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user:
        token = sign({"uid": user.id, "sv": user.session_version}, "reset")
        tasks.add_task(system_email, user.email, "Reset your password",
                       f"Reset your password within one hour:\n{settings.BASE_URL}/reset?token={token}")
    flash(request, "If that account exists, a reset link has been sent.")
    return redirect("/login")


@router.get("/reset")
def reset_page(request: Request, token: str = ""):
    return render(request, "auth.html", mode="reset", token=token)


@router.post("/reset", dependencies=[Depends(csrf)])
def reset(request: Request, db: Session = Depends(get_db), token: str = Form(""), password: str = Form("")):
    throttle(request, "reset", 8, 900)
    data = unsign(token, "reset", 3600)
    user = db.get(User, data["uid"]) if data else None
    if not user or user.session_version != data["sv"]:
        flash(request, "That reset link is invalid or expired.", "error")
        return redirect("/forgot")
    if not 10 <= len(password) <= 200:
        return render(request, "auth.html", mode="reset", token=token, error="Use at least 10 characters.", http_status=400)
    user.password_hash = hash_password(password)
    user.session_version += 1  # signs out other sessions and invalidates the link
    user.api_token_hash = ""
    user.verified = True
    db.commit()
    flash(request, "Password updated. Please log in.")
    request.session.pop("uid", None)
    return redirect("/login")
