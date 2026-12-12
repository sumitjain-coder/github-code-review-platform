// ---------- Re-run review button ----------
// The review runs in a background queue. We ask for it, then check on its
// progress every couple of seconds and load the result when it is done.
const rerunButton = document.getElementById("rerun-btn");
const statusText = document.getElementById("rerun-status");
const csrfToken = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

if (rerunButton) {
  rerunButton.addEventListener("click", async () => {
    const prId = rerunButton.dataset.prId;
    const giveUp = () => { rerunButton.disabled = false; };

    rerunButton.disabled = true;
    statusText.textContent = "Sending to the review queue…";

    try {
      const start = await fetch(`/api/pr/${prId}/rerun`, { method: "POST", headers: { "X-CSRF-Token": csrfToken } });
      if (start.status === 401) { window.location.href = "/login"; return; }
      let job = await start.json();
      if (!job.job_id) {
        statusText.textContent = `Couldn’t start: ${job.message || "unknown problem"}`;
        giveUp();
        return;
      }

      const deadline = Date.now() + 5 * 60 * 1000;
      while (job.status === "queued" || job.status === "running") {
        if (Date.now() > deadline) {
          statusText.textContent = "Still working. Check back in a few minutes.";
          giveUp();
          return;
        }
        if (job.status === "queued") {
          statusText.textContent = job.ahead > 0 ? `Waiting in line (${job.ahead} ahead)…` : "Starting…";
        } else {
          statusText.textContent = "Reviewing… this can take a minute.";
        }
        await sleep(2000);
        const poll = await fetch(`/api/jobs/${job.job_id}`);
        if (poll.status === 401) { window.location.href = "/login"; return; }
        job = await poll.json();
      }

      if (job.status === "done") {
        statusText.textContent = "Done! Loading the new review…";
        window.location.href = `/pr/${prId}`;
      } else {
        statusText.textContent = `Couldn’t finish: ${job.message || job.status}`;
        giveUp();
      }
    } catch (error) {
      statusText.textContent = "Network problem. Is the server still running?";
      giveUp();
    }
  });
}

// ---------- Repository filter (only on the repos page, when it has a search box) ----------
const repoFilter = document.getElementById("repo-filter");

if (repoFilter) {
  const cards = document.querySelectorAll(".repo-card");
  const emptyMessage = document.getElementById("repo-filter-empty");

  repoFilter.addEventListener("input", () => {
    const query = repoFilter.value.trim().toLowerCase();
    let visible = 0;

    cards.forEach((card) => {
      const match = card.dataset.name.includes(query);
      card.hidden = !match;
      if (match) visible += 1;
    });

    emptyMessage.hidden = visible > 0;
  });
}

// ---------- Severity filter (only on reviews with many findings) ----------
const filterBar = document.getElementById("severity-filters");

if (filterBar) {
  const chips = filterBar.querySelectorAll(".chip");
  const findings = document.querySelectorAll(".finding");
  let activeFilter = null;

  chips.forEach((chip) => {
    chip.addEventListener("click", () => {
      // Clicking the active badge again clears the filter
      activeFilter = activeFilter === chip.dataset.filter ? null : chip.dataset.filter;

      chips.forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.filter === activeFilter)));
      findings.forEach((f) => {
        f.hidden = activeFilter !== null && f.dataset.severity !== activeFilter;
      });
    });
  });
}
