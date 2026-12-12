# VeriFlow — AI-Powered GitHub Code Review Platform — Learning & Build Roadmap

**Stack:** Python (Flask) · MySQL (SQLAlchemy) · HTML/CSS/JS (Jinja templates) · Gemini API · gunicorn
**Approach:** Each phase builds a working, demoable increment. Don't move to the next phase until the current one runs end-to-end.
**Status legend:** ✅ done · 🧪 built, waiting for your own test run · 🔜 next · 🗓 planned · 💡 backlog

*Last updated after Phase 8a.*

---

## Status board

| Phase | What | Status |
|---|---|---|
| 0 | Foundations | ✅ |
| 1 | Manual proof of concept (Gemini) | ✅ |
| 2 | GitHub App + webhook skeleton | ✅ |
| 3 | Webhook → diff → LLM → comment (MVP) | ✅ |
| 4 | MySQL persistence | ✅ |
| 5 | Inline comments at exact lines | ✅ |
| 6 | Frontend dashboard | ✅ |
| 7 | Context quality: **7a** full-file context, **7b** impact analysis | ✅ tested on a real repo (test plan completed) |
| 8a | Hardening for a public server (queue, timeouts, logging, limits, HTTPS, login) | 🧪 tested here (86 checks + 12 live gunicorn checks). Run the "Phase 8a checks" in `TEST_PLAN.md` on your machine |
| 8b | Archive and data lifecycle | 🔜 |
| 9 | Frontend redesign (discussion first) | 🗓 |
| 10 | Sign in with GitHub and per-user access | 🗓 |
| 11 | Pre-launch readiness | 🗓 |
| 12 | Deployment | 🗓 |
| 13 | README, report, and demo | 🗓 |
| 14+ | Backlog | 💡 |

**Why this order:** 8b comes first because 10 and 11 depend on it (uninstalled and deleted repos must be handled before real users arrive). 9 comes before 10 so the sign-in screens are designed once, inside the new look. 11 is everything a public host needs that isn't code you can see. 12 and 13 come last so they describe the finished system. Phases 9 and 10 can swap if you prefer.

**Two paths, depending on your deadline:**
- **Minimum path to a hosted, defensible demo:** finish 8a → 8b (just the repo-sync part) → 11 (essentials) → 12 → 13. Local accounts are enough if only you and your evaluators sign in.
- **Full path:** every phase in order. Phases 9 and 10 are what make it look and behave like a real product.

---

## Project map (as built after 8a)

| File | Role |
|---|---|
| `app.py` | Flask app: security headers, HTTPS, webhook (queues reviews), dashboard pages, re-run and progress API, `/health` |
| `auth.py` | Login, sessions, CSRF, login throttling, password change, admin user management |
| `jobs.py` | Durable review queue (MySQL), background worker, crash recovery, daily limits |
| `review_service.py` | The review pipeline: fetch files → context → impact → AI → post → save |
| `github_client.py` | GitHub API: app JWT, installation tokens, PR files, file contents, repo snapshot download |
| `ai_reviewer.py` | Prompt, Gemini call with timeout, deadline and retries, comment formatting |
| `context_builder.py` | 7a: what the AI reads (full file or windows, skip rules, size budgets) |
| `impact_analyzer.py` | 7b: changed functions/classes and where else they are used |
| `diff_utils.py` | Maps file line numbers to GitHub diff positions (inline comments) |
| `models.py`, `database.py`, `persistence.py` | Tables, schema upgrades, saving reviews |
| `settings.py`, `logging_config.py` | All tunable values from `.env`; structured logging |
| `gunicorn.conf.py`, `Procfile` | Production server settings and start command |
| `templates/`, `static/` | Pages (repos, PRs, review detail, login, account, users) and CSS/JS |
| `TEST_PLAN.md`, `test-repo-seed/` | Scenarios A–O and the demo repository for testing |

---

## Phase 0 — Foundations You Need Before Writing Code ✅

