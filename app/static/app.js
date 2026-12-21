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
  const res = await fetch(path, { ...options, headers: { ...authHeaders(), ...(options.headers || {}) } });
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
const ROLE_LABEL = { proposal: "Proposal", project_update: "Project update", risk_register: "Risk register", contract: "Contract", report: "Report", other: "Document" };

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
    .replace(/\s?\[((?:S|F)\d+\??(?:,\s*(?:S|F)\d+\??)*)\]/g, (_m, ids) =>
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
    if (/^- /.test(line) || /^\d+\. /.test(line)) {
      const ordered = /^\d+\. /.test(line);
      const items = [];
      while (i < lines.length && (/^- /.test(lines[i]) || /^\d+\. /.test(lines[i]))) { items.push(lines[i].replace(/^(- |\d+\. )/, "")); i++; }
      const tag = ordered ? "ol" : "ul";
      out.push(`<${tag}>` + items.map((t) => `<li>${inline(t)}</li>`).join("") + `</${tag}>`);
      continue;
    }
    if (line.startsWith("# ")) out.push(`<h2>${inline(line.slice(2))}</h2>`);
    else if (line.startsWith("## ")) out.push(`<h3>${inline(line.slice(3))}</h3>`);
    else if (line.trim()) out.push(`<p>${inline(line)}</p>`);
    i++;
  }
  return out.join("\n");
}

// Clicking a citation marker highlights its evidence card.
document.addEventListener("click", (e) => {
  const id = e.target.dataset?.cite;
  if (!id) return;
  const card = document.getElementById(`src-${id}`);
  if (!card) return;
  card.scrollIntoView({ behavior: "smooth", block: "center" });
  card.classList.add("flash");
  setTimeout(() => card.classList.remove("flash"), 1400);
});

// ---------------------------------------------------------------- register

async function loadDocuments() {
  const docs = await api("/api/documents");
  const list = $("#documents");
  if (!docs.length) {
    list.innerHTML = '<li class="register-empty">No documents yet. Add the project documents to start.</li>';
    return;
  }
  list.innerHTML = docs.map((d) => {
    const ocr = d.ocr_pages.length ? `OCR, page${d.ocr_pages.length > 1 ? "s" : ""} ${d.ocr_pages.join(", ")}` : "Native text";
    return `
    <li class="doc">
      <div class="doc-rank" title="Authority rank">D${d.rank}</div>
      <div>
        <div class="doc-title">${esc(d.title || d.filename)}</div>
        <div class="doc-file">${esc(d.filename)}</div>
        <div class="doc-meta">
          <span class="pill ${esc(d.status)}">${STATUS_LABEL[d.status] || esc(d.status)}</span>
          <span class="pill">${ROLE_LABEL[d.doc_role] || esc(d.doc_role)}</span>
          ${d.version_label ? `<span class="pill">v${esc(String(d.version_label).replace(/^v/i, ""))}</span>` : ""}
        </div>
        <div class="doc-facts">${formatDate(d.document_date)} · ${d.file_type.toUpperCase()}${d.page_count ? `, ${d.page_count} p.` : ""} · ${ocr}</div>
        <div class="doc-facts">${d.chunk_count} passages indexed, ${d.fact_count} key facts</div>
        <div class="doc-actions">
          <button class="textlink" data-details="${d.id}" aria-expanded="false">Key facts</button>
          <button class="textlink danger" data-delete="${d.id}">Remove</button>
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
        <td>${esc(f.value)}<span class="q">${f.page ? `p. ${f.page} ` : ""}${esc(f.section || "")}</span></td></tr>`).join("") || '<tr><td colspan="2">No key facts found.</td></tr>'}
    </tbody></table>`;
}

$("#documents").addEventListener("click", async (e) => {
  if (e.target.dataset.details) await toggleDetails(e.target);
  if (e.target.dataset.delete && confirm("Remove this document and its indexed passages?")) {
    await api(`/api/documents/${e.target.dataset.delete}`, { method: "DELETE" });
    loadDocuments();
  }
});

async function uploadFiles(files) {
  const status = $("#upload-status");
  status.classList.remove("error");
  let done = 0;
  for (const file of files) {
    status.textContent = `Reading ${file.name} (${done + 1} of ${files.length}): extracting text, OCR and indexing…`;
    const form = new FormData();
    form.append("file", file);
    try { await api("/api/documents", { method: "POST", body: form }); done++; }
    catch (err) { status.classList.add("error"); status.textContent = `${file.name}: ${err.message}`; await loadDocuments(); return; }
    await loadDocuments();
  }
  status.textContent = `${done} document${done === 1 ? "" : "s"} added to the register.`;
}

$("#file-input").addEventListener("change", (e) => { const files = [...e.target.files]; e.target.value = ""; if (files.length) uploadFiles(files); });
const zone = $("#dropzone");
["dragenter", "dragover"].forEach((ev) => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.remove("over"); }));
zone.addEventListener("drop", (e) => { const files = [...e.dataTransfer.files]; if (files.length) uploadFiles(files); });

// ---------------------------------------------------------------- tabs

function showTab(name) {
  for (const t of ["ask", "report"]) {
    const active = t === name;
    $(`#tab-${t}`).classList.toggle("active", active);
    $(`#tab-${t}`).setAttribute("aria-selected", String(active));
    $(`#view-${t}`).hidden = !active;
  }
}
$("#tab-ask").addEventListener("click", () => showTab("ask"));
$("#tab-report").addEventListener("click", () => showTab("report"));

