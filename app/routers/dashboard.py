from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload
import secrets
from ..config import settings
from ..db import get_db
from ..models import Application, Job, Match, User
from ..plans import limits, record, require_quota, used
from ..services import ai, applications as apps, matching, sources
from ..services.cv import parse_profile, read_cv
from ..web import csrf, current_user, flash, redirect, render, throttle

router = APIRouter()
POST = [Depends(csrf)]


@router.get("/dashboard")
def dashboard(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    counts = dict(db.execute(select(Application.status, func.count()).where(Application.user_id == user.id)
                             .group_by(Application.status)).all())
    top = db.scalars(select(Match).options(joinedload(Match.job)).where(
        Match.user_id == user.id, Match.hidden.is_(False)).order_by(Match.score.desc()).limit(5)).all()
    strong = db.scalar(select(func.count(Match.id)).where(Match.user_id == user.id, Match.score >= 60)) or 0
    stats = [("Strong matches", strong), ("Drafts to review", counts.get("draft", 0)),
             ("Applied", counts.get("sent", 0) + counts.get("submitted", 0)),
             ("Interviews", counts.get("interview", 0))]
    quota = [(label, used(db, user, k), limits(user)[k]) for label, k in
             (("Cover letters", "letters"), ("Job analyses", "analyses"), ("Email applications", "sends"))]
    p = user.profile
    steps = [("Upload your CV", bool(p.cv_text), "/profile"),
             ("Verify your email", user.verified, "/dashboard"),
             ("Connect your mailbox", bool(user.mail), "/settings"),
             ("Set automation rules", bool(user.rule and user.rule.enabled), "/automation")]
    return render(request, "dashboard.html", user, stats=stats, top=top, quota=quota, steps=steps)


@router.get("/profile")
def profile(request: Request, user: User = Depends(current_user)):
    return render(request, "profile.html", user, p=user.profile)


@router.post("/profile/cv", dependencies=POST)
def upload(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db),
           cv: UploadFile = File(...)):
    throttle(request, "upload", 10, 600, key=str(user.id))
    data = cv.file.read(settings.MAX_UPLOAD_BYTES + 1)
    name = (cv.filename or "cv").replace("\\", "/").split("/")[-1]
    name = "".join(c for c in name if c.isprintable() and c != '"')[-150:]
    try:
        if len(data) > settings.MAX_UPLOAD_BYTES:
            raise ValueError("The file is larger than 5 MB.")
        text = read_cv(name, data)
    except ValueError as exc:
        flash(request, str(exc), "error")
        return redirect("/profile")
    p = user.profile
    p.cv_text, p.cv_blob, p.cv_filename, p.review = text, data, name, {}
    parsed = parse_profile(text)
    p.skills, p.titles, p.years = parsed["skills"], parsed["titles"], parsed["years"]
    for field in ("phone", "linkedin", "headline"):
        if not getattr(p, field):
            setattr(p, field, parsed[field][:200])
    db.commit()
    matching.refresh_matches(db, user)
    flash(request, f"CV analysed: {len(p.skills)} skills found. Check the profile below.")
    return redirect("/profile")


def _list(value: str, n: int) -> list[str]:
    return list(dict.fromkeys(x.strip().lower()[:60] for x in value.split(",") if x.strip()))[:n]


@router.post("/profile", dependencies=POST)
def save_profile(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db),
                 headline: str = Form(""), phone: str = Form(""), location: str = Form(""),
                 linkedin: str = Form(""), website: str = Form(""), years: int = Form(0),
                 skills: str = Form(""), titles: str = Form("")):
    p = user.profile
    p.headline, p.phone, p.location = headline[:200], phone[:60], location[:120]
    p.linkedin, p.website, p.years = linkedin[:250], website[:250], max(0, min(years, 60))
    p.skills, p.titles = _list(skills, 80), _list(titles, 8)
    db.commit()
    matching.refresh_matches(db, user)
    flash(request, "Profile saved and matches updated.")
    return redirect("/profile")


