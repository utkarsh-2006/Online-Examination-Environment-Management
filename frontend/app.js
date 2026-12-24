/* Exam Ingestion Studio — single-page frontend (no build step, no external libraries).
 *
 * Screens: Upload → Processing → Editor (review) → Configuration → Preview (student exam) → Summary.
 * Every piece of document-derived content is rendered through `richNode()`, a whitelist sanitizer
 * built on DOMParser (which never executes scripts). Nothing from a document is assigned to innerHTML.
 */
"use strict";

// ------------------------------------------------------------------ utilities
const $app = document.getElementById("app");
const TYPE_LABELS = {
  mcq_single: "Single-choice MCQ", mcq_multi: "Multiple-select MCQ", true_false: "True / False",
  fill_blank: "Fill in the blank", numerical: "Numerical", short_answer: "Short answer", long_answer: "Long answer",
  match_following: "Match the following", assertion_reason: "Assertion & reason", image_based: "Image-based",
  case_based: "Passage / case-based", unclassified: "Unclassified (review)",
};
const ANSWER_LABELS = {
  extracted: ["Answer from source", "b-ok"], teacher_confirmed: ["Confirmed by teacher", "b-brand"],
  missing: ["Answer missing", "b-warn"], uncertain: ["Answer uncertain", "b-err"],
};
const OBJECTIVE = new Set(["mcq_single", "mcq_multi", "true_false", "assertion_reason", "match_following", "fill_blank", "numerical"]);
const LANG_NAMES = { en: "English", ta: "தமிழ்", hi: "हिन्दी", te: "తెలుగు", ml: "മലയാളം", kn: "ಕನ್ನಡ" };
const LETTERS = "ABCDEFGH";
const AR_OPTIONS = [
  "Both A and R are true and R is the correct explanation of A",
  "Both A and R are true but R is not the correct explanation of A",
  "A is true but R is false",
  "A is false but R is true",
];

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (k === "class") el.className = v;
      else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
      else if (k === "value") el.value = v;
      else if (k === "checked" || k === "disabled" || k === "selected") el[k] = !!v;
      else el.setAttribute(k, v === true ? "" : v);
    }
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
// replaceChildren() would turn null into the text "null"; drop empty children first
const setKids = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false));
const hex = (n) => Array.from(crypto.getRandomValues(new Uint8Array(n)), (b) => b.toString(16).padStart(2, "0")).join("").slice(0, n);
const newId = (p) => `${p}_${hex(10)}`;
const fmtBytes = (n) => (n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);
const pct = (x) => (x === null || x === undefined ? "—" : `${Math.round(x * 100)}%`);

function toast(msg, err = false) {
  const t = h("div", { class: "toast" + (err ? " err" : "") }, msg);
  document.body.append(t);
  setTimeout(() => t.remove(), 3200);
}

// gateway errors come from the hosting proxy (server restarting / unreachable), not from the app
const UNAVAILABLE = new Set([0, 502, 503, 504]);
async function api(path, opts = {}) {
  let r;
  try {
    r = await fetch(path, { headers: opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}, ...opts });
  } catch {
    const e = new Error("The server could not be reached. Check the connection and try again.");
    e.status = 0;
    throw e;
  }
  let data = null;
  try { data = await r.json(); } catch { /* non-JSON, e.g. the host's 502 page */ }
  if (!r.ok) {
    const msg = (data && data.detail) || (UNAVAILABLE.has(r.status)
      ? "The server is temporarily unavailable (it may be restarting). Wait a moment and try again."
      : `Request failed (${r.status} ${r.statusText}).`);
    const e = new Error(msg);
    e.status = r.status;
    throw e;
  }
  return data;
}

// --------------------------------------------------------- safe rich text ----
const ALLOWED = new Set(["B", "STRONG", "I", "EM", "U", "SUB", "SUP", "BR", "SPAN", "P", "SMALL", "CODE", "PRE", "UL", "OL", "LI",
  "TABLE", "THEAD", "TBODY", "TR", "TH", "TD"]);
const MATHML = new Set(["math", "mrow", "mi", "mn", "mo", "msup", "msub", "msubsup", "mfrac", "msqrt", "mroot", "mtext", "mspace",
  "mover", "munder", "munderover", "mtable", "mtr", "mtd", "semantics", "mstyle"]);
const ALLOWED_ATTR = { SPAN: ["class"], CODE: ["class"], TD: ["colspan", "rowspan"], TH: ["colspan", "rowspan"], math: ["display"], mo: ["stretchy", "fence"] };
const MATH_NS = "http://www.w3.org/1998/Math/MathML";

function richNode(html, tag = "div", cls = "") {
  const out = h(tag, { class: ("rich " + cls).trim() });
  if (!html) return out;
  const doc = new DOMParser().parseFromString(`<body>${html}</body>`, "text/html");
  const copy = (src, dst) => {
    for (const n of src.childNodes) {
      if (n.nodeType === Node.TEXT_NODE) { dst.append(document.createTextNode(n.textContent)); continue; }
      if (n.nodeType !== Node.ELEMENT_NODE) continue;
      const isMath = n.namespaceURI === MATH_NS || MATHML.has(n.localName);
      if (isMath && MATHML.has(n.localName)) {
        const el = document.createElementNS(MATH_NS, n.localName);
        for (const a of ALLOWED_ATTR[n.localName] || []) if (n.hasAttribute(a)) el.setAttribute(a, n.getAttribute(a));
        copy(n, el); dst.append(el);
      } else if (ALLOWED.has(n.tagName)) {
        const el = document.createElement(n.tagName.toLowerCase());
        for (const a of ALLOWED_ATTR[n.tagName] || []) if (n.hasAttribute(a)) el.setAttribute(a, n.getAttribute(a).replace(/[^\w\- ]/g, ""));
        copy(n, el); dst.append(el);
      } else if (!["SCRIPT", "STYLE", "IFRAME", "OBJECT", "EMBED", "TEMPLATE", "NOSCRIPT"].includes(n.tagName)) {
        copy(n, dst); // unknown tag: keep its text only
      }
    }
  };
  copy(doc.body, out);
  return out;
}
const plain = (html) => (html ? new DOMParser().parseFromString(`<body>${html}</body>`, "text/html").body.textContent.replace(/\s+/g, " ").trim() : "");

const SAFE_IMG = /^\/api\/assets\/[a-z]+_[0-9a-f]{10}\/img_[0-9a-f]{10}\.png$/;
const SAFE_PAGE = /^\/api\/assets\/[a-z]+_[0-9a-f]{10}\/page_\d{1,4}\.png$/;
const imgOk = (a) => a.kind === "image" && SAFE_IMG.test(a.url || "");

function assetFigure(a) {
  return imgOk(a)
    ? h("figure", { style: { margin: 0 } }, h("img", { src: a.url, alt: a.caption || "question image", loading: "lazy" }),
        a.caption ? h("figcaption", { class: "small muted" }, a.caption) : null)
    : h("div", { class: "ext-img" }, "⚠ Image not included in the upload (not fetched for safety): ", h("span", { class: "mono" }, a.url || a.caption || "unknown"));
}

function assetNodes(assets) {
  if (!assets || !assets.length) return null;
  return h("div", { class: "assets" }, assets.map(assetFigure));
}

// lettered parts of a question; alternatives are printed with "OR" between them (student view and editor)
function partsNode(q, assetsOf, textOf = (p) => p.text) {
  if (!q.parts || !q.parts.length) return null;
  return h("div", { class: "parts" },
    q.part_mode === "alternatives" ? h("div", { class: "small muted" }, `Answer either ${q.parts.map((p) => `(${p.label})`).join(" or ")}.`) : null,
    q.parts.map((p, i) => [
      i > 0 && q.part_mode === "alternatives" ? h("div", { class: "or-sep" }, h("span", null, "OR")) : null,
      h("div", { class: "part" },
        h("div", { class: "part-head" }, h("b", { class: "part-label" }, `(${p.label || "?"})`),
          p.marks !== null && p.marks !== undefined ? h("span", { class: "small muted" }, `${p.marks} mark${p.marks === 1 ? "" : "s"}`) : null),
        richNode(textOf(p), "div", "qtext"), assetsOf(p)),
    ]));
}

// ---------------------------------------------------------------- routing ----
const STEPS = [
  ["upload", "1 Upload"], ["processing", "2 Process"], ["edit", "3 Review & edit"], ["config", "4 Configure"], ["paper", "5 Exam preview"], ["summary", "6 Summary"],
];
const state = { exam: null, dirty: false, lastExamId: sessionStorage.getItem("lastExamId"), lastJobs: sessionStorage.getItem("lastJobs") };

function renderStepper(active) {
  const nav = document.getElementById("stepper");
  nav.replaceChildren();
  const idx = STEPS.findIndex((s) => s[0] === active);
  const id = state.lastExamId;
  for (const [i, [key, label]] of STEPS.entries()) {
    let href = null;
    if (key === "upload") href = "#/";
    else if (key === "processing" && state.lastJobs) href = `#/processing/${state.lastJobs}`;
    else if (id && ["edit", "config", "summary"].includes(key)) href = `#/exam/${id}/${key}`;
    else if (key === "paper" && sessionStorage.getItem("lastPaper")) href = `#/paper/${sessionStorage.getItem("lastPaper")}`;
    const cls = `step ${i === idx ? "active" : i < idx ? "done" : ""}`;
    // reachable steps are real links (keyboard and screen-reader friendly); the others stay plain text
    nav.append(href && i !== idx ? h("a", { class: cls + " link", href }, label) : h("span", { class: cls, "aria-current": i === idx ? "step" : null }, label));
  }
  // on phones the stepper is a horizontal strip: bring the current step into view
  const act = nav.querySelector(".step.active");
  if (act && nav.scrollWidth > nav.clientWidth) nav.scrollLeft = Math.max(0, act.offsetLeft - (nav.clientWidth - act.offsetWidth) / 2);
}
// layouts that differ by screen width (kept in step with the breakpoints in styles.css)
const WIDE_EDITOR = window.matchMedia("(min-width: 1001px)");
WIDE_EDITOR.addEventListener("change", (e) => { if (e.matches) document.querySelectorAll("details.side-more").forEach((d) => (d.open = true)); });

window.addEventListener("beforeunload", (e) => { if (state.dirty) { e.preventDefault(); e.returnValue = ""; } });
document.getElementById("brand").addEventListener("click", () => (location.hash = "#/"));

