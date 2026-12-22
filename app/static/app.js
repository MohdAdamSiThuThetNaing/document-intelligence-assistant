const $ = (sel) => document.querySelector(sel);

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ---------------------------------------------------------------- session

const session = { token: null, user: null, workspaces: [], workspaceId: null };

function store(key, value) {
  try { value === null ? localStorage.removeItem(key) : localStorage.setItem(key, value); } catch (_) { /* storage unavailable */ }
}
function load(key) {
  try { return localStorage.getItem(key); } catch (_) { return null; }
}

function authHeaders() {
  const h = {};
  if (session.token) h.Authorization = `Bearer ${session.token}`;
  if (session.workspaceId) h["X-Workspace-Id"] = session.workspaceId;
  return h;
}

async function api(path, options = {}) {
  let res;
  try {
    // A request that never returns (server stopped or restarted) gives up after 3 minutes.
    res = await fetch(path, { ...options, headers: { ...authHeaders(), ...(options.headers || {}) }, signal: AbortSignal.timeout(options.timeoutMs || 180000) });
  } catch (err) {
    throw new Error(err.name === "TimeoutError"
      ? "No answer from the server after 3 minutes. Try again; if it keeps happening, check the server terminal."
      : "Connection to the server was lost. Check that it is running, then try again.");
  }
  if (res.status === 401 && !path.startsWith("/api/auth/")) { signOut("Your session has ended. Please sign in again."); throw new Error("Please sign in."); }
  if (!res.ok) {
    let message = await res.text();
    try { message = JSON.parse(message).detail ?? message; } catch (_) { /* plain text */ }
    throw new Error(typeof message === "string" ? message : JSON.stringify(message));
  }
  return res.status === 204 ? null : res.json();
}

const jsonPost = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function busy(button, on, label) {
  button.disabled = on;
  if (on) { button.dataset.label = button.textContent; button.textContent = label; }
  else if (button.dataset.label) { button.textContent = button.dataset.label; }
}

const STATUS_LABEL = { approved: "Approved", proposed: "Proposed", draft: "Draft", superseded: "Superseded", unknown: "Status not stated" };
const ROLE_LABEL = { proposal: "Proposal", project_update: "Project update", risk_register: "Risk register", contract: "Contract", report: "Report", financial_model: "Financial model", dataset: "Data table", brief: "Project brief", approval: "Approval", consultation: "Consultation", requirements: "Requirements", other: "Document" };

function formatDate(value) {
  if (!value) return "Date not stated";
  const d = new Date(value + "T00:00:00");
  return isNaN(d) ? value : d.toLocaleDateString("en-AU", { day: "numeric", month: "short", year: "numeric" });
}

// ---------------------------------------------------------------- markdown

let verifiedIds = new Set();

function inline(text) {
  return esc(text)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/^_(.+)_$/, "<em>$1</em>")
    .replace(/\s?\[((?:S|F|C|A|E)\d+\??(?:,\s*(?:S|F|C|A|E)\d+\??)*)\]/g, (_m, ids) =>
      ids.split(",").map((raw) => {
        const id = raw.trim().replace("?", "");
        const unverified = raw.includes("?") || (verifiedIds.size && !verifiedIds.has(id));
        return `<button type="button" class="cite${unverified ? " unverified" : ""}" data-cite="${id}" aria-label="Source ${id}">${id}</button>`;
      }).join(""));
}

function renderMarkdown(md) {
  const out = [];
  const lines = md.split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.startsWith("|")) {
      const rows = [];
      while (i < lines.length && lines[i].startsWith("|")) { rows.push(lines[i]); i++; }
      const cells = (r) => r.slice(1, -1).split("|").map((c) => c.trim());
      const body = rows.filter((r) => !/^\|\s*-/.test(r));
      out.push("<table><thead><tr>" + cells(body[0]).map((c) => `<th>${inline(c)}</th>`).join("") + "</tr></thead><tbody>" +
        body.slice(1).map((r) => "<tr>" + cells(r).map((c) => `<td>${inline(c)}</td>`).join("") + "</tr>").join("") + "</tbody></table>");
      continue;
    }
    // List items: "- ", "* " or "• " (bullets) and "1. " (numbered), with optional indent.
    const bullet = /^\s*([-*\u2022]|\d+\.)\s+/;
    if (bullet.test(line) && !/^\s*\*\*[^*]+\*\*\s*$/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const same = (l) => bullet.test(l) && /^\s*\d+\./.test(l) === ordered;
      const items = [];
      while (i < lines.length) {
        if (same(lines[i])) { items.push(lines[i].replace(bullet, "")); i++; continue; }
        // Blank lines between items (as some models write them) keep the list together.
        if (!lines[i].trim() && i + 1 < lines.length && same(lines[i + 1])) { i++; continue; }
        break;
      }
      const tag = ordered ? "ol" : "ul";
      out.push(`<${tag}>` + items.map((t) => `<li>${inline(t)}</li>`).join("") + `</${tag}>`);
      continue;
    }
    if (line.startsWith("# ")) out.push(`<h2>${inline(line.slice(2))}</h2>`);
    else if (line.startsWith("## ")) out.push(`<h3>${inline(line.slice(3))}</h3>`);
    else if (line.startsWith("### ")) out.push(`<h4>${inline(line.slice(4))}</h4>`);
    else if (line.trim()) out.push(`<p>${inline(line)}</p>`);
    i++;
  }
  return out.join("\n");
}

// Clicking a citation marker highlights its evidence card.
document.addEventListener("click", (e) => {
  const id = e.target.dataset?.cite;
  if (!id) return;
  const card = (e.target.closest(".memo") || e.target.closest(".paper"))?.querySelector(`[data-src="${CSS.escape(id)}"]`);
  if (!card) return;
  card.scrollIntoView({ behavior: "smooth", block: "center" });
  card.classList.add("flash");
  setTimeout(() => card.classList.remove("flash"), 1400);
});

// ---------------------------------------------------------------- register

async function loadDocuments() {
  const docs = await api("/api/documents");
  renderRoleFilters(docs);
  $("#reindex-all").hidden = currentRole() === "viewer" || !docs.some((d) => d.has_original);
  const list = $("#documents");
  if (!docs.length) {
    list.innerHTML = '<li class="register-empty">No documents yet. Add the project documents to start.</li>';
    return;
  }
  list.innerHTML = docs.map((d) => {
    const ocr = d.data_summary ? esc(d.data_summary) : d.ocr_pages.length ? `OCR, page${d.ocr_pages.length > 1 ? "s" : ""} ${d.ocr_pages.join(", ")}` : "Native text";
    return `
    <li class="doc">
      <div class="doc-rank" title="Authority rank">D${d.rank}</div>
      <div>
        <div class="doc-title">${esc(d.title || d.filename)}</div>
        <div class="doc-file">${esc(d.filename)}</div>
        <div class="doc-meta">
          ${d.superseded_by ? `<span class="pill superseded" title="Replaced by ${esc(d.superseded_by)}">Superseded</span>` : ""}
          <span class="pill ${esc(d.status)}">${STATUS_LABEL[d.status] || esc(d.status)}</span>
          <span class="pill">${ROLE_LABEL[d.doc_role] || esc(d.doc_role)}</span>
          ${d.version_label ? `<span class="pill">v${esc(String(d.version_label).replace(/^v/i, ""))}</span>` : ""}
        </div>
        <div class="doc-facts">${formatDate(d.document_date)} · ${d.file_type.toUpperCase()}${d.page_count ? `, ${d.page_count} p.` : ""} · ${ocr}</div>
        <div class="doc-facts">${d.chunk_count} passages indexed, ${d.fact_count} key facts</div>
        ${d.superseded_by ? `<div class="doc-facts superseded-note">Superseded by ${esc(d.superseded_by)}</div>` : ""}
        ${d.has_original ? "" : '<div class="doc-facts hint">Uploaded before original files were kept: upload it again once to enable Reindex.</div>'}
        <div class="doc-actions">
          <button class="textlink" data-details="${d.id}" aria-expanded="false">Key facts</button>
          ${d.has_original ? `<button class="textlink" data-download="${d.id}" data-name="${esc(d.filename)}">Original</button>` : ""}
          <span class="edit-only">
            <button class="textlink" data-replace="${d.id}" title="Upload a new version; this one is kept as superseded history">Replace</button>
            ${d.has_original ? `<button class="textlink" data-reindex="${d.id}" title="Process the stored file again">Reindex</button>` : ""}
            <button class="textlink danger" data-delete="${d.id}">Remove</button>
          </span>
        </div>
        <div id="details-${d.id}" class="doc-details" hidden></div>
      </div>
    </li>`;
  }).join("");
}

