"""Token-authenticated API used by the browser extension."""
from urllib.parse import urlsplit
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..db import get_db
from ..models import Application, User
from ..security import token_hash
from ..web import throttle

router = APIRouter(prefix="/api/ext")


def token_user(request: Request, authorization: str = Header(""), db: Session = Depends(get_db)) -> User:
    throttle(request, "api", 60, 60)
    token = authorization.removeprefix("Bearer ").strip()
    user = db.scalar(select(User).where(User.api_token_hash == token_hash(token))) if token else None
    if not user:
        raise HTTPException(401, "Invalid token")
    return user


def _norm(url: str) -> str:
    p = urlsplit(url)
    return (p.netloc + p.path).lower().rstrip("/").removesuffix("/apply").removesuffix("/application")


@router.get("/autofill")
def autofill(url: str = "", user: User = Depends(token_user)):
    p = user.profile
    first, _, last = user.name.partition(" ")
    letter, title = "", ""
    target = _norm(url)
    for a in user.applications:
        if a.job.url and target and _norm(a.job.url) == target:
            letter, title = a.cover_letter, a.job.title
            break
    return {"first_name": first, "last_name": last, "full_name": user.name, "email": user.email,
            "phone": p.phone, "location": p.location, "linkedin": p.linkedin, "website": p.website,
            "cover_letter": letter, "matched_job": title}
