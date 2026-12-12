"""
REVIEW JOB QUEUE (Phase 8a)
----------------------------
Reviews no longer run "inside" a web request or an in-memory thread that
dies on restart. Instead:

  1. A webhook (or the Re-run button) writes a row to the `review_jobs`
     table and answers immediately.
  2. A background worker thread claims jobs from that table, one at a time,
     and runs them.
  3. If the server restarts mid-review, the job is still in the table and
     gets picked up again.

Safety properties:
  * The same GitHub delivery can't create two jobs (unique delivery id).
  * Several pushes to one PR while a review is waiting collapse into ONE job
    (the review always reads the newest commit anyway).
  * "Claiming" a job is a single conditional UPDATE, so even with several
    server processes a job is never run twice at the same time.
  * Daily limits stop webhook bursts or button-mashing from using up the
    free AI quota.
"""

import logging
import os
import socket
import threading
import time
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError

import settings
import github_client
from database import db
from models import ReviewJob, LoginAttempt
from review_service import run_review_pipeline

log = logging.getLogger("veriflow.jobs")

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"
FINISHED_STATUSES = ("done", "failed", "skipped")

_worker_lock = threading.Lock()
_worker_thread = None
_stop_event = threading.Event()


def _utcnow():
    return datetime.utcnow()


def _today_start():
    return _utcnow().replace(hour=0, minute=0, second=0, microsecond=0)


# ---------------------------------------------------------------
# Adding work to the queue
# ---------------------------------------------------------------
def enqueue_review(*, source, owner, repo_name, installation_id, pr_number,
                   pr_title, pr_author, post_to_github,
                   delivery_id=None, requested_by=None):
    """Returns (job, created). created=False means an existing job was reused."""
    if delivery_id:
        existing = ReviewJob.query.filter_by(delivery_id=delivery_id).first()
        if existing:
            return existing, False

    same_pr = ReviewJob.query.filter_by(
        owner=owner, repo_name=repo_name, pr_number=pr_number, post_to_github=post_to_github
    )

    # A re-run clicked while one is already running: just follow that one
    if source == "rerun":
        running = same_pr.filter_by(status="running").first()
        if running:
            return running, False

    # Already waiting in line: refresh its details instead of adding a duplicate
    waiting = same_pr.filter_by(status="queued").order_by(ReviewJob.id).first()
    if waiting:
        waiting.pr_title = pr_title
        waiting.pr_author = pr_author
        db.session.commit()
        return waiting, False

    job = ReviewJob(
        source=source, owner=owner, repo_name=repo_name, installation_id=str(installation_id),
        pr_number=pr_number, pr_title=pr_title, pr_author=pr_author,
        post_to_github=post_to_github, delivery_id=delivery_id,
        requested_by=requested_by, status="queued",
    )
    db.session.add(job)
    try:
        db.session.commit()
    except IntegrityError:
        # Two copies of the same delivery arrived at the same instant
        db.session.rollback()
        existing = ReviewJob.query.filter_by(delivery_id=delivery_id).first()
        if existing:
            return existing, False
        raise
    return job, True


# ---------------------------------------------------------------
# Taking work off the queue
# ---------------------------------------------------------------
def claim_next_job():
    """
    Atomically moves the oldest queued job to 'running' and returns it.
    The UPDATE only succeeds if the job is STILL queued, so if two workers
    race for the same job, exactly one of them wins.
    """
    candidates = ReviewJob.query.filter_by(status="queued").order_by(ReviewJob.id).limit(5).all()
    for job in candidates:
        updated = ReviewJob.query.filter_by(id=job.id, status="queued").update(
            {"status": "running", "started_at": _utcnow(), "worker": WORKER_ID,
             "attempts": ReviewJob.attempts + 1},
            synchronize_session=False,
        )
        db.session.commit()
        if updated == 1:
            db.session.refresh(job)
            return job
    return None


def _finish(job_id, status, message, review_id=None):
    ReviewJob.query.filter_by(id=job_id).update(
        {"status": status, "message": (message or "")[:500], "review_id": review_id, "finished_at": _utcnow()},
        synchronize_session=False,
    )
    db.session.commit()


def recover_jobs(at_boot=False):
    """
    Puts jobs that were 'running' when a server died back in the queue.
    At boot, with a single server process, EVERY running job is orphaned.
    Otherwise only jobs running longer than JOB_STALE_MINUTES are presumed dead.
    """
    query = ReviewJob.query.filter_by(status="running")
    if not (at_boot and settings.SINGLE_INSTANCE):
        cutoff = _utcnow() - timedelta(minutes=settings.JOB_STALE_MINUTES)
        query = query.filter(ReviewJob.started_at < cutoff)

    for job in query.all():
        if job.attempts >= settings.JOB_MAX_ATTEMPTS:
            new = {"status": "failed", "finished_at": _utcnow(),
                   "message": "Gave up: the review was interrupted too many times."}
            log.error("job=%s abandoned after %s interrupted attempts", job.id, job.attempts)
        else:
            new = {"status": "queued", "message": "Interrupted by a restart; queued again."}
            log.warning("job=%s was interrupted; queued again (attempt %s)", job.id, job.attempts)
        # Conditional, so a worker that just finished the job isn't overwritten
        ReviewJob.query.filter_by(id=job.id, status="running").update(new, synchronize_session=False)
    db.session.commit()


