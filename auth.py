"""
ACCOUNTS AND LOGIN (Phase 8a)
------------------------------
Replaces the old browser password popup with a real login page.

How it works, in plain terms:
  * Accounts live in the `users` table. There is NO public sign-up: an admin
    creates each account and hands over a temporary password, which the user
    must change at first login.
  * Passwords are stored only as salted scrypt hashes, never as text.
  * After login, Flask puts the user's id in a SIGNED cookie. The browser can
    read it but can't change it without breaking the signature.
  * Every form/button that changes something sends a secret CSRF token, so a
    malicious website can't make your browser do things on your behalf.
  * Repeated wrong passwords are slowed down (login throttling).
  * Changing a password, or disabling an account, logs that user out everywhere.

Every page needs login by default; only the few paths in PUBLIC_PATHS don't.
"""

import hashlib
import hmac
import logging
import os
import re
import secrets
from datetime import datetime, timedelta
from functools import wraps

from flask import (Blueprint, abort, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import settings
from database import db
from models import LoginAttempt, User

log = logging.getLogger("veriflow.auth")
auth_bp = Blueprint("auth", __name__)

# Reachable without logging in. /webhook has its own signature check;
# /health is for the hosting platform's uptime checks.
PUBLIC_PATHS = {"/login", "/health", "/webhook"}
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
TOO_COMMON = {"password1234", "1234567890", "qwertyuiop", "admin12345", "letmein1234", "iloveyou123"}


# ---------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------
def hash_password(password):
    try:
        return generate_password_hash(password, method="scrypt")
    except (ValueError, AttributeError):  # a few Python builds ship without scrypt
        return generate_password_hash(password, method="pbkdf2:sha256")


def verify_password(stored_hash, password):
    try:
        return check_password_hash(stored_hash, password)
    except ValueError:
        return False


# Checked when the username doesn't exist, so "unknown user" and "wrong
# password" take the same time and can't be told apart.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def password_problem(password, username=""):
    """Returns a message if the password is too weak, else None."""
    if len(password) < settings.MIN_PASSWORD_LENGTH:
        return f"Use at least {settings.MIN_PASSWORD_LENGTH} characters."
    if username and password.lower() == username.lower():
        return "The password can't be the same as the username."
    if password.lower() in TOO_COMMON or len(set(password)) < 4:
        return "That password is too easy to guess."
    return None


def _stamp(user):
    """Changes whenever the password changes, so old sessions stop working."""
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:16]


# ---------------------------------------------------------------
# CSRF protection
# ---------------------------------------------------------------
def csrf_token():
    token = session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf"] = token
    return token


def check_csrf():
    """Runs before every request that changes data."""
    if request.method in ("GET", "HEAD", "OPTIONS") or request.path == "/webhook":
        return None
    sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
    expected = session.get("csrf") or ""
    if expected and hmac.compare_digest(sent, expected):
        return None
    log.warning("CSRF check failed path=%s ip=%s", request.path, request.remote_addr)
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "message": "Security check failed. Reload the page and try again."}), 403
    abort(403)


# ---------------------------------------------------------------
# Who is logged in?
# ---------------------------------------------------------------
def _load_user():
    g.user = None
    uid = session.get("uid")
    if not uid:
        return
    user = db.session.get(User, uid)
    if user and user.is_active and hmac.compare_digest(session.get("pws", ""), _stamp(user)):
        g.user = user
    else:
        session.clear()  # disabled, deleted, or password changed since this session started


