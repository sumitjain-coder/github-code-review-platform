"""
LOGGING
--------
Real log lines (time, level, which part of the app) instead of print().
Hosting platforms collect whatever is written to stdout, so that is where
we send it. Never log passwords, tokens, or API keys.
"""

import logging
import sys


def setup_logging(level="INFO"):
    root = logging.getLogger()
    if getattr(root, "_veriflow_configured", False):
        return  # already set up (this can be called more than once)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"))
    root.handlers[:] = [handler]
    root.setLevel(level)

    # Libraries get chatty at INFO; we only want their warnings
    for noisy in ("httpx", "httpcore", "urllib3", "google_genai", "google.genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    root._veriflow_configured = True