Goal: understand the three domains this project touches, so later steps aren't cargo-culted.

| Concept | Why it matters | What to learn |
|---|---|---|
| GitHub Apps vs OAuth Apps vs PATs | You need the right auth model for a "platform," not a personal script | Installation tokens, permissions, webhook secrets |
| Webhooks | This is how GitHub tells your server "a PR happened" | Event payloads, signature verification (HMAC) |
| Diffs & patches | This is literally what you're feeding the AI | Unified diff format, hunks, line vs. "position" numbering |
| LLM prompting basics | Garbage prompt → garbage review | System prompts, few-shot examples, structured (JSON) output |
| REST API design | Your Flask backend is itself an API | Routes, status codes, request/response bodies |

**Checkpoint:** You should be able to explain, in your own words, "what happens between a developer opening a PR and a comment appearing on it" — even before any of it is built.

---

## Phase 1 — Manual Proof of Concept (No Server Yet) ✅

Goal: prove the AI can actually produce a useful code review before you build any infrastructure around it.

**Steps:**
1. Pick any public GitHub PR (yours or an open-source one).
2. Manually copy the diff.
3. Write a prompt and send it to Groq/Gemini via their Python SDK in a plain script.
4. Ask for output in strict JSON: `file`, `line`, `severity`, `comment`.
5. Read the output critically — is it actually catching real issues, or just restating the code?

**Deliverable:** a single `poc.py` script: paste a diff in → structured review out.

**Why this phase exists:** it isolates prompt quality from infrastructure complexity. If your prompts are weak, no amount of backend engineering fixes that later.

**Skip trap to avoid:** don't jump to webhooks yet. People who skip this phase end up debugging "is it my server or my prompt?" simultaneously, which is miserable.

**As built:** Gemini via the `google-genai` SDK. Output includes a beginner-friendly plain-English summary, an impact summary, and findings with "why it matters" and a suggested fix. Google retires model names often; the model name is one constant in `ai_reviewer.py`.

---

## Phase 2 — GitHub App + Webhook Skeleton ✅

Goal: get GitHub talking to your local machine.

**Steps:**
1. Register a GitHub App (not OAuth App) in your GitHub settings.
2. Set permissions: `Pull requests: Read & Write`, `Contents: Read`.
3. Subscribe to the `pull_request` webhook event.
4. Spin up a minimal Flask app with one route: `/webhook`.
5. Use `ngrok` to expose localhost so GitHub can reach it.
6. Log the raw payload when a PR is opened — don't process anything yet, just prove the event arrives.
7. Implement HMAC signature verification (security basic — reject unsigned requests).

**Deliverable:** open a PR on a test repo → see the JSON payload printed in your Flask console.

**Checkpoint:** you understand the difference between the GitHub App's JWT (app-level auth) and an installation access token (repo-level auth) — you'll need both.

**As built:** App `sumit-ai-code-reviewer`. Lesson learned: on macOS, port 5000 belongs to AirPlay Receiver (it answers 403), so the app runs on 5001.

---

## Phase 3 — Connect the Dots: Webhook → Diff → LLM → Comment ✅

Goal: your first true end-to-end loop.

**Steps:**
1. On `pull_request` webhook (`opened` or `synchronize` action), extract PR number + repo.
2. Call GitHub's API to fetch the diff (`GET /repos/{owner}/{repo}/pulls/{pull_number}` with the diff media type, or the `/files` endpoint).
3. Send the diff to your LLM function from Phase 1.
4. Take the JSON response and post it back as a **single summary comment** (not inline yet — inline is Phase 5) via `POST /repos/{owner}/{repo}/issues/{issue_number}/comments`.

**Deliverable:** open a real PR → within seconds, an AI-generated review comment appears on it automatically.

**This is your MVP.** If your college deadline is tight, this alone is a legitimate, demoable project.

---

## Phase 4 — Persistence Layer (MySQL) ✅