@router.post("/profile/review", dependencies=POST)
def review(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    throttle(request, "ai", 15, 60, key=str(user.id))
    if not user.profile.cv_text:
        flash(request, "Upload a CV first.", "error")
    else:
        require_quota(db, user, "reviews")
        user.profile.review = ai.cv_review(user.profile)
        record(db, user, "reviews")
        db.commit()
    return redirect("/profile")


@router.get("/jobs")
def jobs(request: Request, q: str = "", remote: str = "", min_score: int = 0, page: int = 1,
         user: User = Depends(current_user), db: Session = Depends(get_db)):
    query = select(Match).join(Job).where(Match.user_id == user.id, Match.hidden.is_(False),
                                          Match.score >= max(0, min(min_score, 100)))
    if q:
        term = f"%{q[:80]}%"
        query = query.where(or_(Job.title.ilike(term), Job.company.ilike(term), Job.location.ilike(term)))
    if remote:
        query = query.where(Job.remote.is_(True))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    page = max(1, min(page, 10000))
    rows = db.scalars(query.options(joinedload(Match.job)).order_by(Match.score.desc(), Job.id.desc())
                      .offset((page - 1) * 20).limit(20)).all()
    return render(request, "jobs.html", user, rows=rows, total=total, page=page, pages=max(1, -(-total // 20)),
                  q=q, remote=remote, min_score=min_score)


@router.post("/jobs/refresh", dependencies=POST)
def refresh(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    throttle(request, "refresh", 5, 600, key=str(user.id))
    if request.query_params.get("sync"):
        throttle(request, "sync-global", 1, 600, key="all")  # protects the upstream job APIs
        sources.sync_all(db)
    n = matching.refresh_matches(db, user)
    flash(request, f"Scored {n} jobs against your profile." if n else
          "Nothing to score yet. Upload your CV, then sync or add jobs.", "ok" if n else "error")
    return redirect("/jobs")


@router.post("/jobs/add", dependencies=POST)
def add_job(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db),
            title: str = Form(...), company: str = Form(...), url: str = Form(""), location: str = Form(""),
            remote: str = Form(""), description: str = Form(...)):
    throttle(request, "addjob", 30, 3600, key=str(user.id))
    desc = description.strip()[:20000]
    job = Job(owner_id=user.id, source="manual", external_id=f"{user.id}-{secrets.token_hex(8)}",
              title=title.strip()[:300], company=company.strip()[:200], location=location[:300],
              remote=bool(remote), url=sources.safe_url(url), description=desc,
              apply_email=sources.find_apply_email(desc))
    db.add(job)
    db.flush()
    score, matched, missing = matching.score_job(user.profile, job)
    m = Match(user_id=user.id, job_id=job.id, score=score, matched=matched, missing=missing)
    db.add(m)
    db.commit()
    return redirect(f"/jobs/{m.id}")


def own_match(db, user, match_id) -> Match:
    m = db.get(Match, match_id)
    if not m or m.user_id != user.id:
        raise HTTPException(404, "Job not found")
    return m


@router.get("/jobs/{match_id}")
def job_detail(match_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    m = own_match(db, user, match_id)
    existing = db.scalar(select(Application).where(Application.user_id == user.id, Application.job_id == m.job_id))
    return render(request, "job.html", user, m=m, j=m.job, existing=existing)


@router.post("/jobs/{match_id}/analyse", dependencies=POST)
def analyse(match_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    throttle(request, "ai", 15, 60, key=str(user.id))
    m = own_match(db, user, match_id)
    require_quota(db, user, "analyses")
    m.analysis = ai.job_analysis(user.profile, m.job, m.matched, m.missing)
    record(db, user, "analyses")
    db.commit()
    return redirect(f"/jobs/{m.id}")


@router.post("/jobs/{match_id}/hide", dependencies=POST)
def hide(match_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    own_match(db, user, match_id).hidden = True
    db.commit()
    return redirect("/jobs")


@router.post("/jobs/{match_id}/apply", dependencies=POST)
def draft(match_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    throttle(request, "ai", 15, 60, key=str(user.id))
    m = own_match(db, user, match_id)
    if not user.profile.cv_text:
        flash(request, "Upload your CV before creating applications.", "error")
        return redirect("/profile")
    a = apps.create_draft(db, user, m)
    return redirect(f"/applications/{a.id}")


def own_app(db, user, app_id) -> Application:
    a = db.get(Application, app_id)
    if not a or a.user_id != user.id:
        raise HTTPException(404, "Application not found")
    return a


@router.get("/applications")
def applications(request: Request, status: str = "", user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    query = select(Application).options(joinedload(Application.job)).where(Application.user_id == user.id)
    if status in apps.STATUSES:
        query = query.where(Application.status == status)
    rows = db.scalars(query.order_by(Application.created_at.desc()).limit(300)).all()
    return render(request, "applications.html", user, rows=rows, status=status, statuses=apps.STATUSES)


@router.get("/applications/{app_id}")
def application(app_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = own_app(db, user, app_id)
    return render(request, "application.html", user, a=a, j=a.job, statuses=apps.STATUSES)


@router.post("/applications/{app_id}", dependencies=POST)
def update_application(app_id: int, request: Request, user: User = Depends(current_user),
                       db: Session = Depends(get_db), subject: str = Form(""), cover_letter: str = Form(""),
                       status: str = Form("draft"), action: str = Form("save")):
    a = own_app(db, user, app_id)
    if a.status == "sending":
        flash(request, "This application is being sent.", "error")
        return redirect(f"/applications/{a.id}")
    a.subject, a.cover_letter = subject.strip()[:300], cover_letter.strip()[:8000]
    if status in apps.STATUSES:
        # "sent" is only ever set by the sending service
        if status != "sent" or a.sent_at:
            a.status = status
    db.commit()
    if action == "send":
        throttle(request, "send", 10, 60, key=str(user.id))
        try:
            apps.send_application(db, user, a)
            flash(request, "Application sent from your mailbox with your CV attached.")
        except apps.SendError as exc:
            flash(request, str(exc), "error")
    else:
        flash(request, "Saved.")
    return redirect(f"/applications/{a.id}")


@router.post("/applications/{app_id}/delete", dependencies=POST)
def delete_application(app_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = own_app(db, user, app_id)
    db.delete(a)
    db.commit()
    return redirect("/applications")
