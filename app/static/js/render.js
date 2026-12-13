/* One modular renderer per typed SSE event + connected stepper, histogram, KPIs, and HITL panels */
(function (global) {
  "use strict";

  const STAGE_BY_NODE = {
    intake: "intake",
    assess_clarity: "clarify",
    clarify: "clarify",
    plan_search: "plan",
    approve_plan: "plan",
    fetch_postings: "fetch",
    dedupe_normalize: "fetch",
    assess_sufficiency: "fetch",
    broaden: "fetch",
    dispatch_batches: "analyse",
    analyze_batch: "analyse",
    merge_analysis: "analyse",
    synthesize_brief: "brief",
    render_outputs: "brief",
    finalize: "brief",
  };

  const NODE_TITLES = {
    run_started: "Run initialized",
    intake: "Normalized hiring request",
    assess_clarity: "Evaluated request clarity",
    clarify: "Human clarification pause",
    plan_search: "Drafted search strategy",
    approve_plan: "Search plan approval gate",
    fetch_postings: "Fetched live Adzuna postings",
    dedupe_normalize: "Deduplicated & normalized salary/skills",
    assess_sufficiency: "Checked evidence threshold",
    broaden: "Broadened search scope",
    dispatch_batches: "Dispatched parallel Send batches",
    analyze_batch: "Analyzed job posting batch",
    merge_analysis: "Merged quantiles & evidence IDs",
    synthesize_brief: "Synthesized MarketBrief schema",
    render_outputs: "Rendered JSON & Markdown briefs",
    finalize: "Finalized brief artifacts",
    brief_ready: "Brief ready",
  };

  const STAGE_ORDER = ["intake", "clarify", "plan", "fetch", "analyse", "brief"];
  const TIMELINE_CAP = 400;

  function escapeHtml(raw) {
    return String(raw ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function formatNumber(n) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "--";
    return Math.round(Number(n)).toLocaleString("en-US");
  }

  function confidenceClass(conf) {
    const c = String(conf || "").toLowerCase();
    if (c === "high") return "chip-high";
    if (c === "medium") return "chip-med";
    return "chip-neutral";
  }

  function setStageState(stage, state) {
    const idx = STAGE_ORDER.indexOf(stage);
    document.querySelectorAll(".rail-seg").forEach((el) => {
      const s = el.getAttribute("data-stage");
      const sIdx = STAGE_ORDER.indexOf(s);
      if (s === stage) {
        el.className = `rail-seg ${state}`;
      } else if (idx >= 0 && sIdx < idx && !el.classList.contains("error")) {
        el.className = "rail-seg done";
      }
    });
  }

  function setActivityBanner(headline, subline, mode = "running") {
    const banner = document.getElementById("live-activity-banner");
    const spinner = document.getElementById("activity-spinner");
    const headEl = document.getElementById("activity-headline");
    const subEl = document.getElementById("activity-subline");
    if (!banner) return;
    if (mode === "hidden") {
      banner.classList.add("d-none");
      return;
    }
    banner.classList.remove("d-none");
    if (headEl && headline) headEl.textContent = headline;
    if (subEl && subline !== undefined) subEl.textContent = subline;
    if (spinner) {
      spinner.classList.toggle("d-none", mode !== "running");
    }
  }

  function resetConsoleVisuals() {
    const idleView = document.getElementById("studio-idle-view");
    const activeView = document.getElementById("studio-active-view");
    if (idleView) idleView.classList.add("d-none");
    if (activeView) activeView.classList.remove("d-none");

    document.querySelectorAll(".rail-seg").forEach((el) => {
      el.className = "rail-seg";
    });
    const cards = document.getElementById("timeline-cards");
    if (cards) cards.innerHTML = "";
    const collapseBar = document.getElementById("collapse-bar");
    if (collapseBar) collapseBar.classList.add("d-none");
    const pauseSlot = document.getElementById("pause-slot");
    if (pauseSlot) {
      pauseSlot.classList.add("d-none");
      pauseSlot.innerHTML = "";
    }
    const timelineShell = document.getElementById("timeline-shell");
    if (timelineShell) timelineShell.classList.remove("d-none");
    const logToggle = document.getElementById("btn-toggle-pause-log");
    if (logToggle) logToggle.classList.add("d-none");

    const matrix = document.getElementById("batch-matrix");
    if (matrix) {
      matrix.classList.add("d-none");
      matrix.innerHTML = "";
    }

    const briefIdle = document.getElementById("brief-idle-state");
    if (briefIdle) briefIdle.classList.add("d-none");
    const briefActive = document.getElementById("brief-active-body");
    if (briefActive) briefActive.classList.remove("d-none");
    const briefDownloads = document.getElementById("brief-downloads");
    if (briefDownloads) briefDownloads.classList.add("d-none");

    const outlook = document.getElementById("brief-outlook-chip");
    if (outlook) {
      outlook.className = "status-chip chip-neutral";
      outlook.textContent = "Streaming...";
    }

    const kpiAnalysed = document.getElementById("kpi-analysed");
    if (kpiAnalysed) kpiAnalysed.textContent = "--";
    const kpiDisclosed = document.getElementById("kpi-disclosed");
    if (kpiDisclosed) kpiDisclosed.textContent = "--";
    const kpiMedian = document.getElementById("kpi-median");
    if (kpiMedian) kpiMedian.textContent = "--";
    const bandLabel = document.getElementById("salary-band-label");
    if (bandLabel) bandLabel.textContent = "--";
    const insightsCount = document.getElementById("insights-count-label");
    if (insightsCount) insightsCount.textContent = "0";
    const topPostings = document.getElementById("top-postings-count");
    if (topPostings) topPostings.textContent = "0";
    const summaryStatus = document.getElementById("summary-status");
    if (summaryStatus) summaryStatus.textContent = "Streaming";
    const summaryBody = document.getElementById("brief-summary-body");
    if (summaryBody) {
      summaryBody.textContent = "Assembling executive summary from live batch analysis...";
    }
    const histBox = document.getElementById("salary-histogram");
    if (histBox) {
      histBox.innerHTML =
        '<div class="xsmall text-muted-label py-3 text-center">Waiting for disclosed salary data...</div>';
    }
    const salaryCaption = document.getElementById("salary-caption");
    if (salaryCaption) salaryCaption.textContent = "Waiting for merge_analysis...";
    const insightsList = document.getElementById("brief-insights-list");
    if (insightsList) insightsList.innerHTML = "";
    const skillsList = document.getElementById("brief-skills-list");
    if (skillsList) {
      skillsList.innerHTML = '<span class="status-chip chip-neutral">Extracting skills...</span>';
    }
    const notesMetrics = document.getElementById("notes-metrics");
    if (notesMetrics) notesMetrics.textContent = "--";
    const assumptionsList = document.getElementById("brief-assumptions-list");
    if (assumptionsList) {
      assumptionsList.innerHTML = "<li>Assumptions populate upon brief finalization.</li>";
    }
    setActivityBanner("Initializing agent...", "Preparing LangGraph workflow", "running");
  }

  function enforceTimelineCap(ctx) {
    const cards = document.getElementById("timeline-cards");
    const items = Array.from(cards.querySelectorAll(".timeline-card"));
    if (items.length <= TIMELINE_CAP) {
      document.getElementById("collapse-bar").classList.add("d-none");
      return;
    }
    const overflow = items.length - TIMELINE_CAP;
    if (!ctx.expandedOlder) {
      items.slice(0, overflow).forEach((el) => el.classList.add("d-none"));
      const bar = document.getElementById("collapse-bar");
      const btn = document.getElementById("btn-show-earlier");
      btn.textContent = `Show ${overflow} earlier`;
      bar.classList.remove("d-none");
    }
  }

  function appendTimelineCard(ctx, opts) {
    const empty = document.getElementById("timeline-empty");
    if (empty) empty.remove();
    const cards = document.getElementById("timeline-cards");
    const card = document.createElement("div");
    card.className = `timeline-card ${opts.statusClass || ""}`;
    if (opts.id) card.id = opts.id;
    const niceTitle = NODE_TITLES[opts.node] || opts.node;
    card.innerHTML = `
      <div class="d-flex justify-content-between align-items-center gap-2 mb-1">
        <div class="d-flex align-items-center gap-2 min-w-0">
          <i class="bi ${escapeHtml(opts.icon || "bi-circle")}"></i>
          <span class="fw-medium text-truncate">${escapeHtml(niceTitle)}</span>
          <span class="xsmall font-mono text-muted-label d-none d-sm-inline">${escapeHtml(opts.node)}</span>
        </div>
        <span class="font-mono xsmall text-muted-label flex-shrink-0" data-role="timer">${escapeHtml(opts.rightText || "")}</span>
      </div>
      <div class="small text-secondary-custom" data-role="msg">${escapeHtml(opts.message || "")}</div>
      <div data-role="extra"></div>
    `;
    cards.appendChild(card);
    enforceTimelineCap(ctx);
    ctx.scrollToLatestIfPinned();
    return card;
  }

  function stopCardTimer(ctx, node) {
    const queue = ctx.activeNodeCards[node];
    if (!Array.isArray(queue) || queue.length === 0) return null;
    const rec = queue.shift();
    if (rec && rec.timerId) {
      clearInterval(rec.timerId);
    }
    return rec;
  }

  function renderRunStarted(ev, ctx) {
    resetConsoleVisuals();
    ctx.activeNodeCards = {};
    ctx.lastNodeCards = {};
    ctx.insightCount = 0;
    ctx.expandedOlder = false;
    const req = (ev.data && ev.data.request) || {};
    const title = [req.role, req.location].filter(Boolean).join(" · ") || "Untitled search";
    document.getElementById("top-run-title").textContent = title;
    const chip = document.getElementById("top-thread-chip");
    chip.classList.remove("d-none");
    document.getElementById("top-thread-text").textContent = ev.thread_id.slice(0, 12);
    document.getElementById("btn-open-postings").disabled = false;
    document.getElementById("btn-replay").disabled = false;
    setStageState("intake", "active");
    appendTimelineCard(ctx, {
      node: "run_started",
      statusClass: "status-ok",
      icon: "bi-play-circle text-primary",
      rightText: `#${ev.seq}`,
      message: `Initialized thread ${ev.thread_id.slice(0, 8)} for "${title}".`,
    });
  }

  function renderNodeStarted(ev, ctx) {
    const stage = STAGE_BY_NODE[ev.node];
    if (stage) setStageState(stage, "active");
    setActivityBanner(NODE_TITLES[ev.node] || ev.node, "Running node...", "running");
    if (ctx.replaying) return;
    const startedAt = performance.now();
    const card = appendTimelineCard(ctx, {
      node: ev.node,
      statusClass: "status-on",
      icon: "bi-hourglass-split text-primary",
      rightText: "0 ms",
      message: "Running...",
    });
    const timerEl = card.querySelector('[data-role="timer"]');
    const timerId = setInterval(() => {
      if (timerEl) timerEl.textContent = `${Math.round(performance.now() - startedAt)} ms`;
    }, 100);
    if (!Array.isArray(ctx.activeNodeCards[ev.node])) {
      ctx.activeNodeCards[ev.node] = [];
    }
    ctx.activeNodeCards[ev.node].push({ el: card, timerId, startedAt });
  }

  function renderNodeProgress(ev, ctx) {
    const d = ev.data || {};
    if (d.message) {
      setActivityBanner(NODE_TITLES[ev.node] || ev.node, d.message, "running");
    }
    const cur = Number(d.current || 0);
    const tot = Math.max(Number(d.total || 1), 1);
    const pct = Math.max(0, Math.min(100, Math.round((cur / tot) * 100)));
    const queue = ctx.activeNodeCards[ev.node];
    const activeRec = Array.isArray(queue) && queue.length > 0 ? queue[queue.length - 1] : null;
    const prevEl = ctx.lastNodeCards && ctx.lastNodeCards[ev.node];
    const targetEl = (activeRec && activeRec.el) || prevEl;
    const barHtml = `<div class="progress-thin"><span style="width:${pct}%"></span></div>`;
    if (targetEl) {
      targetEl.querySelector('[data-role="extra"]').innerHTML = barHtml;
      if (activeRec) {
        targetEl.querySelector('[data-role="msg"]').textContent = d.message || "";
      }
    } else {
      const card = appendTimelineCard(ctx, {
        node: ev.node,
        statusClass: "status-on",
        icon: "bi-bar-chart-steps text-primary",
        rightText: `${cur}/${tot}`,
        message: d.message || "Progress update",
      });
      card.querySelector('[data-role="extra"]').innerHTML = barHtml;
      ctx.lastNodeCards[ev.node] = card;
    }
    if (ev.node === "dedupe_normalize" && cur > 0) {
      document.getElementById("kpi-analysed").textContent = formatNumber(cur);
      document.getElementById("top-postings-count").textContent = String(cur);
    }
  }

  function renderNodeFinished(ev, ctx) {
    const d = ev.data || {};
    setActivityBanner(NODE_TITLES[ev.node] || ev.node, d.summary || `${ev.node} completed`, "running");
    const rec = stopCardTimer(ctx, ev.node);
    const durText = `${Math.round(Number(d.duration_ms || 0))} ms`;
    let finishedEl = null;
    if (rec && rec.el) {
      rec.el.className = "timeline-card status-ok";
      rec.el.querySelector(".bi").className = "bi bi-check-circle-fill text-success";
      rec.el.querySelector('[data-role="timer"]').textContent = durText;
      rec.el.querySelector('[data-role="msg"]').textContent = d.summary || `${ev.node} finished`;
      finishedEl = rec.el;
    } else {
      finishedEl = appendTimelineCard(ctx, {
        node: ev.node,
        statusClass: "status-ok",
        icon: "bi-check-circle-fill text-success",
        rightText: durText,
        message: d.summary || `${ev.node} completed`,
      });
    }
    ctx.lastNodeCards[ev.node] = finishedEl;
    const stage = STAGE_BY_NODE[ev.node];
    if (stage && ev.node !== "assess_clarity" && ev.node !== "plan_search") {
      if (ev.node === "finalize") setStageState("brief", "done");
      else if (ev.node === "merge_analysis") setStageState("analyse", "done");
      else if (ev.node === "approve_plan") setStageState("plan", "done");
      else if (ev.node === "clarify") setStageState("clarify", "done");
      else if (ev.node === "intake") setStageState("intake", "done");
    }
  }

  function renderBatchProgress(ev) {
    const d = ev.data || {};
    const total = Math.max(Number(d.total || 1), 1);
    const matrix = document.getElementById("batch-matrix");
    matrix.classList.remove("d-none");
    if (matrix.children.length !== total) {
      matrix.innerHTML = "";
      for (let i = 0; i < Math.min(total, 16); i += 1) {
        const cell = document.createElement("span");
        cell.className = "batch-cell";
        cell.title = `Batch ${i + 1}`;
        matrix.appendChild(cell);
      }
    }
    const cellIdx = Number(d.index || 0);
    if (matrix.children[cellIdx]) {
      matrix.children[cellIdx].classList.add("done");
      matrix.children[cellIdx].title = `Batch ${cellIdx + 1}: ${d.relevant || 0} relevant, ${d.dropped || 0} dropped`;
    }
  }

  function renderClarifyPanel(data, ctx) {
    const slot = document.getElementById("pause-slot");
    const questions = Array.isArray(data.questions) ? data.questions : [];
    const attempt = Number(data.attempt || 1);
    const badge = attempt === 1
      ? '<span class="status-chip chip-med">1 follow-up allowed</span>'
      : '<span class="status-chip chip-neutral">Final follow-up</span>';
    const ambiguityHtml = data.ambiguity
      ? `<p class="small text-secondary-custom mb-3">${escapeHtml(data.ambiguity)}</p>`
      : "";
    const inputsHtml = questions.map((q, idx) => `
      <div class="mb-3">
        <label class="form-label field-label" for="clarify-input-${idx}">${idx + 1}. ${escapeHtml(q)}</label>
        <input type="text" class="form-control ui-input clarify-input" id="clarify-input-${idx}" placeholder="Type specific answer..." autocomplete="off" />
      </div>
    `).join("");

    slot.innerHTML = `
      <div class="pause-card-surface">
        <div class="d-flex align-items-center justify-content-between gap-2 mb-2">
          <div class="d-flex align-items-center gap-2">
            <i class="bi bi-question-circle-fill text-warning fs-5"></i>
            <h3 class="h6 mb-0 fw-semibold">Clarification needed</h3>
          </div>
          ${badge}
        </div>
        ${ambiguityHtml}
        <form id="live-clarify-form">
          ${inputsHtml}
          <div class="d-flex justify-content-between align-items-center pt-1">
            <span class="xsmall text-muted-label">Submit unlocks as soon as one answer is filled.</span>
            <button type="submit" class="btn btn-primary btn-ui-primary btn-sm" id="live-clarify-submit" disabled>
              <i class="bi bi-send me-1"></i>Resume run
            </button>
          </div>
        </form>
      </div>
    `;
    slot.classList.remove("d-none");
    const logToggle = document.getElementById("btn-toggle-pause-log");
    if (logToggle) {
      logToggle.classList.remove("d-none");
      logToggle.innerHTML = '<i class="bi bi-list-ul me-1"></i>View log';
    }

    const inputs = Array.from(slot.querySelectorAll(".clarify-input"));
    const submitBtn = document.getElementById("live-clarify-submit");
    const syncValid = () => {
      submitBtn.disabled = !inputs.some((inp) => inp.value.trim().length > 0);
    };
    inputs.forEach((inp) => inp.addEventListener("input", syncValid));
    document.getElementById("live-clarify-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      submitBtn.disabled = true;
      await ctx.onSubmitClarify(inputs.map((inp) => inp.value.trim()));
    });
    slot.focus();
  }

  function renderPlanPanel(data, ctx) {
    const slot = document.getElementById("pause-slot");
    const plan = data.plan || {};
    const variants = Array.isArray(plan.title_variants) ? [...plan.title_variants] : [];

    slot.innerHTML = `
      <div class="pause-card-surface">
        <div class="d-flex align-items-center justify-content-between gap-2 mb-2">
          <div class="d-flex align-items-center gap-2">
            <i class="bi bi-sliders2 text-warning fs-5"></i>
            <h3 class="h6 mb-0 fw-semibold">Approve search plan</h3>
          </div>
          <span class="status-chip chip-med">Human checkpoint</span>
        </div>
        <p class="small text-secondary-custom mb-3">
          Confirm or adjust job title variants, geography, window, and currency before querying Adzuna.
        </p>
        <div class="mb-3">
          <label class="form-label field-label">Title variants</label>
          <div class="d-flex flex-wrap gap-2 mb-2" id="live-plan-tags"></div>
          <div class="input-group input-group-sm">
            <input type="text" class="form-control ui-input form-control-sm" id="live-variant-add-input" placeholder="Add job title variant..." />
            <button type="button" class="btn btn-ui-secondary" id="live-variant-add-btn">Add</button>
          </div>
        </div>
        <div class="row g-2 mb-3">
          <div class="col-md-5">
            <label class="form-label field-label" for="live-plan-location">Location</label>
            <input type="text" class="form-control ui-input form-control-sm" id="live-plan-location" value="${escapeHtml(plan.location || "")}" />
          </div>
          <div class="col-md-2">
            <label class="form-label field-label" for="live-plan-days">Days old</label>
            <input type="number" min="1" max="365" class="form-control ui-input form-control-sm font-mono" id="live-plan-days" value="${Number(plan.days_old || 30)}" />
          </div>
          <div class="col-md-2">
            <label class="form-label field-label" for="live-plan-target">Target</label>
            <input type="number" min="10" max="300" class="form-control ui-input form-control-sm font-mono" id="live-plan-target" value="${Number(plan.target_count || 80)}" />
          </div>
          <div class="col-md-3">
            <label class="form-label field-label" for="live-plan-currency">Currency</label>
            <input type="text" maxlength="3" class="form-control ui-input form-control-sm font-mono" id="live-plan-currency" value="${escapeHtml(plan.target_currency || "INR")}" />
          </div>
        </div>
        <div class="d-flex flex-wrap justify-content-end gap-2">
          <button type="button" class="btn btn-sm btn-outline-danger" id="live-plan-cancel">Cancel</button>
          <button type="button" class="btn btn-ui-secondary btn-sm" id="live-plan-edit">Approve with edits</button>
          <button type="button" class="btn btn-primary btn-ui-primary btn-sm" id="live-plan-approve">
            <i class="bi bi-check2 me-1"></i>Approve
          </button>
        </div>
      </div>
    `;
    slot.classList.remove("d-none");
    const logToggle = document.getElementById("btn-toggle-pause-log");
    if (logToggle) {
      logToggle.classList.remove("d-none");
      logToggle.innerHTML = '<i class="bi bi-list-ul me-1"></i>View log';
    }

    const tagsEl = document.getElementById("live-plan-tags");
    const drawTags = () => {
      tagsEl.innerHTML = variants.map((v, i) => `
        <span class="status-chip chip-neutral">${escapeHtml(v)}
          <button type="button" class="btn-close ms-1" style="font-size:8px" aria-label="Remove ${escapeHtml(v)}" data-idx="${i}"></button>
        </span>
      `).join("");
      tagsEl.querySelectorAll("button").forEach((b) => {
        b.addEventListener("click", () => {
          if (variants.length > 1) {
            variants.splice(Number(b.getAttribute("data-idx")), 1);
            drawTags();
          }
        });
      });
    };
    drawTags();

    const addInput = document.getElementById("live-variant-add-input");
    const addVariant = () => {
      const val = addInput.value.trim();
      if (val && !variants.includes(val)) {
        variants.push(val);
        addInput.value = "";
        drawTags();
      }
    };
    document.getElementById("live-variant-add-btn").addEventListener("click", addVariant);
    addInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addVariant();
      }
    });

    const collectPlan = () => ({
      title_variants: variants,
      location: document.getElementById("live-plan-location").value.trim(),
      country: plan.country || "in",
      days_old: Number(document.getElementById("live-plan-days").value || 30),
      target_count: Number(document.getElementById("live-plan-target").value || 80),
      target_currency: document.getElementById("live-plan-currency").value.trim().toUpperCase() || "INR",
    });

    document.getElementById("live-plan-approve").addEventListener("click", () => ctx.onApprovePlan());
    document.getElementById("live-plan-edit").addEventListener("click", () => ctx.onEditPlan(collectPlan()));
    document.getElementById("live-plan-cancel").addEventListener("click", () => ctx.onCancelPlan());
    slot.focus();
  }

  function renderInterrupt(ev, ctx) {
    const d = ev.data || {};
    const stage = d.kind === "plan_approval" ? "plan" : "clarify";
    const rec = stopCardTimer(ctx, ev.node);
    const pauseMsg =
      d.kind === "plan_approval"
        ? "Paused for search plan approval."
        : "Paused for hiring request clarification.";
    setStageState(stage, "paused");
    ctx.setConnectionStatus("paused", "Paused — input needed");
    setActivityBanner(
      d.kind === "plan_approval" ? "Awaiting search plan approval" : "Awaiting hiring clarification",
      d.kind === "plan_approval"
        ? "Review and approve the search plan above to fetch live postings."
        : "Answer the clarification questions above to resume.",
      "paused"
    );
    if (rec && rec.el) {
      rec.el.className = "timeline-card status-warn";
      const iconEl = rec.el.querySelector(".bi");
      if (iconEl) iconEl.className = "bi bi-pause-circle-fill text-warning";
      const timerEl = rec.el.querySelector('[data-role="timer"]');
      if (timerEl) timerEl.textContent = `#${ev.seq}`;
      const msgEl = rec.el.querySelector('[data-role="msg"]');
      if (msgEl) msgEl.textContent = pauseMsg;
    } else {
      appendTimelineCard(ctx, {
        node: ev.node,
        statusClass: "status-warn",
        icon: "bi-pause-circle-fill text-warning",
        rightText: `#${ev.seq}`,
        message: pauseMsg,
      });
    }
    if (!ctx.skipPauseMount) {
      if (d.kind === "plan_approval") renderPlanPanel(d, ctx);
      else renderClarifyPanel(d, ctx);
    }
  }

  function renderWarning(ev, ctx) {
    const d = ev.data || {};
    appendTimelineCard(ctx, {
      node: ev.node,
      statusClass: "status-warn",
      icon: "bi-exclamation-triangle-fill text-warning",
      rightText: `#${ev.seq}`,
      message: d.message || "Warning reported.",
    });
  }

  function renderBriefDelta(ev, ctx) {
    const d = ev.data || {};
    const list = document.getElementById("brief-insights-list");
    ctx.insightCount += 1;
    document.getElementById("insights-count-label").textContent = String(ctx.insightCount);

    if (d.dimension === "compensation") {
      const kpiDisclosed = document.getElementById("kpi-disclosed");
      const kpiMedian = document.getElementById("kpi-median");
      const text = String(d.text || "");
      const pctMatch =
        text.match(/(\d+(?:\.\d+)%)\s+disclosure\s+share/i) ||
        text.match(/disclosure\s+share\s+(?:of\s+)?(\d+(?:\.\d+)%)/i) ||
        text.match(/Disclosed:\s*\d+\s+of\s+\d+\s+\((\d+(?:\.\d+)%)\)/i);
      const medMatch = text.match(/median(?:\s+\w+){0,3}?\s+(?:of\s+)?([\d,]+(?:\.\d+)?\s+[A-Z]{3})/i);
      if (Number(d.n || 0) === 0) {
        if (kpiDisclosed) kpiDisclosed.textContent = "0.0%";
        if (kpiMedian) kpiMedian.textContent = "Unavailable";
      } else {
        if (kpiDisclosed && pctMatch) kpiDisclosed.textContent = pctMatch[1];
        if (kpiMedian && medMatch) kpiMedian.textContent = medMatch[1];
      }
    }

    const pids = Array.isArray(d.posting_ids) ? d.posting_ids : [];
    const first4 = pids.slice(0, 4);
    const rest = pids.slice(4);

    const card = document.createElement("article");
    card.className = "insight-card";
    const chipsHtml = first4
      .map((id) => `<button type="button" class="evidence-chip font-mono" data-pid="${escapeHtml(id)}">${escapeHtml(id)}</button>`)
      .join("");
    const expandBtn = rest.length
      ? `<button type="button" class="evidence-chip font-mono" data-expand="1">+${rest.length} more</button>`
      : "";
    const hiddenChips = rest
      .map((id) => `<button type="button" class="evidence-chip font-mono d-none extra-chip" data-pid="${escapeHtml(id)}">${escapeHtml(id)}</button>`)
      .join("");

    card.innerHTML = `
      <div class="d-flex justify-content-between align-items-center mb-2">
        <span class="panel-heading">${escapeHtml(d.dimension)}</span>
        <span class="status-chip ${confidenceClass(d.confidence)}">${escapeHtml(d.confidence)} · n=<span class="font-mono">${Number(d.n || 0)}</span></span>
      </div>
      <p class="small text-body-clean mb-2">${escapeHtml(d.text)}</p>
      <div class="d-flex flex-wrap gap-1 align-items-center">${chipsHtml}${hiddenChips}${expandBtn}</div>
    `;
    card.querySelectorAll("[data-pid]").forEach((btn) => {
      btn.addEventListener("click", () => ctx.onOpenEvidenceIds([btn.getAttribute("data-pid")]));
    });
    const exp = card.querySelector("[data-expand]");
    if (exp) {
      exp.addEventListener("click", () => {
        card.querySelectorAll(".extra-chip").forEach((c) => c.classList.remove("d-none"));
        exp.remove();
      });
    }
    list.appendChild(card);
  }

  function renderSalaryHistogram(hist) {
    const box = document.getElementById("salary-histogram");
    const caption = document.getElementById("salary-caption");
    if (!hist || !Array.isArray(hist.buckets) || hist.buckets.length === 0) {
      box.innerHTML = '<div class="xsmall text-muted-label py-3 text-center">No disclosed annual salaries in corpus.</div>';
      caption.textContent = "Disclosed pay unavailable — no midpoint fabricated.";
      return;
    }
    const maxCount = Math.max(...hist.buckets.map((b) => Number(b.count || 0)), 1);
    const W = 320;
    const H = 72;
    const bw = W / hist.buckets.length;
    const bars = hist.buckets.map((b, i) => {
      const cnt = Number(b.count || 0);
      const h = cnt > 0 ? Math.max(5, Math.round((cnt / maxCount) * (H - 8))) : 3;
      const x = (i * bw + 1.5).toFixed(1);
      const y = (H - h).toFixed(1);
      const w = Math.max(3, bw - 3).toFixed(1);
      const title = `${formatNumber(b.start)}–${formatNumber(b.end)} ${hist.currency}: ${cnt} posting(s)`;
      return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="2.5" fill="var(--accent)" fill-opacity="${cnt ? "0.85" : "0.18"}"><title>${escapeHtml(title)}</title></rect>`;
    }).join("");
    box.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" role="img" aria-label="20-bucket disclosed salary histogram">${bars}</svg>
      <div class="d-flex justify-content-between xsmall font-mono text-muted-label mt-1">
        <span>${formatNumber(hist.min)} ${escapeHtml(hist.currency)}</span>
        <span>${formatNumber(hist.max)} ${escapeHtml(hist.currency)}</span>
      </div>
    `;
    caption.textContent = `${hist.count} disclosed postings mapped across 20 annual salary buckets.`;
  }

  function renderBriefReady(ev, ctx) {
    const d = ev.data || {};
    setStageState("brief", "done");
    ctx.setConnectionStatus("connected", "Complete");
    setActivityBanner("", "", "hidden");

    const pauseSlot = document.getElementById("pause-slot");
    if (pauseSlot) pauseSlot.classList.add("d-none");
    const timelineShell = document.getElementById("timeline-shell");
    if (timelineShell) timelineShell.classList.remove("d-none");
    const logToggle = document.getElementById("btn-toggle-pause-log");
    if (logToggle) logToggle.classList.add("d-none");

    const outlook = d.outlook || "Competitive";
    const outlookChip = document.getElementById("brief-outlook-chip");
    outlookChip.textContent = outlook;
    outlookChip.className = `status-chip ${outlook === "Favourable" ? "chip-high" : outlook === "Hard to fill" ? "chip-danger" : "chip-med"}`;

    document.getElementById("summary-status").textContent = "Verified brief";
    document.getElementById("brief-summary-body").innerHTML = `<p class="mb-2">${escapeHtml(d.summary || "")}</p><p class="text-muted-label xsmall mb-0">${escapeHtml(d.outlook_reason || "")}</p>`;

    const rec = d.recommendations || {};
    const band = rec.salary_band || {};
    if (band.min !== null && band.min !== undefined && band.max !== null && band.max !== undefined) {
      document.getElementById("salary-band-label").textContent = `${formatNumber(band.min)}–${formatNumber(band.max)} ${band.currency || ""}`;
    } else {
      document.getElementById("salary-band-label").textContent = `Unavailable (${band.currency || ""})`;
    }
    renderSalaryHistogram(d.histogram);

    const skills = Array.isArray(rec.lead_skills) ? rec.lead_skills : [];
    document.getElementById("brief-skills-list").innerHTML = skills.length
      ? skills.map((s) => `<span class="status-chip chip-high">${escapeHtml(s)}</span>`).join("")
      : '<span class="status-chip chip-neutral">None matched</span>';

    const notes = d.run_notes || {};
    const analysed = Number(notes.postings_analysed || 0);
    document.getElementById("kpi-analysed").textContent = formatNumber(analysed);
    document.getElementById("top-postings-count").textContent = String(analysed);
    document.getElementById("notes-metrics").textContent = `${analysed} analysed · ${notes.dropped || 0} dropped · ${notes.broaden_attempts || 0} broaden`;

    const kpiDisclosed = document.getElementById("kpi-disclosed");
    const kpiMedian = document.getElementById("kpi-median");
    if (kpiDisclosed) {
      if (d.histogram && typeof d.histogram.count === "number" && analysed > 0) {
        kpiDisclosed.textContent = `${((d.histogram.count / analysed) * 100).toFixed(1)}%`;
      } else if (kpiDisclosed.textContent === "--") {
        kpiDisclosed.textContent = "0.0%";
      }
    }
    if (kpiMedian) {
      if (d.histogram && d.histogram.median !== null && d.histogram.median !== undefined) {
        kpiMedian.textContent = `${formatNumber(d.histogram.median)} ${d.histogram.currency || band.currency || ""}`.trim();
      } else if (kpiMedian.textContent === "--" && (!d.histogram || !d.histogram.count)) {
        kpiMedian.textContent = "Unavailable";
      }
    }

    if (global.bootstrap && global.bootstrap.Tab) {
      const briefTabBtn = document.getElementById("tab-brief-btn");
      if (briefTabBtn) global.bootstrap.Tab.getOrCreateInstance(briefTabBtn).show();
    }

    const assumptions = Array.isArray(notes.assumptions) ? notes.assumptions : [];
    document.getElementById("brief-assumptions-list").innerHTML = assumptions.length
      ? assumptions.map((a) => `<li class="mb-1">${escapeHtml(a)}</li>`).join("")
      : "<li>None recorded.</li>";

    const dlWrap = document.getElementById("brief-downloads");
    dlWrap.classList.remove("d-none");
    document.getElementById("download-json-link").href = `${d.json_url}&download=1`;
    document.getElementById("download-md-link").href = `${d.md_url}&download=1`;

    appendTimelineCard(ctx, {
      node: "brief_ready",
      statusClass: "status-ok",
      icon: "bi-check-all text-success",
      rightText: `#${ev.seq}`,
      message: `Market brief finalized (${outlook}). JSON and Markdown downloads ready.`,
    });
  }

  function renderError(ev, ctx) {
    const d = ev.data || {};
    const stage = STAGE_BY_NODE[ev.node] || "brief";
    stopCardTimer(ctx, ev.node);
    setStageState(stage, "error");
    ctx.setConnectionStatus("error", "Error");
    setActivityBanner("Execution error", d.message || "Execution error.", "error");
    document.getElementById("brief-outlook-chip").className = "status-chip chip-danger";
    document.getElementById("brief-outlook-chip").textContent = "Error";
    appendTimelineCard(ctx, {
      node: d.node || ev.node,
      statusClass: "status-err",
      icon: "bi-x-octagon-fill text-danger",
      rightText: `#${ev.seq}`,
      message: d.message || "Execution error.",
    });
  }

  global.ScoutRender = {
    run_started: renderRunStarted,
    node_started: renderNodeStarted,
    node_progress: renderNodeProgress,
    node_finished: renderNodeFinished,
    batch_progress: renderBatchProgress,
    interrupt: renderInterrupt,
    warning: renderWarning,
    brief_delta: renderBriefDelta,
    brief_ready: renderBriefReady,
    error: renderError,
    escapeHtml,
    formatNumber,
  };
})(window);