async function toggleDetails(button) {
  const id = button.dataset.details;
  const target = $(`#details-${id}`);
  const open = target.hidden;
  button.setAttribute("aria-expanded", String(open));
  target.hidden = !open;
  if (!open || target.dataset.loaded) return;
  const d = await api(`/api/documents/${id}`);
  target.dataset.loaded = "1";
  target.innerHTML = `
    <p>${esc(d.summary)}</p>
    <table class="fact-table"><tbody>
      ${d.facts.map((f) => `<tr><th>${esc(f.field.replace(/_/g, " "))}</th>
        <td>${esc(f.value)}<span class="q">${f.cell_range ? `${esc(f.cell_range)} ` : f.page ? `p. ${f.page} ` : ""}${f.cell_range ? "" : esc(f.section || "")}</span></td></tr>`).join("") || '<tr><td colspan="2">No key facts found.</td></tr>'}
    </tbody></table>
    ${d.quality_notes && d.quality_notes.length ? `<div class="quality-notes"><strong>Data notes</strong><ul>${d.quality_notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></div>` : ""}`;
}

let replaceTarget = null;

$("#documents").addEventListener("click", async (e) => {
  const t = e.target;
  const status = $("#upload-status");
  status.classList.remove("error");
  try {
    if (t.dataset.download) await download(`/api/documents/${t.dataset.download}/file`, t.dataset.name);
    if (t.dataset.replace) { replaceTarget = t.dataset.replace; $("#replace-input").click(); }
    if (t.dataset.reindex) {
      await api(`/api/documents/${t.dataset.reindex}/reindex`, { method: "POST" });
      status.textContent = "Reindex queued. The document stays searchable until the new index is ready.";
      refreshJobs();
    }
  } catch (err) { status.classList.add("error"); status.textContent = err.message; }
  if (t.dataset.details) await toggleDetails(t);
  if (e.target.dataset.delete && confirm("Remove this document and its indexed passages?")) {
    await api(`/api/documents/${e.target.dataset.delete}`, { method: "DELETE" });
    loadDocuments();
  }
});

async function uploadFiles(files) {
  const status = $("#upload-status");
  status.classList.remove("error");
  status.textContent = "";
  const problems = [];
  for (const file of files) {
    const form = new FormData();
    form.append("file", file);
    try { await api("/api/documents", { method: "POST", body: form }); }
    catch (err) { problems.push(`${file.name}: ${err.message}`); }
  }
  if (problems.length) { status.classList.add("error"); status.textContent = problems.join(" "); }
  refreshJobs();
}

// ---------------------------------------------------------------- background jobs

let jobTimer = null;
let showFinished = false;
const seenFinished = new Set();
const KIND_DONE = { ingest: "Added to the document register.", report: "Report ready.", analyze: "Document analysis updated.", reindex: "Reindexed.", research: "Research finished." };
const JOB_LABEL = { queued: "Waiting", running: "Running", succeeded: "Done", failed: "Failed", cancelled: "Cancelled" };

function jobRow(j) {
  const active = j.status === "queued" || j.status === "running";
  const canEdit = currentRole() !== "viewer";
  let detail = j.stage || "";
  if (j.status === "queued" && j.attempts > 0 && j.error) detail = `Retrying after: ${j.error}`;
  if (j.status === "failed") detail = j.error || "Failed";
  if (j.status === "cancelled") detail = "Cancelled. Nothing was saved.";
  if (j.status === "succeeded") detail = KIND_DONE[j.kind] || "Done.";
  const actions = !canEdit ? "" : active
    ? `<button class="link" data-job-cancel="${j.id}">${j.cancel_requested ? "Cancelling…" : "Cancel"}</button>`
    : (j.status === "failed" || j.status === "cancelled") ? `<button class="link" data-job-retry="${j.id}">Retry</button>` : "";
  return `<li class="job job-${j.status}">
    <div class="job-head"><span class="job-label">${esc(j.label)}</span><span class="job-state">${JOB_LABEL[j.status]}${j.status === "running" ? ` ${j.progress}%` : ""}</span></div>
    ${active ? `<div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${j.progress}"><span style="width:${j.progress}%"></span></div>` : ""}
    <div class="job-detail">${esc(detail)}${j.attempts > 1 ? ` <span class="muted-inline">attempt ${j.attempts} of ${j.max_attempts}</span>` : ""}</div>
    <div class="job-actions">${actions}<button class="link" data-job-log="${j.id}">Log</button></div>
    <ol class="job-log" id="log-${j.id}" hidden></ol>
  </li>`;
}

async function refreshJobs() {
  clearTimeout(jobTimer);
  if (!session.workspaceId) return;
  let list;
  try { list = await api("/api/jobs"); } catch (_) { return; }
  // Show active jobs plus anything that finished in the last 10 minutes.
  const recent = list.filter((j) => ["queued", "running"].includes(j.status) || Date.now() - new Date(j.finished_at || j.created_at) < 10 * 60 * 1000);
  const open = new Set([...document.querySelectorAll(".job-log:not([hidden])")].map((el) => el.id));
  $("#activity").hidden = recent.length === 0;
  const busyJobs = recent.filter((j) => j.status !== "succeeded");
  const finished = recent.filter((j) => j.status === "succeeded");
  $("#jobs").innerHTML = busyJobs.map(jobRow).join("") + (finished.length ? `
    <li class="job-finished"><button class="link" data-job-toggle aria-expanded="${showFinished}">${showFinished ? "Hide" : "Show"} ${finished.length} finished</button></li>
    ${showFinished ? finished.map(jobRow).join("") : ""}` : "");
  open.forEach((id) => { const el = document.getElementById(id); if (el) showLog(id.slice(4), el); });

  let docsChanged = false;
  for (const j of list) {
    if (j.status !== "succeeded" || seenFinished.has(j.id)) continue;
    seenFinished.add(j.id);
    if (["ingest", "analyze", "reindex"].includes(j.kind)) docsChanged = true;
    if (j.kind === "analyze" && !$("#view-analysis").hidden) loadAnalysis();
    if (j.kind === "research" && !$("#view-research").hidden) loadResearch();
    if (j.kind === "report" && j.id === pendingReportJob) {
      pendingReportJob = null;
      await openReport(j.result.report_id);
      $("#report-status").textContent = "";
      busy($("#report-form button"), false);
    }
    if (j.kind === "report_edit" && j.id === pendingEditJob) {
      pendingEditJob = null;
      await openReport(j.result.report_id);
      busy($("#revise-form button"), false);
    }
  }
  const reportJob = list.find((j) => j.id === pendingReportJob);
  if (reportJob) updateReportStatus(reportJob);
  const editJob = list.find((j) => j.id === pendingEditJob);
  if (editJob) updateEditStatus(editJob);
  if (docsChanged) loadDocuments();
  if (list.some((j) => j.status === "succeeded" && ["analyze", "research", "ingest", "reindex"].includes(j.kind) && !suggestedFor.has(j.id))) {
    list.forEach((j) => suggestedFor.add(j.id));
    loadSuggestions();
  }
  if (list.some((j) => j.status === "queued" || j.status === "running")) jobTimer = setTimeout(refreshJobs, 1200);
}

async function showLog(id, el) {
  const job = await api(`/api/jobs/${id}`);
  el.innerHTML = job.events.map((e) => `<li class="log-${e.level}"><time>${new Date(e.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time> ${esc(e.message)}</li>`).join("");
  el.hidden = false;
}

$("#jobs").addEventListener("click", async (e) => {
  const t = e.target;
  try {
    if ("jobToggle" in t.dataset) { showFinished = !showFinished; refreshJobs(); return; }
    if (t.dataset.jobCancel) { await api(`/api/jobs/${t.dataset.jobCancel}/cancel`, { method: "POST" }); refreshJobs(); }
    if (t.dataset.jobRetry) { await api(`/api/jobs/${t.dataset.jobRetry}/retry`, { method: "POST" }); refreshJobs(); }
    if (t.dataset.jobLog) {
      const el = document.getElementById(`log-${t.dataset.jobLog}`);
      if (el.hidden) await showLog(t.dataset.jobLog, el); else el.hidden = true;
    }
  } catch (err) { $("#upload-status").classList.add("error"); $("#upload-status").textContent = err.message; }
});

$("#replace-input").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file || !replaceTarget) return;
  const status = $("#upload-status");
  const form = new FormData();
  form.append("file", file);
  try {
    await api(`/api/documents?replaces=${encodeURIComponent(replaceTarget)}`, { method: "POST", body: form });
    status.classList.remove("error");
    status.textContent = `${file.name} is being processed as the new version. The old version will be kept as superseded.`;
  } catch (err) { status.classList.add("error"); status.textContent = err.message; }
  replaceTarget = null;
  refreshJobs();
});

$("#reindex-all").addEventListener("click", async () => {
  const status = $("#upload-status");
  try {
    const r = await api("/api/documents/reindex", { method: "POST" });
    status.classList.toggle("error", r.queued.length === 0 && r.skipped.length > 0);
    status.textContent = `${r.queued.length} document${r.queued.length === 1 ? "" : "s"} queued for reindexing.`
      + (r.skipped.length ? ` Skipped: ${r.skipped.map((x) => `${x.filename} (${x.reason})`).join("; ")}` : "");
    refreshJobs();
  } catch (err) { status.classList.add("error"); status.textContent = err.message; }
});

$("#file-input").addEventListener("change", (e) => { const files = [...e.target.files]; e.target.value = ""; if (files.length) uploadFiles(files); });
const zone = $("#dropzone");
["dragenter", "dragover"].forEach((ev) => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.remove("over"); }));
zone.addEventListener("drop", (e) => { const files = [...e.dataTransfer.files]; if (files.length) uploadFiles(files); });

// ---------------------------------------------------------------- tabs

function showTab(name) {
  if (name === "analysis") loadAnalysis();
  if (name === "finance") loadFinance();
  if (name === "research") loadResearch();
  if (name === "report") loadLatestReport();
  for (const t of ["ask", "report", "finance", "analysis", "research"]) {
    const active = t === name;
    $(`#tab-${t}`).classList.toggle("active", active);
    $(`#tab-${t}`).setAttribute("aria-selected", String(active));
    $(`#view-${t}`).hidden = !active;
  }
}
$("#tab-ask").addEventListener("click", () => showTab("ask"));
$("#tab-report").addEventListener("click", () => showTab("report"));
$("#tab-analysis").addEventListener("click", () => showTab("analysis"));
$("#tab-finance").addEventListener("click", () => showTab("finance"));
$("#tab-research").addEventListener("click", () => showTab("research"));

// ---------------------------------------------------------------- external research

function externalLink(url, label) {
  return `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label || url)}</a>`;
}

async function loadResearch() {
  const body = $("#research-body");
  const status = $("#research-status");
  let r;
  try { r = await api("/api/research"); } catch (err) { status.textContent = err.message; return; }
  const editor = currentRole() !== "viewer";
  $("#research-run").hidden = !editor;
  $("#research-add").hidden = !editor;
  status.classList.remove("error");
  if (r.pending_job) {
    status.innerHTML = `<span class="loading">${esc(r.pending_job.stage || "Research waiting to start")}</span> <span class="muted-inline">${r.pending_job.progress}%</span>`;
    busy($("#research-run"), true, "Researching…");
    setTimeout(() => { if (!$("#view-research").hidden) loadResearch(); }, 2500);
  } else {
    status.textContent = r.run && r.run.status === "failed" ? "The last research run failed; see Processing for its log." : "";
    busy($("#research-run"), false);
  }
  const run = r.run;
  const findings = (run && run.findings && run.findings.findings) || [];
  const topics = (run && run.plan && run.plan.topics) || [];
  const limitations = (run && run.findings && run.findings.limitations) || [];
  body.innerHTML = `
    ${topics.length ? `<section class="analysis-block"><h3>Research questions</h3><ul class="analysis-list">${topics.map((t) => `
      <li><strong>${esc(t.question)}</strong><p>${esc(t.why)}${t.places && t.places.length ? ` · Places: ${esc(t.places.join(", "))}` : ""}</p></li>`).join("")}</ul></section>` : ""}
    <section class="analysis-block"><h3>Findings</h3>
      ${findings.length ? `<ul class="analysis-list">${findings.map((f) => `
        <li><div><span class="pill external">External</span> <strong>${esc(f.topic)}</strong></div>
          <div class="prose">${renderMarkdown(f.finding)}</div>
          <p><em>For the project:</em> ${esc(f.relevance)}</p>
          ${f.citations.map((c) => `<blockquote>${esc(c.quote)}</blockquote><div class="fin-cite">${esc(c.source_id)} · ${externalLink(c.url, c.title)}</div>`).join("")}
        </li>`).join("")}</ul>` : `<p class="hint">${run ? "No verified findings yet." : "Run research to gather official context for the project."}</p>`}
      ${limitations.length ? `<div class="notice gap"><h4>Limitations</h4><ul>${limitations.map((l) => `<li>${esc(l)}</li>`).join("")}</ul></div>` : ""}
    </section>
    <section class="analysis-block"><h3>External sources</h3>
      ${r.sources.length ? `<ul class="analysis-list">${r.sources.map((src) => `
        <li><div><span class="doc-ref">${esc(src.source_id)}</span> <span class="pill external">${esc(src.provider === "ABS" ? "ABS" : "Web")}</span>
          ${externalLink(src.url, src.title)} <span class="muted-inline">retrieved ${esc(String(src.retrieved_at).slice(0, 16).replace("T", " "))}</span>
          ${editor ? `<button class="textlink danger" data-remove-source="${src.id}">Remove</button>` : ""}</div>
          <details class="full-passage"><summary>Show content</summary><pre class="chunk">${esc(src.content)}</pre></details></li>`).join("")}</ul>`
        : '<p class="hint">No external sources yet.</p>'}
    </section>
    ${run && run.log && run.log.length ? `<details class="passages"><summary>Research log (${run.log.length})</summary><ul>${run.log.map((l) => `<li>${esc(l)}</li>`).join("")}</ul></details>` : ""}`;
}

$("#research-run").addEventListener("click", async () => {
  try { await api("/api/research", { method: "POST" }); refreshJobs(); loadResearch(); }
  catch (err) { $("#research-status").classList.add("error"); $("#research-status").textContent = err.message; }
});

$("#research-add").addEventListener("submit", async (e) => {
  e.preventDefault();
  const status = $("#research-status");
  const url = $("#research-url").value.trim();
  if (!url) return;
  try {
    await jsonPost("/api/research/sources", { url });
    $("#research-url").value = "";
    status.classList.remove("error");
    status.textContent = "Source added. It is used in the next research run and in answers that ask for external context.";
    loadResearch();
  } catch (err) { status.classList.add("error"); status.textContent = err.message; }
});

$("#research-body").addEventListener("click", async (e) => {
  const id = e.target.dataset.removeSource;
  if (!id) return;
  await api(`/api/research/sources/${id}`, { method: "DELETE" });
  loadResearch();
});

// ---------------------------------------------------------------- financials

const SERIES_COLORS = ["var(--series-1)", "var(--series-2)", "var(--series-3)"];
let financeData = [];

function fmtNumber(v) {
  if (v === null || v === undefined) return "—";
  if (typeof v !== "number") return esc(String(v));
  if (Math.abs(v) >= 1000) return Math.round(v).toLocaleString("en-AU");
  return Number(v.toPrecision(6)).toString();
}
const fmtPct = (x) => (x === null || x === undefined ? "n/a" : `${(x * 100).toFixed(2)}%`);

function lineChart(labels, series, title) {
  // One axis only; a gap where a value is missing (never drawn as zero).
  const W = 640, H = 260, L = 72, R = 120, T = 16, B = 32;
  const all = series.flatMap((s) => s.values).filter((v) => typeof v === "number");
  if (!all.length) return "";
  let lo = Math.min(0, ...all), hi = Math.max(...all);
  if (hi === lo) hi = lo + 1;
  // Round tick steps (1, 2, 2.5 or 5 x a power of ten).
  const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((st) => st >= raw);
  lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
  const x = (i) => L + (labels.length === 1 ? 0 : (i * (W - L - R)) / (labels.length - 1));
  const y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
  const ticks = [];
  for (let t = lo; t <= hi + step / 2; t += step) ticks.push(t);
  const grid = ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}" class="grid"/><text x="${L - 8}" y="${y(t) + 4}" class="tick" text-anchor="end">${fmtNumber(t)}</text>`).join("");
  const xl = labels.map((l, i) => `<text x="${x(i)}" y="${H - 10}" class="tick" text-anchor="middle">${esc(String(l))}</text>`).join("");
  const lines = series.map((s, k) => {
    const color = SERIES_COLORS[k % SERIES_COLORS.length];
    let d = "", pen = false;
    s.values.forEach((v, i) => { if (typeof v === "number") { d += `${pen ? "L" : "M"}${x(i)},${y(v)}`; pen = true; } else pen = false; });
    const dots = s.values.map((v, i) => typeof v === "number"
      ? `<circle cx="${x(i)}" cy="${y(v)}" r="4" fill="${color}" stroke="var(--surface)" stroke-width="2"><title>${esc(s.name)} · ${esc(String(labels[i]))}: ${fmtNumber(v)}</title></circle>` : "").join("");
    const lastI = s.values.map((v, i) => (typeof v === "number" ? i : -1)).filter((i) => i >= 0).pop();
    const label = lastI !== undefined ? `<text x="${x(lastI) + 10}" y="${y(s.values[lastI]) + 4}" class="series-label">${esc(s.name)}</text>` : "";
    return `<path d="${d}" fill="none" stroke="${color}" stroke-width="2"/>${dots}${label}`;
  }).join("");
  return `<svg viewBox="0 0 ${W} ${H}" class="chart" role="img" aria-label="${esc(title)}">${grid}${xl}${lines}</svg>`;
}

function legend(series) {
  return series.length < 2 ? "" : `<div class="legend">${series.map((s, k) => `<span><i style="background:${SERIES_COLORS[k % SERIES_COLORS.length]}"></i>${esc(s.name)}</span>`).join("")}</div>`;
}

function workbookCard(r, index) {
  const check = r.check;
  const badge = check.ok ? `<span class="pill approved">${check.matched} of ${check.checked} formulas match Excel</span>`
    : `<span class="pill proposed">${check.matched} of ${check.checked} formulas match Excel</span>`;
  const rows = r.runs[0].rows.filter((row) => row.headers.filter(Boolean).length >= 2);
  const pick = rows.findIndex((row) => /surplus|profit|net/i.test(row.label));
  const options = rows.map((row, i) => `<option value="${i}" ${i === (pick >= 0 ? pick : rows.length - 1) ? "selected" : ""}>${esc(row.label)}</option>`).join("");
  const sw = r.scenario_switch;
  return `<article class="finance-card" data-index="${index}">
    <header><h3>${esc(r.title)}</h3><div class="doc-file">${esc(r.filename)}</div>${badge}</header>
    <p class="hint">${sw ? `Scenario switch <strong>${esc(sw.cell)}</strong> “${esc(sw.label)}”: ${sw.options.map((o) => `${o.value} = ${esc(o.name)}`).join(", ")}. The file was saved with ${esc(String(sw.current))}. Each scenario is recalculated from the formulas.` : "No scenario switch found: values are recalculated as saved."}</p>
    ${rows.length ? `<label class="row-pick">Row <select data-row-pick>${options}</select></label><div class="row-view"></div>` : '<p class="hint">No multi-year rows to chart.</p>'}
  </article>`;
}

function renderWorkbookRow(card) {
  const r = financeData[card.dataset.index];
  const rows = r.runs[0].rows.filter((row) => row.headers.filter(Boolean).length >= 2);
  const i = Number(card.querySelector("[data-row-pick]").value);
  const label = rows[i].label;
  const headers = rows[i].headers;
  const series = r.runs.map((run) => ({ name: run.scenario + (run.is_saved_case ? " (saved)" : ""), values: run.rows.find((x) => x.label === label && x.ref === rows[i].ref).values }));
  const sum = (vals) => vals.filter((v) => typeof v === "number").reduce((a, b) => a + b, 0);
  card.querySelector(".row-view").innerHTML = `
    <table class="fin-table"><thead><tr><th>Scenario</th>${headers.map((h) => `<th>${esc(h)}</th>`).join("")}<th>Sum</th></tr></thead><tbody>
    ${series.map((s) => `<tr><th>${esc(s.name)}</th>${s.values.map((v) => `<td>${fmtNumber(v)}</td>`).join("")}<td>${fmtNumber(sum(s.values))}</td></tr>`).join("")}
    </tbody></table>
    <div class="fin-cite">Cells ${esc(rows[i].ref)}</div>
    ${legend(series)}${lineChart(headers, series, label)}`;
}

function tableCard(r, index) {
  const options = r.series.map((s, i) => `<option value="${i}">${esc(s.column)}</option>`).join("");
  return `<article class="finance-card" data-index="${index}">
    <header><h3>${esc(r.title)}</h3><div class="doc-file">${esc(r.filename)}</div></header>
    ${r.series.length ? `<label class="row-pick">Column <select data-col-pick>${options}</select></label><div class="row-view"></div>` : '<p class="hint">No numeric columns.</p>'}
  </article>`;
}

function renderTableColumn(card) {
  const r = financeData[card.dataset.index];
  const s = r.series[Number(card.querySelector("[data-col-pick]").value)];
  const growth = Object.fromEntries(s.growth.map((g) => [String(g.to), g]));
  card.querySelector(".row-view").innerHTML = `
    <div class="stat"><span class="stat-value">${fmtPct(s.cagr)}</span><span class="stat-label">CAGR ${esc(String(s.first.key))}–${esc(String(s.last.key))}</span></div>
    <p class="hint">${esc(s.basis)}.</p>
    <table class="fin-table"><thead><tr><th>${esc(r.key)}</th><th>${esc(s.column)}</th><th>Change on previous</th></tr></thead><tbody>
    ${r.keys.map((k) => { const v = s.values[String(k)]; const g = growth[String(k)];
      return `<tr class="${v === null ? "missing" : ""}"><th>${esc(String(k))}</th><td>${v === null ? "missing (not zero)" : fmtNumber(v)}</td><td>${g ? (g.growth === null ? esc(g.note || "n/a") : fmtPct(g.growth)) : ""}</td></tr>`; }).join("")}
    </tbody></table>
    ${lineChart(r.keys, [{ name: s.column, values: r.keys.map((k) => s.values[String(k)]) }], s.column)}`;
}

async function loadFinance() {
  const body = $("#finance-body");
  try { financeData = await api("/api/finance"); } catch (err) { body.innerHTML = `<div class="notice warn">${esc(err.message)}</div>`; return; }
  if (!financeData.length) { body.innerHTML = '<div class="empty"><p>Add an Excel workbook or CSV data table to see recalculated scenarios and growth.</p></div>'; return; }
  body.innerHTML = financeData.map((r, i) => r.error ? `<article class="finance-card"><h3>${esc(r.title)}</h3><p class="notice warn">${esc(r.error)}</p></article>`
    : r.type === "xlsx" ? workbookCard(r, i) : tableCard(r, i)).join("");
  body.querySelectorAll("[data-row-pick]").forEach((sel) => { const card = sel.closest(".finance-card"); renderWorkbookRow(card); sel.addEventListener("change", () => renderWorkbookRow(card)); });
  body.querySelectorAll("[data-col-pick]").forEach((sel) => { const card = sel.closest(".finance-card"); renderTableColumn(card); sel.addEventListener("change", () => renderTableColumn(card)); });
}

// ---------------------------------------------------------------- document analysis

const RELATION_LABEL = { supersedes: "supersedes", amends: "amends", responds_to: "responds to", references: "refers to" };

function docRef(d) {
  return d ? `<span class="doc-ref">${esc(d.register_id)}</span> ${esc(d.title)}` : "(removed document)";
}

async function loadAnalysis() {
  const body = $("#analysis-body");
  const status = $("#analysis-status");
  let a;
  try { a = await api("/api/analysis"); } catch (err) { status.textContent = err.message; return; }
  status.classList.remove("error");
  if (a.pending_job) {
    status.innerHTML = `<span class="loading">${esc(a.pending_job.stage || "Analysis waiting to run")}</span>`;
    setTimeout(() => { if (!$("#view-analysis").hidden) loadAnalysis(); }, 2000);
  } else status.textContent = "";
  $("#analysis-run").hidden = currentRole() === "viewer";
  if (!a.updated_at) {
    body.innerHTML = '<div class="empty"><p>Add documents to see how they relate, where they disagree and what is missing.</p></div>';
    return;
  }
  const stale = a.document_count !== a.current_documents ? " The document set has changed since then." : "";
  $("#analysis-meta").textContent = `Compared ${a.document_count} documents · updated ${new Date(a.updated_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}.${stale}`;
  const quote = (q) => q ? `<blockquote>${esc(q)}</blockquote>` : "";
  const applies = (c, v) => c.applies && v.document && v.document.id === c.applies.id;
  body.innerHTML = `
    <section class="analysis-block">
      <h3>Versions and relationships</h3>
      ${a.relationships.length ? `<ul class="analysis-list">${a.relationships.map((r) => `
        <li><div>${docRef(r.source)} <strong class="rel">${RELATION_LABEL[r.relation] || esc(r.relation)}</strong> ${docRef(r.target)}</div>
          <p>${esc(r.explanation)}</p>${quote(r.quote)}</li>`).join("")}</ul>` : '<p class="hint">No document states that it replaces, changes or answers another.</p>'}
    </section>
    <section class="analysis-block">
      <h3>Conflicts between documents</h3>
      ${a.conflicts.length ? a.conflicts.map((c) => `
        <div class="conflict-card">
          <h4>${esc(c.topic)}</h4>
          <table class="conflict-table"><thead><tr><th>Document</th><th>Value</th><th>Quote</th></tr></thead><tbody>
          ${c.values.map((v) => `<tr class="${applies(c, v) ? "applies" : ""}"><td>${docRef(v.document)}</td><td>${esc(v.value)}${applies(c, v) ? ' <span class="pill approved">Applies</span>' : ""}</td><td class="q">${esc(v.quote)}</td></tr>`).join("")}
          </tbody></table>
          <p>${esc(c.resolution)}</p>
        </div>`).join("") : '<p class="hint">No conflicting values found.</p>'}
    </section>
    <section class="analysis-block">
      <h3>Missing or unconfirmed information</h3>
      ${a.gaps.length ? `<ul class="analysis-list">${a.gaps.map((g) => `
        <li><div><strong>${esc(g.item)}</strong> <span class="pill">${g.basis === "stated_open" ? "Stated as open" : "Not in any document"}</span></div>
          <p>${esc(g.explanation)}${g.document ? ` (${docRef(g.document)})` : ""}</p>${quote(g.quote)}</li>`).join("")}</ul>` : '<p class="hint">No gaps found.</p>'}
    </section>`;
}

$("#analysis-run").addEventListener("click", async () => {
  try { await api("/api/analysis", { method: "POST" }); refreshJobs(); loadAnalysis(); }
  catch (err) { $("#analysis-status").textContent = err.message; }
});

// ---------------------------------------------------------------- Q&A

function groupCitations(citations) {
  // One card per source: several quotes from the same source (e.g. rows of one calculation) are listed together.
  const groups = new Map();
  for (const c of citations) {
    if (!groups.has(c.source_id)) groups.set(c.source_id, { ...c, quotes: [] });
    groups.get(c.source_id).quotes.push({ quote: c.quote, location: c.location, verified: c.verified, match: c.match });
  }
  return [...groups.values()];
}

function sourceCard(c) {
  const quotes = c.quotes || [{ quote: c.quote, location: c.location, verified: c.verified, match: c.match }];
  const several = quotes.length > 1;
  const status = c.kind === "external" ? '<span class="pill external">External</span> '
    : c.kind === "analysis" ? "Document analysis · " : c.status ? `${STATUS_LABEL[c.status] || esc(c.status)} · ` : "";
  return `
    <div class="source" data-src="${esc(c.source_id)}">
      <span class="source-id">${esc(c.source_id)}</span><span class="source-doc">${esc(c.document_title)}</span>
      <span class="source-loc">${status}${several ? `${quotes.length} quotes` : esc(quotes[0].location)}</span>
      ${quotes.map((q) => `${several ? `<span class="quote-loc">${esc(q.location)}</span>` : ""}
        ${q.quote ? `<blockquote>${esc(q.quote)}</blockquote>` : ""}
        ${!q.verified ? '<span class="unverified-note">Quote not matched word-for-word in the source</span>'
          : q.match === "figures" ? '<span class="figures-note">Reworded; every figure matches the calculation</span>' : ""}`).join("")}
      ${c.text ? `<details class="full-passage"><summary>Show full passage</summary><pre class="chunk">${esc(c.text)}</pre></details>` : ""}
    </div>`;
}

function renderAnswer(a) {
  verifiedIds = new Set(a.citations.filter((c) => c.verified).map((c) => c.source_id));
  const label = { answered: "Answered from documents", partially_answered: "Partially answered", not_found: "Not found in documents" }[a.status];
  const conflicts = a.conflicts.map((c) => `
    <div class="notice"><h4>Documents disagree on ${esc(c.topic)}</h4>
      <ul>${c.values.map((v) => `<li>${esc(v.value)} <span class="source-loc" style="display:inline">(${esc(v.document_title || v.source_id)})</span></li>`).join("")}</ul>
      <div>${esc(c.resolution)}</div></div>`).join("");
  const gaps = a.information_gaps.length
    ? `<div class="notice gap"><h4>Not available in the documents</h4><ul>${a.information_gaps.map((g) => `<li>${esc(g)}</li>`).join("")}</ul></div>` : "";
  const warnings = a.warnings.map((w) => `<div class="notice warn">${esc(w)}</div>`).join("");

  const turn = document.createElement("div");
  turn.className = "turn";
  turn.innerHTML = `
    <div class="memo">
      <div class="memo-main">
        <p class="memo-q">${esc(a.question)}</p>
        ${a.standalone_question ? `<p class="understood">Understood as: ${esc(a.standalone_question)}</p>` : ""}
        ${a.filters ? `<p class="understood">Filtered: ${esc(describeFilters(a.filters))}</p>` : ""}
        ${a.route ? `<p class="understood route" title="${esc((a.route.reasons || []).join("; "))}">Answered with: ${esc(a.route.label)}${a.model ? ` · model ${esc(a.model)}` : ""}</p>` : ""}
        <div class="verdict"><span class="badge ${a.status}">${label}</span>
          ${a.applicable_document ? `<span>Applicable document: ${esc(a.applicable_document)}</span>` : ""}</div>
        <div class="prose">${renderMarkdown(a.answer)}</div>
        ${conflicts}${gaps}${warnings}
        <details class="passages"><summary>Show all ${a.sources.length} retrieved passages</summary>
          ${a.sources.map((s) => `<pre class="chunk">${s.source_id} · ${esc(s.document_title)} · ${esc(s.location)}${s.similarity !== null ? ` · similarity ${s.similarity}` : ""}\n${esc(s.text)}</pre>`).join("")}
        </details>
      </div>
      <aside class="evidence">
        <h3>Evidence</h3>
        ${groupCitations(a.citations).map(sourceCard).join("") || '<p class="hint">No sources cited.</p>'}
      </aside>
    </div>`;
  const thread = $("#answer");
  thread.querySelector(".empty")?.remove();
  thread.querySelector(".loading")?.remove();
  thread.querySelectorAll(".turn").forEach((t) => t.classList.add("earlier"));
  // Newest answer first, right under the question box; earlier turns follow below it.
  thread.prepend(turn);
  turn.scrollIntoView({ behavior: "smooth", block: "nearest" });
  setConversation(a.conversation_id);
}

// ---------------------------------------------------------------- conversation and filters

let conversationId = null;
let conversationTurns = 0;

function setConversation(id) {
  if (id && id === conversationId) conversationTurns += 1;
  else { conversationId = id; conversationTurns = id ? 1 : 0; }
  $("#conversation-state").hidden = !conversationId;
  $("#new-conversation").hidden = !conversationId;
  $("#conversation-state").textContent = conversationId
    ? `Conversation: ${conversationTurns} question${conversationTurns === 1 ? "" : "s"}. Follow-ups use the earlier answers.` : "";
}

function newConversation() {
  setConversation(null);
  $("#answer").innerHTML = '<div class="empty"><p>New conversation. Ask a question about the documents.</p></div>';
}
$("#new-conversation").addEventListener("click", newConversation);

function currentFilters() {
  const roles = [...document.querySelectorAll("#filter-roles input:checked")].map((i) => i.value);
  const superseded = $("#filter-superseded").checked;
  if (!roles.length && superseded) return null;
  return { doc_roles: roles.length ? roles : null, include_superseded: superseded };
}

function externalChoice() {
  return { auto: null, always: true, never: false }[$("#filter-external").value];
}

function describeFilters(f) {
  const parts = [];
  if (f.doc_roles && f.doc_roles.length) parts.push(f.doc_roles.map((r) => ROLE_LABEL[r] || r).join(", "));
  if (f.include_superseded === false) parts.push("current versions only");
  return parts.join(" · ") || "all documents";
}

function updateExternalSummary() {
  const choice = $("#filter-external").value;
  return choice === "always" ? " · with external research" : choice === "never" ? " · no external research" : "";
}

function updateFilterSummary() {
  const f = currentFilters();
  $("#filter-summary").textContent = (f ? `Search: ${describeFilters(f)}` : "Search all documents") + updateExternalSummary();
}

function renderRoleFilters(docs) {
  const box = $("#filter-roles");
  const checked = new Set([...box.querySelectorAll("input:checked")].map((i) => i.value));
  const roles = [...new Set(docs.map((d) => d.doc_role))].sort();
  box.innerHTML = roles.map((r) => `<label class="check"><input type="checkbox" value="${esc(r)}" ${checked.has(r) ? "checked" : ""}> ${esc(ROLE_LABEL[r] || r)}</label>`).join("");
  updateFilterSummary();
}

$("#filter-box").addEventListener("change", updateFilterSummary);
$("#filter-clear").addEventListener("click", () => {
  document.querySelectorAll("#filter-roles input").forEach((i) => { i.checked = false; });
  $("#filter-superseded").checked = true;
  $("#filter-external").value = "auto";
  updateFilterSummary();
});

async function ask(question) {
  const button = $("#ask-form button");
  busy(button, true, "Searching…");
  const thread = $("#answer");
  thread.querySelector(".empty")?.remove();
  thread.querySelectorAll(".notice.ask-error").forEach((n) => n.remove());
  thread.insertAdjacentHTML("afterbegin", '<div class="loading">Searching the documents and checking every citation</div>');
  try {
    const body = { question, conversation_id: conversationId, include_external: externalChoice() };
    const filters = currentFilters();
    if (filters) body.filters = filters;
    renderAnswer(await jsonPost("/api/ask", body));
  } catch (err) {
    thread.querySelector(".loading")?.remove();
    thread.insertAdjacentHTML("afterbegin", `<div class="notice warn ask-error">${esc(err.message)}</div>`);
  }
  busy(button, false);
}

$("#ask-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#question").value.trim();
  if (q.length < 3) { $("#answer").insertAdjacentHTML("afterbegin", '<div class="notice warn ask-error">Type a question of at least a few words.</div>'); return; }
  ask(q);
});
$("#ask-suggestions").addEventListener("click", (e) => {
  const b = e.target.closest(".suggestion[data-q]");
  if (b) { $("#question").value = b.dataset.q; ask(b.dataset.q); }
});

