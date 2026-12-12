"""
PRODUCTION SERVER SETTINGS (gunicorn)
--------------------------------------
Start with:   gunicorn -c gunicorn.conf.py app:app
(Set APP_ENV=production and the other variables from .env.example first.)

Why these numbers:
  * ONE worker process with several threads is the safe default. The review
    queue is durable and safe with more workers too, but each extra worker
    runs its own review at the same time, which uses your free AI quota faster.
    If you ever raise WEB_CONCURRENCY above 1, also set SINGLE_INSTANCE=false.
  * Do NOT turn on `preload_app`: the background review worker has to start
    INSIDE each worker process, and a thread started before the fork is lost.
"""

import os

bind = f"0.0.0.0:{os.getenv('PORT', '8000')}"
workers = int(os.getenv("WEB_CONCURRENCY", "1"))
worker_class = "gthread"
threads = int(os.getenv("GUNICORN_THREADS", "8"))
timeout = 120            # a worker that stops responding for this long is restarted
graceful_timeout = 30    # time allowed to finish current requests on shutdown
keepalive = 5
accesslog = "-"          # request log to stdout
errorlog = "-"           # error log to stdout


def post_worker_init(worker):
    """Runs inside every worker once the app is loaded: start the review queue worker."""
    from jobs import start_worker
    start_worker(worker.wsgi)
