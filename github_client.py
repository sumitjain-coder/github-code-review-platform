"""
GITHUB CLIENT MODULE
---------------------
Everything related to talking to GitHub's API lives here, separate
from our Flask routes and separate from our AI logic. This keeps
each file focused on one job — a good habit for any real project.

Concepts used here (see Phase 3 study notes):
1. We sign a short-lived JWT using our App's private key (.pem file)
   to prove "we are legitimately this GitHub App."
2. We exchange that JWT for an "installation access token" — a
   temporary token scoped to the specific repo(s) our app is
   installed on. This is what we actually use for real API calls.
"""

import os
import time
import jwt  # from the PyJWT package
import requests
from urllib.parse import quote
from dotenv import load_dotenv

load_dotenv()

GITHUB_APP_ID = os.getenv("GITHUB_APP_ID")
PRIVATE_KEY_PATH = os.getenv("GITHUB_PRIVATE_KEY_PATH")

GITHUB_API_BASE = "https://api.github.com"

# Every network call gets a timeout. Without one, a stuck connection
# would hang the background review forever.
REQUEST_TIMEOUT = 30
MAX_FILE_BYTES = 300_000  # skip files bigger than this when fetching context


def _load_private_key():
    with open(PRIVATE_KEY_PATH, "r") as key_file:
        return key_file.read()


def generate_app_jwt():
    """
    Creates a short-lived (10 minute) signed token proving we are
    legitimately this GitHub App. This is NOT used for normal API
    calls — it's only used once, to request an installation token.
    """
    private_key = _load_private_key()
    now = int(time.time())

    payload = {
        "iat": now - 60,       # issued-at, backdated slightly to avoid clock drift issues
        "exp": now + (10 * 60),  # expires in 10 minutes (GitHub's max allowed)
        "iss": GITHUB_APP_ID,  # who is issuing this token (our App ID)
    }

    return jwt.encode(payload, private_key, algorithm="RS256")


def get_installation_token(installation_id):
    """
    Exchanges our App-level JWT for a temporary token scoped to one
    specific installation (i.e., one specific set of repos). This is
    the token we'll actually use to fetch diffs and post comments.
    """
    app_jwt = generate_app_jwt()

    url = f"{GITHUB_API_BASE}/app/installations/{installation_id}/access_tokens"
    headers = {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
    }

    response = requests.post(url, headers=headers, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()  # raises an error if something went wrong

    return response.json()["token"]


def fetch_pr_files(owner, repo, pr_number, installation_token):
    """
    Fetches the raw list of changed files in a PR, each with its
    filename and patch. We keep this "raw" so callers can use the
    patches both for building AI prompt text AND for diff-position
    mapping (Phase 5) — two different uses of the same data.
    """
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls/{pr_number}/files"
    headers = {
        "Authorization": f"Bearer {installation_token}",
        "Accept": "application/vnd.github+json",
    }

    response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.json()


def build_diff_text(files):
    """
    Combines each file's patch into one text block suitable for
    sending to the AI. Files with no patch (e.g. binary files) are
    skipped.
    """
    combined_diff_parts = []
    for file in files:
        filename = file.get("filename")
        patch = file.get("patch")
        if patch:
            combined_diff_parts.append(f"--- {filename} ---\n{patch}")

    return "\n\n".join(combined_diff_parts)


def get_pr_diff(owner, repo, pr_number, installation_token):
    """
    Convenience function kept for backwards compatibility: fetches
    files and immediately returns the combined diff text.
    """
    files = fetch_pr_files(owner, repo, pr_number, installation_token)
    return build_diff_text(files)


def post_pr_review(owner, repo, pr_number, installation_token, body, comments):
    """
    Posts a full "review" — a general summary comment (body) plus a
    list of inline comments attached to exact lines. Each item in
    "comments" must be a dict: {"path": ..., "position": ..., "body": ...}

    event="COMMENT" means this just leaves feedback without formally
    approving or requesting changes — the right choice for an
    automated bot rather than a human decision.
    """
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls/{pr_number}/reviews"
    headers = {
        "Authorization": f"Bearer {installation_token}",
        "Accept": "application/vnd.github+json",
    }

    payload = {
        "body": body,
        "event": "COMMENT",
        "comments": comments,
    }

    response = requests.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.json()


def post_pr_comment(owner, repo, pr_number, installation_token, body):
    """
    Posts a single, simple comment (no inline attachments). Kept
    around as a fallback for cases where inline commenting isn't
    possible (e.g. every finding failed to map to a diff position).
    """
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/issues/{pr_number}/comments"
    headers = {
        "Authorization": f"Bearer {installation_token}",
        "Accept": "application/vnd.github+json",
    }

    response = requests.post(url, headers=headers, json={"body": body}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()

    return response.json()


def get_pr_head_sha(owner, repo, pr_number, installation_token):
    """The newest commit on the PR. We read file contents at THIS commit
    so the AI sees the new version of the code, not the old one."""
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls/{pr_number}"
    headers = {
        "Authorization": f"Bearer {installation_token}",
        "Accept": "application/vnd.github+json",
    }
    response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.json()["head"]["sha"]


def fetch_file_content(owner, repo, path, ref, installation_token):
    """
    Returns the text of one file at a given commit, or None if it can't be
    used (missing, too big, or not text). Never raises: a missing context
    file should downgrade that file to "diff only", not fail the review.
    """
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/contents/{quote(path, safe='/')}"
    headers = {
        "Authorization": f"Bearer {installation_token}",
        # "raw" returns the file text directly instead of base64 JSON
        "Accept": "application/vnd.github.raw+json",
    }

    try:
        response = requests.get(url, headers=headers, params={"ref": ref},
                                timeout=REQUEST_TIMEOUT, stream=True)
    except requests.RequestException:
        return None

    try:
        if response.status_code != 200:
            return None

        declared = response.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > MAX_FILE_BYTES:
            return None

        chunks, size = [], 0
        for chunk in response.iter_content(chunk_size=65536):
            size += len(chunk)
            if size > MAX_FILE_BYTES:
                return None
            chunks.append(chunk)
    except requests.RequestException:
        return None
    finally:
        response.close()

    try:
        return b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        return None  # binary file