// ---------------------------------------------------------------- Q&A

function sourceCard(c) {
  return `
    <div class="source" id="src-${esc(c.source_id)}">
      <span class="source-id">${esc(c.source_id)}</span><span class="source-doc">${esc(c.document_title)}</span>
      <span class="source-loc">${STATUS_LABEL[c.status] || esc(c.status)} · ${esc(c.location)}</span>
      ${c.quote ? `<blockquote>${esc(c.quote)}</blockquote>` : ""}
      ${c.verified ? "" : '<span class="unverified-note">Quote not matched word-for-word in the source</span>'}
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

  $("#answer").innerHTML = `
    <div class="memo">
      <div class="memo-main">
        <p class="memo-q">${esc(a.question)}</p>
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
        ${a.citations.map(sourceCard).join("") || '<p class="hint">No sources cited.</p>'}
      </aside>
    </div>`;
}

async function ask(question) {
  const button = $("#ask-form button");
  busy(button, true, "Searching…");
  $("#answer").innerHTML = '<div class="loading">Searching the documents and checking every citation</div>';
  try { renderAnswer(await jsonPost("/api/ask", { question })); }
  catch (err) { $("#answer").innerHTML = `<div class="notice warn">${esc(err.message)}</div>`; }
  busy(button, false);
}

$("#ask-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#question").value.trim();
  if (q.length < 3) { $("#answer").innerHTML = '<div class="notice warn">Type a question of at least a few words.</div>'; return; }
  ask(q);
});
document.querySelectorAll(".suggestion[data-q]").forEach((s) => s.addEventListener("click", () => { $("#question").value = s.dataset.q; ask(s.dataset.q); }));

// ---------------------------------------------------------------- report

let currentReport = null;

function renderReport(r) {
  currentReport = r.id;
  verifiedIds = new Set();
  $("#report-empty").hidden = true;
  $("#report").hidden = false;
  $("#report-version").textContent = `Version ${r.version}${r.updated_at ? ` · updated ${new Date(r.updated_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : ""}`;
  $("#export-md").dataset.url = `/api/reports/${r.id}/export?format=md`;
  $("#export-docx").dataset.url = `/api/reports/${r.id}/export?format=docx`;
  $("#report-body").innerHTML = renderMarkdown(r.markdown);
  $("#report-chat").innerHTML = r.messages.map((m) => `<div class="msg ${m.role}">${esc(m.content)}</div>`).join("");
  const chat = $("#report-chat");
  chat.scrollTop = chat.scrollHeight;
}

async function generateReport() {
  const button = $("#report-form button");
  const status = $("#report-status");
  busy(button, true, "Generating…");
  status.classList.remove("error");
  status.innerHTML = '<span class="loading">Gathering evidence for each section and drafting the report</span>';
  try { renderReport(await jsonPost("/api/reports", { request: $("#report-request").value.trim() || null })); status.textContent = ""; }
  catch (err) { status.classList.add("error"); status.textContent = err.message; }
  busy(button, false);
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
  $("#report-chat").insertAdjacentHTML("beforeend", `<div class="msg user">${esc(instruction)}</div><div class="msg assistant loading">Revising</div>`);
  try { renderReport(await jsonPost(`/api/reports/${currentReport}/messages`, { instruction })); input.value = ""; }
  catch (err) { $("#report-chat").lastElementChild.outerHTML = `<div class="notice warn">${esc(err.message)}</div>`; }
  busy(button, false);
}

$("#revise-form").addEventListener("submit", (e) => { e.preventDefault(); reviseReport(); });
document.querySelectorAll(".revise-suggestion").forEach((s) => s.addEventListener("click", () => {
  $("#revise-input").value = s.textContent;
  reviseReport();
}));

// Downloads go through fetch so the session token is sent (a plain link cannot send it).
async function download(url, filename) {
  const res = await fetch(url, { headers: authHeaders() });
  if (!res.ok) { alertBox(await res.text()); return; }
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function alertBox(message) { $("#report-status").classList.add("error"); $("#report-status").textContent = message; }
$("#export-docx").addEventListener("click", () => download($("#export-docx").dataset.url, "report.docx"));
$("#export-md").addEventListener("click", () => download($("#export-md").dataset.url, "report.md"));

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
  $("#report").hidden = true;
  $("#report-empty").hidden = false;
  currentReport = null;
  loadDocuments().catch((err) => { $("#documents").innerHTML = `<li class="register-empty">${esc(err.message)}</li>`; });
  loadMembers();
}

function signOut(message) {
  session.token = null; session.user = null; session.workspaces = []; session.workspaceId = null;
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
