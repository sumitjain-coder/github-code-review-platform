"""
CONTEXT BUILDER (Phase 7a)
---------------------------
Decides WHAT the AI gets to read for one pull request, within budgets
that keep reviews fast, cheap, and inside free-tier limits.

For every changed file we end up in exactly one of these buckets:
  full          whole file sent (small files)
  windowed      only ~40 lines around each change (big files)
  diff_only     only the changed lines (no extra context)
  skipped       ignored on purpose (lock files, images, minified code...)
  not_reviewed  couldn't fit or had no text diff

The result carries a "scope" summary, so the review can honestly say
what the AI did and did not look at.
"""

import re

# ---------------- Budgets (tune these freely) ----------------
MAX_CONTEXT_FILES = 15            # at most this many files get extra context
SMALL_FILE_MAX_LINES = 400        # up to this many lines -> send the whole file
WINDOW_LINES = 40                 # bigger files -> this many lines around each change
MAX_CONTEXT_CHARS_PER_FILE = 24_000
MAX_DIFF_CHARS_PER_FILE = 20_000
TOTAL_CHAR_BUDGET = 120_000       # diffs + context combined (~30k tokens)

# ---------------- Files we never send ----------------
SKIP_FILENAMES = {"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "go.sum"}
MINIFIED_SUFFIXES = (".min.js", ".min.css", ".map")
BINARY_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".svg", ".pdf", ".zip",
    ".gz", ".tar", ".woff", ".woff2", ".ttf", ".eot", ".mp3", ".mp4", ".mov",
)
SKIP_DIRS = {"node_modules", "vendor", "dist", ".venv", "venv", "__pycache__", "site-packages"}

HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def skip_reason(filename):
    """Returns why a file should be ignored, or None if it should be reviewed."""
    lower = filename.lower()
    base = lower.rsplit("/", 1)[-1]
    folders = set(lower.split("/")[:-1])

    if base in SKIP_FILENAMES or base.endswith(".lock"):
        return "lock file"
    if base.endswith(MINIFIED_SUFFIXES):
        return "minified or generated file"
    if base.endswith(BINARY_SUFFIXES):
        return "image, font, or binary file"
    if folders & SKIP_DIRS:
        return "dependency or build folder"
    return None


def _changed_ranges(patch):
    """Line ranges (in the NEW file) touched by this patch, from its @@ headers."""
    ranges = []
    for line in patch.split("\n"):
        match = HUNK_RE.match(line)
        if match:
            start = int(match.group(1))
            length = int(match.group(2)) if match.group(2) is not None else 1
            ranges.append((start, start + max(length, 1) - 1))
    return ranges


def _merge_windows(ranges, total_lines):
    """Expands each change by WINDOW_LINES either side and merges overlaps."""
    windows = []
    for start, end in sorted(ranges):
        low = max(1, start - WINDOW_LINES)
        high = min(total_lines, end + WINDOW_LINES)
        if low > high:
            continue
        if windows and low <= windows[-1][1] + 1:
            windows[-1] = (windows[-1][0], max(windows[-1][1], high))
        else:
            windows.append((low, high))
    return windows


def _number_lines(lines, first_line=1):
    # Showing real line numbers helps the AI report the right line later.
    return "\n".join(f"{n:>5} | {text}" for n, text in enumerate(lines, start=first_line))


def _render_windows(lines, windows):
    chunks = [_number_lines(lines[low - 1:high], first_line=low) for low, high in windows]
    return "\n  ...\n".join(chunks)