Goal: stop treating reviews as ephemeral — store them so you can build a dashboard and show history.

**Schema to design:**
- `repositories` (id, owner, name, installation_id)
- `pull_requests` (id, repo_id, pr_number, title, author, status)
- `reviews` (id, pr_id, created_at, raw_llm_response, summary)
- `review_comments` (id, review_id, file_path, line_number, severity, comment_text)

**Steps:**
1. Design the schema on paper first (relationships between the four tables).
2. Implement with `SQLAlchemy` (recommended — handles migrations more gracefully than raw `mysql-connector`).
3. On every webhook-triggered review, write to `pull_requests` → `reviews` → `review_comments`.
4. Write a couple of read queries you'll need later: "all reviews for repo X," "latest review for PR Y."

**Checkpoint:** you can query MySQL directly and see review history accumulating as you test PRs.

**As built:** the findings table is called `review_findings`. Later phases added `scope_json` and `impact_json` columns to `reviews`, and the tables `users`, `login_attempts` and `review_jobs`. Schema upgrades currently use a small `ensure_schema()` helper (Phase 11 replaces this with real migrations).

---

## Phase 5 — Precision: Inline Comments at Exact Lines ✅

Goal: move from "one big comment" to comments attached to the exact changed line — this is what makes it feel like a real reviewer, not a chatbot.