// Suggested questions come from the workspace's own documents, analysis, calculations and research.
async function loadSuggestions() {
  const box = $("#ask-suggestions");
  let list = [];
  try { list = await api("/api/suggestions"); } catch (_) { /* keep the box empty */ }
  box.hidden = !list.length;
  box.innerHTML = list.map((s) => `<button class="suggestion" data-q="${esc(s.question)}" title="${esc(s.basis)}">${esc(s.question)}</button>`).join("");
}

// ---------------------------------------------------------------- report

let currentReport = null;      // id
let reportData = null;         // the version on screen
let latestVersion = null;
let editScope = null;          // section key the next change is limited to
let pendingReportJob = null;
let pendingEditJob = null;
const suggestedFor = new Set();
let openSections = new Set(["executive_summary"]);  // the others start collapsed
let openReportId = null;

function barChart(labels, series, title) {
  // Grouped bars from zero; a missing value is no bar (never a zero bar).
  const W = 640, H = 260, L = 72, R = 16, T = 16, B = 32;
  const all = series.flatMap((s) => s.values).filter((v) => typeof v === "number");
  if (!all.length) return "";
  let lo = Math.min(0, ...all), hi = Math.max(0, ...all);
  if (hi === lo) hi = lo + 1;
  const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((st) => st >= raw);
  lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
  const y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
  const band = (W - L - R) / labels.length, gap = 2, bw = Math.max(4, (band * 0.75) / series.length - gap);
  const ticks = [];
  for (let t = lo; t <= hi + step / 2; t += step) ticks.push(t);
  const grid = ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}" class="grid"/><text x="${L - 8}" y="${y(t) + 4}" class="tick" text-anchor="end">${fmtNumber(t)}</text>`).join("");
  const xl = labels.map((l, i) => `<text x="${L + band * (i + 0.5)}" y="${H - 10}" class="tick" text-anchor="middle">${esc(String(l))}</text>`).join("");
  const bars = series.map((s, k) => s.values.map((v, i) => {
    if (typeof v !== "number") return "";
    const x = L + band * i + band * 0.125 + k * (bw + gap);
    const top = Math.min(y(v), y(0)), h = Math.max(1, Math.abs(y(v) - y(0)));
    return `<rect x="${x}" y="${top}" width="${bw}" height="${h}" rx="2" fill="${SERIES_COLORS[k % SERIES_COLORS.length]}"><title>${esc(s.name)} · ${esc(String(labels[i]))}: ${fmtNumber(v)}</title></rect>`;
  }).join("")).join("");
  return `<svg viewBox="0 0 ${W} ${H}" class="chart" role="img" aria-label="${esc(title)}">${grid}${xl}${bars}</svg>`;
}