async function route() {
  const hsh = location.hash.replace(/^#\/?/, "");
  const parts = hsh.split("/").filter(Boolean);
  if (state.dirty && !(parts[0] === "exam" && parts[2] === "edit")) {
    if (!confirm("You have unsaved edits. Leave without saving?")) { history.back(); return; }
    state.dirty = false;
  }
  window.scrollTo(0, 0);
  // leaving the student exam by any route (e.g. the phone's Back button) must not leave its full-screen overlay behind
  if (parts[0] !== "paper") document.querySelectorAll(".exam-shell, .modal-bg").forEach((e) => e.remove());
  try {
    if (!parts.length) return viewUpload();
    if (parts[0] === "processing") return viewProcessing(parts[1].split(","));
    if (parts[0] === "exam") {
      state.lastExamId = parts[1];
      sessionStorage.setItem("lastExamId", parts[1]);
      if (parts[2] === "edit") return viewEditor(parts[1]);
      if (parts[2] === "config") return viewConfig(parts[1]);
      if (parts[2] === "summary") return viewSummary(parts[1]);
    }
    if (parts[0] === "paper") return viewPaper(parts[1]);
    return viewUpload();
  } catch (e) {
    $app.replaceChildren(h("div", { class: "panel" }, h("h2", null, "Something went wrong"), h("p", null, e.message), h("a", { href: "#/", class: "btn" }, "Back to upload")));
  }
}
window.addEventListener("hashchange", route);

// ================================================================== UPLOAD ===
const EXT = { html: "html", htm: "html", pdf: "pdf", docx: "docx", md: "markdown", markdown: "markdown" };
let pendingFiles = [];
let health = null;

async function viewUpload() {
  renderStepper("upload");
  document.querySelector(".exam-shell")?.remove();
  if (!health) health = await api("/api/health").catch(() => null);
  const maxMb = health ? health.max_upload_mb : 25;
  const list = h("div", { class: "file-list" });
  const go = h("button", { class: "btn primary big", disabled: true, onclick: () => startUpload() }, "Process documents →");
  const input = h("input", { type: "file", multiple: true, accept: ".html,.htm,.pdf,.docx,.md,.markdown", style: { display: "none" },
    onchange: (e) => addFiles(e.target.files) });
  const dz = h("div", { class: "dropzone", role: "button", tabindex: "0", "aria-label": "Choose question papers to upload", onclick: () => input.click(),
    onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } } },
    h("div", { class: "big-icon" }, "📄"),
    h("h2", null, h("span", { class: "desk-only" }, "Drop existing question papers here"), h("span", { class: "mob-only" }, "Add question papers")),
    h("p", { class: "muted" }, h("span", { class: "desk-only" }, "or click to choose files · "), "HTML, PDF, Word (.docx), Markdown · up to 10 files, ", maxMb, " MB each"),
    h("span", { class: "btn primary big dz-btn mob-only" }, "Choose files"),
    h("p", { class: "small muted" }, "No special template needed — upload the papers and question banks you already have."));
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("over"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("over"));
  dz.addEventListener("drop", (e) => { e.preventDefault(); dz.classList.remove("over"); addFiles(e.dataTransfer.files); });

  function addFiles(fs) {
    for (const f of fs) {
      if (pendingFiles.some((p) => p.name === f.name && p.size === f.size)) continue;
      pendingFiles.push(f);
    }
    drawList();
  }
  function drawList() {
    list.replaceChildren();
    for (const f of pendingFiles) {
      const ext = (f.name.split(".").pop() || "").toLowerCase();
      const fmt = EXT[ext];
      let problem = !fmt ? `Unsupported type .${ext} — use .html, .pdf, .docx or .md` : f.size > maxMb * 1e6 ? `Too large (limit ${maxMb} MB)` : f.size === 0 ? "Empty file" : "";
      list.append(h("div", { class: "file-item" + (problem ? " bad" : "") },
        h("span", { class: "badge b-fmt" }, fmt || ext || "?"),
        h("div", { class: "file-name", style: { flex: 1 } }, h("b", null, f.name), h("div", { class: "small muted" }, fmtBytes(f.size), problem ? " · " : "", problem ? h("span", { style: { color: "var(--err)" } }, problem) : "")),
        h("button", { class: "btn sm ghost", "aria-label": `Remove ${f.name}`, onclick: () => { pendingFiles = pendingFiles.filter((x) => x !== f); drawList(); } }, "Remove")));
    }
    go.disabled = !pendingFiles.length;
    go.textContent = pendingFiles.length > 1 ? `Process ${pendingFiles.length} documents →` : "Process documents →";
  }
  async function startUpload() {
    go.disabled = true;
    go.textContent = "Uploading…";
    const fd = new FormData();
    for (const f of pendingFiles) fd.append("files", f, f.name);
    try {
      const r = await api("/api/upload", { method: "POST", body: fd });
      pendingFiles = [];
      const ids = r.jobs.map((j) => j.id).join(",");
      state.lastJobs = ids;
      sessionStorage.setItem("lastJobs", ids);
      location.hash = `#/processing/${ids}`;
    } catch (e) {
      toast(e.message, true);
      go.disabled = false;
      go.textContent = "Process documents →";
    }
  }

  const fmtCards = h("div", { class: "fmt-cards" },
    [["HTML", ".html .htm", "Interactive question banks (embedded JS data), quiz forms, ordinary pages"],
     ["PDF", ".pdf", "Digital papers (layout, tables, images) and scanned papers via OCR"],
     ["Word", ".docx", "Paragraphs, auto-numbering, tables, images, equations"],
     ["Markdown", ".md", "Headings, lists, tables, code, $math$, task-list answers"]].map(([n, e, d]) =>
      h("div", { class: "fmt-card" }, h("b", null, n, " ", h("span", { class: "small muted mono" }, e)), h("span", { class: "small muted" }, d))));

  const recent = h("div", { class: "panel" }, h("h3", null, "Recent imports"), h("p", { class: "muted small" }, "Loading…"));
  $app.replaceChildren(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Turn existing papers into interactive examinations"),
      h("div", { class: "flow" }, ...["Upload", "Understand", "Extract", "Structure", "Review", "Generate exam"].flatMap((s, i) => (i ? ["→", h("b", null, s)] : [h("b", null, s)]))))),
    h("div", { class: "hero" },
      h("div", { class: "panel" }, dz, input, list, h("div", { class: "row upload-go", style: { marginTop: "14px" } }, h("span", { class: "spacer" }), go)),
      h("div", { class: "grid" },
        h("div", { class: "panel" }, h("h3", null, "Supported source formats"), fmtCards,
          h("p", { class: "small muted", style: { marginTop: "10px" } },
            "Uploaded files are treated as untrusted: scripts inside HTML are never executed, images are re-encoded, and originals are stored apart from generated exams.",
            health ? ` OCR engine: ${health.ocr_engine || "not available"}.` : "")))),
    h("div", { style: { marginTop: "16px" } }, recent));

  try {
    const r = await api("/api/exams");
    recent.replaceChildren(h("h3", null, "Recent imports"));
    if (!r.exams.length) recent.append(h("p", { class: "muted small" }, "Nothing imported yet."));
    else recent.append(h("table", { class: "recent-table" },
      h("thead", null, h("tr", null, ["Examination", "Source document", "Questions", "Status", ""].map((t) => h("th", null, t)))),
      h("tbody", null, r.exams.slice(0, 15).map((e) => h("tr", null,
        h("td", { class: "rt-title" }, h("b", null, e.title), e.subject ? h("div", { class: "small muted" }, e.subject) : null),
        h("td", { class: "rt-src" }, h("span", { class: "badge b-fmt" }, e.format || "?"), " ", h("span", { class: "small" }, e.source || "")),
        h("td", { class: "rt-q", "data-label": "Questions" }, e.questions),
        h("td", { class: "rt-status" }, h("span", { class: "badge " + (e.status === "generated" ? "b-ok" : "b-info") }, e.status)),
        h("td", { class: "rt-actions" }, h("div", { class: "row" },
          h("a", { class: "btn sm", href: `#/exam/${e.id}/edit` }, "Review"),
          h("a", { class: "btn sm", href: `#/exam/${e.id}/summary` }, "Summary"),
          h("button", { class: "btn sm ghost danger", onclick: async () => { if (confirm(`Delete the draft "${e.title}"?`)) { await api(`/api/exams/${e.id}`, { method: "DELETE" }); viewUpload(); } } }, "Delete"))))))));
  } catch (e) { recent.replaceChildren(h("p", { class: "muted" }, e.message)); }
}

// ============================================================== PROCESSING ===
let pollTimer = null;
async function viewProcessing(ids) {
  renderStepper("processing");
  clearTimeout(pollTimer);
  const wrap = h("div", { class: "grid" });
  $app.replaceChildren(h("div", { class: "page-head" }, h("div", null, h("h1", null, "Processing documents"),
    h("p", null, "Each document goes through the same pipeline: validate → identify format → format-specific parsing → question extraction → validation → exam template."))), wrap);
  const last = {};   // last good state of each job, kept while the server is unreachable
  let downSince = 0;
  const tick = async () => {
    let unreachable = false;
    const jobs = await Promise.all(ids.map((id) => api(`/api/jobs/${id}`).catch((e) => {
      if (UNAVAILABLE.has(e.status)) {
        unreachable = true;
        return { ...(last[id] || { id, stages: [], log: [] }), status: "running", phase: "Waiting for the server", unreachable: true };
      }
      return { id, status: "failed", phase: "Failed", error_code: e.status === 404 ? "job_not_found" : "request_failed",
        error: e.status === 404 ? "This processing job is not known to the server (it may have been cleared by a redeploy). Upload the file again." : e.message, stages: [], log: [] };
    })));
    jobs.forEach((j) => { if (!j.unreachable) last[j.id] = j; });
    downSince = unreachable ? downSince || Date.now() : 0;
    // give a restarting server up to 3 minutes before giving up
    if (unreachable && Date.now() - downSince > 180000) {
      jobs.forEach((j) => { if (j.unreachable) Object.assign(j, { status: "failed", phase: "Failed", error_code: "server_unavailable",
        error: "The server stopped responding for more than 3 minutes while processing this document. Reload the page later and upload the file again." }); });
    }
    wrap.replaceChildren(...jobs.map(jobCard));
    if (jobs.some((j) => j.status === "queued" || j.status === "running")) pollTimer = setTimeout(tick, unreachable ? 3000 : 700);
    else if (jobs.length === 1 && jobs[0].status === "done") { state.lastExamId = jobs[0].exam_id; sessionStorage.setItem("lastExamId", jobs[0].exam_id); renderStepper("processing"); }
  };
  await tick();
}

function jobCard(j) {
  const st = j.stats || {};
  const head = h("div", { class: "row" },
    j.format ? h("span", { class: "badge b-fmt" }, j.format) : null,
    h("h3", { class: "job-name", style: { margin: 0 } }, j.filename || j.id),
    j.size ? h("span", { class: "small muted" }, fmtBytes(j.size)) : null,
    h("span", { class: "spacer" }),
    h("span", { class: "badge " + (j.unreachable ? "b-warn" : { done: "b-ok", failed: "b-err", running: "b-brand", queued: "b-info" }[j.status] || "b-info") },
      j.status === "running" && j.phase ? `● ${j.phase}…` : { done: "✓ Completed", failed: "✕ Failed", running: "● Processing…", queued: "Queued" }[j.status] || j.status));
  const stages = h("div", { class: "stages" }, (j.stages || []).map((s) => h("div", { class: "stage" },
    h("span", { class: `dot ${s.status}` }), h("b", null, s.name), h("span", { class: s.status === "failed" ? "" : "muted", style: s.status === "failed" ? { color: "var(--err)" } : null }, s.detail || (s.status === "pending" ? "waiting" : "")))));
  const out = h("div", { class: "panel job" }, head, stages);
  if (j.unreachable) out.append(h("div", { class: "issues" }, h("li", { class: "warning" }, "The server is not responding right now (it may be restarting). Still checking the status of this document…")));
  const ERR_TITLES = { file_too_large: "File too large", unsupported_type: "Unsupported file type", empty_file: "Empty file", invalid_file: "File not accepted",
    unreadable_document: "Document could not be read", page_limit: "Too many pages", ocr_memory: "OCR limit", memory_limit: "Memory limit", out_of_memory: "Out of memory",
    timeout: "Processing time limit", interrupted: "Processing interrupted", internal_error: "Internal error", server_unavailable: "Server unavailable",
    job_not_found: "Job not found", request_failed: "Request failed" };
  if (j.status === "failed") out.append(h("div", { class: "issues" }, h("li", { class: "error" }, j.error_code && ERR_TITLES[j.error_code] ? h("b", null, `${ERR_TITLES[j.error_code]}: `) : null, j.error)));
  if (j.status === "done") {
    const a = st.answers || {};
    out.append(h("div", { class: "stat-grid sg-5" },
      statBox(st.total_questions, "questions identified"), statBox(Object.keys(st.by_type || {}).length, "question types"),
      statBox(a.extracted, "answer keys from source"), statBox((a.missing || 0) + (a.uncertain || 0), "answers missing / uncertain"),
      statBox((st.validation?.needs_review || 0) + (st.validation?.error || 0), "need teacher review")),
      h("div", { class: "row job-actions" }, h("a", { class: "btn primary", href: `#/exam/${j.exam_id}/edit` }, "Review & edit questions →"),
        h("a", { class: "btn", href: `#/exam/${j.exam_id}/summary` }, "Processing summary"),
        h("a", { class: "btn", href: `#/exam/${j.exam_id}/config` }, "Configure & generate")));
  }
  if (j.log && j.log.length) out.append(h("details", null, h("summary", { class: "small muted" }, "Processing log"), h("div", { class: "log" }, j.log.join("\n"))));
  return out;
}
const statBox = (n, l, onclick) => h("div", { class: "stat" + (onclick ? " clickable" : ""), onclick }, h("div", { class: "n" }, n ?? "—"), h("div", { class: "l" }, l));

// ================================================================== EDITOR ===
const ed = { page: 0, per: 20, filter: { q: "", type: "", status: "", section: "" }, open: new Set() };

async function loadExam(id) {
  if (state.exam && state.exam.id === id && state.dirty) return state.exam;
  state.exam = await api(`/api/exams/${id}`);
  state.dirty = false;
  return state.exam;
}

async function saveExam(silent = false) {
  const ex = state.exam;
  const body = { ...ex };
  delete body.stats;
  const saved = await api(`/api/exams/${ex.id}`, { method: "PUT", body: JSON.stringify(body) });
  state.exam = saved;
  state.dirty = false;
  if (!silent) toast("Saved — validation refreshed");
  return saved;
}

function markDirty() {
  state.dirty = true;
  const s = document.getElementById("save-state");
  if (s) { s.textContent = "Unsaved changes"; s.className = "badge b-warn"; }
}

async function viewEditor(id) {
  renderStepper("edit");
  const exam = await loadExam(id);
  ed.open.clear();
  drawEditor(exam);
}

function filteredQuestions(exam) {
  const f = ed.filter;
  const needle = f.q.trim().toLowerCase();
  return exam.questions.filter((q) => {
    if (f.type && q.type !== f.type) return false;
    if (f.section && q.section_id !== f.section) return false;
    if (f.status) {
      const st = q.validation?.status;
      if (f.status === "review" && st === "ok") return false;
      if (f.status === "error" && st !== "error") return false;
      if (f.status === "missing" && q.answer.status !== "missing") return false;
      if (f.status === "uncertain" && q.answer.status !== "uncertain") return false;
      if (f.status === "lowconf" && q.confidence >= 0.7) return false;
      if (f.status === "images" && !q.assets.length && !(q.parts || []).some((p) => p.assets.length)) return false;
      if (f.status === "imgcheck" && ![...q.assets, ...(q.parts || []).flatMap((p) => p.assets)].some((a) => a.association && a.association.confidence === "medium")
        && !(q.validation?.issues || []).some((i) => ["image_unassigned", "figure_missing"].includes(i.code))) return false;
      if (f.status === "ok" && st !== "ok") return false;
      if (f.status === "blocking" && !isBlocking(q)) return false;
    }
    if (needle && !(plain(q.text) + " " + Object.values(q.translations || {}).map(plain).join(" ") + " " + q.options.map((o) => plain(o.text)).join(" ")
      + " " + (q.parts || []).map((p) => plain(p.text)).join(" ")).toLowerCase().includes(needle)) return false;
    return true;
  });
}

// ---- content review gate: suspect equations / symbols block generation until the teacher decides (server-enforced)
const isBlocking = (q) => (q.validation?.issues || []).some((i) => i.blocking);
const hasContentReview = (q) => (q.validation?.issues || []).some((i) => ["equation_unreadable", "equation_check", "symbol_lost"].includes(i.code));