def prune_old_rows():
    """Housekeeping: old finished jobs and old failed-login records are deleted."""
    now = _utcnow()
    ReviewJob.query.filter(
        ReviewJob.status.in_(FINISHED_STATUSES), ReviewJob.finished_at < now - timedelta(days=30)
    ).delete(synchronize_session=False)
    LoginAttempt.query.filter(LoginAttempt.created_at < now - timedelta(days=2)).delete(synchronize_session=False)
    db.session.commit()


# ---------------------------------------------------------------
# Daily limits
# ---------------------------------------------------------------
def _limit_reason(job):
    """Returns a message if running this job would exceed a daily limit, else None."""
    started_today = ReviewJob.query.filter(
        ReviewJob.id != job.id,
        ReviewJob.started_at >= _today_start(),
        ReviewJob.status.in_(("running",) + ("done", "failed")),
    )
    if settings.MAX_REVIEWS_PER_DAY and started_today.count() >= settings.MAX_REVIEWS_PER_DAY:
        return (f"The daily review limit ({settings.MAX_REVIEWS_PER_DAY} reviews) has been reached. "
                "It resets at 00:00 UTC.")
    per_repo = started_today.filter_by(owner=job.owner, repo_name=job.repo_name)
    if settings.MAX_REVIEWS_PER_REPO_PER_DAY and per_repo.count() >= settings.MAX_REVIEWS_PER_REPO_PER_DAY:
        return (f"This repository has reached its daily review limit "
                f"({settings.MAX_REVIEWS_PER_REPO_PER_DAY} reviews). It resets at 00:00 UTC.")
    return None


def _tell_pr_review_skipped(job, reason):
    """Leave a short note on the PR so people aren't left wondering. Never raises."""
    try:
        token = github_client.get_installation_token(job.installation_id)
        github_client.post_pr_comment(
            job.owner, job.repo_name, job.pr_number, token,
            f"### ⏸️ VeriFlow skipped this review\n\n{reason}\n\n"
            "Push a new commit after the limit resets, or ask the maintainer to raise it.",
        )
    except Exception:
        log.exception("job=%s could not post the 'review skipped' note", job.id)


def process_job(job):
    """Runs one claimed job to completion and records the outcome."""
    log.info("job=%s started repo=%s/%s pr=%s source=%s attempt=%s",
             job.id, job.owner, job.repo_name, job.pr_number, job.source, job.attempts)
    try:
        reason = _limit_reason(job)
        if reason:
            log.warning("job=%s skipped: %s", job.id, reason)
            _finish(job.id, "skipped", reason)
            if job.source == "webhook" and job.post_to_github:
                _tell_pr_review_skipped(job, reason)
            return

        result = run_review_pipeline(
            owner=job.owner, repo_name=job.repo_name, installation_id=job.installation_id,
            pr_number=job.pr_number, pr_title=job.pr_title, pr_author=job.pr_author,
            post_to_github=job.post_to_github,
        )
        status = "done" if result["ok"] else "failed"
        _finish(job.id, status, result["message"], result.get("review_id"))
        log.info("job=%s %s: %s", job.id, status, result["message"])
    except Exception as error:
        log.exception("job=%s crashed", job.id)
        db.session.rollback()
        _finish(job.id, "failed", f"Unexpected error: {type(error).__name__}")


# ---------------------------------------------------------------
# The background worker
# ---------------------------------------------------------------
def _worker_loop(app):
    log.info("worker started (%s)", WORKER_ID)
    try:
        with app.app_context():
            recover_jobs(at_boot=True)
    except Exception:
        log.exception("could not recover interrupted jobs at startup")

    last_housekeeping = 0.0
    while not _stop_event.is_set():
        try:
            with app.app_context():
                if time.time() - last_housekeeping > 60:
                    recover_jobs()
                    prune_old_rows()
                    last_housekeeping = time.time()

                job = claim_next_job()
                if job is not None:
                    process_job(job)
                    continue  # look for the next job straight away
        except Exception:
            log.exception("worker loop error (will retry)")
        _stop_event.wait(settings.WORKER_POLL_SECONDS)
    log.info("worker stopped")


def start_worker(app):
    """Starts the worker thread in this process (does nothing if it is already running)."""
    global _worker_thread
    with _worker_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return False
        _stop_event.clear()
        _worker_thread = threading.Thread(target=_worker_loop, args=(app,), name="veriflow-worker", daemon=True)
        _worker_thread.start()
        return True


def worker_alive():
    return _worker_thread is not None and _worker_thread.is_alive()


def stop_worker(wait_seconds=5):
    _stop_event.set()
    if _worker_thread is not None:
        _worker_thread.join(timeout=wait_seconds)


# ---------------------------------------------------------------
# Status for the dashboard's progress display
# ---------------------------------------------------------------
def job_status_payload(job):
    ahead = 0
    if job.status in ("queued", "running"):
        ahead = ReviewJob.query.filter(
            ReviewJob.id < job.id, ReviewJob.status.in_(("queued", "running"))
        ).count()
    return {
        "ok": job.status != "failed",
        "job_id": job.id,
        "status": job.status,
        "message": job.message or "",
        "review_id": job.review_id,
        "ahead": ahead,
    }
