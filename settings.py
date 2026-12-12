"""
SETTINGS
---------
Every tunable value lives here, read from environment variables (.env).
Code elsewhere reads them as `settings.NAME` at the moment it needs them,
so there is one place to look when you want to change a limit.

APP_ENV decides how strict the server is:
  development  (default)  friendly for your own machine
  production              HTTPS enforced, secure cookies, required secrets
"""

import os
from dotenv import load_dotenv

load_dotenv()


def _bool(name, default):
    value = os.getenv(name)
    return default if value is None else value.strip().lower() in ("1", "true", "yes", "on")


def _int(name, default):
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
IS_PRODUCTION = APP_ENV == "production"

SECRET_KEY = os.getenv("SECRET_KEY")        # signs login cookies; REQUIRED in production
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# Behind a hosting platform's proxy, the real client address and "https"
# arrive in X-Forwarded-* headers. Only trust them when we know a proxy is there.
TRUST_PROXY = _bool("TRUST_PROXY", IS_PRODUCTION)
FORCE_HTTPS = _bool("FORCE_HTTPS", IS_PRODUCTION)

# --- Review limits (protect your free AI quota) ---
MAX_REVIEWS_PER_DAY = _int("MAX_REVIEWS_PER_DAY", 30)                  # all repos together; 0 = no limit
MAX_REVIEWS_PER_REPO_PER_DAY = _int("MAX_REVIEWS_PER_REPO_PER_DAY", 15)  # per repository; 0 = no limit

# --- Background job queue ---
JOB_STALE_MINUTES = _int("JOB_STALE_MINUTES", 10)   # a 'running' job older than this is presumed dead
JOB_MAX_ATTEMPTS = _int("JOB_MAX_ATTEMPTS", 3)      # a job that keeps getting interrupted is abandoned
SINGLE_INSTANCE = _bool("SINGLE_INSTANCE", True)    # exactly one server process? then restarts recover jobs instantly
WORKER_POLL_SECONDS = _int("WORKER_POLL_SECONDS", 2)

# --- Gemini ---
GEMINI_TIMEOUT_SECONDS = _int("GEMINI_TIMEOUT_SECONDS", 60)   # one request; a hard deadline wraps it

# --- Accounts and login ---
SESSION_HOURS = _int("SESSION_HOURS", 12)
MIN_PASSWORD_LENGTH = _int("MIN_PASSWORD_LENGTH", 10)
LOGIN_MAX_FAILURES = _int("LOGIN_MAX_FAILURES", 5)         # per username, inside the window below
LOGIN_MAX_FAILURES_PER_IP = _int("LOGIN_MAX_FAILURES_PER_IP", 20)
LOGIN_WINDOW_MINUTES = _int("LOGIN_WINDOW_MINUTES", 10)