function reviewGatePanel(q, redraw) {
  if (!hasContentReview(q)) return null;
  const blocking = isBlocking(q);
  const decision = q.metadata?.content_review?.status;
  const s = q.source || {};
  const decide = async (status) => {
    if (status === "override" && !confirm("Publish this question exactly as extracted?\n\nThe equations or symbols may be wrong in the student examination. Only do this if you have compared the question with the source page and it is acceptable.")) return;
    q.metadata.content_review = status ? { status } : null;
    if (!status) delete q.metadata.content_review;
    markDirty();
    await saveExam();
    ed.open.add(q.id);
    drawEditor(state.exam);
    setTimeout(() => document.getElementById(`q-${q.id}`)?.scrollIntoView({ block: "center" }), 30);
  };
  if (blocking) {
    return h("div", { class: "gate gate-block", role: "alert" },
      h("div", { class: "gate-title" }, "⛔ Blocks generation — equation needs your review"),
      h("p", { class: "small" }, `This question contains an equation or symbol that may not have been extracted correctly. Compare it with ${s.document || "the source"}${s.page ? `, page ${s.page}` : ""}, fix it with Edit, then confirm. The examination cannot be generated until you decide.`),
      decision === "corrected" ? h("p", { class: "small gate-warn" }, "You marked it as corrected, but unreadable equation symbols are still in the text.") : null,
      h("div", { class: "row" },
        h("button", { class: "btn sm primary", onclick: () => decide("corrected") }, "✓ I have corrected this"),
        h("button", { class: "btn sm danger", onclick: () => decide("override") }, "Publish as extracted (override)"),
        decision ? h("button", { class: "btn sm ghost", onclick: () => decide(null) }, "Undo decision") : null));
  }
  return h("div", { class: "gate gate-done" },
    h("span", { class: "small" }, decision === "override" ? "⚠ Equations published as extracted — teacher override" : "✓ Equations checked and corrected by the teacher",
      q.metadata?.content_review?.at ? ` (${new Date(q.metadata.content_review.at).toLocaleString()})` : ""),
    h("button", { class: "btn sm ghost", onclick: () => decide(null) }, "Undo"));
}

function drawEditor(exam) {
  const st = exam.stats || {};
  const secs = Object.fromEntries(exam.sections.map((s) => [s.id, s]));
  const listEl = h("div");
  const setFilter = (k, v) => { ed.filter[k] = v; ed.page = 0; drawList(); };
  const blockedNow = exam.questions.filter(isBlocking);

  const side = h("aside", { class: "side" },
    blockedNow.length ? h("div", { class: "panel gate gate-block", role: "alert" },
      h("div", { class: "gate-title" }, `⛔ ${blockedNow.length} question${blockedNow.length === 1 ? "" : "s"} block generation`),
      h("p", { class: "small" }, "Equations or symbols that may be corrupted: ", blockedNow.map((q) => `Q${q.number || exam.questions.indexOf(q) + 1}`).join(", "),
        ". Correct and confirm each one, or publish it as extracted."),
      h("button", { class: "btn sm", onclick: () => setFilterUI("status", "blocking") }, "Show them")) : null,
    h("div", { class: "panel" },
      h("div", { class: "row" }, h("span", { class: "badge b-fmt" }, exam.import_report?.format || "?"), h("span", { class: "small muted" }, exam.import_report?.filename)),
      h("h3", { style: { marginTop: "8px" } }, exam.title),
      h("div", { class: "stat-grid" },
        statBox(st.total_questions, "questions", () => { resetFilters(); }),
        statBox(st.objective_with_key + " / " + st.objective_questions, "objective with key"),
        statBox(st.answers?.missing, "answers missing", () => setFilterUI("status", "missing")),
        statBox(st.answers?.uncertain, "answers uncertain", () => setFilterUI("status", "uncertain")),
        statBox(st.validation?.needs_review, "need review", () => setFilterUI("status", "review")),
        statBox(st.validation?.error, "errors", () => setFilterUI("status", "error")),
        statBox(pct(st.avg_confidence), "avg confidence"),
        statBox(st.low_confidence, "low confidence", () => setFilterUI("status", "lowconf")))),
    // secondary panels: always open beside the list on wide screens, collapsible above it on narrow ones
    h("details", { class: "side-more", open: WIDE_EDITOR.matches }, h("summary", null, "Question types, answer keys & extraction notes"),
    h("div", { class: "side-more-body" },
    h("div", { class: "panel" }, h("h4", null, "Questions by type"),
      Object.entries(st.by_type || {}).sort((a, b) => b[1] - a[1]).map(([t, n]) => h("div", { class: "type-row", style: { cursor: "pointer" }, onclick: () => setFilterUI("type", t) },
        h("div", null, h("div", null, TYPE_LABELS[t] || t), h("div", { class: "bar" }, h("span", { style: { width: `${(100 * n) / Math.max(1, st.total_questions)}%` } }))), h("b", null, n)))),
    h("div", { class: "panel" }, h("h4", null, "Answer key status"),
      Object.entries(st.answers || {}).map(([k, n]) => h("div", { class: "row small", style: { justifyContent: "space-between" } }, h("span", { class: "badge " + ANSWER_LABELS[k][1] }, ANSWER_LABELS[k][0]), h("b", null, n))),
      h("p", { class: "small muted", style: { marginTop: "8px" } }, "Answers are only ever taken from the source document or set by you. Missing answers are never guessed.")),
    exam.import_report?.warnings?.length ? h("div", { class: "panel" }, h("h4", null, "Extraction notes"),
      h("ul", { class: "issues" }, exam.import_report.warnings.slice(0, 12).map((w) => h("li", { class: "info" }, w))),
      exam.import_report.unrecognised?.length ? h("p", { class: "small", style: { color: "var(--warn)" } }, `${exam.import_report.unrecognised.length} piece(s) of content could not be placed — see the summary.`) : null) : null)));

  const fSearch = h("input", { type: "search", placeholder: "Search question text…", value: ed.filter.q, oninput: (e) => setFilter("q", e.target.value) });
  const fType = h("select", { onchange: (e) => setFilter("type", e.target.value) }, h("option", { value: "" }, "All types"),
    Object.entries(TYPE_LABELS).map(([k, v]) => h("option", { value: k, selected: ed.filter.type === k }, v)));
  const fStatus = h("select", { onchange: (e) => setFilter("status", e.target.value) },
    [["", "All statuses"], ["blocking", "Blocks generation"], ["review", "Needs review / errors"], ["error", "Errors only"], ["missing", "Answer missing"], ["uncertain", "Answer uncertain"], ["lowconf", "Low confidence"], ["images", "With images"], ["imgcheck", "Images to check"], ["ok", "Validated OK"]]
      .map(([k, v]) => h("option", { value: k, selected: ed.filter.status === k }, v)));
  const fSection = exam.sections.length ? h("select", { onchange: (e) => setFilter("section", e.target.value) }, h("option", { value: "" }, "All sections"),
    exam.sections.map((s) => h("option", { value: s.id, selected: ed.filter.section === s.id }, s.title.slice(0, 60)))) : null;
  function setFilterUI(k, v) { ed.filter[k] = v; ed.page = 0; drawEditor(state.exam); }
  function resetFilters() { ed.filter = { q: "", type: "", status: "", section: "" }; ed.page = 0; drawEditor(state.exam); }

  // phones: a sticky strip of the questions on this page; tapping a number scrolls to that card
  const strip = h("nav", { class: "qstrip mob-only", "aria-label": "Questions on this page" });
  function drawStrip(slice, pageNo, pages) {
    strip.replaceChildren(h("span", { class: "qstrip-page" }, `p. ${pageNo}/${pages}`), ...slice.map((q) => {
      const vs = q.validation?.status || "needs_review";
      return h("button", { class: `qchip st-${vs}`, title: `Question ${state.exam.questions.indexOf(q) + 1}`, onclick: () => {
        const el = document.getElementById(`q-${q.id}`);
        if (el) window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - strip.offsetHeight - 10, behavior: "smooth" });
      } }, state.exam.questions.indexOf(q) + 1);
    }));
  }

  function drawList() {
    const qs = filteredQuestions(state.exam);
    const pages = Math.max(1, Math.ceil(qs.length / ed.per));
    ed.page = Math.min(ed.page, pages - 1);
    const slice = qs.slice(ed.page * ed.per, (ed.page + 1) * ed.per);
    drawStrip(slice, ed.page + 1, pages);
    const pager = () => h("div", { class: "pager" },
      h("button", { class: "btn sm", disabled: ed.page === 0, onclick: () => { ed.page--; drawList(); window.scrollTo(0, 0); } }, "‹ Prev"),
      h("span", { class: "small muted pager-info" }, `Page ${ed.page + 1} of ${pages} · ${qs.length} question(s) shown of ${state.exam.questions.length}`),
      h("button", { class: "btn sm", disabled: ed.page >= pages - 1, onclick: () => { ed.page++; drawList(); window.scrollTo(0, 0); } }, "Next ›"));
    listEl.replaceChildren(pager(), ...(slice.length ? slice.map((q) => questionCard(q, secs)) : [h("div", { class: "empty" }, "No questions match these filters.")]), qs.length > ed.per ? pager() : "");
  }

  const saveState = h("span", { id: "save-state", class: "badge " + (state.dirty ? "b-warn" : "b-ok") }, state.dirty ? "Unsaved changes" : "All changes saved");
  $app.replaceChildren(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Review extracted examination"),
      h("p", null, "Check what was extracted, correct anything uncertain and confirm answer keys. Nothing is published until you generate the exam.")),
      h("span", { class: "spacer" }), h("a", { class: "btn", href: `#/exam/${exam.id}/summary` }, "Processing summary")),
    h("div", { class: "editor-layout" }, side,
      h("section", { class: "editor-main" },
        h("div", { class: "filters" }, fSearch, fType, fStatus, fSection, h("span", { class: "spacer" }),
          h("button", { class: "btn", onclick: () => addQuestion() }, "+ Add question")),
        strip,
        unassignedPanel(exam),
        listEl,
        h("div", { class: "savebar" }, saveState, h("span", { class: "spacer" }),
          h("button", { class: "btn", onclick: async () => { await saveExam(); drawEditor(state.exam); } }, h("span", { class: "desk-only" }, "Save & re-validate"), h("span", { class: "mob-only" }, "Save")),
          h("button", { class: "btn primary", onclick: async () => { if (state.dirty) await saveExam(true); location.hash = `#/exam/${exam.id}/config`; } },
            h("span", { class: "desk-only" }, "Continue to configuration →"), h("span", { class: "mob-only" }, "Configure →"))))));
  drawList();

  function addQuestion() {
    const q = {
      id: newId("q"), number: String(state.exam.questions.length + 1), type: "mcq_single", text: "", translations: {},
      options: [0, 1, 2, 3].map((i) => ({ id: newId("opt"), label: LETTERS[i], text: "", translations: {} })),
      answer: { status: "missing", option_ids: [], text: [], pairs: {}, raw: "", note: "" }, match: null, assertion: "", reason: "",
      passage_id: null, marks: 1, negative_marks: null, section_id: ed.filter.section || null, assets: [], parts: [], part_mode: "all", explanation: "",
      source: { document: "(added by teacher)", format: "manual", page: null, locator: "editor", excerpt: "" },
      confidence: 1, type_confidence: 1, validation: { status: "needs_review", issues: [] }, metadata: { added_by_teacher: true },
    };
    state.exam.questions.push(q);
    ed.open.add(q.id);
    ed.filter = { q: "", type: "", status: "", section: ed.filter.section };
    ed.page = Math.floor((filteredQuestions(state.exam).length - 1) / ed.per);
    markDirty();
    drawList();
    setTimeout(() => document.getElementById(`q-${q.id}`)?.scrollIntoView({ behavior: "smooth" }), 50);
  }
}

// ------------------------------------------------- image association review ---
// Every extracted image carries where it came from (page, position, caption) and why it was placed
// where it is. Teachers can check the source page, move, reorder or detach images, and decide the
// ones the importer could not match with confidence. Nothing here is guessed automatically.
const CONF_LABELS = {
  high: ["Matched by caption / reference", "b-ok"], medium: ["Placed by layout — check", "b-warn"],
  low: ["Needs your decision", "b-err"], teacher: ["Set by you", "b-brand"],
};
const targetName = (q, p) => `Q${q.number || "?"}${p && p.label ? `(${p.label})` : ""}`;

function imageTargets(exam) {
  const out = [];
  for (const q of exam.questions) {
    const snippet = plain(q.text || (q.parts?.[0]?.text ?? "")).slice(0, 48);
    if (!q.parts || !q.parts.length) out.push({ key: `${q.id}|`, q, p: null, label: `${targetName(q)} — ${snippet}` });
    else {
      out.push({ key: `${q.id}|`, q, p: null, label: `${targetName(q)} (whole question)` });
      for (const p of q.parts) out.push({ key: `${q.id}|${p.id}`, q, p, label: `${targetName(q, p)} — ${plain(p.text).slice(0, 48)}` });
    }
  }
  return out;
}

function detachAsset(exam, a) {
  const drop = (list) => { const i = list.indexOf(a); if (i >= 0) list.splice(i, 1); };
  for (const q of exam.questions) { drop(q.assets); for (const p of q.parts || []) drop(p.assets); }
  drop(exam.unassigned_assets);
}

function placeAsset(exam, a, q, p) {
  detachAsset(exam, a);
  (p ? p.assets : q.assets).push(a);
  const prev = a.association || {};
  a.association = { ...prev, question_id: q.id, part_id: p ? p.id : null, target: targetName(q, p), confidence: "teacher", method: "teacher",
    evidence: `attached to ${targetName(q, p)} by the teacher` + (prev.evidence && prev.method !== "teacher" ? ` (importer: ${prev.evidence})` : ""),
    suggested_question_id: null, suggested_part_id: null, suggested_target: "" };
  markDirty();
}

function unassignAsset(exam, a, q, p) {
  detachAsset(exam, a);
  exam.unassigned_assets.push(a);
  a.association = { ...(a.association || {}), question_id: null, part_id: null, target: "", confidence: "low", method: "teacher",
    evidence: `removed from ${targetName(q, p)} by the teacher`, suggested_question_id: q.id, suggested_part_id: p ? p.id : null, suggested_target: targetName(q, p) };
  markDirty();
}