def build_review_context(files, fetch_file):
    """
    files:      the raw list from GitHub's "PR files" API
    fetch_file: a function(path) -> file text, or None if it can't be fetched

    Returns {"diff_text": str, "context_text": str, "scope": dict}.
    """
    scope = {"full": [], "windowed": [], "diff_only": [], "truncated": [],
             "skipped": [], "not_reviewed": []}

    # --- Step 1: drop files we never want to send ---
    candidates = []
    for f in files:
        name = f.get("filename", "")
        reason = skip_reason(name)
        if reason:
            scope["skipped"].append({"file": name, "reason": reason})
        elif not f.get("patch"):
            scope["not_reviewed"].append(
                {"file": name, "reason": "no text diff available (binary, rename only, or too large for GitHub to show)"}
            )
        else:
            candidates.append(f)

    # Biggest changes first: they matter most when the budget is tight
    candidates.sort(key=lambda f: f.get("changes", 0), reverse=True)

    # --- Step 2: add every diff we can afford ---
    budget = TOTAL_CHAR_BUDGET
    diff_parts = []
    included = []
    for f in candidates:
        name = f["filename"]
        patch = f["patch"]
        if len(patch) > MAX_DIFF_CHARS_PER_FILE:
            patch = patch[:MAX_DIFF_CHARS_PER_FILE] + "\n[... diff cut short ...]"
            scope["truncated"].append(name)

        part = f"--- {name} ---\n{patch}"
        if len(part) > budget:
            scope["not_reviewed"].append({"file": name, "reason": "over the size limit for a single review"})
            if name in scope["truncated"]:
                scope["truncated"].remove(name)
            continue

        budget -= len(part)
        diff_parts.append(part)
        included.append(f)

    # --- Step 3: with the budget left, add surrounding code ---
    context_parts = []
    for index, f in enumerate(included):
        name = f["filename"]

        if index >= MAX_CONTEXT_FILES or f.get("status") == "removed":
            scope["diff_only"].append(name)
            continue

        try:
            content = fetch_file(name)
        except Exception:
            content = None
        if content is None:
            scope["diff_only"].append(name)
            continue

        lines = content.splitlines()
        if len(lines) <= SMALL_FILE_MAX_LINES:
            mode, label, text = "full", "full file", _number_lines(lines)
        else:
            windows = _merge_windows(_changed_ranges(f["patch"]), len(lines))
            mode, label, text = "windowed", "lines around the changes", _render_windows(lines, windows)

        if len(text) > MAX_CONTEXT_CHARS_PER_FILE:
            text = text[:MAX_CONTEXT_CHARS_PER_FILE] + "\n[... context cut short ...]"

        if len(text) > budget:
            scope["diff_only"].append(name)
            continue

        budget -= len(text)
        context_parts.append(f"=== {name} ({label}) ===\n{text}")
        scope[mode].append(name)

    return {
        "diff_text": "\n\n".join(diff_parts),
        "context_text": "\n\n".join(context_parts),
        "scope": scope,
    }


# ---------------- Scope reporting ----------------
def needs_note(scope):
    """True when the AI saw less than everything, so the review should say so."""
    return bool(scope["diff_only"] or scope["truncated"] or scope["skipped"] or scope["not_reviewed"])


def _name_list(names, limit=5):
    shown = ", ".join(f"`{n}`" for n in names[:limit])
    extra = len(names) - limit
    return shown + (f" and {extra} more" if extra > 0 else "")


def scope_note_markdown(scope):
    """A short 'Review scope' section for the GitHub comment (empty if nothing was trimmed)."""
    if not needs_note(scope):
        return ""

    analysed = len(scope["full"]) + len(scope["windowed"])
    lines = ["### Review scope", f"- {analysed} file(s) reviewed together with the surrounding code."]

    if scope["diff_only"]:
        lines.append(f"- Reviewed from the changed lines only: {_name_list(scope['diff_only'])}")
    if scope["truncated"]:
        lines.append(f"- Very long change, only the first part was read: {_name_list(scope['truncated'])}")
    skipped = scope["skipped"] + scope["not_reviewed"]
    if skipped:
        details = ", ".join(f"`{s['file']}` ({s['reason']})" for s in skipped[:5])
        extra = len(skipped) - 5
        lines.append(f"- Not reviewed: {details}" + (f" and {extra} more" if extra > 0 else ""))

    return "\n".join(lines)
