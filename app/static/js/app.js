/* Vanilla EventSource client, Last-Event-ID replay/reconnect, light-default theme toggle, and HITL resume handlers */
(function () {
  "use strict";

  const EVENT_TYPES = [
    "run_started",
    "node_started",
    "node_progress",
    "node_finished",
    "batch_progress",
    "interrupt",
    "warning",
    "brief_delta",
    "brief_ready",
    "error",
  ];

  const state = {
    runId: null,
    threadId: null,
    lastSeq: 0,
    totalEvents: 0,
    source: null,
    reconnectDelay: 1000,
    terminalReached: false,
    pinnedBottom: true,
    activeNodeCards: {},
    insightCount: 0,
    expandedOlder: false,
    replaying: false,
    skipPauseMount: false,
    postingsFilter: { page: 1, q: "", skill: "", disclosedOnly: false, ids: [] },
  };

  function setConnectionStatus(dotClass, label) {
    const dot = document.getElementById("live-dot");
    dot.className = `live-dot ${dotClass}`;
    document.getElementById("live-status-text").textContent = label;
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("scout-theme", theme);
    const icon = document.getElementById("theme-icon");
    icon.className = theme === "dark" ? "bi bi-sun" : "bi bi-moon-stars";
  }

  function initTheme() {
    const saved = localStorage.getItem("scout-theme");
    applyTheme(saved === "dark" ? "dark" : "light");
    document.getElementById("btn-theme-toggle").addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") || "light";
      applyTheme(cur === "dark" ? "light" : "dark");
    });
  }

  function scrollToLatestIfPinned() {
    const el = document.getElementById("timeline-cards");
    if (state.pinnedBottom) {
      el.scrollTop = el.scrollHeight;
    }
  }

  function setupScrollWatcher() {
    const el = document.getElementById("timeline-cards");
    const jump = document.getElementById("btn-jump-latest");
    el.addEventListener("scroll", () => {
      const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
      state.pinnedBottom = dist < 36;
      jump.classList.toggle("d-none", state.pinnedBottom);
    });
    jump.addEventListener("click", () => {
      state.pinnedBottom = true;
      el.scrollTop = el.scrollHeight;
      jump.classList.add("d-none");
    });
    document.getElementById("btn-show-earlier").addEventListener("click", () => {
      state.expandedOlder = true;
      el.querySelectorAll(".timeline-card.d-none").forEach((c) => c.classList.remove("d-none"));
      document.getElementById("collapse-bar").classList.add("d-none");
    });
  }

  function handleStreamEvent(ev) {
    if (!ev || typeof ev.seq !== "number") return;
    if (ev.seq <= state.lastSeq) return;
    state.lastSeq = ev.seq;
    state.totalEvents += 1;
    document.getElementById("event-count-badge").textContent = `${state.totalEvents} events`;

    const renderer = window.ScoutRender[ev.type];
    if (typeof renderer === "function") {
      renderer(ev, ctx);
    }
    if (ev.type === "brief_ready" || ev.type === "error") {
      state.terminalReached = true;
      closeStream();
      refreshRunsList();
    }
  }

  function closeStream() {
    if (state.source) {
      state.source.close();
      state.source = null;
    }
  }

  function connectEvents(runId, { replay = false } = {}) {
    closeStream();
    state.runId = runId;
    state.terminalReached = false;
    state.replaying = replay;
    if (replay) {
      state.lastSeq = 0;
      state.totalEvents = 0;
    }
    localStorage.setItem("scout-active-run", runId);

    const qs = state.lastSeq > 0 ? `?last_event_id=${state.lastSeq}` : "";
    const url = `/runs/${encodeURIComponent(runId)}/events${qs}`;
    const es = new EventSource(url);
    state.source = es;
    setConnectionStatus("connected", "Live stream");

    es.onopen = () => {
      state.reconnectDelay = 1000;
      if (!state.terminalReached) setConnectionStatus("connected", "Live stream");
      state.replaying = false;
    };

    EVENT_TYPES.forEach((evtName) => {
      es.addEventListener(evtName, (raw) => {
        try {
          const parsed = JSON.parse(raw.data);
          handleStreamEvent(parsed);
        } catch (_err) {
          // Ignore malformed keepalive fragments cleanly.
        }
      });
    });

    es.onerror = async () => {
      if (state.terminalReached) {
        closeStream();
        return;
      }
      closeStream();
      setConnectionStatus("paused", "Reconnecting...");
      try {
        const res = await fetch(`/runs/${encodeURIComponent(runId)}`);
        if (res.status === 404) {
          setConnectionStatus("error", "Run unavailable");
          localStorage.removeItem("scout-active-run");
          return;
        }
        const meta = await res.json();
        if (meta.status === "completed" || meta.status === "error" || meta.status === "cancelled") {
          state.terminalReached = true;
          setConnectionStatus(meta.status === "completed" ? "connected" : "error", meta.status);
          return;
        }
      } catch (_ignored) {}
      const waitMs = state.reconnectDelay;
      state.reconnectDelay = Math.min(10000, state.reconnectDelay * 2);
      setTimeout(() => {
        if (!state.terminalReached && state.runId === runId) {
          connectEvents(runId);
        }
      }, waitMs);
    };
  }

  async function postResume(body) {
    if (!state.runId) return;
    setConnectionStatus("connected", "Resuming...");
    const res = await fetch(`/runs/${encodeURIComponent(state.runId)}/resume`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Resume failed" }));
      setConnectionStatus("error", err.detail || "Resume failed");
      const submitBtn = document.getElementById("live-clarify-submit");
      if (submitBtn) submitBtn.disabled = false;
      window.ScoutRender.error(
        { seq: state.lastSeq + 1, node: "resume", data: { node: "resume", message: err.detail } },
        ctx,
      );
      return;
    }
    const pauseSlot = document.getElementById("pause-slot");
    if (pauseSlot) pauseSlot.classList.add("d-none");
    const timelineShell = document.getElementById("timeline-shell");
    if (timelineShell) timelineShell.classList.remove("d-none");
    const logToggle = document.getElementById("btn-toggle-pause-log");
    if (logToggle) logToggle.classList.add("d-none");
    if (!state.source && !state.terminalReached) {
      connectEvents(state.runId);
    }
  }

  async function editPlan(editedPlan) {
    if (!state.runId) return;
    setConnectionStatus("connected", "Re-planning...");
    const res = await fetch(`/runs/${encodeURIComponent(state.runId)}/plan/edit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ edited_plan: editedPlan }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Plan edit failed" }));
      setConnectionStatus("error", err.detail || "Plan edit failed");
      window.ScoutRender.error(
        { seq: state.lastSeq + 1, node: "approve_plan", data: { node: "approve_plan", message: err.detail } },
        ctx,
      );
      return;
    }
    const pauseSlot = document.getElementById("pause-slot");
    if (pauseSlot) pauseSlot.classList.add("d-none");
    const timelineShell = document.getElementById("timeline-shell");
    if (timelineShell) timelineShell.classList.remove("d-none");
    const logToggle = document.getElementById("btn-toggle-pause-log");
    if (logToggle) logToggle.classList.add("d-none");
    if (!state.source && !state.terminalReached) {
      connectEvents(state.runId);
    }
  }

  async function loadPostings() {
    if (!state.runId) return;
    const f = state.postingsFilter;
    const params = new URLSearchParams({
      page: String(f.page),
      page_size: "25",
      q: f.q,
      skill: f.skill,
      disclosed_only: String(f.disclosedOnly),
    });
    if (f.ids.length) params.set("ids", f.ids.join(","));

    const res = await fetch(`/runs/${encodeURIComponent(state.runId)}/postings?${params.toString()}`);
    if (!res.ok) return;
    const data = await res.json();

    document.getElementById("postings-total-label").textContent = `${data.total} posting(s)`;
    document.getElementById("postings-page-label").textContent = `Page ${data.page} / ${data.pages}`;
    document.getElementById("postings-prev").disabled = data.page <= 1;
    document.getElementById("postings-next").disabled = data.page >= data.pages;
    document.getElementById("btn-clear-id-filter").classList.toggle("d-none", f.ids.length === 0);
    document.getElementById("postings-filter-badge").textContent = f.ids.length ? `${f.ids.length} evidence ID(s)` : "";

    const esc = window.ScoutRender.escapeHtml;
    const fmt = window.ScoutRender.formatNumber;
    const list = document.getElementById("postings-list");
    list.innerHTML = data.items.map((p) => {
      const payText = p.is_disclosed && p.annual_median
        ? `${fmt(p.annual_min)}–${fmt(p.annual_max)} ${esc(p.currency || "")}`
        : (p.is_predicted ? "Predicted (excluded)" : "Pay undisclosed");
      const skillsHtml = (p.skills || []).slice(0, 6).map((s) => `<span class="status-chip chip-neutral">${esc(s)}</span>`).join("");
      const linkHtml = p.redirect_url
        ? `<a href="${esc(p.redirect_url)}" target="_blank" rel="noopener noreferrer" class="small text-primary text-decoration-none">View listing <i class="bi bi-box-arrow-up-right"></i></a>`
        : "";
      return `
        <div class="insight-card p-3">
          <div class="d-flex justify-content-between align-items-start gap-2">
            <div>
              <div class="fw-medium small">${esc(p.title)}</div>
              <div class="xsmall text-secondary-custom">${esc(p.company)} · ${esc(p.location)}</div>
            </div>
            <span class="font-mono xsmall text-muted-label">${esc(p.id)}</span>
          </div>
          <div class="d-flex justify-content-between align-items-center mt-2 mb-2">
            <span class="xsmall font-mono ${p.is_disclosed ? "text-primary fw-medium" : "text-muted-label"}">${payText}</span>
            ${linkHtml}
          </div>
          <div class="d-flex flex-wrap gap-1">${skillsHtml}</div>
        </div>
      `;
    }).join("") || '<div class="text-center small text-muted-label py-4">No matching postings found.</div>';
  }

  async function refreshRunsList() {
    try {
      const res = await fetch("/runs");
      if (!res.ok) return;
      const data = await res.json();
      const menu = document.getElementById("recent-runs-menu");
      const cur = state.runId || "";
      const items = data.runs || [];
      if (!items.length) {
        menu.innerHTML = '<li><span class="dropdown-item-text small text-muted-label">No saved SQLite runs yet</span></li>';
        return;
      }
      const esc = window.ScoutRender.escapeHtml;
      menu.innerHTML = items.map((r) => {
        const badgeCls = r.status === "completed" ? "chip-high" : r.status === "paused" ? "chip-med" : r.status === "error" ? "chip-danger" : "chip-neutral";
        const loc = r.request.location ? ` · ${r.request.location}` : "";
        return `
          <li>
            <button type="button" class="dropdown-item d-flex justify-content-between align-items-center gap-2 history-run-item ${r.run_id === cur ? "active" : ""}" data-run-id="${esc(r.run_id)}">
              <span class="text-truncate" style="max-width:240px">${esc(r.request.role)}${esc(loc)}</span>
              <span class="status-chip ${badgeCls}">${esc(r.status)}</span>
            </button>
          </li>
        `;
      }).join("");
      menu.querySelectorAll(".history-run-item").forEach((btn) => {
        btn.addEventListener("click", () => {
          const rid = btn.getAttribute("data-run-id");
          if (rid) connectEvents(rid, { replay: true });
        });
      });
    } catch (_ignored) {}
  }

  const ctx = {
    activeNodeCards: {},
    lastNodeCards: {},
    insightCount: 0,
    expandedOlder: false,
    replaying: false,
    skipPauseMount: false,
    setConnectionStatus,
    scrollToLatestIfPinned,
    onSubmitClarify: (answers) => postResume({ answers }),
    onApprovePlan: () => postResume({ action: "approve" }),
    onEditPlan: (editedPlan) => editPlan(editedPlan),
    onCancelPlan: () => postResume({ action: "cancel" }),
    onOpenEvidenceIds: (ids) => {
      state.postingsFilter.ids = ids;
      state.postingsFilter.page = 1;
      loadPostings();
      const drawer = bootstrap.Offcanvas.getOrCreateInstance(document.getElementById("postings-drawer"));
      drawer.show();
    },
  };

  function wireControls() {
    document.getElementById("start-run-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const role = document.getElementById("input-role").value.trim();
      if (!role) return;
      const payload = {
        role,
        location: document.getElementById("input-location").value.trim(),
        seniority: document.getElementById("input-seniority").value.trim() || null,
        work_mode: document.getElementById("input-mode").value || null,
        currency: document.getElementById("input-currency").value.trim() || null,
      };
      const btn = document.getElementById("btn-start-run");
      btn.disabled = true;
      try {
        const res = await fetch("/runs", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) {
          alert(data.detail || "Could not start run.");
          return;
        }
        state.threadId = data.thread_id;
        state.lastSeq = 0;
        state.totalEvents = 0;
        connectEvents(data.run_id);
        refreshRunsList();
      } finally {
        btn.disabled = false;
      }
    });

    document.querySelectorAll(".preset-btn").forEach((b) => {
      b.addEventListener("click", () => {
        document.getElementById("input-role").value = b.getAttribute("data-role") || "";
        document.getElementById("input-location").value = b.getAttribute("data-location") || "";
        document.getElementById("input-seniority").value = b.getAttribute("data-seniority") || "";
      });
    });

    const toggleLauncherBtn = document.getElementById("btn-toggle-launcher");
    if (toggleLauncherBtn) {
      toggleLauncherBtn.addEventListener("click", (e) => {
        const card = document.getElementById("launcher-card");
        if (!card) return;
        const hidden = card.classList.toggle("d-none");
        e.currentTarget.setAttribute("aria-expanded", String(!hidden));
      });
    }

    const togglePauseLogBtn = document.getElementById("btn-toggle-pause-log");
    if (togglePauseLogBtn) {
      togglePauseLogBtn.addEventListener("click", (e) => {
        const slot = document.getElementById("pause-slot");
        const shell = document.getElementById("timeline-shell");
        if (!slot || !shell) return;
        const showLog = slot.classList.toggle("d-none");
        shell.classList.toggle("d-none", !showLog);
        e.currentTarget.innerHTML = showLog
          ? '<i class="bi bi-pencil-square me-1"></i>Back to form'
          : '<i class="bi bi-list-ul me-1"></i>View log';
      });
    }

    document.getElementById("btn-replay").addEventListener("click", () => {
      if (state.runId) connectEvents(state.runId, { replay: true });
    });

    document.getElementById("btn-reset-home").addEventListener("click", () => {
      closeStream();
      localStorage.removeItem("scout-active-run");
      window.location.href = "/";
    });

    document.querySelectorAll(".mode-option").forEach((opt) => {
      opt.addEventListener("click", () => {
        const val = opt.getAttribute("data-value") || "";
        document.getElementById("input-mode").value = val;
        document.getElementById("mode-dropdown-label").textContent = opt.textContent.trim();
        document.querySelectorAll(".mode-option").forEach((o) => o.classList.remove("active"));
        opt.classList.add("active");
      });
    });

    ["btn-open-postings", "btn-brief-postings"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) {
        el.addEventListener("click", () => {
          state.postingsFilter.ids = [];
          state.postingsFilter.page = 1;
          loadPostings();
        });
      }
    });

    document.getElementById("postings-search").addEventListener("input", (e) => {
      state.postingsFilter.q = e.target.value;
      state.postingsFilter.page = 1;
      loadPostings();
    });
    document.getElementById("postings-skill").addEventListener("input", (e) => {
      state.postingsFilter.skill = e.target.value;
      state.postingsFilter.page = 1;
      loadPostings();
    });
    document.getElementById("postings-disclosed").addEventListener("change", (e) => {
      state.postingsFilter.disclosedOnly = e.target.checked;
      state.postingsFilter.page = 1;
      loadPostings();
    });
    document.getElementById("btn-clear-id-filter").addEventListener("click", () => {
      state.postingsFilter.ids = [];
      state.postingsFilter.page = 1;
      loadPostings();
    });
    document.getElementById("postings-prev").addEventListener("click", () => {
      if (state.postingsFilter.page > 1) {
        state.postingsFilter.page -= 1;
        loadPostings();
      }
    });
    document.getElementById("postings-next").addEventListener("click", () => {
      state.postingsFilter.page += 1;
      loadPostings();
    });
  }

  async function restoreLastSession() {
    await refreshRunsList();
    const savedRun = localStorage.getItem("scout-active-run");
    if (!savedRun) return;
    try {
      const res = await fetch(`/runs/${encodeURIComponent(savedRun)}`);
      if (!res.ok) {
        localStorage.removeItem("scout-active-run");
        return;
      }
      connectEvents(savedRun, { replay: true });
    } catch (_ignored) {}
  }

  document.addEventListener("DOMContentLoaded", () => {
    initTheme();
    setupScrollWatcher();
    wireControls();
    restoreLastSession();
  });
})();
