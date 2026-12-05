"""
IMPACT ANALYZER (Phase 7b)
---------------------------
Answers: "this PR changed code, so what ELSE in the project uses it?"

How it works, in plain steps:
  1. From the diff, find functions/classes that were CHANGED, REMOVED,
     or had their PARAMETERS changed.
  2. Search every source file in a snapshot of the repository for those
     names, and collect where they are used.
  3. Hand the list to the AI (so its explanation is concrete) and save
     it for the dashboard.

Limits, stated honestly:
  - Search is by NAME, so unrelated code with the same name can match,
    and calls built dynamically (getattr, eval...) can be missed.
  - Definitions are understood for Python (exact, via `ast`) and
    JavaScript/TypeScript (pattern matching, approximate).
"""

import ast
import re

import context_builder as cb

# File types whose function/class definitions we understand
DEF_LANGS = {".py": "py", ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js", ".ts": "js", ".tsx": "js"}
# File types we search for usages
SEARCH_EXTS = set(DEF_LANGS) | {".html", ".htm", ".vue", ".java", ".go", ".rb", ".php", ".cs"}

# Names too common to search for: they would match everywhere and mean nothing
MIN_NAME_LENGTH = 4
GENERIC_NAMES = {
    "main", "init", "test", "tests", "setup", "run", "get", "set", "add", "name", "data",
    "value", "index", "app", "error", "print", "list", "open", "close", "start", "stop",
    "update", "delete", "create", "save", "load", "render", "handle", "handler", "callback",
    "wrapper", "helper", "result", "results", "response", "request", "config", "settings",
    "parse", "format", "check", "process", "default", "constructor", "toString", "length",
}

MAX_CANDIDATE_SYMBOLS = 30
MAX_SYMBOLS_SHOWN = 12
MAX_USAGES_STORED = 8
MAX_SNIPPET_CHARS = 140
PROMPT_MAX_CHARS = 8000
COMMENT_PREFIXES = ("#", "//", "/*", "*", "<!--")
KIND_PRIORITY = {"removed": 0, "signature_changed": 1, "changed": 2}

PY_DEF = re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\((.*)$")
PY_CLASS = re.compile(r"^\s*class\s+([A-Za-z_]\w*)")
JS_FUNC = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)")
JS_CLASS = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)")
JS_METHOD = re.compile(r"^\s+(?:static\s+)?(?:async\s+)?(?:get\s+|set\s+)?\*?\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*\{\s*$")
# Words that look like "name(...) {" but are control flow, not method definitions
_NOT_METHODS = {"if", "for", "while", "switch", "catch", "function", "return", "else", "with", "do", "try", "finally"}
JS_ARROW = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
    r"(?:async\s*)?(?:function\b[^(]*\(([^)]*)|\(([^)]*)\)\s*=>|([A-Za-z_$][\w$]*)\s*=>)"
)


# ---------------- Small helpers ----------------
def _ext(path):
    dot = path.rfind(".")
    return path[dot:].lower() if dot != -1 else ""


def def_language(path):
    return DEF_LANGS.get(_ext(path))


def is_searchable(path):
    """Should this file be part of the usage search?"""
    return (
        _ext(path) in SEARCH_EXTS
        and cb.skip_reason(path) is None
        and not path.startswith("/")
        and ".." not in path.split("/")
    )


def needs_impact_analysis(files):
    """Only download the repository if at least one changed file has code we understand."""
    return any(
        def_language(f.get("filename", "")) and f.get("patch") and not cb.skip_reason(f.get("filename", ""))
        for f in files
    )


def is_notable(symbol):
    """Worth showing: it is used somewhere, or it was removed / had its parameters changed."""
    return symbol["usage_count"] > 0 or symbol["kind"] in ("removed", "signature_changed")


def _norm_params(rest):
    params = rest.rsplit(")", 1)[0] if ")" in rest else rest
    return re.sub(r"\s+", "", params)


def _definition_in_line(line, lang):
    """If this line defines a function/class, returns (name, params); otherwise None."""
    if lang == "py":
        match = PY_DEF.match(line)
        if match:
            return match.group(1), _norm_params(match.group(2))
        match = PY_CLASS.match(line)
        return (match.group(1), "") if match else None

    match = JS_FUNC.match(line)
    if match:
        return match.group(1), _norm_params(match.group(2))
    match = JS_CLASS.match(line)
    if match:
        return match.group(1), ""
    match = JS_ARROW.match(line)
    if match:
        return match.group(1), _norm_params(match.group(2) or match.group(3) or match.group(4) or "")
    match = JS_METHOD.match(line)
    if match and match.group(1) not in _NOT_METHODS:
        return match.group(1), _norm_params(match.group(2))
    return None


