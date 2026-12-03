import logging, smtplib
from datetime import timedelta
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from ..models import Application, Match, User, now
from ..plans import QuotaError, limits, record, require_quota
from . import ai, mailer
from .cv import has_term

log = logging.getLogger("jobpilot.apps")
STATUSES = ["draft", "approved", "sent", "submitted", "interview", "offer", "rejected", "failed"]


class SendError(Exception):
    pass


def create_draft(db: Session, user: User, match: Match, automated=False) -> Application:
    found = db.scalar(select(Application).where(Application.user_id == user.id, Application.job_id == match.job_id))
    if found:
        return found
    require_quota(db, user, "letters")
    job = match.job
    letter = ai.cover_letter(user, user.profile, job, match.matched)
    app = Application(user_id=user.id, job_id=job.id, cover_letter=letter, automated=automated,
                      subject=f"Application for {job.title} - {user.name}"[:300])
    db.add(app)
    record(db, user, "letters")
    db.commit()
    return app


def sent_today(db: Session, user: User) -> int:
    return db.scalar(select(func.count(Application.id)).where(
        Application.user_id == user.id, Application.sent_at >= now() - timedelta(days=1))) or 0


def send_application(db: Session, user: User, app: Application) -> None:
    job = app.job
    if not job.apply_email:
        raise SendError("This job has no application email. Submit it on the employer's site.")
    if not user.verified:
        raise SendError("Verify your email address before sending applications.")
    if not user.mail:
        raise SendError("Connect your email account in Settings first.")
    if not user.profile or not user.profile.cv_blob:
        raise SendError("Upload your CV first.")
    if sent_today(db, user) >= limits(user)["daily"]:
        raise SendError("Daily sending limit reached. It protects your email reputation.")
    require_quota(db, user, "sends")
    # Atomic claim: only one process can move a row into "sending", preventing duplicate emails.
    claimed = db.execute(update(Application).where(
        Application.id == app.id, Application.status.in_(["draft", "approved", "failed"]),
        Application.sent_at.is_(None)).values(status="sending")).rowcount
    db.commit()
    if claimed != 1:
        raise SendError("This application was already sent or is being sent.")
    try:
        msg = mailer.build_application(user, job.apply_email, app.subject, app.cover_letter,
                                       user.profile.cv_filename, user.profile.cv_blob)
        mailer.send_as_user(user, msg)
    except (OSError, ValueError, smtplib.SMTPException) as exc:
        log.warning("send failed for application %s: %s", app.id, type(exc).__name__)
        db.refresh(app)
        app.status, app.note = "failed", "Sending failed. Check your mail settings."
        db.commit()
        raise SendError(app.note)
    db.refresh(app)
    app.status, app.sent_at, app.note = "sent", now(), f"Emailed to {job.apply_email}"
    record(db, user, "sends")
    db.commit()


def run_rule(db: Session, user: User) -> dict:
    """One automation pass: draft strong matches, optionally email the ones that accept email."""
    rule = user.rule
    stats = {"drafted": 0, "sent": 0}
    if not rule or not rule.enabled or not limits(user)["automation"] or not user.profile:
        return stats
    cap = min(rule.daily_limit, limits(user)["daily"])
    made = db.scalar(select(func.count(Application.id)).where(
        Application.user_id == user.id, Application.automated.is_(True),
        Application.created_at >= now() - timedelta(days=1))) or 0
    taken = select(Application.job_id).where(Application.user_id == user.id)
    candidates = db.scalars(select(Match).where(
        Match.user_id == user.id, Match.hidden.is_(False), Match.score >= rule.min_score,
        Match.job_id.not_in(taken)).order_by(Match.score.desc()).limit(200)).all()
    include = [k.strip().lower() for k in rule.include_keywords.split(",") if k.strip()]
    exclude = [k.strip().lower() for k in rule.exclude_keywords.split(",") if k.strip()]
    for match in candidates:
        if made >= cap:
            break
        job = match.job
        text = f"{job.title} {job.company} {job.description}".lower()
        if rule.remote_only and not job.remote:
            continue
        if include and not any(has_term(text, k) for k in include):
            continue
        if any(has_term(text, k) for k in exclude):
            continue
        try:
            app = create_draft(db, user, match, automated=True)
        except QuotaError:
            break
        made += 1
        stats["drafted"] += 1
        if rule.auto_send and job.apply_email and job.owner_id is None:
            try:
                send_application(db, user, app)
                stats["sent"] += 1
            except (SendError, QuotaError) as exc:
                db.refresh(app)
                app.note = str(exc)[:500]
                db.commit()
    rule.last_run = now()
    db.commit()
    return stats