function showSourcePage(a) {
  if (!SAFE_PAGE.test(a.page_url || "")) { toast("No preview of the source page is available for this image.", true); return; }
  const wrap = h("div", { class: "page-wrap" }, h("img", { src: a.page_url, alt: `Source page ${a.page}` }));
  if (a.bbox && a.page_size) {
    const [x0, y0, x1, y1] = a.bbox, [W, H] = a.page_size;
    wrap.append(h("div", { class: "bbox", title: "Where this image is on the page",
      style: { left: `${(100 * x0) / W}%`, top: `${(100 * y0) / H}%`, width: `${(100 * (x1 - x0)) / W}%`, height: `${(100 * (y1 - y0)) / H}%` } }));
  }
  const close = () => { ov.remove(); document.removeEventListener("keydown", esc); };
  const esc = (e) => { if (e.key === "Escape") close(); };
  const ov = h("div", { class: "modal-bg", role: "dialog", "aria-modal": "true", "aria-label": `Source page ${a.page}`, onclick: (e) => { if (e.target === ov) close(); } },
    h("div", { class: "modal" },
      h("div", { class: "row" }, h("b", null, `${a.source_document || "Source document"} — page ${a.page}`),
        h("span", { class: "small muted" }, "the outlined area is this image"), h("span", { class: "spacer" }),
        h("button", { class: "btn sm", onclick: close }, "Close")),
      wrap));
  document.addEventListener("keydown", esc);
  document.body.append(ov);
  ov.querySelector("button").focus();
}

function assetMeta(a) {
  const as = a.association || {};
  const [cl, cc] = CONF_LABELS[as.method === "teacher_excluded" ? "teacher" : as.confidence] || ["Not checked", "b-info"];
  return h("div", { class: "asset-meta small" },
    h("div", { class: "row", style: { gap: "4px" } }, h("span", { class: "badge " + cc }, as.method === "teacher_excluded" ? "Not part of any question" : cl),
      a.page ? h("span", { class: "muted" }, `page ${a.page}`) : null, a.figure ? h("span", { class: "muted" }, `· figure ${a.figure}`) : null),
    as.evidence ? h("div", { class: "muted" }, as.evidence) : null);
}

function assetTools(a, extra) {
  return h("div", { class: "row asset-tools" },
    imgOk(a) ? h("a", { class: "btn sm ghost", href: a.url, target: "_blank", rel: "noopener" }, "Open image") : null,
    a.page_url ? h("button", { class: "btn sm ghost", onclick: () => showSourcePage(a) }, `Source page ${a.page || ""}`) : null,
    extra);
}

function targetSelect(exam, label, onpick, current) {
  return h("select", { class: "asset-move", "aria-label": label, onchange: (e) => {
    const t = imageTargets(exam).find((x) => x.key === e.target.value);
    if (t) onpick(t);
  } }, h("option", { value: "" }, label), imageTargets(exam).filter((t) => t.key !== current).map((t) => h("option", { value: t.key }, t.label)));
}

// images attached to a question or one of its parts (editor)
function editorAssets(q, p) {
  const exam = state.exam;
  const list = p ? p.assets : q.assets;
  if (!list || !list.length) return null;
  const redraw = (focusQ) => { drawEditor(exam); setTimeout(() => document.getElementById(`q-${focusQ.id}`)?.scrollIntoView({ block: "center" }), 30); };
  return h("div", { class: "assets" }, list.map((a, i) => h("div", { class: "asset-card" + (a.association?.confidence === "medium" ? " check" : "") },
    assetFigure(a), assetMeta(a),
    assetTools(a, [
      list.length > 1 ? h("button", { class: "btn sm ghost", "aria-label": "Move image earlier", disabled: i === 0, onclick: () => { [list[i - 1], list[i]] = [list[i], list[i - 1]]; markDirty(); redraw(q); } }, "↑") : null,
      list.length > 1 ? h("button", { class: "btn sm ghost", "aria-label": "Move image later", disabled: i === list.length - 1, onclick: () => { [list[i + 1], list[i]] = [list[i], list[i + 1]]; markDirty(); redraw(q); } }, "↓") : null,
      a.association?.confidence === "medium" ? h("button", { class: "btn sm", onclick: () => { placeAsset(exam, a, q, p); redraw(q); } }, "✓ Correct") : null,
      targetSelect(exam, "Move to…", (t) => { placeAsset(exam, a, t.q, t.p); toast(`Image moved to ${targetName(t.q, t.p)}`); redraw(t.q); }, `${q.id}|${p ? p.id : ""}`),
      h("button", { class: "btn sm ghost danger", onclick: () => { unassignAsset(exam, a, q, p); toast("Image removed from the question — it is under 'Images to assign'"); redraw(q); } }, "Remove"),
    ]))));
}

// images the importer could not match with confidence: shown above the question list until decided
function unassignedPanel(exam) {
  const all = exam.unassigned_assets || [];
  if (!all.length) return null;
  const open = all.filter((a) => a.association?.method !== "teacher_excluded");
  const excluded = all.filter((a) => a.association?.method === "teacher_excluded");
  const redraw = () => drawEditor(exam);
  const card = (a) => {
    const as = a.association || {};
    const sq = exam.questions.find((q) => q.id === as.suggested_question_id);
    const sp = sq && (sq.parts || []).find((p) => p.id === as.suggested_part_id);
    return h("div", { class: "asset-card" }, assetFigure(a), assetMeta(a),
      assetTools(a, [
        sq && as.method !== "teacher_excluded" ? h("button", { class: "btn sm", onclick: () => { placeAsset(exam, a, sq, sp || null); toast(`Image attached to ${targetName(sq, sp)}`); redraw(); } }, `Attach to ${targetName(sq, sp)}`) : null,
        targetSelect(exam, "Attach to…", (t) => { placeAsset(exam, a, t.q, t.p); toast(`Image attached to ${targetName(t.q, t.p)}`); redraw(); }),
        as.method !== "teacher_excluded"
          ? h("button", { class: "btn sm ghost", onclick: () => { a.association = { ...as, method: "teacher_excluded", evidence: "marked by the teacher as not part of any question" }; markDirty(); redraw(); } }, "Not part of a question")
          : h("button", { class: "btn sm ghost", onclick: () => { a.association = { ...as, method: "teacher", evidence: "returned to the queue by the teacher" }; markDirty(); redraw(); } }, "Undo"),
      ]));
  };
  return h("div", { class: "panel unassigned" },
    h("h3", { style: { margin: "0 0 4px" } }, `Images to assign (${open.length})`),
    h("p", { class: "small muted", style: { margin: "0 0 8px" } }, "These images were extracted from the document but could not be matched to a question with confidence, so none of them was attached automatically. "
      + "Check the source page, then attach each one to its question or part, or mark it as not part of any question."),
    open.length ? h("div", { class: "assets" }, open.map(card)) : h("p", { class: "small" }, "All images have been decided."),
    excluded.length ? h("details", null, h("summary", { class: "small muted" }, `${excluded.length} image(s) marked as not part of any question`), h("div", { class: "assets" }, excluded.map(card))) : null);
}

function answerSummary(q) {
  const a = q.answer;
  if (q.type === "true_false") return a.option_ids[0] ? (a.option_ids[0] === "true" ? "True" : "False") : "";
  if (a.option_ids.length) return q.options.filter((o) => a.option_ids.includes(o.id)).map((o) => o.label).join(", ");
  if (Object.keys(a.pairs || {}).length) return Object.entries(a.pairs).map(([l, r]) => `${LETTERS[+l]}→${+r + 1}`).join(", ");
  if (a.text?.length) return a.text.join(" / ");
  return "";
}

function confNode(c) {
  const col = c >= 0.85 ? "var(--ok)" : c >= 0.7 ? "#e0a100" : "var(--err)";
  return h("span", { class: "conf", title: "Extraction confidence" }, h("span", { class: "bar" }, h("span", { style: { width: `${c * 100}%`, background: col } })), pct(c));
}

function questionView(q, lang = null) {
  const exam = state.exam;
  const box = h("div", { class: "qbody" });
  if (q.passage_id) {
    const p = exam.passages.find((x) => x.id === q.passage_id);
    if (p) box.append(h("details", { class: "passage-box" }, h("summary", null, h("b", null, "Passage: "), p.title || "linked passage"), richNode(p.text), assetNodes(p.assets)));
  }
  box.append(richNode(q.text, "div", "qtext"));
  for (const [lg, t] of Object.entries(q.translations || {})) if (t && t !== q.text) box.append(h("div", { class: "qtext alt" }, h("span", { class: "badge b-info" }, LANG_NAMES[lg] || lg), " ", richNode(t, "span")));
  box.append(partsNode(q, (p) => editorAssets(q, p)) || "");
  if (q.assertion || q.reason) box.append(h("div", { class: "ar" }, h("div", null, h("b", null, "Assertion (A): "), richNode(q.assertion, "span")), h("div", null, h("b", null, "Reason (R): "), richNode(q.reason, "span"))));
  if (q.match && (q.match.left.length || q.match.right.length)) {
    const n = Math.max(q.match.left.length, q.match.right.length);
    const g = h("div", { class: "match-grid" }, h("div", { class: "col-h" }, "Column I"), h("div", { class: "col-h" }, "Column II"));
    for (let i = 0; i < n; i++) {
      const lt = (q.match.left_translations && Object.values(q.match.left_translations)[0]) || [];
      const rt = (q.match.right_translations && Object.values(q.match.right_translations)[0]) || [];
      g.append(h("div", { class: "cell" }, h("b", null, LETTERS[i], ". "), richNode(q.match.left[i] || "", "span"), lt[i] ? h("div", { class: "small muted" }, richNode(lt[i], "span")) : null),
        h("div", { class: "cell" }, h("b", null, i + 1, ". "), richNode(q.match.right[i] || "", "span"), rt[i] ? h("div", { class: "small muted" }, richNode(rt[i], "span")) : null));
    }
    box.append(g);
  }
  if (q.type === "true_false") {
    box.append(h("ul", { class: "opts" }, ["true", "false"].map((v) => h("li", { class: q.answer.option_ids[0] === v ? (q.answer.status === "uncertain" ? "uncertain" : "correct") : "" },
      h("span", { class: "opt-label" }, q.answer.option_ids[0] === v ? "✓" : "○"), v === "true" ? "True" : "False"))));
  } else if (q.options.length) {
    box.append(h("ul", { class: "opts" }, q.options.map((o) => {
      const correct = q.answer.option_ids.includes(o.id);
      return h("li", { class: correct ? (q.answer.status === "uncertain" ? "uncertain" : "correct") : "" },
        h("span", { class: "opt-label" }, o.label || "•"), h("div", null, richNode(o.text, "span"),
          Object.entries(o.translations || {}).filter(([, t]) => t && t !== o.text).map(([lg, t]) => h("div", { class: "small muted" }, richNode(t, "span")))),
        correct ? h("span", { class: "badge " + (q.answer.status === "uncertain" ? "b-warn" : "b-ok"), style: { marginLeft: "auto" } }, q.answer.status === "uncertain" ? "possible answer" : "correct") : null);
    })));
  }
  if (q.answer.text?.length && !q.options.length) box.append(h("div", { class: "small", style: { marginTop: "6px" } }, h("b", null, "Answer / model answer: "), q.answer.text.join(" / ")));
  if (q.answer.pairs && Object.keys(q.answer.pairs).length && !q.options.length) box.append(h("div", { class: "small", style: { marginTop: "6px" } }, h("b", null, "Correct matching: "), answerSummary(q)));
  box.append(editorAssets(q, null) || "");
  if (q.explanation) box.append(h("div", { class: "small muted", style: { marginTop: "6px" } }, h("b", null, "Explanation: "), richNode(q.explanation, "span")));
  const ocrLines = q.metadata?.ocr_uncertain_lines;
  if (ocrLines?.length) box.append(h("div", { class: "small", style: { marginTop: "6px", color: "var(--warn)" } }, "Low-confidence OCR lines: ",
    ocrLines.map((l) => h("span", { class: "badge b-warn", style: { marginRight: "4px" } }, `“${l.text.slice(0, 50)}” ${pct(l.confidence)}`))));
  const issues = (q.validation?.issues || []);
  if (issues.length) box.append(h("ul", { class: "issues" }, issues.map((i) => h("li", { class: i.blocking ? "error" : i.severity }, i.message))));
  const s = q.source || {};
  box.append(h("div", { class: "src" }, "Source: ", h("b", null, s.document || "?"), s.page ? ` · page ${s.page}` : "", s.locator && s.locator !== `page ${s.page}` ? ` · ${s.locator}` : "",
    q.answer.note ? h("div", null, "Answer evidence: ", q.answer.raw ? h("span", { class: "mono" }, q.answer.raw, " ") : "", "— ", q.answer.note) : null,
    s.excerpt ? h("details", null, h("summary", null, "Raw source excerpt"), h("div", { class: "mono" }, s.excerpt)) : null));
  return box;
}

