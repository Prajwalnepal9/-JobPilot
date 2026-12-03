"""Background worker: sync jobs, re-score, run automation rules.
Run separately in production:  python -m app.worker"""
import logging, time
from sqlalchemy import delete, select
from .config import settings
from .db import SessionLocal, init_db
from .models import Application, Job, Rule, User, now
from .services import applications, matching, sources
from datetime import timedelta

log = logging.getLogger("jobpilot.worker")


def cycle() -> None:
    with SessionLocal() as db:
        log.info("sync: %s", sources.sync_all(db))
        used = select(Application.job_id)
        db.execute(delete(Job).where(Job.owner_id.is_(None), Job.fetched_at < now() - timedelta(days=30),
                                     Job.id.not_in(used)))
        db.commit()
        ids = db.scalars(select(User.id).join(Rule).where(Rule.enabled.is_(True))).all()
    for uid in ids:
        with SessionLocal() as db:
            try:
                user = db.get(User, uid)
                matching.refresh_matches(db, user)
                log.info("user %s: %s", uid, applications.run_rule(db, user))
            except Exception:
                db.rollback()
                log.exception("automation failed for user %s", uid)


def loop(stop=None) -> None:
    while not (stop and stop.is_set()):
        try:
            cycle()
        except Exception:
            log.exception("worker cycle failed")
        delay = max(settings.WORKER_INTERVAL_MINUTES, 15) * 60
        if stop:
            stop.wait(delay)
        else:
            time.sleep(delay)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    settings.validate()
    init_db()
    loop()