**The hard part, explained:**
GitHub's review API doesn't use file line numbers — it uses **diff position** (the line's offset within the unified diff hunk). This trips almost everyone up.

**Steps:**
1. Learn to parse a unified diff yourself (or use a library) to map `file + line number → diff position`.
2. Update your LLM prompt to ask for real file line numbers (easier for the model to reason about).
3. Translate those line numbers to diff positions in your Flask code before calling the API.
4. Use `POST /repos/{owner}/{repo}/pulls/{pull_number}/reviews` with a `comments` array (each with `path`, `position`, `body`) instead of a single issue comment.

**Deliverable:** AI comments now appear inline, attached to the exact changed line, like a human reviewer left them.

**As built:** `diff_utils.py`. A finding whose line isn't part of the diff falls back into the summary comment instead of being lost.

---

## Phase 6 — Frontend Dashboard (HTML/CSS/JS) ✅

Goal: give your project a visible, demoable face beyond raw GitHub comments — this matters a lot for a college presentation.

**Steps:**
1. Flask + Jinja templates for server-rendered pages (simplest path, no need for a JS framework).
2. Pages to build:
   - **Connected repos** list
   - **PR list** per repo, with status (reviewed / pending)
   - **Review detail page**: shows the AI's comments, severity tags, file/line references
3. Use vanilla JS + `fetch()` for dynamic bits: a "Re-run Review" button that hits a Flask endpoint via AJAX without a full page reload.
4. Basic CSS — doesn't need to be fancy, but a clean severity-color-coded comment list (red/yellow/green) reads well in a demo.

**Deliverable:** a working dashboard where a professor can click through repos → PRs → see AI reviews, without touching GitHub directly.

**As built:** branded VeriFlow, dark theme, plain-English summary and impact shown first on every review, pagination, collapsible history, severity filters on long reviews, a review-scope bar. This is a deliberately simple first version; Phase 9 redesigns it.

---

## Phase 7 — Context Quality (What Separates a Toy from a Real Tool) ✅

Goal: improve review *quality*, not just plumbing. This is where you can show depth if your project is evaluated on sophistication.

| Technique | What it solves | Status |
|---|---|---|
| Fetch full file content, not just diff hunks | LLM sees surrounding context, catches issues diff-only misses | ✅ **7a** |
| Repo-wide search for related code | Model knows what else depends on the changed code | ✅ **7b** (name-based impact analysis, not embeddings) |
| Severity/category tagging | Structured output lets you filter noise (nitpicks vs. real bugs) | ✅ |
| Per-repo config file (`.veriflow.yml`) | Lets users customize what the AI checks for | 💡 backlog |
| Incremental review (only new commits) | Don't re-review the whole PR on every push | 💡 backlog |
| Embedding / vector search | Finds related code by meaning, not just by name | 💡 backlog |

**As built:**
- **7a** (`context_builder.py`): small files are sent whole, large files as windows around each change, lock files/minified/binary/vendored files skipped, and hard size budgets. The review states exactly what was and wasn't read.
- **7b** (`impact_analyzer.py`): finds changed functions and classes (exact for Python, pattern-based for JavaScript/TypeScript), flags removed/renamed functions and changed parameters, and searches the whole repository for where they are used. The repository is downloaded as one archive with strict safety limits.

**Checkpoint:** you can articulate *why* a raw-diff-only reviewer is weaker than a context-aware one — this is a good viva/defense talking point.

---

## Phase 8 — Hardening, Data Lifecycle, and Polish

The original Phase 8 ("polish and presentation") is split up: hardening and error handling are 8a, repository lifecycle is 8b, and the README and diagram move to Phase 13 so they describe the finished system.

### Phase 8a — Hardening for a public server 🧪

Goal: remove everything that is fine on your laptop but unsafe or fragile on a public server.

**Built:**
- **Production server:** `gunicorn` (`gunicorn.conf.py`, `Procfile`). Flask's debug mode is off by default.
- **Durable review queue:** reviews are rows in `review_jobs`, run one at a time by a background worker. A restart doesn't lose them, duplicate GitHub deliveries are ignored, repeated pushes to one PR merge into one review, and a job can't run twice.
- **Failure handling:** every Gemini call has a timeout plus a hard deadline; timeouts, rate limits and overload are retried; bad requests are not. Every GitHub call has a timeout.
- **Cost control:** daily review limits (all repos, and per repo). A skipped review leaves a short note on the PR.
- **Logging:** structured log lines everywhere; verified that no key, token or password is ever logged.
- **HTTPS and headers:** HTTPS redirect, secure cookies, HSTS, Content-Security-Policy, proxy support, database connection pool settings.
- **Accounts and login:** real login page, invite-only accounts, hashed passwords, sessions, CSRF protection, login throttling, forced password change, admin user management.
- **Re-run** is now queued with live progress; **`/health`** reports database and worker status.

**Study notes (done):** dev vs production servers, logging, sessions and CSRF, password hashing, job queues.
**Checkpoint:** all "Phase 8a checks" in `TEST_PLAN.md` pass on your machine.

### Phase 8b — Archive and Data Lifecycle 🔜

Goal: the dashboard stays truthful when repositories are deleted, renamed, or uninstalled.

**Study first:** soft delete vs hard delete; GitHub App installation events (`installation`, `installation_repositories`, `repository`); making webhook handlers idempotent.

**Steps:**
1. **Stable identity:** store GitHub's immutable repository id. Today a repo is identified by owner/name, so a rename or transfer would create a duplicate card.
2. **Archive flag:** add `archived_at` to repositories.
3. **"Check GitHub connections" button:** asks GitHub which repos each installation can still access and archives the rest. This works without any App settings changes.
4. **Automatic detection:** first verify in GitHub's docs which events are sent when a repo is deleted, removed from the installation, or the app is uninstalled; then handle them (this needs the right event subscriptions on the App).
5. **UI:** archived repos move to a collapsed "No longer connected" section with a label; Re-run is disabled for them.
6. **Permanent delete:** admin only, with typed confirmation; removes findings → reviews → PRs → jobs → repository.
7. **Reconnect:** a new PR event for an archived repo un-archives it automatically.
8. **PR state:** handle `closed` (merged or not) and `reopened` so the PR list can show Open / Merged / Closed and filter by it.
9. **Optional retention:** delete reviews older than N days (setting, off by default).

**Deliverable:** delete a repo on GitHub → it moves to "No longer connected" with history readable; rename a repo → no duplicate; permanent delete leaves no orphan rows.
**Checkpoint:** a test for each lifecycle event, using the demo repo.

---

## Phase 9 — Frontend Redesign 🗓 (discussion first)

Goal: replace the functional-but-basic UI with a polished, production-quality interface. **We agree on the direction together before any code is written.**

**Discuss first (come with answers, screenshots, or links):**
1. **Audience and tone:** beginner programmers, professors, teams? Friendly and educational, or sleek developer tool?
2. **Reference designs:** sites or apps you like (screenshots or links are ideal), sample designs, or Figma files. Also say what you *dislike*.
3. **Look and feel:** colors and brand (a logo for VeriFlow?), dark only or dark + light with a toggle, typography, amount of animation.
4. **Scope:** which pages matter most, and any features you've seen elsewhere that you want (charts, a diff viewer, filters, onboarding).
5. **Technical approach:** keep Jinja + plain CSS/JS, or add a tool (e.g., a CSS framework or a small JS library). My default is to stay simple; we decide together.

**Study first:** design systems (colors, type scale, spacing, components), responsive layout (flexbox/grid), accessibility basics (contrast, keyboard use, focus), and what a Content-Security-Policy means for your files (below).

**Steps:**
1. **Direction:** pick references, palette, type, and tone; sketch the key screens.
2. **Design system:** tokens (colors, fonts, spacing, radius), then reusable components: buttons, badges, cards, tables, forms, tabs, accordions, toasts, empty states, loading skeletons.
3. **Pages, in this order:** landing page (public, explains the product, will hold "Sign in with GitHub" and "Install" buttons) → login → dashboard overview (key numbers, activity, severity trends) → repositories → PR list (search, filters, sorting) → review detail → admin pages → account.
4. **Beginner-friendly layer:** the product's promise. Glossary tooltips, clearer severity explanations, a "what does this mean?" experience, examples. AI text that contains \`backticks\` is rendered as proper inline code.
5. **Quality pass:** mobile and tablet layouts, accessibility checks, loading and empty states, performance, print-friendly review pages. Capture final screenshots for the README and report.

**Constraint to know now:** the site's Content-Security-Policy only allows scripts and styles from our own server. Any chart library, icons, or fonts must be saved into `static/` (no CDN links) unless we deliberately change the policy.

**Deliverable:** a consistent, responsive, accessible interface you're proud to demo.
**Checkpoint:** every page uses the shared components, works on a phone-sized window, and is usable with a keyboard.

---

## Phase 10 — Sign in with GitHub and Per-User Access 🗓

Goal: people sign in with the account they already have, and each person sees only the repositories they have access to on GitHub.

**Decision (recommended):** **GitHub sign-in only.** Google sign-in only proves who someone is; it can't tell us which GitHub repos they may see, and it adds a second identity system. We keep local accounts only as an admin "break-glass" login (or retire them).

**Study first:** the OAuth 2.0 authorization-code flow and the `state` parameter; GitHub App *user* authorization vs installation tokens; **authentication vs authorization**; IDOR (guessing ids like `/pr/12` to see someone else's data).

**Steps:**
1. **GitHub App settings:** callback URL, client secret, user-authorization options (needs a stable public URL, which comes from Phase 12; we develop against an ngrok URL meanwhile).
2. **Sign-in flow:** "Sign in with GitHub" → GitHub → callback → verify `state` → exchange the code → read the user's profile; create or link the account. Avoid storing long-lived tokens.
3. **Access model:** work out which installations and repositories the signed-in user can see, cache it with a short expiry, and refresh at login.
4. **Enforce everywhere:** every page and API route that takes an id (`/repo/<id>`, `/pr/<id>`, `/api/jobs/<id>`, re-run) checks access. This is the part most projects get wrong.
5. **Install flow:** an "Install VeriFlow" button → GitHub App installation → a setup page showing the repositories now connected.
6. **Roles:** decide who may re-run (read access or write access) and who is an admin of the whole site.
7. **Sign-in page and header** show the GitHub avatar and username (styled in the new design).

**Deliverable:** two different GitHub users each see only their own repositories.
**Checkpoint:** an automated test proving user A can't open user B's PR, review, or job by changing the number in the URL.

---

## Phase 11 — Pre-Launch Readiness 🗓

Goal: everything a public host needs that isn't visible in the UI.

**Code and configuration**
- **Private key from an environment variable:** hosts have no key file, so the GitHub App key must load from an env var (today it loads from a file path).
- **Real database migrations** (Alembic / Flask-Migrate) instead of the `ensure_schema()` helper; documented backup and restore; `utf8mb4` everywhere; connection limits matched to the host's database plan.
- **Review controls:** skip draft PRs, bot PRs (e.g., dependency bots), and PRs with a `skip-review` label, to save quota.
- **Abuse protection:** cap the number of queued jobs per repository; request size limits (webhook limit exists).

**Privacy and legal**
- **Privacy policy and terms pages**, and a clear notice of what is sent to Gemini. On Google's free tier, prompts may be used to improve Google's products, so we must decide what is acceptable for private repositories.
- **Public or private GitHub App?** Private (installable only by you) is safest for a college demo; public lets others install it. This decision drives the privacy work.
- **Data deletion:** what happens to a user's data on uninstall (ties to 8b).

**Operations**
- **Admin operations page:** queue length, worker status, today's usage against the limits, failed jobs with a retry button.
- **Monitoring:** an uptime check on `/health`, and error alerts (e.g., an error-tracking service's free tier) so problems don't go unnoticed.
- **Runbook:** how to restart, rotate a secret, read logs, and what to do when the daily quota runs out.

**Quality gates**
- **Automated tests in the repo** (the checks we ran during development, turned into a proper `tests/` folder) and **CI** that runs them on every push.
- **Pinned dependency versions** and a dependency vulnerability scan; secret scanning of the repo.
- **Demo mode:** seeded sample repositories and reviews, so a presentation still works if GitHub, Gemini, or the venue's Wi-Fi fails.

**Deliverable:** a short pre-launch checklist where every item is ticked.
**Checkpoint:** the app starts from a clean clone using only environment variables, and the tests pass in CI.

---

## Phase 12 — Deployment 🗓

Goal: VeriFlow running on the public internet, reachable by evaluators, with real GitHub webhooks.

**Study first:** how a hosting platform runs a web process and terminates HTTPS; environment variables vs files; managed databases; why a *sleeping* app can miss GitHub's roughly 10-second webhook deadline.

**Steps:**
1. **Choose the host and database.** Research current free tiers at that time (sleep policy, always-on option, MySQL availability, limits). Terms change often, so we verify rather than assume. Candidates to compare: Render, Railway, Fly.io, an always-free cloud VM, PythonAnywhere.
2. **Second GitHub App for production.** A GitHub App has one webhook URL, so keep your current app for local development (ngrok) and create a separate production app.
3. **Staging first:** deploy, point the production app at it, and run the full `TEST_PLAN.md` against the live URL.
4. **Provision:** database, environment variables (never the `.env` file), migrations, first admin account, `APP_ENV=production`.
5. **Update GitHub App URLs:** webhook, callback, setup, homepage. Confirm HTTPS and the security headers.
6. **Keep it awake and watched:** uptime monitor on `/health`, alerts on, logs readable.
7. **Back up, then test restoring the backup.**
8. **Rollback plan** and a short list of "if X breaks, do Y".

**Deliverable:** a public URL where an evaluator can sign in, install the app on a test repo, open a PR, and watch a review appear.
**Checkpoint:** the live smoke test passes, and a deliberate restart mid-review recovers the job.

---

## Phase 13 — Documentation, Report, and Demo 🗓

Goal: make the project understandable, defensible, and easy to present.

**Steps:**
1. **README:** what it is, why it's different (plain-English explanations, impact analysis), features with screenshots, architecture, setup, environment variables, how to deploy, limits, and future work.
2. **Architecture diagram and a PR-lifecycle sequence diagram:** webhook → queue → worker → GitHub and Gemini → database → dashboard.
3. **Security and privacy section:** webhook signatures, hashed passwords, CSRF, headers, secrets handling, what is sent to the AI.
4. **Testing evidence:** the automated tests, the test plan results, screenshots.
5. **Project report outline:** problem, design decisions, challenges (diff positions, queue durability, deployment), results, limitations, future work.
6. **Demo script (5–7 minutes)** with a backup plan (demo mode, recorded video).
7. **Viva preparation:** the talking points below, rehearsed.
8. **Repository hygiene:** license, changelog, tidy history, no secrets anywhere.

**Deliverable:** a README and report that a stranger could follow, and a rehearsed demo.

---

## Backlog (after launch, if time allows) 💡

- Per-repo config file (`.veriflow.yml`) and incremental review (only new commits)
- Auto-fix suggestions using GitHub's suggestion syntax
- Feedback loop: thumbs up/down on findings to tune the prompts
- GitHub Check Runs (a pass/fail status on the PR)
- Backup AI provider when the free quota is used up (e.g., Groq)
- Email or Slack notifications
- Embedding-based related-code search
- Team and organization views, analytics over time

---

## Viva talking points by phase

| Phase | A question you should be able to answer |
|---|---|
| 2 | Why a GitHub App instead of an OAuth app or a personal token? What does HMAC verification prevent? |
| 5 | Why does GitHub use "diff position" instead of line numbers, and how did you map between them? |
| 7a | Why is a diff-only reviewer weaker than one that sees the surrounding file? |
| 7b | How do you find what a change affects, and what are the limits of name matching? |
| 8a | Why a database-backed queue? What happens if the server dies mid-review? How do you stop one request from using your whole AI quota? |
| 8a | How are passwords stored? What is CSRF, and how do you prevent it? |
| 10 | What is the difference between authentication and authorization? How do you stop one user reading another's reviews? |
| 12 | Why a separate production GitHub App? Why must the server stay awake? |

---

## Decisions still to make

| Decision | When | My current suggestion |
|---|---|---|
| Frontend direction, references, brand | Phase 9 | Discuss together; bring examples |
| Sign-in providers | Phase 10 | GitHub only |
| Keep local accounts after GitHub sign-in? | Phase 10 | Keep one admin break-glass account |
| Public or private GitHub App | Phase 11 | Private until privacy work is done |
| Host and database | Phase 12 | Research current free tiers first |
| Data retention period | Phase 8b / 11 | Off by default; decide before launch |
| GitHub comment header ("🤖 AI Code Review") rebranded to VeriFlow? | Phase 9 | Yes, with the redesign |

---

## Suggested pacing (estimates; adjust to your deadline)

| Phase | Estimate |
|---|---|
| 0–7 | ✅ done |
| 8a | your local test run (about a day) |
| 8b | 3–4 days |
| 9 | 1.5–2 weeks (the biggest phase) |
| 10 | about 1 week |
| 11 | about 1 week |
| 12 | 3–4 days |
| 13 | 4–5 days |

---

## Guardrails for the Whole Project

At every phase, resist the urge to add features from a *later* phase before the current one works reliably end-to-end. A working Phase 3 (single summary comment) is a stronger submission than a half-broken Phase 5 (inline comments) — reviewers and professors notice reliability more than feature count.

Added for the final stretch:
- **Deploy to staging before production,** and run the full test plan against the live URL.
- **Freeze features one week before your demo.** The last week is for testing, documentation, and rehearsal.
- **Never present something you haven't run end-to-end** on the machine and network you'll present on.
- **Every phase ends with its checkpoint.** If a checkpoint fails, we fix it before moving on.