def enforce_login():
    """Runs before every request: everything except PUBLIC_PATHS needs a login."""
    g.user = None
    path = request.path
    if path.startswith("/static/") or path in ("/health", "/webhook"):
        return None

    _load_user()
    if path == "/login":
        return None

    if g.user is None:
        if path.startswith("/api/"):
            return jsonify({"ok": False, "message": "Your session ended. Please sign in again."}), 401
        target = request.full_path.rstrip("?") if request.method == "GET" else None
        return redirect(url_for("auth.login", next=target))

    if g.user.must_change_password and path not in ("/account", "/logout"):
        return redirect(url_for("auth.account"))
    return None


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None or not g.user.is_admin:
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def safe_next(target):
    """Only allow redirects to pages on THIS site (blocks 'open redirect' tricks)."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return url_for("repos_page")
    return target


# ---------------------------------------------------------------
# Slowing down password guessing
# ---------------------------------------------------------------
def _recent(column, value):
    since = datetime.utcnow() - timedelta(minutes=settings.LOGIN_WINDOW_MINUTES)
    return LoginAttempt.query.filter(column == value, LoginAttempt.created_at >= since).count()


def is_throttled(username, ip):
    return (_recent(LoginAttempt.username, username) >= settings.LOGIN_MAX_FAILURES
            or _recent(LoginAttempt.ip, ip) >= settings.LOGIN_MAX_FAILURES_PER_IP)


def record_failure(username, ip):
    db.session.add(LoginAttempt(username=username[:64], ip=(ip or "?")[:64]))
    db.session.commit()


# ---------------------------------------------------------------
# Pages
# ---------------------------------------------------------------
@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(url_for("repos_page"))

    next_url = request.values.get("next", "")
    if request.method == "GET":
        return render_template("login.html", next_url=next_url, error=None)

    username = (request.form.get("username") or "").strip().lower()[:64]
    password = request.form.get("password") or ""
    ip = request.remote_addr or "?"

    if is_throttled(username, ip):
        log.warning("login throttled username=%r ip=%s", username, ip)
        minutes = settings.LOGIN_WINDOW_MINUTES
        return render_template("login.html", next_url=next_url,
                               error=f"Too many failed attempts. Please wait about {minutes} minutes and try again."), 429

    user = User.query.filter_by(username=username).first()
    password_ok = verify_password(user.password_hash if user else _DUMMY_HASH, password)

    if not (user and user.is_active and password_ok):
        record_failure(username, ip)
        log.warning("login failed username=%r ip=%s", username, ip)
        return render_template("login.html", next_url=next_url,
                               error="Wrong username or password."), 401

    session.clear()  # a fresh session on every login
    session["uid"] = user.id
    session["pws"] = _stamp(user)
    session["csrf"] = secrets.token_urlsafe(32)
    session.permanent = True
    user.last_login_at = datetime.utcnow()
    LoginAttempt.query.filter_by(username=username).delete(synchronize_session=False)
    db.session.commit()
    log.info("login ok user=%s ip=%s", user.username, ip)
    return redirect(safe_next(next_url))


@auth_bp.route("/logout", methods=["POST"])
def logout():
    if g.user is not None:
        log.info("logout user=%s", g.user.username)
    session.clear()
    return redirect(url_for("auth.login"))


@auth_bp.route("/account", methods=["GET", "POST"])
def account():
    user = g.user
    error = None
    if request.method == "POST":
        current = request.form.get("current_password") or ""
        new = request.form.get("new_password") or ""
        confirm = request.form.get("confirm_password") or ""
        ip = request.remote_addr or "?"

        if is_throttled(user.username, ip):
            error = "Too many failed attempts. Please wait a few minutes."
        elif not verify_password(user.password_hash, current):
            record_failure(user.username, ip)
            error = "Your current password isn't correct."
        elif new != confirm:
            error = "The two new passwords don't match."
        elif new == current:
            error = "Choose a different password from the current one."
        else:
            error = password_problem(new, user.username)

        if error is None:
            user.password_hash = hash_password(new)
            user.must_change_password = False
            db.session.commit()
            session["pws"] = _stamp(user)  # keep THIS session; every other one is signed out
            log.info("password changed user=%s", user.username)
            flash("Your password was updated.", "success")
            return redirect(url_for("repos_page"))
        return render_template("account.html", error=error, forced=user.must_change_password), 400

    return render_template("account.html", error=None, forced=user.must_change_password)


# ---------------------------------------------------------------
# Admin: manage users
# ---------------------------------------------------------------
def _users_page(new_credentials=None, error=None, status=200):
    users = User.query.order_by(User.username).all()
    return render_template("users.html", users=users, new_credentials=new_credentials, error=error), status


@auth_bp.route("/admin/users")
@admin_required
def users_page():
    return _users_page()


@auth_bp.route("/admin/users/create", methods=["POST"])
@admin_required
def create_user():
    username = (request.form.get("username") or "").strip().lower()
    role = "admin" if request.form.get("role") == "admin" else "member"

    if not USERNAME_RE.match(username):
        return _users_page(error="Usernames are 3-32 characters: lowercase letters, numbers, dots, dashes, underscores.", status=400)
    if User.query.filter_by(username=username).first():
        return _users_page(error="That username is already taken.", status=400)

    temp_password = secrets.token_urlsafe(9)
    db.session.add(User(username=username, password_hash=hash_password(temp_password),
                        role=role, must_change_password=True))
    db.session.commit()
    log.info("user created by=%s new_user=%s role=%s", g.user.username, username, role)
    # Shown once, on this page only: it is never stored or logged in readable form
    return _users_page(new_credentials={"username": username, "password": temp_password, "what": "created"})


@auth_bp.route("/admin/users/<int:user_id>/reset", methods=["POST"])
@admin_required
def reset_user_password(user_id):
    user = db.session.get(User, user_id) or abort(404)
    if user.id == g.user.id:
        return _users_page(error="Change your own password from the Account page.", status=400)

    temp_password = secrets.token_urlsafe(9)
    user.password_hash = hash_password(temp_password)
    user.must_change_password = True
    db.session.commit()
    log.info("password reset by=%s user=%s", g.user.username, user.username)
    return _users_page(new_credentials={"username": user.username, "password": temp_password, "what": "reset"})


@auth_bp.route("/admin/users/<int:user_id>/toggle", methods=["POST"])
@admin_required
def toggle_user(user_id):
    user = db.session.get(User, user_id) or abort(404)
    if user.id == g.user.id:
        return _users_page(error="You can't disable your own account.", status=400)

    user.is_active = not user.is_active
    db.session.commit()
    log.info("user %s by=%s user=%s", "enabled" if user.is_active else "disabled", g.user.username, user.username)
    flash(f"{user.username} was {'enabled' if user.is_active else 'disabled'}.", "success")
    return redirect(url_for("auth.users_page"))


# ---------------------------------------------------------------
# Wiring and first-run setup
# ---------------------------------------------------------------
def init_auth(app):
    app.register_blueprint(auth_bp)
    app.before_request(enforce_login)   # who are you?
    app.before_request(check_csrf)      # is this request really from our own pages?
    app.context_processor(lambda: {"csrf_token": csrf_token, "current_user": g.get("user"),
                                   "min_password_length": settings.MIN_PASSWORD_LENGTH})


def bootstrap_admin():
    """
    On the very first start (no users yet) create the first admin from .env.
    After that the .env password is ignored: change it on the Account page.
    """
    if User.query.count() > 0:
        return

    username = (os.getenv("ADMIN_USERNAME") or "admin").strip().lower()
    password = os.getenv("ADMIN_PASSWORD") or os.getenv("DASHBOARD_PASSWORD")  # old name still accepted
    if not password:
        raise RuntimeError("No accounts exist yet. Add ADMIN_PASSWORD=<a strong password> to .env to create the first admin.")
    problem = password_problem(password, username)
    if problem:
        raise RuntimeError(f"ADMIN_PASSWORD in .env is too weak: {problem}")

    db.session.add(User(username=username, password_hash=hash_password(password), role="admin"))
    db.session.commit()
    log.info("first admin account created: %s", username)
