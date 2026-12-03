from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from ..models import Job, Match, Profile, User
from .cv import extract_skills, has_term


def score_job(profile: Profile, job: Job) -> tuple[int, list, list]:
    """Transparent score: skills 60, role title 30, location 10."""
    mine = {s.lower().strip() for s in (profile.skills or []) if s.strip()}
    text = f"{job.title}\n{job.description}".lower()
    wanted = set(extract_skills(text)) | {s for s in mine if has_term(text, s)}
    matched = sorted(mine & wanted)
    missing = sorted(wanted - mine)
    coverage = len(matched) / len(wanted) if wanted else 0
    depth = min(len(matched) / 5, 1)
    skill_points = 60 * (0.6 * coverage + 0.4 * depth)

    title = job.title.lower()
    title_points = 0.0
    for t in profile.titles or []:
        words = [w for w in t.lower().split() if len(w) > 1]
        if words:
            title_points = max(title_points, 30 * sum(has_term(title, w) for w in words) / len(words))

    loc = (profile.location or "").lower().split(",")[-1].strip()
    location_points = 10 if job.remote or (loc and loc in job.location.lower()) else 0
    return round(skill_points + title_points + location_points), matched, missing[:15]


def refresh_matches(db: Session, user: User, limit: int = 3000) -> int:
    profile = user.profile
    if not profile or not (profile.skills or profile.titles):
        return 0
    jobs = db.scalars(select(Job).where(or_(Job.owner_id.is_(None), Job.owner_id == user.id))
                      .order_by(Job.fetched_at.desc()).limit(limit)).all()
    existing = {m.job_id: m for m in db.scalars(select(Match).where(Match.user_id == user.id))}
    for job in jobs:
        score, matched, missing = score_job(profile, job)
        m = existing.get(job.id)
        if not m:
            m = Match(user_id=user.id, job_id=job.id)
            db.add(m)
        m.score, m.matched, m.missing = score, matched, missing
    db.commit()
    return len(jobs)
