/* One renderer per typed SSE event + progress rail, histogram, and pause panels */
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
    if (c === "high") return "tag-high";
    if (c === "medium") return "tag-med";
    return "tag-low";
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

  function resetConsoleVisuals() {
    document.querySelectorAll(".rail-seg").forEach((el) => {
      el.className = "rail-seg";
    });
    const cards = document.getElementById("timeline-cards");
    cards.innerHTML = "";
    document.getElementById("collapse-bar").classList.add("d-none");
    document.getElementById("pause-slot").classList.add("d-none");
    document.getElementById("pause-slot").innerHTML = "";
    document.getElementById("timeline-shell").classList.remove("d-none");
    document.getElementById("btn-toggle-pause-log").classList.add("d-none");

    const matrix = document.getElementById("batch-matrix");
    matrix.classList.add("d-none");
    matrix.innerHTML = "";

    document.getElementById("brief-downloads").classList.add("d-none");
    document.getElementById("brief-outlook-chip").className = "chip tag-low";
    document.getElementById("brief-outlook-chip").textContent = "Running";
    document.getElementById("summary-status").textContent = "Streaming";
    document.getElementById("brief-summary-body").innerHTML =
      '<div class="skeleton-line w-100 mb-1"></div><div class="skeleton-line w-75"></div>';
    document.getElementById("salary-band-label").textContent = "--";
    document.getElementById("salary-histogram").innerHTML = '<div class="skeleton-hist"></div>';
    document.getElementById("salary-caption").textContent = "Waiting for disclosed pay metrics";
    document.getElementById("insights-count-label").textContent = "0/3";
    document.getElementById("brief-insights-list").innerHTML =
      '<div class="brief-subcard p-3 mb-2 skeleton-card"><div class="skeleton-line w-50 mb-2"></div><div class="skeleton-line w-100"></div></div>';
    document.getElementById("brief-skills-list").innerHTML =
      '<span class="chip tag-low">Awaiting analysis</span>';
    document.getElementById("notes-metrics").textContent = "--";
    document.getElementById("brief-assumptions-list").innerHTML =
      '<li class="text-faint">Assumptions populate upon synthesis.</li>';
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
    card.innerHTML = `
      <div class="d-flex justify-content-between align-items-center gap-2 mb-1">
        <div class="d-flex align-items-center gap-2">
          <i class="bi ${escapeHtml(opts.icon || "bi-circle")}"></i>
          <span class="fw-medium font-mono">${escapeHtml(opts.node)}</span>
        </div>
        <span class="font-mono small text-faint" data-role="timer">${escapeHtml(opts.rightText || "")}</span>
      </div>
      <div class="small text-muted-custom" data-role="msg">${escapeHtml(opts.message || "")}</div>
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
      icon: "bi-play-circle",
      rightText: `#${ev.seq}`,
      message: `Started run for "${title}".`,
    });
  }

  function renderNodeStarted(ev, ctx) {
    const stage = STAGE_BY_NODE[ev.node];
    if (stage) setStageState(stage, "active");
    if (ctx.replaying) {
      return;
    }
    const startedAt = performance.now();
    const card = appendTimelineCard(ctx, {
      node: ev.node,
      statusClass: "status-on",
      icon: "bi-hourglass-split",
      rightText: "0 ms",
      message: "Executing node...",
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
    const cur = Number(d.current || 0);
    const tot = Math.max(Number(d.total || 1), 1);
    const pct = Math.max(0, Math.min(100, Math.round((cur / tot) * 100)));
    const queue = ctx.activeNodeCards[ev.node];
    const rec = Array.isArray(queue) && queue.length > 0 ? queue[queue.length - 1] : null;
    const barHtml = `<div class="progress-thin"><span style="width:${pct}%"></span></div>`;
    if (rec && rec.el) {
      rec.el.querySelector('[data-role="msg"]').textContent = d.message || "";
      rec.el.querySelector('[data-role="extra"]').innerHTML = barHtml;
      return;
    }
    const card = appendTimelineCard(ctx, {
      node: ev.node,
      statusClass: "status-on",
      icon: "bi-bar-chart-steps",
      rightText: `${cur}/${tot}`,
      message: d.message || "Progress update",
    });
    card.querySelector('[data-role="extra"]').innerHTML = barHtml;
  }

  function renderNodeFinished(ev, ctx) {
    const d = ev.data || {};
    const rec = stopCardTimer(ctx, ev.node);
    const durText = `${Math.round(Number(d.duration_ms || 0))} ms`;
    if (rec && rec.el) {
      rec.el.className = "timeline-card status-ok";
      rec.el.querySelector(".bi").className = "bi bi-check2-circle text-success";
      rec.el.querySelector('[data-role="timer"]').textContent = durText;
      rec.el.querySelector('[data-role="msg"]').textContent = d.summary || `${ev.node} finished`;
    } else {
      appendTimelineCard(ctx, {
        node: ev.node,
        statusClass: "status-ok",
        icon: "bi-check2-circle",
        rightText: durText,
        message: d.summary || `${ev.node} completed`,
      });
    }
    const stage = STAGE_BY_NODE[ev.node];
    if (stage && ev.node !== "assess_clarity" && ev.node !== "plan_search") {
      if (ev.node === "finalize") setStageState("brief", "done");
      else if (ev.node === "merge_analysis") setStageState("analyse", "done");
      else if (ev.node === "approve_plan") setStageState("plan", "done");
      else if (ev.node === "clarify") setStageState("clarify", "done");
      else if (ev.node === "intake") setStageState("intake", "done");
    }
  }

  function renderBatchProgress(ev, ctx) {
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
      ? '<span class="chip tag-med">1 follow-up allowed</span>'
      : '<span class="chip tag-low">Final follow-up</span>';
    const ambiguityHtml = data.ambiguity
      ? `<p class="small text-muted-custom mb-2">${escapeHtml(data.ambiguity)}</p>`
      : "";
    const inputsHtml = questions.map((q, idx) => `
      <div class="mb-3">
        <label class="form-label small fw-medium" for="clarify-input-${idx}">${idx + 1}. ${escapeHtml(q)}</label>
        <input type="text" class="form-control glass-input clarify-input" id="clarify-input-${idx}" placeholder="Provide specific answer..." autocomplete="off" />
      </div>
    `).join("");

    slot.innerHTML = `
      <div class="glass panel-pause p-3">
        <div class="d-flex align-items-center justify-content-between gap-2 mb-2">
          <div class="d-flex align-items-center gap-2">
            <i class="bi bi-question-circle text-warn"></i>
            <h2 class="h6 mb-0 fw-semibold">Clarification needed</h2>
          </div>
          ${badge}
        </div>
        ${ambiguityHtml}
        <form id="live-clarify-form">
          ${inputsHtml}
          <div class="d-flex justify-content-between align-items-center">
            <span class="small text-faint">Submit enables once one field is non-empty.</span>
            <button type="submit" class="btn btn-primary btn-accent btn-sm" id="live-clarify-submit" disabled>
              <i class="bi bi-send me-1"></i>Resume run
            </button>
          </div>
        </form>
      </div>
    `;
    slot.classList.remove("d-none");
    document.getElementById("timeline-shell").classList.add("d-none");
    const logToggle = document.getElementById("btn-toggle-pause-log");
    logToggle.classList.remove("d-none");
    logToggle.innerHTML = '<i class="bi bi-list-ul me-1"></i>View log';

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
    let variants = Array.isArray(plan.title_variants) ? [...plan.title_variants] : [];

    slot.innerHTML = `
      <div class="glass panel-pause p-3">
        <div class="d-flex align-items-center justify-content-between gap-2 mb-2">
          <div class="d-flex align-items-center gap-2">
            <i class="bi bi-sliders text-warn"></i>
            <h2 class="h6 mb-0 fw-semibold">Approve search plan</h2>
          </div>
          <span class="chip tag-med">Human checkpoint</span>
        </div>
        <div class="mb-2">
          <label class="form-label small fw-medium">Title variants</label>
          <div class="d-flex flex-wrap gap-1 mb-2" id="live-plan-tags"></div>
          <div class="input-group input-group-sm">
            <input type="text" class="form-control glass-input" id="live-variant-add-input" placeholder="Add title variant..." />
            <button type="button" class="btn btn-subtle" id="live-variant-add-btn">Add</button>
          </div>
        </div>
        <div class="row g-2 mb-3">
          <div class="col-md-5">
            <label class="form-label small fw-medium" for="live-plan-location">Location</label>
            <input type="text" class="form-control form-control-sm glass-input" id="live-plan-location" value="${escapeHtml(plan.location || "")}" />
          </div>
          <div class="col-md-2">
            <label class="form-label small fw-medium" for="live-plan-days">Days old</label>
            <input type="number" min="1" max="365" class="form-control form-control-sm glass-input font-mono" id="live-plan-days" value="${Number(plan.days_old || 30)}" />
          </div>
          <div class="col-md-2">
            <label class="form-label small fw-medium" for="live-plan-target">Target</label>
            <input type="number" min="10" max="300" class="form-control form-control-sm glass-input font-mono" id="live-plan-target" value="${Number(plan.target_count || 80)}" />
          </div>
          <div class="col-md-3">
            <label class="form-label small fw-medium" for="live-plan-currency">Currency</label>
            <input type="text" maxlength="3" class="form-control form-control-sm glass-input font-mono" id="live-plan-currency" value="${escapeHtml(plan.target_currency || "INR")}" />
          </div>
        </div>
        <div class="d-flex flex-wrap justify-content-end gap-2">
          <button type="button" class="btn btn-sm btn-outline-danger" id="live-plan-cancel">Cancel</button>
          <button type="button" class="btn btn-sm btn-subtle" id="live-plan-edit">Approve with edits</button>
          <button type="button" class="btn btn-sm btn-primary btn-accent" id="live-plan-approve">
            <i class="bi bi-check2 me-1"></i>Approve
          </button>
        </div>
      </div>
    `;
    slot.classList.remove("d-none");
    document.getElementById("timeline-shell").classList.add("d-none");
    const logToggle = document.getElementById("btn-toggle-pause-log");
    logToggle.classList.remove("d-none");
    logToggle.innerHTML = '<i class="bi bi-list-ul me-1"></i>View log';

    const tagsEl = document.getElementById("live-plan-tags");
    const drawTags = () => {
      tagsEl.innerHTML = variants.map((v, i) => `
        <span class="chip tag-low">${escapeHtml(v)}
          <button type="button" class="btn-close btn-close-sm ms-1" style="font-size:8px" aria-label="Remove ${escapeHtml(v)}" data-idx="${i}"></button>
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
    stopCardTimer(ctx, ev.node);
    setStageState(stage, "paused");
    ctx.setConnectionStatus("paused", "Paused — input needed");
    appendTimelineCard(ctx, {
      node: ev.node,
      statusClass: "status-warn",
      icon: "bi-pause-circle",
      rightText: `#${ev.seq}`,
      message: d.kind === "plan_approval" ? "Paused for search plan approval." : "Paused for hiring request clarification.",
    });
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
      icon: "bi-exclamation-triangle",
      rightText: `#${ev.seq}`,
      message: d.message || "Warning reported.",
    });
  }

  function renderBriefDelta(ev, ctx) {
    const d = ev.data || {};
    const list = document.getElementById("brief-insights-list");
    if (ctx.insightCount === 0) list.innerHTML = "";
    ctx.insightCount += 1;
    document.getElementById("insights-count-label").textContent = `${ctx.insightCount}`;

    const pids = Array.isArray(d.posting_ids) ? d.posting_ids : [];
    const first4 = pids.slice(0, 4);
    const rest = pids.slice(4);

    const card = document.createElement("article");
    card.className = "brief-subcard p-3 mb-2";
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
      <div class="d-flex justify-content-between align-items-center mb-1">
        <span class="small fw-medium text-muted-custom text-capitalize">${escapeHtml(d.dimension)}</span>
        <span class="chip ${confidenceClass(d.confidence)}">${escapeHtml(d.confidence)} · n=<span class="font-mono">${Number(d.n || 0)}</span></span>
      </div>
      <p class="small mb-2">${escapeHtml(d.text)}</p>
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
      box.innerHTML = '<div class="small text-faint py-3 text-center">No disclosed annual salary values in corpus.</div>';
      caption.textContent = "Disclosed pay unavailable — no midpoint fabricated.";
      return;
    }
    const maxCount = Math.max(...hist.buckets.map((b) => Number(b.count || 0)), 1);
    const W = 280;
    const H = 64;
    const bw = W / hist.buckets.length;
    const bars = hist.buckets.map((b, i) => {
      const h = Math.max(2, Math.round((Number(b.count || 0) / maxCount) * (H - 8)));
      const x = (i * bw + 1).toFixed(1);
      const y = (H - h).toFixed(1);
      const w = Math.max(2, bw - 2).toFixed(1);
      const title = `${formatNumber(b.start)}-${formatNumber(b.end)} ${hist.currency}: ${b.count} posting(s)`;
      return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="2" fill="var(--accent)" fill-opacity="${b.count ? "0.78" : "0.14"}"><title>${escapeHtml(title)}</title></rect>`;
    }).join("");
    box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" role="img" aria-label="20-bucket disclosed salary histogram">${bars}</svg>`;
    caption.textContent = `20-bucket spread across ${hist.count} disclosed postings (${formatNumber(hist.min)} - ${formatNumber(hist.max)} ${hist.currency}).`;
  }

  function renderBriefReady(ev, ctx) {
    const d = ev.data || {};
    setStageState("brief", "done");
    ctx.setConnectionStatus("connected", "Complete");

    document.getElementById("pause-slot").classList.add("d-none");
    document.getElementById("timeline-shell").classList.remove("d-none");
    document.getElementById("btn-toggle-pause-log").classList.add("d-none");

    const outlook = d.outlook || "Competitive";
    const outlookChip = document.getElementById("brief-outlook-chip");
    outlookChip.textContent = outlook;
    outlookChip.className = `chip ${outlook === "Favourable" ? "tag-high" : outlook === "Hard to fill" ? "tag-danger" : "tag-med"}`;

    document.getElementById("summary-status").textContent = "Grounded";
    document.getElementById("brief-summary-body").innerHTML = `<p class="mb-1">${escapeHtml(d.summary || "")}</p><p class="text-faint mb-0">${escapeHtml(d.outlook_reason || "")}</p>`;

    const rec = d.recommendations || {};
    const band = rec.salary_band || {};
    if (band.min !== null && band.min !== undefined && band.max !== null && band.max !== undefined) {
      document.getElementById("salary-band-label").textContent = `${formatNumber(band.min)} - ${formatNumber(band.max)} ${band.currency || ""}`;
    } else {
      document.getElementById("salary-band-label").textContent = `Unavailable (${band.currency || ""})`;
    }
    renderSalaryHistogram(d.histogram);

    const skills = Array.isArray(rec.lead_skills) ? rec.lead_skills : [];
    document.getElementById("brief-skills-list").innerHTML = skills.length
      ? skills.map((s) => `<span class="chip tag-low">${escapeHtml(s)}</span>`).join("")
      : '<span class="chip tag-low">None matched</span>';

    const notes = d.run_notes || {};
    document.getElementById("notes-metrics").textContent = `${notes.postings_analysed || 0} analysed · ${notes.dropped || 0} dropped · ${notes.broaden_attempts || 0} broaden`;
    const assumptions = Array.isArray(notes.assumptions) ? notes.assumptions : [];
    document.getElementById("brief-assumptions-list").innerHTML = assumptions.length
      ? assumptions.map((a) => `<li>${escapeHtml(a)}</li>`).join("")
      : "<li>None recorded.</li>";

    const dlWrap = document.getElementById("brief-downloads");
    dlWrap.classList.remove("d-none");
    document.getElementById("download-json-link").href = `${d.json_url}&download=1`;
    document.getElementById("download-md-link").href = `${d.md_url}&download=1`;

    appendTimelineCard(ctx, {
      node: "brief_ready",
      statusClass: "status-ok",
      icon: "bi-check-all",
      rightText: `#${ev.seq}`,
      message: `Market brief finalized (${outlook}). JSON and Markdown ready.`,
    });
  }

  function renderError(ev, ctx) {
    const d = ev.data || {};
    const stage = STAGE_BY_NODE[ev.node] || "brief";
    stopCardTimer(ctx, ev.node);
    setStageState(stage, "error");
    ctx.setConnectionStatus("error", "Error");
    document.getElementById("brief-outlook-chip").className = "chip tag-danger";
    document.getElementById("brief-outlook-chip").textContent = "Error";
    appendTimelineCard(ctx, {
      node: d.node || ev.node,
      statusClass: "status-err",
      icon: "bi-x-octagon",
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