function cellText(v) { return typeof v === "number" ? fmtNumber(v) : inline(String(v ?? "")); }

function visualHtml(v, counters) {
  const cite = v.source_id ? ` <span class="cite" data-cite="${esc(v.source_id)}">${esc(v.source_id)}</span>` : "";
  const caption = `<div class="fin-cite">Source: ${esc(v.filename)}${cite}. ${esc(v.note || "")}</div>`;
  if (v.kind === "chart") {
    counters.figure += 1;
    const draw = v.chart_type === "bar" ? barChart : lineChart;
    return `<figure class="report-visual"><figcaption>Figure ${counters.figure}. ${esc(v.title)}</figcaption>${legend(v.series)}${draw(v.labels, v.series, v.title)}${caption}</figure>`;
  }
  counters.table += 1;
  return `<figure class="report-visual"><figcaption>Table ${counters.table}. ${esc(v.title)}</figcaption>
    <div class="table-wrap"><table class="fin-table"><thead><tr>${v.columns.map((c) => `<th>${esc(String(c))}</th>`).join("")}</tr></thead>
    <tbody>${v.rows.map((r) => `<tr>${r.map((c, i) => i === 0 ? `<th>${cellText(c)}</th>` : `<td>${cellText(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>${caption}</figure>`;
}

function textTableHtml(t, counters) {
  counters.table += 1;
  return `<figure class="report-visual"><figcaption>Table ${counters.table}. ${esc(t.title)}</figcaption>
    <div class="table-wrap"><table class="text-table"><thead><tr>${t.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
    <tbody>${t.rows.map((r) => `<tr>${r.map((c) => `<td>${inline(String(c))}</td>`).join("")}</tr>`).join("")}</tbody></table></div></figure>`;
}

function sectionHtml(s, n, r, editable) {
  const counters = r._counters;
  const changed = r.version > 1 && s.changed_in === r.version;
  const cites = s.citations.length ? `<details class="section-sources"><summary>${s.citations.length} cited quote${s.citations.length > 1 ? "s" : ""}${s.citations.some((c) => !c.verified) ? ` · <span class="warn-inline">${s.citations.filter((c) => !c.verified).length} not matched word-for-word</span>` : ""}</summary>
    <ul>${s.citations.map((c) => `<li><span class="doc-ref">${esc(c.source_id)}</span> “${esc(c.quote)}” ${!c.verified ? '<span class="warn-inline">not matched</span>' : c.match === "figures" ? '<span class="figures-note">figures match</span>' : ""}</li>`).join("")}</ul></details>` : "";
  const open = openSections.has(s.key);
  return `<section class="report-section ${open ? "" : "collapsed"}" data-key="${s.key}" id="sec-${s.key}">
    <header class="section-head">
      <h2><button class="section-toggle" data-toggle="${s.key}" aria-expanded="${open}"><span class="chevron" aria-hidden="true">▸</span><span class="sec-num">${n}</span>${esc(s.title)}</button></h2>
      ${changed ? `<span class="pill changed">Changed in version ${r.version}</span>` : ""}
      ${editable ? `<span class="section-actions"><button class="textlink" data-scope="${s.key}">Ask to change</button><button class="textlink" data-edit="${s.key}">Edit text</button></span>` : ""}
    </header>
    <div class="section-body">${renderMarkdown(s.body)}</div>
    ${s.tables.map((t) => textTableHtml(t, counters)).join("")}
    ${s.visuals.map((v) => visualHtml(v, counters)).join("")}
    ${s.gaps.length ? `<div class="notice gap"><h4>Not available in the sources</h4><ul>${s.gaps.map((g) => `<li>${esc(g)}</li>`).join("")}</ul></div>` : ""}
    ${s.unknown_refs && s.unknown_refs.length ? `<div class="notice warn">References with no matching source: ${esc(s.unknown_refs.join(", "))}</div>` : ""}
    ${cites}
  </section>`;
}

function referencesHtml(refs, n) {
  let group = null;
  const items = refs.map((x) => {
    const head = x.group !== group ? `${group !== null ? "</ul>" : ""}<h4>${esc(x.group)}</h4><ul class="refs">` : "";
    group = x.group;
    const text = x.url ? `${esc(x.text.replace(x.url, ""))}<a href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">${esc(x.url)}</a>` : esc(x.text);
    return `${head}<li data-src="${esc(x.source_id)}"><span class="doc-ref">${esc(x.source_id)}</span> ${text}</li>`;
  }).join("");
  return `<section class="report-section" id="sec-references"><header class="section-head"><h2><span class="sec-num">${n}</span>References</h2></header>${items}${refs.length ? "</ul>" : "<p class='hint'>No sources cited.</p>"}</section>`;
}

function renderReport(r) {
  reportData = r;
  currentReport = r.id;
  verifiedIds = new Set();
  $("#report-empty").hidden = true;
  $("#report").hidden = false;
  const isLatest = r.version === latestVersion;
  const editable = isLatest && currentRole() !== "viewer" && r.format === 2;
  const banner = $("#version-banner");
  banner.hidden = isLatest;
  if (!isLatest) {
    banner.innerHTML = `Viewing version ${r.version}${r.instruction ? ` (${esc(r.instruction)})` : ""}, read only.
      ${currentRole() !== "viewer" ? `<button class="textlink" data-restore="${r.version}">Restore this version</button>` : ""}
      <button class="textlink" data-latest>Back to the latest version</button>`;
  }
  $("#revise-form").hidden = !editable;
  document.querySelectorAll(".revise-suggestion").forEach((b) => { b.hidden = !editable; });
  if (r.format !== 2) {
    $("#report-body").innerHTML = `<div class="notice warn">This report was made by an earlier version of the app and cannot be edited. Generate a new report.</div>${renderMarkdown(r.markdown)}`;
  } else {
    r._counters = { figure: 0, table: 0 };
    const n = r.content.sections.length;
    if (openReportId !== r.id) { openReportId = r.id; openSections = new Set(["executive_summary"]); }
    // Sections changed in this version open by themselves.
    r.content.sections.forEach((s) => { if (r.version > 1 && s.changed_in === r.version) openSections.add(s.key); });
    const visualsOf = (s) => s.visuals.length + s.tables.length;
    $("#report-body").innerHTML = `<h1 class="report-title">${esc(r.content.title)}</h1>
      <p class="hint">Version ${r.version} · ${new Date(r.updated_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</p>
      <nav class="report-toc" aria-label="Contents">
        <div class="toc-head"><strong>Contents</strong>
          <span><button class="textlink" data-expand-all>Expand all</button> · <button class="textlink" data-collapse-all>Collapse all</button></span></div>
        <ol>${r.content.sections.map((s) => `<li><a href="#sec-${s.key}" data-goto="${s.key}">${esc(s.title)}</a>
          <span class="toc-meta">${s.words ? `${s.words} words` : ""}${visualsOf(s) ? ` · ${visualsOf(s)} chart${visualsOf(s) > 1 ? "s/tables" : "/table"}` : ""}${r.version > 1 && s.changed_in === r.version ? ' · <span class="toc-changed">changed</span>' : ""}</span></li>`).join("")}
          <li><a href="#sec-references" data-goto="references">References</a></li></ol>
      </nav>
      ${r.content.sections.map((s, i) => sectionHtml(s, i + 1, r, editable)).join("")}${referencesHtml(r.references, n + 1)}`;
  }
  if (r.messages) {
    $("#report-chat").innerHTML = r.messages.map((m) => `<div class="msg ${m.role}">${esc(m.content)}</div>`).join("");
    $("#report-chat").scrollTop = $("#report-chat").scrollHeight;
  }
}

async function loadVersions() {
  const versions = await api(`/api/reports/${currentReport}/versions`);
  latestVersion = versions.length ? versions[0].version : 1;
  $("#report-versions").innerHTML = versions.map((v) => `<option value="${v.version}">v${v.version} · ${esc(v.instruction || "")}${v.version === latestVersion ? " (latest)" : ""}</option>`).join("");
}

async function openReport(id, version = null) {
  currentReport = id;
  await loadVersions();
  const data = version && version !== latestVersion ? await api(`/api/reports/${id}/versions/${version}`)
    : await api(`/api/reports/${id}`);
  if (data.version !== latestVersion && !version) latestVersion = data.version;
  renderReport(data);
  $("#report-versions").value = String(data.version);
}

$("#report-versions").addEventListener("change", (e) => openReport(currentReport, Number(e.target.value)));

$("#version-banner").addEventListener("click", async (e) => {
  if ("latest" in e.target.dataset) { openReport(currentReport); return; }
  const v = e.target.dataset.restore;
  if (!v) return;
  if (!confirm(`Restore version ${v}? It is saved as a new version; nothing is deleted.`)) return;
  try { await api(`/api/reports/${currentReport}/versions/${v}/restore`, { method: "POST" }); openReport(currentReport); }
  catch (err) { alertBox(err.message); }
});

function setScope(key) {
  editScope = key;
  const box = $("#revise-scope");
  box.hidden = !key;
  if (key) {
    const s = reportData.content.sections.find((x) => x.key === key);
    box.innerHTML = `Only: <strong>${esc(s.title)}</strong> <button class="textlink" data-clear-scope aria-label="Change any section">×</button>`;
    $("#revise-input").focus();
  }
}
$("#revise-scope").addEventListener("click", (e) => { if ("clearScope" in e.target.dataset) setScope(null); });

$("#report-body").addEventListener("click", async (e) => {
  const t = e.target.closest("button, a") || e.target;
  if (t.dataset.toggle) {
    const key = t.dataset.toggle;
    if (openSections.has(key)) openSections.delete(key); else openSections.add(key);
    const el = $(`#sec-${key}`);
    el.classList.toggle("collapsed", !openSections.has(key));
    t.setAttribute("aria-expanded", String(openSections.has(key)));
    return;
  }
  if ("expandAll" in t.dataset || "collapseAll" in t.dataset) {
    openSections = "expandAll" in t.dataset ? new Set(reportData.content.sections.map((s) => s.key)) : new Set();
    document.querySelectorAll("#report-body .report-section[data-key]").forEach((el) => {
      el.classList.toggle("collapsed", !openSections.has(el.dataset.key));
      el.querySelector(".section-toggle").setAttribute("aria-expanded", String(openSections.has(el.dataset.key)));
    });
    return;
  }
  if (t.dataset.goto) {
    e.preventDefault();
    const key = t.dataset.goto;
    const el = $(`#sec-${key}`);
    if (key !== "references" && !openSections.has(key)) {
      openSections.add(key);
      el.classList.remove("collapsed");
      el.querySelector(".section-toggle").setAttribute("aria-expanded", "true");
    }
    el.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  if (t.dataset.scope) { setScope(t.dataset.scope); return; }
  if (t.dataset.edit) {
    const key = t.dataset.edit;
    const section = reportData.content.sections.find((x) => x.key === key);
    const el = $(`#sec-${key} .section-body`);
    el.innerHTML = `<textarea class="section-editor" rows="${Math.min(24, section.body.split("\n").length + 4)}">${esc(section.body)}</textarea>
      <p class="hint">Keep the [S1], [C2] ... markers next to the claims they support. Saving creates a new version.</p>
      <div class="editor-actions"><button class="primary" data-save="${key}">Save section</button> <button class="ghost" data-cancel-edit>Cancel</button></div>`;
    el.querySelector("textarea").focus();
    return;
  }
  if ("cancelEdit" in t.dataset) { renderReport(reportData); return; }
  if (t.dataset.save) {
    const key = t.dataset.save;
    const body = $(`#sec-${key} textarea`).value;
    busy(t, true, "Saving…");
    try {
      const res = await fetch(`/api/reports/${currentReport}/sections/${key}`, { method: "PUT", headers: { ...authHeaders(), "Content-Type": "application/json" }, body: JSON.stringify({ body }) });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not save.");
      await openReport(currentReport);
    } catch (err) { busy(t, false); alertBox(err.message); }
  }
});

function updateReportStatus(j) {
  const status = $("#report-status");
  if (j.status === "queued" || j.status === "running") {
    status.classList.remove("error");
    status.innerHTML = `<span class="loading">${esc(j.stage || "Waiting to start")}</span> <span class="muted-inline">${j.progress}%</span> <button class="link" data-job-cancel-report="${j.id}">Cancel</button>`;
  } else if (j.status === "failed" || j.status === "cancelled") {
    pendingReportJob = null;
    status.classList.add("error");
    status.textContent = j.status === "failed" ? `Report failed: ${j.error}` : "Report cancelled.";
    busy($("#report-form button"), false);
  }
}

function updateEditStatus(j) {
  const last = $("#report-chat .msg.assistant.loading");
  if (j.status === "queued" || j.status === "running") {
    if (last) last.textContent = `${j.stage || "Waiting to start"} · ${j.progress}%`;
  } else if (j.status === "failed" || j.status === "cancelled") {
    pendingEditJob = null;
    if (last) last.outerHTML = `<div class="notice warn">${esc(j.status === "failed" ? j.error : "Cancelled.")}</div>`;
    busy($("#revise-form button"), false);
  }
}

$("#report-status").addEventListener("click", async (e) => {
  if (e.target.dataset.jobCancelReport) { await api(`/api/jobs/${e.target.dataset.jobCancelReport}/cancel`, { method: "POST" }); refreshJobs(); }
});

async function generateReport() {
  const button = $("#report-form button");
  const status = $("#report-status");
  busy(button, true, "Generating…");
  status.classList.remove("error");
  try {
    const job = await jsonPost("/api/reports", { request: $("#report-request").value.trim() || null });
    pendingReportJob = job.id;
    updateReportStatus(job);
    refreshJobs();
  } catch (err) { status.classList.add("error"); status.textContent = err.message; busy(button, false); }
}

$("#report-form").addEventListener("submit", (e) => { e.preventDefault(); generateReport(); });
document.querySelectorAll(".report-suggestion").forEach((s) => s.addEventListener("click", () => {
  $("#report-request").value = s.dataset.focus;
  generateReport();
}));

async function reviseReport() {
  const input = $("#revise-input");
  const instruction = input.value.trim();
  if (!currentReport) return;
  if (instruction.length < 2) { input.focus(); return; }
  const button = $("#revise-form button");
  busy(button, true, "Revising…");
  const scopeTitle = editScope ? reportData.content.sections.find((x) => x.key === editScope).title : null;
  $("#report-chat").insertAdjacentHTML("beforeend", `<div class="msg user">${scopeTitle ? `<em>${esc(scopeTitle)}:</em> ` : ""}${esc(instruction)}</div><div class="msg assistant loading">Waiting to start</div>`);
  try {
    const job = await jsonPost(`/api/reports/${currentReport}/messages`, { instruction, section: editScope });
    pendingEditJob = job.id;
    input.value = "";
    setScope(null);
    refreshJobs();
  } catch (err) {
    $("#report-chat").lastElementChild.outerHTML = `<div class="notice warn">${esc(err.message)}</div>`;
    busy(button, false);
  }
}

$("#revise-form").addEventListener("submit", (e) => { e.preventDefault(); reviseReport(); });
document.querySelectorAll(".revise-suggestion").forEach((s) => s.addEventListener("click", () => {
  $("#revise-input").value = s.textContent;
  reviseReport();
}));

// Downloads go through fetch so the session token is sent (a plain link cannot send it).
async function download(url) {
  const res = await fetch(url, { headers: authHeaders() });
  if (!res.ok) { let msg = await res.text(); try { msg = JSON.parse(msg).detail || msg; } catch (_) {} alertBox(msg); return; }
  const name = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") || "")?.[1] || "report";
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function alertBox(message) { $("#report-status").classList.add("error"); $("#report-status").textContent = message; }
for (const fmt of ["pdf", "docx", "md"]) {
  $(`#export-${fmt}`).addEventListener("click", (e) => {
    const v = reportData && reportData.version !== latestVersion ? `&version=${reportData.version}` : "";
    const button = e.currentTarget;
    busy(button, true, "Preparing…");
    download(`/api/reports/${currentReport}/export?format=${fmt}${v}`).finally(() => busy(button, false));
  });
}

// Open the most recent report when the tab is first shown.
async function loadLatestReport() {
  if (currentReport || pendingReportJob) return;
  try {
    const list = await api("/api/reports");
    if (list.length) await openReport(list[0].id);
  } catch (_) { /* the empty state stays */ }
}

// ---------------------------------------------------------------- sign in / workspaces

function showAuthTab(name) {
  const login = name === "login";
  $("#login-form").hidden = !login;
  $("#register-form").hidden = login;
  $("#auth-tab-login").classList.toggle("active", login);
  $("#auth-tab-register").classList.toggle("active", !login);
  $("#auth-tab-login").setAttribute("aria-selected", String(login));
  $("#auth-tab-register").setAttribute("aria-selected", String(!login));
  $("#auth-error").textContent = "";
}
$("#auth-tab-login").addEventListener("click", () => showAuthTab("login"));
$("#auth-tab-register").addEventListener("click", () => showAuthTab("register"));

function currentRole() {
  return (session.workspaces.find((w) => w.id === session.workspaceId) || {}).role || "viewer";
}

function startSession(body) {
  session.token = body.token || session.token;
  session.user = body.user;
  session.workspaces = body.workspaces;
  const saved = load("workspaceId");
  session.workspaceId = session.workspaces.some((w) => w.id === saved) ? saved : session.workspaces[0]?.id;
  store("token", session.token);
  store("workspaceId", session.workspaceId);
  $("#auth").hidden = true;
  $("#app").hidden = false;
  $("#user-name").textContent = session.user.name || session.user.email;
  $("#workspace-select").innerHTML = session.workspaces.map((w) => `<option value="${w.id}">${esc(w.name)}</option>`).join("");
  $("#workspace-select").value = session.workspaceId;
  enterWorkspace();
}

function enterWorkspace() {
  const role = currentRole();
  $("#role-pill").textContent = role;
  document.body.classList.toggle("readonly", role === "viewer");
  $("#member-form").hidden = role !== "owner";
  $("#answer").innerHTML = '<div class="empty"><p>Answers come only from the documents in this workspace\'s register.</p></div>';
  setConversation(null);
  $("#report").hidden = true;
  $("#report-empty").hidden = false;
  currentReport = null;
  reportData = null;
  pendingReportJob = null;
  pendingEditJob = null;
  busy($("#report-form button"), false);
  $("#report-status").textContent = "";
  loadDocuments().catch((err) => { $("#documents").innerHTML = `<li class="register-empty">${esc(err.message)}</li>`; });
  loadMembers();
  loadSuggestions();
  if (!$("#view-report").hidden) loadLatestReport();
  // Jobs that finished before this page opened should not trigger a reload.
  api("/api/jobs").then((list) => { list.filter((j) => j.status === "succeeded").forEach((j) => { seenFinished.add(j.id); suggestedFor.add(j.id); }); refreshJobs(); }).catch(() => {});
}

function signOut(message) {
  session.token = null; session.user = null; session.workspaces = []; session.workspaceId = null;
  clearTimeout(jobTimer);
  store("token", null);
  $("#app").hidden = true;
  $("#auth").hidden = false;
  $("#auth-error").textContent = message || "";
}

$("#workspace-select").addEventListener("change", (e) => {
  session.workspaceId = e.target.value;
  store("workspaceId", session.workspaceId);
  enterWorkspace();
});
$("#logout").addEventListener("click", () => signOut());

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const button = e.submitter;
  busy(button, true, "Signing in…");
  try { startSession(await jsonPost("/api/auth/login", { email: $("#login-email").value, password: $("#login-password").value })); $("#login-password").value = ""; }
  catch (err) { $("#auth-error").textContent = err.message; }
  busy(button, false);
});

$("#register-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const button = e.submitter;
  if ($("#register-password").value.length < 8) { $("#auth-error").textContent = "Use a password of at least 8 characters."; return; }
  busy(button, true, "Creating account…");
  try {
    startSession(await jsonPost("/api/auth/register", { name: $("#register-name").value, email: $("#register-email").value, password: $("#register-password").value }));
    $("#register-password").value = "";
  } catch (err) { $("#auth-error").textContent = err.message; }
  busy(button, false);
});

async function loadMembers() {
  try {
    const members = await api("/api/workspaces/members");
    $("#members").innerHTML = members.map((m) => `<li><span>${esc(m.name)} <span class="muted-inline">${esc(m.email)}</span></span><span class="role-tag">${esc(m.role)}</span></li>`).join("");
  } catch (_) { $("#members").innerHTML = ""; }
}

$("#member-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const status = $("#member-status");
  try {
    const m = await jsonPost("/api/workspaces/members", { email: $("#member-email").value, role: $("#member-role").value });
    status.textContent = `${m.email} added as ${m.role}.`;
    $("#member-email").value = "";
    loadMembers();
  } catch (err) { status.textContent = err.message; }
});

// Restore the previous session if the token is still valid.
(async () => {
  session.token = load("token");
  if (!session.token) { signOut(); return; }
  try { startSession(await api("/api/me")); }
  catch (_) { signOut(); }
})();