function questionCard(q, secs) {
  const exam = state.exam;
  const idx = exam.questions.indexOf(q);
  const isOpen = ed.open.has(q.id);
  const vs = q.validation?.status || "needs_review";
  const [alabel, acls] = ANSWER_LABELS[q.answer.status] || ["?", "b-info"];
  const card = h("div", { class: `qcard st-${vs}`, id: `q-${q.id}` });
  const redraw = () => { const nc = questionCard(q, secs); card.replaceWith(nc); };
  const head = h("div", { class: "qhead" },
    h("span", { class: "qnum" }, `#${idx + 1}`),
    h("span", { class: "small muted" }, q.number ? `src Q${q.number}` : ""),
    h("span", { class: "badge b-brand" }, TYPE_LABELS[q.type] || q.type),
    h("span", { class: "badge " + acls }, alabel, answerSummary(q) ? `: ${answerSummary(q)}` : ""),
    h("span", { class: "badge " + (vs === "ok" ? "b-ok" : vs === "error" ? "b-err" : "b-warn") }, vs === "ok" ? "✓ valid" : vs === "error" ? "error" : "review"),
    q.metadata?.reviewed ? h("span", { class: "badge b-info" }, "reviewed") : null,
    isBlocking(q) ? h("span", { class: "badge b-err", title: "Suspect equation or symbol: review it before the examination can be generated" }, "⛔ blocks generation") : null,
    confNode(q.confidence),
    h("span", { class: "small muted" }, `${q.marks} mark${q.marks === 1 ? "" : "s"}`),
    q.section_id && secs[q.section_id] ? h("span", { class: "small muted", title: secs[q.section_id].title }, "· ", secs[q.section_id].title.slice(0, 28)) : null,
    h("span", { class: "spacer" }),
    h("span", { class: "qactions" },
      h("button", { class: "btn sm ghost", title: "Move up", "aria-label": "Move question up", disabled: idx === 0, onclick: () => move(-1) }, "↑"),
      h("button", { class: "btn sm ghost", title: "Move down", "aria-label": "Move question down", disabled: idx === exam.questions.length - 1, onclick: () => move(1) }, "↓"),
      h("button", { class: "btn sm" + (isOpen ? " primary" : ""), "aria-expanded": isOpen ? "true" : "false", onclick: () => { isOpen ? ed.open.delete(q.id) : ed.open.add(q.id); redraw(); } }, isOpen ? "Done" : "Edit"),
      h("button", { class: "btn sm ghost danger", onclick: () => { if (confirm("Delete this question?")) { exam.questions.splice(exam.questions.indexOf(q), 1); markDirty(); card.remove(); } } }, "Delete")));
  card.append(head, reviewGatePanel(q, redraw) || "", questionView(q));
  if (isOpen) card.append(editBox(q, redraw));

  function move(d) {
    const i = exam.questions.indexOf(q);
    const j = i + d;
    if (j < 0 || j >= exam.questions.length) return;
    [exam.questions[i], exam.questions[j]] = [exam.questions[j], exam.questions[i]];
    markDirty();
    drawEditor(exam);
    setTimeout(() => document.getElementById(`q-${q.id}`)?.scrollIntoView({ block: "center" }), 30);
  }
  return card;
}

function teacherSetAnswer(q) {
  q.answer.status = (q.answer.option_ids.length || q.answer.text.length || Object.keys(q.answer.pairs).length) ? "teacher_confirmed" : "missing";
  q.answer.note = q.answer.status === "teacher_confirmed" ? "set by teacher in the review editor" : "";
}

function richArea(value, onchange, rows = 3) {
  const ta = h("textarea", { rows, value: value || "" });
  const prev = h("div", { class: "preview-box small" }, richNode(value));
  const wrapSel = (tag) => {
    const s = ta.selectionStart, e = ta.selectionEnd;
    ta.value = ta.value.slice(0, s) + `<${tag}>` + ta.value.slice(s, e) + `</${tag}>` + ta.value.slice(e);
    ta.dispatchEvent(new Event("input"));
  };
  ta.addEventListener("input", () => { onchange(ta.value); prev.replaceChildren(richNode(ta.value)); });
  return h("div", { class: "grid", style: { gap: "4px" } },
    h("div", { class: "toolbar" }, h("button", { class: "btn sm", type: "button", onclick: () => wrapSel("sub") }, "X₂ sub"), h("button", { class: "btn sm", type: "button", onclick: () => wrapSel("sup") }, "X² sup"),
      h("button", { class: "btn sm", type: "button", "aria-label": "Bold", onclick: () => wrapSel("b") }, "B"), h("span", { class: "small muted toolbar-hint" }, " formatting tags such as <sub>, <sup>, <b> are kept; everything else is stripped")),
    ta, h("div", { class: "small muted" }, "Preview:"), prev);
}

function editBox(q, redraw) {
  const exam = state.exam;
  const box = h("div", { class: "edit-box" });
  const change = () => markDirty();

  const typeSel = h("select", { onchange: (e) => {
    const t = e.target.value;
    q.type = t;
    if (t === "true_false") { q.answer.option_ids = q.answer.option_ids.filter((x) => x === "true" || x === "false"); }
    else q.answer.option_ids = q.answer.option_ids.filter((x) => q.options.some((o) => o.id === x));
    if (["mcq_single", "mcq_multi", "assertion_reason"].includes(t) && q.options.length < 2) {
      while (q.options.length < 4) q.options.push({ id: newId("opt"), label: LETTERS[q.options.length], text: "", translations: {} });
    }
    if (t === "match_following" && !q.match) q.match = { left: ["", ""], right: ["", ""], left_translations: {}, right_translations: {} };
    q.metadata.reviewed = true;
    change(); redraw();
  } }, Object.entries(TYPE_LABELS).map(([k, v]) => h("option", { value: k, selected: q.type === k }, v)));

  // a question made of parts carries its parts' marks: one alternative's marks for "(a) OR (b)", the sum otherwise
  const partsTotal = () => {
    if (!q.parts?.length || q.parts.some((p) => p.marks === null || p.marks === undefined)) return null;
    const m = q.parts.map((p) => Number(p.marks));
    return q.part_mode === "alternatives" ? Math.max(...m) : m.reduce((a, b) => a + b, 0);
  };
  const syncMarks = () => { const t = partsTotal(); if (t !== null) q.marks = t; };
  const derived = partsTotal() !== null;
  const marks = h("input", { type: "number", min: 0, step: 0.5, value: q.marks, disabled: derived,
    title: derived ? (q.part_mode === "alternatives" ? "Set by the part marks: the student answers one alternative, so it counts once" : "Set by the part marks (sum of the parts)") : "",
    onchange: (e) => { q.marks = parseFloat(e.target.value) || 0; change(); redraw(); } });
  const secSel = h("select", { onchange: (e) => { q.section_id = e.target.value || null; change(); } }, h("option", { value: "" }, "(no section)"),
    exam.sections.map((s) => h("option", { value: s.id, selected: q.section_id === s.id }, s.title.slice(0, 60))));

  box.append(h("div", { class: "grid cols-3" }, h("label", { class: "field" }, "Question type", typeSel), h("label", { class: "field" }, "Marks", marks), h("label", { class: "field" }, "Section", secSel)));
  box.append(h("label", { class: "field" }, q.parts?.length ? "Common question text (before the parts, may be empty)" : "Question text", richArea(q.text, (v) => { q.text = v; change(); })));
  if (q.parts?.length) {
    box.append(h("label", { class: "field" }, "Parts", h("select", { onchange: (e) => { q.part_mode = e.target.value; syncMarks(); change(); redraw(); } },
      h("option", { value: "alternatives", selected: q.part_mode === "alternatives" }, "Alternatives — the student answers one (printed with OR)"),
      h("option", { value: "all", selected: q.part_mode !== "alternatives" }, "Sub-parts — the student answers all of them"))));
    for (const p of q.parts) {
      box.append(h("div", { class: "part-edit" },
        h("div", { class: "grid cols-3" },
          h("label", { class: "field" }, "Part label", h("input", { type: "text", maxlength: 4, value: p.label, oninput: (e) => { p.label = e.target.value.trim(); change(); } })),
          h("label", { class: "field" }, "Part marks", h("input", { type: "number", min: 0, step: 0.5, value: p.marks ?? "", onchange: (e) => { p.marks = e.target.value === "" ? null : parseFloat(e.target.value); syncMarks(); change(); redraw(); } }))),
        h("label", { class: "field" }, `Part (${p.label || "?"}) text`, richArea(p.text, (v) => { p.text = v; change(); }, 2))));
    }
  }
  for (const lg of Object.keys(q.translations || {})) {
    box.append(h("label", { class: "field" }, `Question text — ${LANG_NAMES[lg] || lg}`, richArea(q.translations[lg], (v) => { q.translations[lg] = v; if (lg === "en") q.text = v; change(); }, 2)));
  }
  if (q.type === "assertion_reason") {
    box.append(h("div", { class: "grid cols-2" },
      h("label", { class: "field" }, "Assertion (A)", h("textarea", { rows: 2, value: plain(q.assertion), oninput: (e) => { q.assertion = e.target.value; change(); } })),
      h("label", { class: "field" }, "Reason (R)", h("textarea", { rows: 2, value: plain(q.reason), oninput: (e) => { q.reason = e.target.value; change(); } }))));
  }

  // ---- options / answers
  const multi = q.type === "mcq_multi";
  if (["mcq_single", "mcq_multi", "assertion_reason", "match_following"].includes(q.type)) {
    const optWrap = h("div", { class: "grid", style: { gap: "6px" } });
    const drawOpts = () => {
      optWrap.replaceChildren(h("div", { class: "small muted" }, multi ? "Options — tick every correct option" : "Options — select the correct option"));
      q.options.forEach((o, i) => {
        const sel = h("input", { type: multi ? "checkbox" : "radio", name: `ans-${q.id}`, checked: q.answer.option_ids.includes(o.id), title: "Correct answer",
          onchange: () => {
            if (multi) q.answer.option_ids = q.options.filter((x, j) => optWrap.querySelectorAll(`input[name=ans-${q.id}]`)[j].checked).map((x) => x.id);
            else q.answer.option_ids = [o.id];
            teacherSetAnswer(q); change(); redraw();
          } });
        optWrap.append(h("div", { class: "opt-edit" }, sel, h("b", null, o.label),
          h("input", { type: "text", value: o.text, oninput: (e) => { o.text = e.target.value; change(); } }),
          h("div", { class: "row opt-actions" },
            h("button", { class: "btn sm ghost", "aria-label": `Move option ${o.label} up`, disabled: i === 0, onclick: () => { [q.options[i - 1], q.options[i]] = [q.options[i], q.options[i - 1]]; relabel(); change(); drawOpts(); } }, "↑"),
            h("button", { class: "btn sm ghost danger", "aria-label": `Remove option ${o.label}`, onclick: () => { q.options.splice(i, 1); q.answer.option_ids = q.answer.option_ids.filter((x) => x !== o.id); relabel(); change(); drawOpts(); } }, "✕"))));
      });
      optWrap.append(h("div", { class: "row" },
        h("button", { class: "btn sm", onclick: () => { q.options.push({ id: newId("opt"), label: LETTERS[q.options.length] || String(q.options.length + 1), text: "", translations: {} }); change(); drawOpts(); } }, "+ Add option"),
        q.type === "assertion_reason" ? h("button", { class: "btn sm", onclick: () => {
          if (q.options.length && !confirm("Replace the current options with the four standard assertion–reason options?")) return;
          q.options = AR_OPTIONS.map((t, i) => ({ id: newId("opt"), label: LETTERS[i], text: t, translations: {} })); q.answer.option_ids = []; teacherSetAnswer(q); change(); drawOpts(); } }, "Insert standard A/R options") : null,
        q.answer.option_ids.length ? h("button", { class: "btn sm ghost", onclick: () => { q.answer.option_ids = []; teacherSetAnswer(q); change(); redraw(); } }, "Clear answer") : null));
    };
    const relabel = () => q.options.forEach((o, i) => (o.label = LETTERS[i] || String(i + 1)));
    drawOpts();
    box.append(optWrap);
  }
  if (q.type === "match_following") {
    q.match = q.match || { left: [], right: [], left_translations: {}, right_translations: {} };
    const mw = h("div", { class: "grid", style: { gap: "6px" } });
    const drawMatch = () => {
      const n = Math.max(q.match.left.length, q.match.right.length);
      mw.replaceChildren(h("div", { class: "small muted" }, "Matching lists" + (q.options.length ? " (students choose one of the code options above)" : " — choose the correct partner for each item")));
      for (let i = 0; i < n; i++) {
        const pairSel = q.options.length ? null : h("select", { onchange: (e) => { if (e.target.value === "") delete q.answer.pairs[i]; else q.answer.pairs[i] = +e.target.value; teacherSetAnswer(q); change(); } },
          h("option", { value: "" }, "correct match…"), q.match.right.map((r, j) => h("option", { value: j, selected: q.answer.pairs[i] === j }, `${j + 1}. ${plain(r).slice(0, 30)}`)));
        mw.append(h("div", { class: "row match-edit" }, h("b", null, LETTERS[i] || i + 1),
          h("input", { type: "text", style: { flex: 1 }, value: plain(q.match.left[i] || ""), oninput: (e) => { q.match.left[i] = e.target.value; change(); } }),
          h("b", null, i + 1),
          h("input", { type: "text", style: { flex: 1 }, value: plain(q.match.right[i] || ""), oninput: (e) => { q.match.right[i] = e.target.value; change(); } }),
          pairSel));
      }
      mw.append(h("div", { class: "row" }, h("button", { class: "btn sm", onclick: () => { q.match.left.push(""); q.match.right.push(""); change(); drawMatch(); } }, "+ Add row"),
        n ? h("button", { class: "btn sm ghost danger", onclick: () => { q.match.left.pop(); q.match.right.pop(); delete q.answer.pairs[n - 1]; change(); drawMatch(); } }, "Remove last row") : null));
    };
    drawMatch();
    box.append(mw);
  }
  if (q.type === "true_false") {
    box.append(h("div", { class: "row" }, h("span", { class: "small muted" }, "Correct answer:"),
      ["true", "false"].map((v) => h("label", { class: "check" }, h("input", { type: "radio", name: `tf-${q.id}`, checked: q.answer.option_ids[0] === v,
        onchange: () => { q.answer.option_ids = [v]; teacherSetAnswer(q); change(); redraw(); } }), v === "true" ? "True" : "False")),
      h("button", { class: "btn sm ghost", onclick: () => { q.answer.option_ids = []; teacherSetAnswer(q); change(); redraw(); } }, "Clear")));
  }
  if (["fill_blank", "numerical", "short_answer", "long_answer", "case_based", "image_based", "unclassified"].includes(q.type)) {
    box.append(h("label", { class: "field" }, q.type === "fill_blank" ? "Accepted answers (separate alternatives with |) — used for automatic marking"
      : q.type === "numerical" ? "Correct value with unit, e.g. 3 A (the value after the last “=” is used; a different value goes to the teacher)"
      : "Model answer (optional, shown to the teacher when marking)",
      h("input", { type: "text", value: (q.answer.text || []).join(" | "), onchange: (e) => { q.answer.text = e.target.value.split("|").map((s) => s.trim()).filter(Boolean); teacherSetAnswer(q); change(); redraw(); } })));
  }
  if (exam.passages.length) {
    box.append(h("label", { class: "field" }, "Linked passage", h("select", { onchange: (e) => { q.passage_id = e.target.value || null; change(); } }, h("option", { value: "" }, "(none)"),
      exam.passages.map((p) => h("option", { value: p.id, selected: q.passage_id === p.id }, (p.title || plain(p.text)).slice(0, 60))))));
  }
  box.append(h("label", { class: "field" }, "Explanation (optional)", h("textarea", { rows: 2, value: plain(q.explanation), oninput: (e) => { q.explanation = e.target.value; change(); } })));
  box.append(h("div", { class: "row" },
    ["extracted", "uncertain"].includes(q.answer.status) && (q.answer.option_ids.length || q.answer.text.length || Object.keys(q.answer.pairs).length)
      ? h("button", { class: "btn sm primary", onclick: () => { q.answer.status = "teacher_confirmed"; q.answer.note = (q.answer.note ? q.answer.note + "; " : "") + "confirmed by teacher"; change(); redraw(); } }, "✓ Confirm this answer") : null,
    h("label", { class: "check small", title: hasContentReview(q) ? "Equation checks are not cleared by this box: use the review buttons at the top of the question" : "" },
      h("input", { type: "checkbox", checked: !!q.metadata.reviewed, onchange: (e) => { q.metadata.reviewed = e.target.checked; change(); } }), "Mark extraction warnings as reviewed"),
    h("span", { class: "spacer" }),
    h("button", { class: "btn sm", onclick: async () => { await saveExam(); ed.open.add(q.id); drawEditor(state.exam); setTimeout(() => document.getElementById(`q-${q.id}`)?.scrollIntoView({ block: "center" }), 30); } }, "Save & re-validate")));
  return box;
}