# ---------------- Reading the diff ----------------
def _diff_info(patch, lang):
    """
    Walks one file's patch and collects:
      added_defs / removed_defs   {name: params} for definitions on +/- lines
      added_lines                 line numbers (in the new file) that were added
      delete_points               new-file line numbers where lines were removed
    """
    added_defs, removed_defs = {}, {}
    added_lines, delete_points = set(), set()
    new_line = None

    for line in patch.split("\n"):
        hunk = cb.HUNK_RE.match(line)
        if hunk:
            new_line = int(hunk.group(1))
            continue
        if new_line is None or line.startswith("\\"):
            continue

        if line.startswith("+"):
            added_lines.add(new_line)
            found = _definition_in_line(line[1:], lang)
            if found:
                added_defs[found[0]] = found[1]
            new_line += 1
        elif line.startswith("-"):
            delete_points.add(new_line)
            found = _definition_in_line(line[1:], lang)
            if found:
                removed_defs[found[0]] = found[1]
        else:
            new_line += 1

    return {"added_defs": added_defs, "removed_defs": removed_defs,
            "added_lines": added_lines, "delete_points": delete_points}


def _symbols_in_text(text, lang):
    """All function/class definitions in a file as (name, first_line, last_line)."""
    if lang == "py":
        try:
            tree = ast.parse(text)
        except Exception:
            tree = None
        if tree is not None:
            symbols = []
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    start = min([node.lineno] + [d.lineno for d in node.decorator_list])
                    symbols.append((node.name, start, node.end_lineno or node.lineno))
            return symbols

    # JavaScript/TypeScript (or Python that doesn't parse): a definition is
    # assumed to run until the next one starts, capped at 150 lines.
    lines = text.split("\n")
    starts = []
    for number, line in enumerate(lines, 1):
        found = _definition_in_line(line, lang)
        if found:
            starts.append((found[0], number))

    symbols = []
    for i, (name, start) in enumerate(starts):
        next_start = starts[i + 1][1] if i + 1 < len(starts) else len(lines) + 1
        symbols.append((name, start, min(next_start - 1, start + 150)))
    return symbols


def _touched_symbols(symbols, info):
    """Definitions whose body contains an added line or a deletion."""
    touched = [
        (name, start, end) for name, start, end in symbols
        if any(start <= n <= end for n in info["added_lines"])
        or any(start < p <= end for p in info["delete_points"])
    ]
    # If a class AND one of its methods both changed, keep only the method
    return [
        s for s in touched
        if not any(
            o is not s and s[1] <= o[1] and o[2] <= s[2] and (s[1], s[2]) != (o[1], o[2])
            for o in touched
        )
    ]


# ---------------- Main analysis ----------------
def unavailable(reason):
    return {"available": False, "partial": False, "note": reason,
            "searched_files": 0, "symbols": [], "ignored": []}


