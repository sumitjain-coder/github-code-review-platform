"""
VERIFLOW — FLASK APP
---------------------
- /login, /logout, /account     sign in, sign out, change your password
- /admin/users                  admins create and manage accounts (see auth.py)
- /webhook                      GitHub sends PR events here (HMAC-signed); reviews are QUEUED
- /                             Dashboard: connected repositories
- /repo/<id>                    Dashboard: pull requests for one repository
- /pr/<id>                      Dashboard: review details for one pull request
- /api/pr/<id>/rerun            Re-run button: queues a review
- /api/jobs/<id>                Progress of a queued review
- /health                       Uptime check for the hosting platform

Run it:
  development   python app.py
  production    gunicorn -c gunicorn.conf.py app:app      (with APP_ENV=production)
"""

import hashlib
import hmac
import json
import logging
import os
import secrets
from datetime import datetime, timedelta

from flask import Flask, abort, g, jsonify, redirect, render_template, request
from sqlalchemy import func, text
from werkzeug.middleware.proxy_fix import ProxyFix

import settings
from logging_config import setup_logging

setup_logging(settings.LOG_LEVEL)

import jobs  # noqa: E402  (imported after logging is configured)
from auth import bootstrap_admin, init_auth  # noqa: E402
from database import db, ensure_schema  # noqa: E402
from models import PullRequest, Repository, Review, ReviewFinding, ReviewJob  # noqa: E402

log = logging.getLogger("veriflow.app")
app = Flask(__name__)


# ---------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------
if settings.IS_PRODUCTION and (not settings.SECRET_KEY or len(settings.SECRET_KEY) < 32):
    raise RuntimeError(
        "SECRET_KEY is missing or too short. In production it must be at least 32 random characters. "
        'Create one with: python -c "import secrets; print(secrets.token_hex(32))"'
    )
if not settings.SECRET_KEY:
    log.warning("SECRET_KEY is not set, so a temporary one is used. Everyone is signed out whenever the server restarts.")
app.secret_key = settings.SECRET_KEY or secrets.token_hex(32)


def _engine_options():
    options = {
        "pool_pre_ping": True,   # test a connection before using it (hosted databases drop idle ones)
        "pool_recycle": 280,     # ...and replace connections before that happens
    }
    if not os.getenv("DATABASE_URL", "").startswith("sqlite"):
        options.update(pool_size=10, max_overflow=10)
    return options


app.config.update(
    SQLALCHEMY_DATABASE_URI=os.getenv("DATABASE_URL"),
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    SQLALCHEMY_ENGINE_OPTIONS=_engine_options(),
    SESSION_COOKIE_HTTPONLY=True,            # JavaScript can't read the login cookie
    SESSION_COOKIE_SAMESITE="Lax",           # not sent on cross-site POSTs
    SESSION_COOKIE_SECURE=settings.FORCE_HTTPS,  # only sent over HTTPS when HTTPS is enforced
    PERMANENT_SESSION_LIFETIME=timedelta(hours=settings.SESSION_HOURS),
    MAX_CONTENT_LENGTH=10 * 1024 * 1024,     # webhook payloads are small; refuse giant bodies
)

if settings.TRUST_PROXY:
    # A hosting platform's proxy terminates HTTPS and forwards plain HTTP to us.
    # This makes Flask believe the X-Forwarded-* headers about the real client and scheme.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

db.init_app(app)

with app.app_context():
    db.create_all()      # creates any missing tables (users, review_jobs, ... are new in 8a)
    ensure_schema()      # adds newer columns to tables that already exist
    bootstrap_admin()    # first start only: create the first admin account


# ---------------------------------------------------------------
# HTTPS and security headers
# ---------------------------------------------------------------
@app.before_request
def redirect_to_https():
    # Registered BEFORE login handling, so a password is never even asked for over plain HTTP.
    if not settings.FORCE_HTTPS or request.is_secure or request.path in ("/health", "/webhook"):
        return None
    return redirect(request.url.replace("http://", "https://", 1), code=301)


init_auth(app)  # login gate + CSRF protection + account pages


CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "base-uri 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
)


@app.after_request
def add_security_headers(response):
    headers = response.headers
    headers.setdefault("X-Content-Type-Options", "nosniff")        # browsers must not guess file types
    headers.setdefault("X-Frame-Options", "DENY")                  # nobody may embed this site in a frame
    headers.setdefault("Referrer-Policy", "same-origin")
    headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)  # only our own scripts/styles run
    if settings.FORCE_HTTPS:
        headers.setdefault("Strict-Transport-Security", "max-age=31536000")  # "always use HTTPS" for a year
    if not request.path.startswith("/static/") and request.path != "/health":
        headers["Cache-Control"] = "no-store"                      # private pages aren't cached by browsers
    return response