// ================================================================== CONFIG ===
async function viewConfig(id) {
  renderStepper("config");
  const exam = await loadExam(id);
  const s = exam.settings;
  const st = exam.stats || {};
  const secCount = {};
  for (const q of exam.questions) secCount[q.section_id || ""] = (secCount[q.section_id || ""] || 0) + 1;
  const included = new Set(s.included_sections.length ? s.included_sections : exam.sections.map((x) => x.id));
  const f = {
    title: h("input", { type: "text", value: exam.title }), subject: h("input", { type: "text", value: exam.subject }),
    institution: h("input", { type: "text", value: exam.institution || "", placeholder: "not in the source" }),
    level: h("input", { type: "text", value: exam.academic_level || "", placeholder: "e.g. Grade 12" }),
    duration: h("input", { type: "number", min: 1, value: exam.duration_minutes }),
    total: h("input", { type: "number", min: 0, value: exam.total_marks ?? "", placeholder: `computed: ${st.computed_total_marks}` }),
    instructions: h("textarea", { rows: 5, value: exam.instructions }),
    limit: h("input", { type: "number", min: 1, value: s.question_limit ?? "", placeholder: "all" }),
    shuffleQ: h("input", { type: "checkbox", checked: s.shuffle_questions }), shuffleO: h("input", { type: "checkbox", checked: s.shuffle_options }),
    neg: h("input", { type: "checkbox", checked: s.negative_marking.enabled }), negVal: h("input", { type: "number", min: 0, max: 1, step: 0.05, value: s.negative_marking.per_wrong }),
    showRes: h("input", { type: "checkbox", checked: s.show_results_to_student }), langSwitch: h("input", { type: "checkbox", checked: s.allow_language_switch }),
    lang: h("select", null, exam.languages.map((l) => h("option", { value: l, selected: s.default_language === l }, LANG_NAMES[l] || l))),
  };
  const secBoxes = exam.sections.map((sec) => h("label", { class: "check" }, h("input", { type: "checkbox", value: sec.id, checked: included.has(sec.id) }), `${sec.title} `, h("span", { class: "muted small" }, `(${secCount[sec.id] || 0})`)));
  const readiness = h("div");
  const genInfo = h("div", { class: "small genbar-info" });
  const genBtns = [];  // the same action is offered in the readiness panel (wide screens) and in a sticky bottom bar (phones)
  let readyBlocked = false;
  function computeReadiness() {
    const inc = exam.sections.length ? new Set(secBoxes.map((l) => l.querySelector("input")).filter((i) => i.checked).map((i) => i.value)) : null;
    const pool = exam.questions.filter((q) => !inc || !exam.sections.length || inc.has(q.section_id));
    const errs = pool.filter((q) => q.validation.status === "error");
    const usable = pool.length - errs.length;
    const lim = parseInt(f.limit.value) || null;
    const n = lim ? Math.min(lim, usable) : usable;
    const noKey = pool.filter((q) => OBJECTIVE.has(q.type) && !["extracted", "teacher_confirmed"].includes(q.answer.status)).length;
    const subj = pool.filter((q) => !OBJECTIVE.has(q.type)).length;
    const blocked = pool.filter((q) => q.validation.status !== "error" && isBlocking(q));
    readyBlocked = blocked.length > 0;
    genBtns.forEach((b) => { b.disabled = readyBlocked; b.title = readyBlocked ? "Review the questions that block generation first" : ""; });
    genInfo.textContent = blocked.length ? `${blocked.length} question${blocked.length === 1 ? "" : "s"} must be reviewed first`
      : n === 0 ? "No questions available" : `${n} question${n === 1 ? "" : "s"} ready${errs.length ? ` · ${errs.length} excluded` : ""}`;
    genInfo.style.color = n === 0 || blocked.length ? "var(--err)" : "";
    setKids(readiness, h("div", { class: "stat-grid sg-2" },
      statBox(n, "questions in the generated exam"), statBox(errs.length, "excluded (validation errors)"),
      statBox(noKey, "objective without trusted key → manual marking"), statBox(subj, "subjective → teacher evaluation")),
      blocked.length ? h("div", { class: "gate gate-block", role: "alert" },
        h("div", { class: "gate-title" }, `⛔ Generation is locked: ${blocked.length} question${blocked.length === 1 ? "" : "s"} may contain corrupted equations or symbols`),
        h("p", { class: "small" }, blocked.map((q) => `Q${q.number || exam.questions.indexOf(q) + 1}`).join(", "),
          " — correct and confirm each one in the review editor, or publish it as extracted. You can also leave its section out."),
        h("a", { class: "btn sm", href: `#/exam/${exam.id}/edit`, onclick: () => { ed.filter.status = "blocking"; ed.page = 0; } }, "Review them")) : null,
      errs.length ? h("p", { class: "small", style: { color: "var(--err)" } }, `${errs.length} question(s) have validation errors and will be left out. Fix them in the editor to include them.`) : null,
      n === 0 ? h("p", { class: "small", style: { color: "var(--err)" } }, "No questions available — include a section or fix errors.") : null);
  }
  [...secBoxes.map((l) => l.querySelector("input")), f.limit].forEach((el) => el.addEventListener("input", computeReadiness));
  computeReadiness();

  function collect() {
    exam.title = f.title.value.trim() || exam.title;
    exam.subject = f.subject.value.trim();
    exam.institution = f.institution.value.trim();
    exam.academic_level = f.level.value.trim();
    exam.duration_minutes = Math.max(1, parseInt(f.duration.value) || 60);
    exam.total_marks = f.total.value === "" ? null : parseFloat(f.total.value);
    exam.instructions = f.instructions.value;
    s.question_limit = parseInt(f.limit.value) || null;
    s.shuffle_questions = f.shuffleQ.checked;
    s.shuffle_options = f.shuffleO.checked;
    s.negative_marking.enabled = f.neg.checked;
    s.negative_marking.per_wrong = parseFloat(f.negVal.value) || 0;
    s.show_results_to_student = f.showRes.checked;
    s.allow_language_switch = f.langSwitch.checked;
    s.default_language = f.lang.value;
    const chosen = secBoxes.map((l) => l.querySelector("input")).filter((i) => i.checked).map((i) => i.value);
    s.included_sections = chosen.length === exam.sections.length ? [] : chosen;
    state.dirty = true;
  }
  const setGen = (busy) => genBtns.forEach((b) => { b.disabled = busy || readyBlocked; b.textContent = busy ? "Generating…" : "Generate Examination"; });
  async function generate() {
    collect();
    setGen(true);
    try {
      await saveExam(true);
      const paper = await api(`/api/exams/${exam.id}/generate`, { method: "POST" });
      sessionStorage.setItem("lastPaper", paper.paper_id);
      sessionStorage.removeItem(`exam-state-${paper.paper_id}`);
      location.hash = `#/paper/${paper.paper_id}`;
    } catch (e) { toast(e.message, true); setGen(false); }
  }
  const genButton = () => { const b = h("button", { class: "btn primary big", onclick: generate }, "Generate Examination"); genBtns.push(b); return b; };
  const genBtn = genButton();

  $app.replaceChildren(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Examination configuration"), h("p", null, "Settings for the student-facing examination generated from the reviewed content.")),
      h("span", { class: "spacer" }), h("a", { class: "btn", href: `#/exam/${exam.id}/edit` }, "← Back to review")),
    h("div", { class: "grid cols-2" },
      h("div", { class: "panel grid" },
        h("h3", null, "Examination details"),
        h("label", { class: "field" }, "Examination title", f.title),
        h("div", { class: "grid cols-2" }, h("label", { class: "field" }, "Institution", f.institution), h("label", { class: "field" }, "Academic level", f.level)),
        h("div", { class: "grid cols-2" }, h("label", { class: "field" }, "Subject", f.subject), h("label", { class: "field" }, "Duration (minutes)", f.duration)),
        (exam.metadata && (exam.metadata.subtitle || exam.metadata.candidate_fields.length || Object.keys(exam.metadata.fields).length))
          ? h("div", { class: "small muted" }, "From the paper header: ",
            [exam.metadata.subtitle, ...Object.entries(exam.metadata.fields).map(([k, v]) => `${k}: ${v}`),
              exam.metadata.candidate_fields.length ? `candidate fields: ${exam.metadata.candidate_fields.join(", ")}` : ""].filter(Boolean).join(" · ")) : null,
        h("div", { class: "grid cols-2" }, h("label", { class: "field" }, `Total marks (declared; computed from questions: ${st.computed_total_marks})`, f.total),
          h("label", { class: "field" }, "Default language", f.lang)),
        h("label", { class: "field" }, "Instructions for students", f.instructions)),
      h("div", { class: "grid" },
        h("div", { class: "panel grid" }, h("h3", null, "Question selection & behaviour"),
          exam.sections.length ? h("div", { class: "grid", style: { gap: "4px" } }, h("div", { class: "small muted" }, "Include sections / question banks"), secBoxes) : null,
          h("label", { class: "field" }, "Number of questions (blank = all; picked at random if shuffling)", f.limit),
          h("label", { class: "check" }, f.shuffleQ, "Randomise question order"),
          h("label", { class: "check" }, f.shuffleO, "Randomise option order (MCQs)"),
          h("div", { class: "row" }, h("label", { class: "check" }, f.neg, "Negative marking"), h("span", { class: "small muted" }, "fraction of the question's marks per wrong answer:"), h("div", { style: { width: "90px" } }, f.negVal)),
          h("label", { class: "check" }, f.showRes, "Show score and correct answers after submission"),
          exam.languages.length > 1 ? h("label", { class: "check" }, f.langSwitch, `Allow students to switch language (${exam.languages.map((l) => LANG_NAMES[l] || l).join(" / ")})`) : null),
        h("div", { class: "panel" }, h("h3", null, "Readiness"), readiness,
          h("div", { class: "row desk-only", style: { marginTop: "12px" } }, h("span", { class: "spacer" }), genBtn)),
        (exam.teacher_material || []).length ? h("details", { class: "panel" },
          h("summary", null, h("b", null, `Teacher-only material from the source (${exam.teacher_material.length})`), h("span", { class: "small muted" }, " — never included in the student exam")),
          exam.teacher_material.map((m) => h("div", { style: { marginTop: "10px" } },
            h("div", { class: "small" }, h("span", { class: "badge b-info" }, m.kind.replace("_", " ")), " ", m.title || ""),
            m.text ? richNode(m.text, "div") : null))) : null)),
    h("div", { class: "genbar mob-only" }, genInfo, genButton()));
  computeReadiness();  // again, now that both Generate buttons exist, so a locked examination starts locked
}