def analyze_impact(files, snapshot):
    """
    files:    the PR's changed files (GitHub API list)
    snapshot: result of download_repo_snapshot() with ok == True

    Returns a dict that is saved in the database and shown on the dashboard.
    """
    repo_files = snapshot["files"]

    # Pass 1: read every changed file's diff
    infos = []
    all_added_names = set()
    for f in files:
        name = f.get("filename", "")
        lang = def_language(name)
        if not lang or not f.get("patch") or cb.skip_reason(name):
            continue
        info = _diff_info(f["patch"], lang)
        infos.append((f, lang, info))
        all_added_names |= set(info["added_defs"])

    # Pass 2: decide what happened to each definition
    candidates = {}

    def remember(name, kind, file, old_params=None, new_params=None):
        current = candidates.get(name)
        if current is None or KIND_PRIORITY[kind] < KIND_PRIORITY[current["kind"]]:
            candidates[name] = {"kind": kind, "file": file, "old_params": old_params, "new_params": new_params}

    for f, lang, info in infos:
        filename = f["filename"]
        new_text = None if f.get("status") == "removed" else repo_files.get(filename)
        symbols = _symbols_in_text(new_text, lang) if new_text else []
        names_now = {n for n, _, _ in symbols}
        added, removed = info["added_defs"], info["removed_defs"]

        for name, old_params in removed.items():
            if name in added:
                if added[name] != old_params:
                    remember(name, "signature_changed", filename, old_params, added[name])
            elif name not in names_now and name not in all_added_names:
                remember(name, "removed", filename)

        for name, _, _ in _touched_symbols(symbols, info):
            if name in added and name not in removed:
                continue  # brand-new definition: nothing existing can depend on it yet
            remember(name, "changed", filename)

    # Skip names that would match everywhere
    ignored = sorted(n for n in candidates if len(n) < MIN_NAME_LENGTH or n.lower() in GENERIC_NAMES)
    ordered = sorted((n for n in candidates if n not in ignored),
                     key=lambda n: (KIND_PRIORITY[candidates[n]["kind"]], n))
    names = ordered[:MAX_CANDIDATE_SYMBOLS]

    result = {
        "available": True,
        "partial": bool(snapshot.get("partial")),
        "note": snapshot.get("reason") if snapshot.get("partial") else None,
        "searched_files": len(repo_files),
        "symbols": [],
        "ignored": ignored,
    }
    if not names:
        return result

    # Pass 3: search the repository for each name
    pattern = re.compile(r"(?<![\w$])(" + "|".join(re.escape(n) for n in names) + r")(?![\w$])")
    counts = {n: 0 for n in names}
    other_files = {n: [] for n in names}
    same_file = {n: [] for n in names}

    for path, text in sorted(repo_files.items()):
        if not any(n in text for n in names):  # quick check before the slow per-line scan
            continue
        scan_lang = "py" if path.endswith(".py") else "js"

        for number, line in enumerate(text.split("\n"), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith(COMMENT_PREFIXES):
                continue
            found = {m.group(1) for m in pattern.finditer(line)}
            if not found:
                continue

            definition = _definition_in_line(line, scan_lang)
            for name in found:
                if definition and definition[0] == name:
                    continue  # that's the definition itself, not a usage
                counts[name] += 1
                bucket = same_file if path == candidates[name]["file"] else other_files
                if len(bucket[name]) < MAX_USAGES_STORED:
                    bucket[name].append({"file": path, "line": number, "text": stripped[:MAX_SNIPPET_CHARS]})

    symbols = []
    for name in names:
        info = candidates[name]
        symbols.append({
            "name": name,
            "kind": info["kind"],
            "file": info["file"],
            "old_params": info["old_params"],
            "new_params": info["new_params"],
            "usage_count": counts[name],
            "usages": (other_files[name] + same_file[name])[:MAX_USAGES_STORED],
        })

    symbols.sort(key=lambda s: (KIND_PRIORITY[s["kind"]], -s["usage_count"], s["name"]))
    result["symbols"] = symbols[:MAX_SYMBOLS_SHOWN]
    return result


# ---------------- Turning results into text ----------------
def _kind_sentence(symbol):
    if symbol["kind"] == "removed":
        return "was REMOVED or renamed"
    if symbol["kind"] == "signature_changed":
        return f"now takes different parameters (was ({symbol['old_params']}), now ({symbol['new_params']}))"
    return "was changed"


def format_impact_for_prompt(impact):
    """The block of text the AI reads. Empty string when there's nothing to say."""
    if not impact or not impact.get("available") or not impact["symbols"]:
        return ""

    lines = ["Functions/classes changed by this pull request, and where else the repository uses them "
             "(found by searching for the name):"]
    quiet = []
    for s in impact["symbols"]:
        if not is_notable(s):
            quiet.append(s["name"])
            continue
        places = "no other usages found" if s["usage_count"] == 0 else f"used in {s['usage_count']} place(s)"
        lines.append(f"- `{s['name']}` (defined in {s['file']}) {_kind_sentence(s)}; {places}:")
        for u in s["usages"]:
            lines.append(f"    {u['file']}:{u['line']}: {u['text']}")
    if quiet:
        lines.append(f"- No other usages found for: {', '.join(quiet)}")
    if impact["partial"]:
        lines.append("(Only part of the repository could be searched, so this list may be incomplete.)")
    lines.append("(Matched by name only, so a match can occasionally be unrelated code.)")

    return "\n".join(lines)[:PROMPT_MAX_CHARS]


def impact_markdown(impact, max_symbols=5, max_usages=3):
    """A short 'what else could this affect' section for the GitHub comment."""
    if not impact or not impact.get("available"):
        return ""
    notable = [s for s in impact["symbols"] if is_notable(s)][:max_symbols]
    if not notable:
        return ""

    lines = ["### What else this could affect"]
    for s in notable:
        warn = "⚠️ " if s["kind"] in ("removed", "signature_changed") else ""
        count = s["usage_count"]
        used = "not used anywhere else" if count == 0 else f"used in {count} other place{'s' if count != 1 else ''}"
        lines.append(f"- {warn}`{s['name']}` {_kind_sentence(s)}, {used}.")
        for u in s["usages"][:max_usages]:
            lines.append(f"  - `{u['file']}:{u['line']}`")
    lines.append("_Found by searching for the name, so a few matches may be unrelated code._")
    return "\n".join(lines)