# ---------------------------------------------------------------
# GitHub webhook: verify, then QUEUE the review and answer immediately
# ---------------------------------------------------------------
WEBHOOK_SECRET = os.getenv("GITHUB_WEBHOOK_SECRET")
if not WEBHOOK_SECRET:
    raise RuntimeError(
        "GITHUB_WEBHOOK_SECRET is missing from .env. It must match the secret "
        "in your GitHub App's webhook settings."
    )


def verify_signature(payload_body, signature_header):
    if signature_header is None:
        return False
    expected = "sha256=" + hmac.new(WEBHOOK_SECRET.encode("utf-8"), payload_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


@app.route("/webhook", methods=["POST"])
def webhook():
    if not verify_signature(request.get_data(), request.headers.get("X-Hub-Signature-256")):
        log.warning("webhook rejected: bad signature ip=%s", request.remote_addr)
        return jsonify({"error": "Invalid signature"}), 401

    event = request.headers.get("X-GitHub-Event")
    delivery_id = request.headers.get("X-GitHub-Delivery")
    payload = request.get_json(silent=True) or {}

    if event == "ping":
        log.info("webhook ping received delivery=%s", delivery_id)
        return jsonify({"status": "pong"}), 200
    if event != "pull_request":
        log.info("webhook ignored event=%s delivery=%s", event, delivery_id)
        return jsonify({"status": "ignored"}), 200

    action = payload.get("action")
    pr = payload.get("pull_request") or {}
    repo = payload.get("repository") or {}
    owner = (repo.get("owner") or {}).get("login")
    repo_name = repo.get("name")
    pr_number = pr.get("number")
    installation_id = (payload.get("installation") or {}).get("id")
    log.info("webhook pull_request action=%s repo=%s/%s pr=%s delivery=%s", action, owner, repo_name, pr_number, delivery_id)

    if action not in ("opened", "synchronize"):
        return jsonify({"status": f"ignored action {action}"}), 200
    if not (owner and repo_name and pr_number and installation_id):
        log.warning("webhook payload is missing required fields delivery=%s", delivery_id)
        return jsonify({"error": "Incomplete payload"}), 400

    job, created = jobs.enqueue_review(
        source="webhook", owner=owner, repo_name=repo_name, installation_id=installation_id,
        pr_number=pr_number, pr_title=(pr.get("title") or "")[:500],
        pr_author=(pr.get("user") or {}).get("login"), post_to_github=True, delivery_id=delivery_id,
    )
    jobs.start_worker(app)  # no-op if the worker thread is already running
    log.info("review %s job=%s", "queued" if created else "already queued (merged into existing job)", job.id)
    return jsonify({"status": "queued" if created else "already queued", "job_id": job.id}), 200


# ---------------------------------------------------------------
# Dashboard helpers
# ---------------------------------------------------------------
SEVERITY_ORDER = {"critical": 0, "warning": 1, "suggestion": 2}


def latest_review_for(pr_id):
    return (
        Review.query.filter_by(pr_id=pr_id)
        .order_by(Review.created_at.desc(), Review.id.desc())
        .first()
    )


def severity_counts(review):
    counts = {"critical": 0, "warning": 0, "suggestion": 0}
    if review:
        for f in review.findings:
            if f.severity in counts:
                counts[f.severity] += 1
    return counts


# ---------------------------------------------------------------
# Dashboard pages
# ---------------------------------------------------------------
PRS_PER_PAGE = 20
HISTORY_LIMIT = 50


@app.route("/", methods=["GET"])
def repos_page():
    repos = Repository.query.all()

    # Three small aggregate queries instead of looping over every PR
    # and review in Python, so this page stays fast as data grows.
    pr_counts = dict(
        db.session.query(PullRequest.repo_id, func.count(PullRequest.id))
        .group_by(PullRequest.repo_id).all()
    )
    last_review = dict(
        db.session.query(PullRequest.repo_id, func.max(Review.created_at))
        .join(Review, Review.pr_id == PullRequest.id)
        .group_by(PullRequest.repo_id).all()
    )

    # Findings only count from each PR's LATEST review
    latest_ids = (
        db.session.query(func.max(Review.id).label("rid"))
        .group_by(Review.pr_id).subquery()
    )
    totals_by_repo = {}
    severity_rows = (
        db.session.query(PullRequest.repo_id, ReviewFinding.severity, func.count(ReviewFinding.id))
        .select_from(PullRequest)
        .join(Review, Review.pr_id == PullRequest.id)
        .join(latest_ids, latest_ids.c.rid == Review.id)
        .join(ReviewFinding, ReviewFinding.review_id == Review.id)
        .group_by(PullRequest.repo_id, ReviewFinding.severity).all()
    )
    for repo_id, severity, count in severity_rows:
        totals_by_repo.setdefault(repo_id, {})[severity] = count

    # Most recently active repositories first (name order breaks ties)
    repos.sort(key=lambda r: (r.owner.lower(), r.name.lower()))
    repos.sort(key=lambda r: last_review.get(r.id) or datetime.min, reverse=True)

    repo_cards = []
    for repo in repos:
        sev = totals_by_repo.get(repo.id, {})
        repo_cards.append({
            "repo": repo,
            "pr_count": pr_counts.get(repo.id, 0),
            "last_review": last_review.get(repo.id),
            "totals": {k: sev.get(k, 0) for k in ("critical", "warning", "suggestion")},
        })

    return render_template("repos.html", repo_cards=repo_cards)


@app.route("/repo/<int:repo_id>", methods=["GET"])
def repo_page(repo_id):
    repo = db.session.get(Repository, repo_id)
    if repo is None:
        abort(404)

    page = request.args.get("page", 1, type=int)
    pagination = (
        PullRequest.query.filter_by(repo_id=repo.id)
        .order_by(PullRequest.pr_number.desc())
        .paginate(page=page, per_page=PRS_PER_PAGE, error_out=False)
    )

    rows = []
    for pr in pagination.items:
        review = latest_review_for(pr.id)
        rows.append({"pr": pr, "review": review, "counts": severity_counts(review)})

    return render_template("repo_detail.html", repo=repo, rows=rows, pagination=pagination)


@app.route("/pr/<int:pr_id>", methods=["GET"])
def review_page(pr_id):
    pr = db.session.get(PullRequest, pr_id)
    if pr is None:
        abort(404)

    history = (
        Review.query.filter_by(pr_id=pr.id)
        .order_by(Review.created_at.desc(), Review.id.desc())
        .limit(HISTORY_LIMIT)
        .all()
    )
    total_reviews = Review.query.filter_by(pr_id=pr.id).count()

    # Show a specific past review if ?review=<id> is given, else the latest
    selected = None
    requested_id = request.args.get("review", type=int)
    if requested_id:
        selected = Review.query.filter_by(id=requested_id, pr_id=pr.id).first()
    if selected is None and history:
        selected = history[0]

    scope = None
    if selected and selected.scope_json:
        try:
            scope = json.loads(selected.scope_json)
        except ValueError:
            scope = None

    impact = None
    if selected and selected.impact_json:
        try:
            impact = json.loads(selected.impact_json)
        except ValueError:
            impact = None

    finding_counts = {}
    if history:
        finding_counts = dict(
            db.session.query(ReviewFinding.review_id, func.count(ReviewFinding.id))
            .filter(ReviewFinding.review_id.in_([r.id for r in history]))
            .group_by(ReviewFinding.review_id).all()
        )

    findings = []
    if selected:
        findings = sorted(
            selected.findings,
            key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.file_path or "", f.line_number or 0),
        )

    return render_template(
        "review_detail.html",
        pr=pr,
        repo=pr.repository,
        review=selected,
        findings=findings,
        counts=severity_counts(selected),
        history=history,
        total_reviews=total_reviews,
        finding_counts=finding_counts,
        scope=scope,
        impact=impact,
    )