// ============================================================ STUDENT EXAM ===
async function viewPaper(paperId) {
  renderStepper("paper");
  const paper = await api(`/api/papers/${paperId}`);
  sessionStorage.setItem("lastPaper", paperId);
  state.lastExamId = paper.exam_id;
  sessionStorage.setItem("lastExamId", paper.exam_id);
  const key = `exam-state-${paperId}`;
  const S = JSON.parse(sessionStorage.getItem(key) || "null") || { started: null, cur: 0, resp: {}, marked: {}, lang: paper.default_language || "en", result: null };
  const persist = () => sessionStorage.setItem(key, JSON.stringify(S));
  document.querySelector(".exam-shell")?.remove();
  const qs = paper.questions;
  const passages = Object.fromEntries(paper.passages.map((p) => [p.id, p]));
  const sections = Object.fromEntries(paper.sections.map((s) => [s.id, s]));
  let timerInt = null;

  if (S.result) return showResult(S.result);
  if (!S.started) return startScreen();
  return runExam();

  function shell(...content) {
    document.querySelector(".exam-shell")?.remove();
    clearInterval(timerInt);
    const sh = h("div", { class: "exam-shell" }, ...content);
    document.body.append(sh);
    return sh;
  }
  function exitPreview() { clearInterval(timerInt); document.querySelector(".exam-shell")?.remove(); location.hash = `#/exam/${paper.exam_id}/config`; }
  function topBar(extra) {
    return h("div", { class: "exam-top" }, h("div", { class: "exam-title" }, h("div", { class: "t" }, paper.title),
      h("div", { class: "small muted exam-meta" }, h("span", { class: "exam-mob" }, "Preview · "), [paper.subject, `${qs.length} questions`, `${paper.total_marks} marks`].filter(Boolean).join(" · "))),
      h("span", { class: "spacer" }), extra, h("span", { class: "badge b-info exam-badge", title: "This is a preview; the controlled examination environment is not part of this demo." }, "Preview mode"),
      h("button", { class: "btn sm exam-exit", onclick: exitPreview }, h("span", { class: "exam-desk" }, "Exit preview"), h("span", { class: "exam-mob" }, "Exit")));
  }
  function langSwitch(onchange, cls = "") {
    if (paper.languages.length < 2 || !paper.allow_language_switch) return null;
    const opts = [...paper.languages, "both"];
    const wrap = h("div", { class: ("lang-switch " + cls).trim(), role: "group", "aria-label": "Question language" }, opts.map((l) => h("button", { class: S.lang === l ? "on" : "", "data-lang": l, "aria-pressed": S.lang === l ? "true" : "false", onclick: () => {
      S.lang = l; persist();
      // there may be two switches (header on wide screens, above the question on phones): keep both in step
      document.querySelectorAll(".exam-shell .lang-switch button").forEach((b) => { b.classList.toggle("on", b.dataset.lang === l); b.setAttribute("aria-pressed", b.dataset.lang === l ? "true" : "false"); });
      onchange();
    } }, l === "both" ? "Both" : LANG_NAMES[l] || l)));
    return wrap;
  }
  function tr(text, translations) {
    // returns [primary, secondary|null] in the selected language mode
    const t = translations || {};
    if (S.lang === "both") {
      const others = Object.entries(t).filter(([, v]) => v && plain(v) !== plain(text));
      return [text, others.length ? others[0][1] : null];
    }
    return [t[S.lang] || text, null];
  }

  function startScreen() {
    const instr = paper.instructions ? h("div", { style: { whiteSpace: "pre-wrap" } }, paper.instructions) : h("p", { class: "muted" }, "No special instructions.");
    shell(topBar(), h("div", { class: "exam-scroll", style: { overflow: "auto" } }, h("div", { class: "panel start-card" },
      h("h1", null, paper.title), h("p", { class: "muted" }, paper.subject),
      h("div", { class: "stat-grid sg-4" }, statBox(qs.length, "questions"), statBox(paper.total_marks, "marks"), statBox(`${paper.duration_minutes} min`, "duration"),
        statBox(paper.negative_marking.enabled ? `−${paper.negative_marking.per_wrong}` : "none", "negative marking")),
      h("h3", { style: { marginTop: "16px" } }, "Instructions"), instr,
      h("p", { class: "small muted" }, `Generated from “${paper.source_document}” (${(paper.source_format || "").toUpperCase()}). Every question below is taken from that document.`),
      h("div", { class: "row start-go" }, h("span", { class: "spacer" }), h("button", { class: "btn primary big", onclick: () => { S.started = Date.now(); persist(); runExam(); } }, "Start examination")))));
  }

  function isAnswered(q) {
    const r = S.resp[q.id];
    if (r === undefined || r === null || r === "") return false;
    if (Array.isArray(r)) return r.length > 0;
    if (typeof r === "object") return Object.values(r).some((v) => v !== "" && v !== null && v !== undefined);
    return String(r).trim() !== "";
  }

  function runExam() {
    const timerEl = h("span", { class: "timer", role: "timer", "aria-label": "Time remaining" }, "--:--");
    const qMain = h("div", { class: "qpane-main" });
    const qHead = h("div", { class: "qpane-head" });
    const palette = h("div", { class: "palette", id: "exam-palette" });
    const progress = h("span");
    const foot = h("div", { class: "qpane-foot" });
    // phones / small screens: the palette is a pull-up drawer opened from the bottom bar
    const palBackdrop = h("div", { class: "pal-backdrop", onclick: () => setPal(false) });
    const sh = shell(topBar(h("div", { class: "row exam-tools" }, langSwitch(() => draw(), "exam-desk"), timerEl)),
      h("div", { class: "exam-body" }, langSwitch(() => draw(), "exam-mob lang-row"), h("div", { class: "qpane" }, qHead, qMain, foot), palette), palBackdrop);
    function setPal(open) {
      sh.classList.toggle("pal-open", open);
      sh.querySelectorAll(".pal-toggle").forEach((b) => b.setAttribute("aria-expanded", open ? "true" : "false"));
      if (open) palette.querySelector(".pal.current")?.focus({ preventScroll: true });
    }

    const endAt = S.started + paper.duration_minutes * 60000;
    const tick = () => {
      const left = Math.max(0, endAt - Date.now());
      const m = Math.floor(left / 60000), sec = Math.floor((left % 60000) / 1000);
      timerEl.textContent = `${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}`;
      timerEl.className = "timer" + (left < 60000 ? " low" : "");
      if (left <= 0) { clearInterval(timerInt); toast("Time is up — submitting automatically"); submit(true); }
    };
    tick();
    timerInt = setInterval(tick, 1000);

    function setResp(q, v) { S.resp[q.id] = v; persist(); drawPalette(); }
    function go(i) {
      S.cur = Math.max(0, Math.min(qs.length - 1, i)); persist(); setPal(false); draw();
      // start each question at its top (the shell scrolls on phones, the question pane on wide screens)
      sh.scrollTop = 0; qMain.scrollTop = 0;
    }

    function draw() {
      const q = qs[S.cur];
      const sec = q.section_id && sections[q.section_id];
      setKids(qHead, h("b", null, `Question ${S.cur + 1} of ${qs.length}`), h("span", { class: "badge b-brand" }, TYPE_LABELS[q.type] || q.type),
        h("span", { class: "small muted" }, `${q.marks} mark${q.marks === 1 ? "" : "s"}`), sec ? h("span", { class: "small muted" }, "· ", sec.title) : null,
        h("span", { class: "spacer" }), q.auto_gradable ? null : h("span", { class: "badge b-info", title: "No trusted answer key; your answer is recorded for the teacher" }, "Teacher-evaluated"));
      qMain.replaceChildren();
      if (q.passage_id && passages[q.passage_id]) {
        const p = passages[q.passage_id];
        qMain.append(h("div", { class: "passage-box" }, h("b", null, p.title || "Passage"), richNode(p.text), assetNodes(p.assets)));
      }
      const [pt, st2] = tr(q.text, q.translations);
      qMain.append(richNode(pt, "div", "qtext"));
      if (st2) qMain.append(richNode(st2, "div", "qtext alt"));
      if (q.assertion || q.reason) qMain.append(h("div", { class: "ar" }, h("div", null, h("b", null, "Assertion (A): "), richNode(q.assertion, "span")), h("div", null, h("b", null, "Reason (R): "), richNode(q.reason, "span"))));
      qMain.append(assetNodes(q.assets) || "");
      qMain.append(partsNode(q, (p) => assetNodes(p.assets)) || "");
      if (q.match && (q.match.left.length || q.match.right.length)) {
        const lt = q.match.left_translations?.[S.lang] || [];
        const rt = q.match.right_translations?.[S.lang] || [];
        const g = h("div", { class: "match-grid" }, h("div", { class: "col-h" }, "Column I"), h("div", { class: "col-h" }, "Column II"));
        const n = Math.max(q.match.left.length, q.match.right.length);
        for (let i = 0; i < n; i++) g.append(h("div", { class: "cell" }, h("b", null, LETTERS[i], ". "), richNode(lt[i] || q.match.left[i] || "", "span")),
          h("div", { class: "cell" }, h("b", null, i + 1, ". "), richNode(rt[i] || q.match.right[i] || "", "span")));
        qMain.append(g);
      }
      qMain.append(h("div", { style: { marginTop: "14px" } }, answerWidget(q)));
      const toggleMark = () => { S.marked[q.id] = !S.marked[q.id]; persist(); drawPalette(); draw(); };
      const clearResp = () => { delete S.resp[q.id]; persist(); draw(); drawPalette(); };
      // phones: review / clear sit under the answers so the sticky bar only holds navigation
      qMain.append(h("div", { class: "row q-tools exam-mob" },
        h("button", { class: "btn" + (S.marked[q.id] ? " marked-on" : ""), "aria-pressed": S.marked[q.id] ? "true" : "false", onclick: toggleMark }, S.marked[q.id] ? "★ Marked for review" : "☆ Mark for review"),
        h("button", { class: "btn ghost", onclick: clearResp }, "Clear response")));
      qMain.append(h("div", { class: "src", style: { marginTop: "18px" } }, "Source: ", q.source.document, q.source.page ? ` · page ${q.source.page}` : "", q.source.locator && q.source.locator !== `page ${q.source.page}` ? ` · ${q.source.locator}` : ""));
      const answered = qs.filter(isAnswered).length;
      foot.replaceChildren(
        h("div", { class: "mini-progress exam-mob", "aria-hidden": "true" }, h("span", { style: { width: `${(100 * answered) / qs.length}%` } })),
        h("button", { class: "btn nav-prev", disabled: S.cur === 0, onclick: () => go(S.cur - 1) }, "‹ Previous"),
        h("button", { class: "btn exam-desk", onclick: toggleMark }, S.marked[q.id] ? "★ Unmark review" : "☆ Mark for review"),
        h("button", { class: "btn ghost exam-desk", onclick: clearResp }, "Clear response"),
        h("span", { class: "spacer" }),
        h("button", { class: "btn pal-toggle exam-mob", "aria-controls": "exam-palette", "aria-expanded": "false", onclick: () => setPal(!sh.classList.contains("pal-open")) },
          h("b", null, `${S.cur + 1}`), h("span", { class: "muted" }, ` / ${qs.length}`), h("span", { class: "pal-toggle-sub" }, `${answered} answered`)),
        S.cur < qs.length - 1 ? h("button", { class: "btn primary nav-next", onclick: () => go(S.cur + 1) }, h("span", { class: "exam-desk" }, "Save & next ›"), h("span", { class: "exam-mob" }, "Next ›"))
          : h("button", { class: "btn primary nav-next", onclick: () => submit(false) }, h("span", { class: "exam-desk" }, "Finish & submit"), h("span", { class: "exam-mob" }, "Submit")));
      drawPalette();
    }

    function answerWidget(q) {
      const r = S.resp[q.id];
      const choice = (id, content, type, checked, onchange) => h("label", { class: "choice" + (checked ? " sel" : "") }, h("input", { type, name: `r-${q.id}`, checked, onchange }), content);
      if (q.type === "true_false") {
        return h("div", null, ["true", "false"].map((v) => choice(v, h("span", null, v === "true" ? "True" : "False"), "radio", r === v, () => { setResp(q, v); draw(); })));
      }
      if (q.options.length && q.type !== "mcq_multi") {
        return h("div", null, q.options.map((o, i) => {
          const [a, b] = tr(o.text, o.translations);
          return choice(o.id, h("div", null, h("b", null, `${LETTERS[i]}. `), richNode(a, "span"), b ? h("div", { class: "alt" }, richNode(b, "span")) : null), "radio", r === o.id, () => { setResp(q, o.id); draw(); });
        }));
      }
      if (q.type === "mcq_multi") {
        const cur = new Set(Array.isArray(r) ? r : []);
        return h("div", null, h("p", { class: "small muted" }, "Select all that apply."), q.options.map((o, i) => {
          const [a, b] = tr(o.text, o.translations);
          return choice(o.id, h("div", null, h("b", null, `${LETTERS[i]}. `), richNode(a, "span"), b ? h("div", { class: "alt" }, richNode(b, "span")) : null), "checkbox", cur.has(o.id),
            (e) => { e.target.checked ? cur.add(o.id) : cur.delete(o.id); setResp(q, [...cur]); draw(); });
        }));
      }
      if (q.type === "match_following" && q.match) {
        const cur = typeof r === "object" && r ? { ...r } : {};
        return h("div", { class: "grid", style: { gap: "8px" } }, q.match.left.map((l, i) => h("div", { class: "row match-ans" }, h("b", { class: "match-ans-l" }, `${LETTERS[i]}. `, richNode(l, "span")), h("span", { class: "match-ans-arrow", "aria-hidden": "true" }, "→"),
          h("select", { class: "match-ans-sel", "aria-label": `Match for ${LETTERS[i]}`, onchange: (e) => { cur[i] = e.target.value; setResp(q, cur); } }, h("option", { value: "" }, "choose…"),
            q.match.right.map((rr, j) => h("option", { value: j, selected: String(cur[i]) === String(j) }, `${j + 1}. ${plain(rr)}`))))));
      }
      if (q.type === "fill_blank") {
        return h("input", { type: "text", placeholder: "Type your answer", value: r || "", style: { maxWidth: "420px" }, oninput: (e) => setResp(q, e.target.value) });
      }
      if (q.type === "numerical") {
        const cur = r && typeof r === "object" ? { ...r } : { working: "", answer: "" };
        const upd = (k) => (e) => { cur[k] = e.target.value; setResp(q, { ...cur }); };
        return h("div", { class: "grid", style: { gap: "10px" } },
          h("label", { class: "field" }, "Working", h("textarea", { rows: 4, placeholder: "Formula and working", value: cur.working || "", oninput: upd("working") })),
          h("label", { class: "field" }, "Final answer (value and unit)", h("input", { type: "text", inputmode: "decimal", placeholder: "e.g. 3 A", value: cur.answer || "", style: { maxWidth: "260px" }, oninput: upd("answer") })));
      }
      return h("textarea", { rows: q.type === "long_answer" ? 10 : 4, placeholder: "Write your answer — it will be recorded for teacher evaluation", value: r || "", oninput: (e) => setResp(q, e.target.value) });
    }

    function drawPalette() {
      const answered = qs.filter(isAnswered).length;
      const marked = qs.filter((q) => S.marked[q.id]).length;
      progress.replaceChildren();
      palette.replaceChildren(
        h("div", { class: "row pal-head exam-mob" }, h("b", null, "Questions"), h("span", { class: "spacer" }), h("button", { class: "btn sm", onclick: () => setPal(false) }, "Close")),
        h("div", null, h("div", { class: "row small" }, h("b", null, `${answered} / ${qs.length} answered`), h("span", { class: "spacer" }), `${Math.round((100 * answered) / qs.length)}%`),
          h("div", { class: "progress", style: { marginTop: "6px" } }, h("span", { style: { width: `${(100 * answered) / qs.length}%` } }))),
        h("div", { class: "pal-grid" }, qs.map((q, i) => h("button", { class: `pal ${isAnswered(q) ? "answered" : ""} ${S.marked[q.id] ? "marked" : ""} ${i === S.cur ? "current" : ""}`, title: TYPE_LABELS[q.type],
          "aria-label": `Question ${i + 1}, ${isAnswered(q) ? "answered" : "not answered"}${S.marked[q.id] ? ", marked for review" : ""}`, "aria-current": i === S.cur ? "true" : null, onclick: () => go(i) }, i + 1))),
        h("div", { class: "legend" }, h("div", null, h("span", { class: "sw", style: { background: "#3bb273" } }), `Answered (${answered})`),
          h("div", null, h("span", { class: "sw", style: { background: "#f4f6fa", border: "1px solid #cdd4e2" } }), `Not answered (${qs.length - answered})`),
          h("div", null, h("span", { class: "sw", style: { background: "#7a5af8" } }), `Marked for review (${marked})`)),
        h("button", { class: "btn primary", onclick: () => submit(false) }, "Submit examination"));
      // the bottom bar's counters change while typing answers, which does not redraw the question
      const mp = foot.querySelector(".mini-progress > span");
      if (mp) mp.style.width = `${(100 * answered) / qs.length}%`;
      const sub = foot.querySelector(".pal-toggle-sub");
      if (sub) sub.textContent = `${answered} answered`;
    }

    function submit(auto) {
      const answered = qs.filter(isAnswered).length;
      const doSubmit = async () => {
        try {
          const res = await api(`/api/papers/${paperId}/submit`, { method: "POST", body: JSON.stringify({ responses: S.resp, started_at: new Date(S.started).toISOString(), time_taken_s: Math.round((Date.now() - S.started) / 1000) }) });
          S.result = res; persist(); clearInterval(timerInt); showResult(res);
        } catch (e) { toast(e.message, true); }
      };
      setPal(false);
      if (auto) return doSubmit();
      // list what is still open, so the student can jump back to it from the confirmation
      const jumpList = (label, idxs) => idxs.length ? h("div", { class: "jump-list" }, h("span", { class: "small muted" }, label),
        h("div", { class: "row" }, idxs.slice(0, 40).map((i) => h("button", { class: "btn sm", onclick: () => { bg.remove(); go(i); } }, i + 1)), idxs.length > 40 ? h("span", { class: "small muted" }, `+${idxs.length - 40} more`) : null)) : null;
      const unanswered = qs.map((q, i) => (isAnswered(q) ? -1 : i)).filter((i) => i >= 0);
      const markedIdx = qs.map((q, i) => (S.marked[q.id] ? i : -1)).filter((i) => i >= 0);
      const keep = h("button", { class: "btn", onclick: () => bg.remove() }, "Keep working");
      const bg = h("div", { class: "modal-bg", onclick: (e) => { if (e.target === bg) bg.remove(); } }, h("div", { class: "modal", role: "dialog", "aria-modal": "true", "aria-labelledby": "submit-title" },
        h("h2", { id: "submit-title" }, "Submit examination?"),
        h("div", { class: "stat-grid sg-3" }, statBox(answered, "answered"), statBox(qs.length - answered, "not answered"), statBox(markedIdx.length, "marked for review")),
        jumpList("Not answered — tap to go back:", unanswered), jumpList("Marked for review:", markedIdx),
        h("p", { class: "muted small" }, "You cannot change your answers after submitting."),
        h("div", { class: "row modal-actions" }, h("span", { class: "spacer" }), keep, h("button", { class: "btn primary", onclick: () => { bg.remove(); doSubmit(); } }, "Submit now"))));
      bg.addEventListener("keydown", (e) => { if (e.key === "Escape") bg.remove(); });
      document.body.append(bg);
      keep.focus();
    }
    draw();
  }

  function showResult(res) {
    const byId = Object.fromEntries(qs.map((q) => [q.id, q]));
    const fmtResp = (q, v) => {
      if (v === undefined || v === null || v === "" || (Array.isArray(v) && !v.length)) return h("span", { class: "muted" }, "—");
      if (q.type === "true_false") return v === "true" ? "True" : "False";
      if (q.options.length) { const ids = Array.isArray(v) ? v : [v]; return q.options.map((o, i) => (ids.includes(o.id) ? LETTERS[i] : null)).filter(Boolean).join(", "); }
      if (q.type === "numerical" && typeof v === "object") return [v.answer || "—", v.working ? ` (working: ${String(v.working).slice(0, 120)})` : ""].join("");
      if (q.type === "match_following" && typeof v === "object") return Object.entries(v).filter(([, x]) => x !== "").map(([l, r]) => `${LETTERS[+l]}→${+r + 1}`).join(", ");
      return String(v).slice(0, 140);
    };
    const fmtCorrect = (q, c) => {
      if (c === undefined || c === null) return "";
      if (q.type === "true_false") return c[0] === "true" ? "True" : "False";
      if (q.options.length && Array.isArray(c)) return q.options.map((o, i) => (c.includes(o.id) ? LETTERS[i] : null)).filter(Boolean).join(", ");
      if (q.type === "match_following" && typeof c === "object" && !Array.isArray(c)) {
        const ri = q.match.right_index;
        return Object.entries(c).map(([l, orig]) => `${LETTERS[+l]}→${ri.indexOf(orig) + 1}`).join(", ");
      }
      return Array.isArray(c) ? c.join(" / ") : String(c);
    };
    const STATUS = { correct: ["Correct", "b-ok"], incorrect: ["Incorrect", "b-err"], partial: ["Partly correct", "b-warn"], unanswered: ["Not answered", "b-info"], pending_manual: ["Teacher to evaluate", "b-brand"] };
    shell(topBar(), h("div", { class: "result-wrap" }, h("div", { style: { maxWidth: "1000px", margin: "0 auto" }, class: "grid" },
      h("div", { class: "panel" }, h("h1", null, "Examination submitted"),
        h("p", { class: "muted" }, `Submitted ${new Date(res.submitted_at).toLocaleString()} · time taken ${Math.floor((res.time_taken_s || 0) / 60)} min ${(res.time_taken_s || 0) % 60} s · attempt ${res.attempt_id}`),
        h("div", { class: "result-head" }, statBox(`${res.score} / ${res.auto_max}`, "auto-marked score"), statBox(res.pending_max, "marks awaiting teacher evaluation"),
          statBox(res.counts.correct, "correct"), statBox(res.counts.incorrect + (res.counts.partial || 0), "incorrect / partial")),
        h("p", { class: "small muted" }, "Objective questions with an answer key from the source (or confirmed by the teacher) are marked automatically. Questions without a trusted key and written answers are stored for teacher evaluation — no answer is guessed."),
        h("div", { class: "row result-actions" }, h("button", { class: "btn", onclick: () => { sessionStorage.removeItem(key); viewPaper(paperId); } }, "Retake preview"),
          h("a", { class: "btn", href: `#/exam/${paper.exam_id}/edit`, onclick: () => document.querySelector(".exam-shell")?.remove() }, "Back to editor"),
          h("a", { class: "btn primary", href: `#/exam/${paper.exam_id}/summary`, onclick: () => document.querySelector(".exam-shell")?.remove() }, "Processing summary"))),
      res.details ? h("div", { class: "panel" }, h("h3", null, "Question-by-question review"),
        h("div", { class: "res-row res-head small muted" }, h("b", null, "#"), h("b", null, "Question · your answer · correct answer · source"), h("b", null, "Status"), h("b", null, "Marks")),
        res.details.map((d) => {
          const q = byId[d.id];
          const [lab, cls] = STATUS[d.status] || [d.status, "b-info"];
          return h("div", { class: "res-row" }, h("b", { class: "rr-seq" }, d.seq),
            h("div", { class: "rr-body" }, richNode(q.text || (q.assertion ? `Assertion (A): ${q.assertion}` : ""), "div"),
              h("div", { class: "small" }, "Your answer: ", h("b", null, fmtResp(q, d.response))),
              d.correct !== undefined && d.correct !== null ? h("div", { class: "small" }, "Correct answer: ", h("b", null, fmtCorrect(q, d.correct))) : null,
              d.model_answer ? h("div", { class: "small" }, "Key / model answer: ", h("b", null, [].concat(d.model_answer).join(" / "))) : null,
              d.reason ? h("div", { class: "small muted" }, d.reason) : null,
              h("div", { class: "src" }, "From ", d.source.document, d.source.page ? `, page ${d.source.page}` : "", d.source.locator && d.source.locator !== `page ${d.source.page}` ? ` (${d.source.locator})` : "")),
            h("span", { class: "rr-status" }, h("span", { class: "badge " + cls }, lab)), h("b", { class: "rr-marks" }, `${d.awarded} / ${d.marks}`));
        })) : h("div", { class: "panel" }, "Results are hidden for this examination."))));
  }
}

