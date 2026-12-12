"""
DATABASE MODELS
----------------
Each class below becomes one MySQL table. SQLAlchemy reads these
Python classes and generates the actual "CREATE TABLE" SQL for us —
we never write raw SQL by hand.

Schema shape (see Phase 4 study notes):
  Repository  --(has many)-->  PullRequest
  PullRequest --(has many)-->  Review
  Review      --(has many)-->  ReviewFinding
"""

from datetime import datetime
from database import db


class Repository(db.Model):
    __tablename__ = "repositories"

    id = db.Column(db.Integer, primary_key=True)
    owner = db.Column(db.String(255), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    installation_id = db.Column(db.String(255), nullable=False)

    # "relationship" doesn't create a column — it just gives us a
    # convenient way to write repo.pull_requests in Python and get
    # back all related rows, without writing a JOIN ourselves.
    pull_requests = db.relationship("PullRequest", backref="repository", lazy=True)


class PullRequest(db.Model):
    __tablename__ = "pull_requests"

    id = db.Column(db.Integer, primary_key=True)
    repo_id = db.Column(db.Integer, db.ForeignKey("repositories.id"), nullable=False)
    pr_number = db.Column(db.Integer, nullable=False)
    title = db.Column(db.String(500), nullable=False)
    author = db.Column(db.String(255), nullable=False)
    status = db.Column(db.String(50), default="reviewed")  # reviewed / pending / failed

    reviews = db.relationship("Review", backref="pull_request", lazy=True)


class Review(db.Model):
    __tablename__ = "reviews"

    id = db.Column(db.Integer, primary_key=True)
    pr_id = db.Column(db.Integer, db.ForeignKey("pull_requests.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    plain_english_summary = db.Column(db.Text)
    impact_summary = db.Column(db.Text)
    raw_llm_response = db.Column(db.Text)  # full JSON, kept for debugging/audit
    scope_json = db.Column(db.Text)  # what the AI did / didn't look at (Phase 7a)
    impact_json = db.Column(db.Text)  # where changed code is used elsewhere (Phase 7b)

    findings = db.relationship("ReviewFinding", backref="review", lazy=True)


class ReviewFinding(db.Model):
    __tablename__ = "review_findings"

    id = db.Column(db.Integer, primary_key=True)
    review_id = db.Column(db.Integer, db.ForeignKey("reviews.id"), nullable=False)
    file_path = db.Column(db.String(500))
    line_number = db.Column(db.Integer)
    severity = db.Column(db.String(50))  # critical / warning / suggestion
    issue = db.Column(db.Text)
    why_it_matters = db.Column(db.Text)
    suggested_fix = db.Column(db.Text)


# ---------------------------------------------------------------
# Phase 8a: accounts, login protection, and the review queue
# (all three are NEW tables, so db.create_all() adds them automatically)
# ---------------------------------------------------------------
class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)   # never the password itself
    role = db.Column(db.String(20), nullable=False, default="member")  # "admin" or "member"
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    must_change_password = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_login_at = db.Column(db.DateTime)

    @property
    def is_admin(self):
        return self.role == "admin"


class LoginAttempt(db.Model):
    """One row per FAILED login. Counting recent rows is how we slow down password guessing."""
    __tablename__ = "login_attempts"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), index=True)
    ip = db.Column(db.String(64), index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class ReviewJob(db.Model):
    """
    One row = one review waiting to run (or already run). Because the queue
    lives in the database, a server restart doesn't lose pending reviews.
    Status flow: queued -> running -> done | failed | skipped
    """
    __tablename__ = "review_jobs"

    id = db.Column(db.Integer, primary_key=True)
    delivery_id = db.Column(db.String(64), unique=True)   # GitHub's unique id per delivery; stops duplicates
    source = db.Column(db.String(20), nullable=False)      # "webhook" or "rerun"
    owner = db.Column(db.String(255), nullable=False)
    repo_name = db.Column(db.String(255), nullable=False)
    installation_id = db.Column(db.String(255), nullable=False)
    pr_number = db.Column(db.Integer, nullable=False)
    pr_title = db.Column(db.String(500))
    pr_author = db.Column(db.String(255))
    post_to_github = db.Column(db.Boolean, nullable=False, default=True)
    requested_by = db.Column(db.String(64))                # dashboard user for re-runs
    status = db.Column(db.String(20), nullable=False, default="queued", index=True)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    worker = db.Column(db.String(100))
    message = db.Column(db.Text)
    review_id = db.Column(db.Integer)                      # the review this job produced
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    started_at = db.Column(db.DateTime)
    finished_at = db.Column(db.DateTime)