# ---------------------------------------------------------------
# Re-run button and progress (the review itself runs in the background worker)
# ---------------------------------------------------------------
@app.route("/api/pr/<int:pr_id>/rerun", methods=["POST"])
def rerun_review(pr_id):
    pr = db.session.get(PullRequest, pr_id)
    if pr is None:
        return jsonify({"ok": False, "message": "Pull request not found."}), 404

    repo = pr.repository
    job, created = jobs.enqueue_review(
        source="rerun", owner=repo.owner, repo_name=repo.name, installation_id=repo.installation_id,
        pr_number=pr.pr_number, pr_title=pr.title, pr_author=pr.author,
        post_to_github=False,  # dashboard re-runs don't spam the PR
        requested_by=g.user.username,
    )
    jobs.start_worker(app)
    payload = jobs.job_status_payload(job)
    payload["created"] = created
    return jsonify(payload), 202


@app.route("/api/jobs/<int:job_id>", methods=["GET"])
def job_status(job_id):
    job = db.session.get(ReviewJob, job_id)
    if job is None:
        return jsonify({"ok": False, "status": "failed", "message": "Review job not found."}), 404
    return jsonify(jobs.job_status_payload(job))


@app.route("/health", methods=["GET"])
def health_check():
    try:
        db.session.execute(text("SELECT 1"))
    except Exception:
        log.exception("health check: database unreachable")
        return jsonify({"status": "database unavailable"}), 503
    return jsonify({"status": "ok", "worker": "running" if jobs.worker_alive() else "stopped"}), 200


if __name__ == "__main__":
    debug = os.getenv("FLASK_DEBUG") == "1"
    if debug:
        log.warning("FLASK_DEBUG=1: the debugger lets anyone who can reach this server run code. "
                    "Never use it while tunnelled with ngrok or hosted.")
    # With the reloader on, this file runs twice; only the child process should start the worker
    if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        jobs.start_worker(app)
    # macOS reserves port 5000 for AirPlay Receiver, so we default to 5001.
    app.run(port=int(os.getenv("PORT", "5001")), debug=debug, use_reloader=debug)