// ================================================================= SUMMARY ===
async function viewSummary(id) {
  renderStepper("summary");
  const s = await api(`/api/exams/${id}/summary`);
  const r = s.report || {};
  const st = s.stats;
  const dur = r.finished_at && r.started_at ? ((new Date(r.finished_at) - new Date(r.started_at)) / 1000).toFixed(1) + " s" : "—";
  const overall = st.validation.error ? ["Has errors", "b-err"] : st.validation.needs_review ? ["Needs review", "b-warn"] : ["All questions valid", "b-ok"];
  $app.replaceChildren(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Processing summary"), h("p", null, s.title)), h("span", { class: "spacer" }),
      h("a", { class: "btn", href: `#/exam/${id}/edit` }, "Review & edit"), h("a", { class: "btn primary", href: `#/exam/${id}/config` }, "Configure & generate")),
    h("div", { class: "grid cols-2" },
      h("div", { class: "panel" }, h("h3", null, "Source document"),
        h("dl", { class: "kv" },
          h("dt", null, "Original filename"), h("dd", null, h("b", null, r.filename)),
          h("dt", null, "Original format"), h("dd", null, h("span", { class: "badge b-fmt" }, r.format)),
          h("dt", null, "Size"), h("dd", null, r.size_bytes ? fmtBytes(r.size_bytes) : "—"),
          h("dt", null, "Pages"), h("dd", null, r.pages ?? "n/a"),
          h("dt", null, "Importer"), h("dd", null, h("span", { class: "mono" }, r.importer)),
          h("dt", null, "Strategy"), h("dd", null, r.strategy),
          h("dt", null, "OCR"), h("dd", null, r.ocr_used ? `yes — ${r.ocr_engine}` : "not needed"),
          h("dt", null, "Languages"), h("dd", null, s.languages.map((l) => LANG_NAMES[l] || l).join(", ")),
          h("dt", null, "Processing time"), h("dd", null, dur),
          h("dt", null, "Validation status"), h("dd", null, h("span", { class: "badge " + overall[1] }, overall[0])))),
      h("div", { class: "panel" }, h("h3", null, "Extraction results"),
        h("div", { class: "stat-grid sg-3" },
          statBox(st.total_questions, "questions identified"), statBox(st.sections, "sections / banks"), statBox(pct(st.avg_confidence), "average confidence"),
          statBox(st.answers.extracted, "answer keys extracted"), statBox(st.answers.teacher_confirmed, "confirmed by teacher"), statBox(st.answers.missing, "answers missing"),
          statBox(st.answers.uncertain, "answers uncertain"), statBox(st.with_images, "with images"), statBox(st.with_translations, "bilingual")))),
    h("div", { class: "grid cols-2", style: { marginTop: "16px" } },
      h("div", { class: "panel" }, h("h3", null, "Question-type breakdown"),
        Object.entries(st.by_type).sort((a, b) => b[1] - a[1]).map(([t, n]) => h("div", { class: "type-row" },
          h("div", null, h("div", null, TYPE_LABELS[t] || t), h("div", { class: "bar" }, h("span", { style: { width: `${(100 * n) / Math.max(1, st.total_questions)}%` } }))), h("b", null, n))),
        h("h3", { style: { marginTop: "14px" } }, "Validation"),
        h("div", { class: "row" }, h("span", { class: "badge b-ok" }, `${st.validation.ok} valid`), h("span", { class: "badge b-warn" }, `${st.validation.needs_review} need review`), h("span", { class: "badge b-err" }, `${st.validation.error} errors`)),
        Object.keys(st.issue_counts).length ? h("ul", { class: "issues" }, Object.entries(st.issue_counts).map(([c, n]) => h("li", { class: "warning" }, `${c.replace(/_/g, " ")} — ${n}`))) : null),
      h("div", { class: "panel" }, h("h3", null, "Pipeline stages"),
        h("div", { class: "stages" }, (r.stages || []).map((x) => h("div", { class: "stage" }, h("span", { class: `dot ${x.status}` }), h("b", null, x.name), h("span", { class: "muted" }, x.detail)))))),
    h("div", { class: "grid cols-2", style: { marginTop: "16px" } },
      h("div", { class: "panel" }, h("h3", null, `Warnings (${(r.warnings || []).length})`),
        (r.warnings || []).length ? h("ul", { class: "issues" }, r.warnings.map((w) => h("li", { class: "warning" }, w))) : h("p", { class: "muted" }, "None.")),
      h("div", { class: "panel" }, h("h3", null, `Missing or unrecognised content (${(r.unrecognised || []).length})`),
        (r.unrecognised || []).length ? h("ul", { class: "issues" }, r.unrecognised.slice(0, 100).map((w) => h("li", { class: "info" }, w))) : h("p", { class: "muted" }, "Everything in the document was placed into the examination structure, or reported in the warnings."),
        h("p", { class: "small muted" }, "Content the engine could not place is listed here rather than dropped silently, so it can be added manually in the editor."))));
}

route();
