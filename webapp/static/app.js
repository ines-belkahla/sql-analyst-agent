/* InsightIQ front end: no build step. Talks to the FastAPI backend (see webapp/server.py). */
(() => {
"use strict";

// ---------- helpers ----------
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const RAW_INT = /year|id$|date|season|round|position|lap|age|number|no$/i;           // do not write 2,009 for a year
const fmt = (v, name = "") => typeof v === "number"
  ? (Number.isInteger(v) && RAW_INT.test(name) ? String(v) : v.toLocaleString("en-US", {maximumFractionDigits: 2}))
  : esc(v);
const fmtMs = ms => ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`;
const view = $("#view");
let charts = [];
let stream = null;

const ICON = {
  wallet: '<path d="M3 7a2 2 0 0 1 2-2h13a1 1 0 0 1 1 1v2"/><path d="M3 7v10a2 2 0 0 0 2 2h14a1 1 0 0 0 1-1v-3"/><path d="M21 10h-5a2 2 0 0 0 0 4h5z"/>',
  flag: '<path d="M5 21V4"/><path d="M5 4h12l-2.5 4 2.5 4H5"/><path d="M5 8h4v4H5zM9 4h4v4H9z" opacity=".5"/>',
  cap: '<path d="M2 9l10-5 10 5-10 5z"/><path d="M6 11v5c0 1.5 3 3 6 3s6-1.5 6-3v-5"/><path d="M22 9v6"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  spark: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8z"/>',
  db: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>',
  download: '<path d="M12 4v11"/><path d="M7 11l5 5 5-5"/><path d="M5 20h14"/>',
  arrow: '<path d="M5 12h14M13 6l6 6-6 6"/>',
};
const svg = (name, size = 18) => `<svg class="ic" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICON[name] || ""}</svg>`;

const DOMAINS = {
  financial:    {label: "Finance",      accent: "#1F9D6B", soft: "#E4F6EE", icon: "wallet", desc: "Financial data and business performance."},
  formula_1:    {label: "Formula 1",    accent: "#DC4B63", soft: "#FDECEF", icon: "flag",   desc: "Formula 1 racing statistics and performance data."},
  student_club: {label: "Student Club", accent: "#7C5CE6", soft: "#F0ECFE", icon: "cap",    desc: "Student club activities, memberships, and events."},
};
const domainOf = id => DOMAINS[id] || {label: id || "Unknown", accent: "#3B82F6", soft: "#EEF5FF", icon: "db", desc: ""};

// Charts follow the app's fonts and soft colours
if (typeof Chart !== "undefined") {
  Chart.defaults.font.family = '"Plus Jakarta Sans", system-ui, sans-serif';
  Chart.defaults.color = "#6B7A93";
  Chart.defaults.borderColor = "#E3ECF8";
  Chart.defaults.plugins.tooltip.backgroundColor = "#16233F";
  Chart.defaults.plugins.tooltip.padding = 10;
  Chart.defaults.plugins.tooltip.cornerRadius = 10;
  Chart.defaults.animation.duration = 700;
}
const vars = d => `--accent:${d.accent};--soft-c:${d.soft}`;
const DB_OPTIONS = ["all", "financial", "formula_1", "student_club"];
const dbLabel = id => id === "all" ? "All Databases" : domainOf(id).label;
const dbSelect = (id, selected) => `<select id="${id}">${DB_OPTIONS.map(o => `<option value="${o}" ${o === selected ? "selected" : ""}>${dbLabel(o)}</option>`).join("")}</select>`;

// Suggestions only: the agent writes its queries from the real schema. Edit freely.
const EXAMPLES = {
  all: ["How many accounts get a monthly statement?", "Which driver has the most race victories?", "How many members does each major have?", "Which constructor scored the most points?"],
  financial: ["How many accounts get a monthly statement?", "What is the total loan amount for each loan status?", "Which districts have the highest average salary?", "How many loans were granted each year?"],
  formula_1: ["Which driver has the most race victories?", "Which constructor scored the most points?", "How many races were held each year since 2000?", "Which circuits hosted the most races?"],
  student_club: ["How many members does each major have?", "Which events had the highest attendance?", "What is the total budget amount per event category?", "How many events were held each month?"],
};

async function api(path) {
  const r = await fetch(path);
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch (e) {} throw new Error(m); }
  return r.json();
}
function ago(ts) {
  if (!ts) return "";
  const s = (Date.now() - new Date(ts.replace(" ", "T") + "Z")) / 1000;
  if (!(s >= 0)) return ts;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}
function cleanup() {
  if (stream) { stream.close(); stream = null; }
  closeDetails();
  charts.forEach(c => c.destroy && c.destroy()); charts = [];
}
function setTitle(title) { $("#pageTitle").textContent = title; }
const goAsk = (q, db, run = true) => { location.hash = "#/assistant?" + new URLSearchParams({q, db, ...(run ? {run: 1} : {})}); };

// ---------- connection health ----------
let health = null;
async function loadHealth() {
  try { health = await api("/api/health"); } catch (e) { health = null; }
  $("#healthChip").innerHTML = !health ? '<span class="pill bad">Backend offline</span>' :
    `<span class="pill ${health.qdrant.ok ? "ok" : "bad"}">Vector search ${health.qdrant.ok ? "connected" : "offline"}</span>
     <span class="pill ${health.llm.configured ? "blue" : "warn"}">${health.llm.configured ? esc(health.llm.model) : "LLM not configured"}</span>`;
  return health;
}

// ---------- router ----------
const PAGES = {dashboard: viewDashboard, assistant: viewAssistant, explorer: viewExplorer, history: viewHistory};
function route() {
  cleanup();
  const [path, query] = (location.hash || "#/assistant").slice(1).split("?");
  const parts = path.split("/").filter(Boolean);
  const page = PAGES[parts[0]] ? parts[0] : "assistant";
  $$("#nav a").forEach(a => a.classList.toggle("active", a.dataset.page === page));
  $("#sidebar").classList.remove("open");
  window.scrollTo({top: 0, behavior: "instant"});
  view.classList.remove("fade-in"); void view.offsetWidth; view.classList.add("fade-in");   // soft page transition
  PAGES[page](parts, new URLSearchParams(query || ""));
}

// ---------- dashboard ----------
function sourceCard(db) {
  const d = domainOf(db.id);
  return `<article class="ticket">
      <h4>${esc(d.label)}</h4><p>${esc(d.desc)}</p>
      <div class="source-stats"><span><b>${db.tables}</b> tables</span><span><b>${fmt(db.rows)}</b> rows</span><span><b>${db.documents ?? "–"}</b> indexed</span></div>
      <a class="link" href="#/explorer/${db.id}">Explore Database ${svg("arrow", 16)}</a></article>`;
}

async function viewDashboard() {
  setTitle("Dashboard");
  view.innerHTML = `
    <section class="section"><div class="section-head"><h3>Connected Data Sources</h3><span>Live status from the backend</span></div>
      <div class="grid3" id="sources"><div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div></div></section>
    <section class="section"><div class="kpis" id="usage"></div></section>
    <section class="section grid2">
      <div class="card"><h3>Recent questions</h3><div id="recent"><div class="skeleton"></div></div></div>
      <div class="card"><h3>Queries by domain</h3><div class="chart-box"><canvas id="domainChart"></canvas></div></div></section>
    <section class="section grid2">
      <div class="card"><h3>Recent insights</h3><div id="insights"></div></div>
      <div class="card"><h3>Connection health</h3><div id="healthList"></div></div></section>`;

  const [h, st, hist] = await Promise.allSettled([loadHealth(), api("/api/stats"), api("/api/history?limit=6")]);
  const hv = h.value;
  $("#sources").innerHTML = hv ? hv.databases.map(sourceCard).join("") :
    '<div class="placeholder" style="grid-column:1/-1">Backend unreachable. Start it with <code>python -m webapp</code>.</div>';
  $("#healthList").innerHTML = !hv ? '<div class="empty">No health data.</div>' : `
    <div class="health-row"><span class="status ${hv.qdrant.ok ? "ok" : "bad"}"><i></i></span><span class="name">Vector search (Qdrant)</span>
      <span class="meta">${hv.qdrant.ok ? `${hv.qdrant.points} table descriptions indexed` : esc(hv.qdrant.error || "offline")}</span></div>
    <div class="health-row"><span class="status ${hv.llm.configured ? "ok" : "bad"}"><i></i></span><span class="name">Language model</span>
      <span class="meta">${hv.llm.configured ? esc(hv.llm.model) : "Set LLM_MODEL in .env"}</span></div>
    ${hv.databases.map(d => `<div class="health-row"><span class="status ${d.ok ? "ok" : "bad"}"><i></i></span><span class="name">${esc(domainOf(d.id).label)} database</span>
      <span class="meta">${d.ok ? `${d.tables} tables · ${d.columns} columns` : esc(d.error || "offline")}</span></div>`).join("")}`;

  const s = st.value;
  $("#usage").innerHTML = !s ? "" : [
    ["Questions asked", s.total], ["Success rate", s.success_rate == null ? "–" : `${Math.round(s.success_rate * 100)}%`],
    ["Average response time", s.avg_seconds == null ? "–" : `${s.avg_seconds} s`]]
    .map(([l, v]) => `<div class="kpi"><small>${l}</small><strong>${v}</strong></div>`).join("");
  const items = hist.value ? hist.value.items : [];
  $("#recent").innerHTML = items.length ? items.map(it => `
    <div class="list-row" data-q="${esc(it.question)}" data-db="${esc(it.selected)}" style="--accent:${domainOf(it.db_id).accent}">
      <span class="dot-d"></span><span class="q" title="${esc(it.question)}">${esc(it.question)}</span>
      <span class="pill ${it.status === "success" ? "ok" : "bad"}">${it.status}</span><time>${ago(it.created_at)}</time></div>`).join("")
    : '<div class="empty">No question yet. Ask your first one above.</div>';
  $$("#recent .list-row").forEach(r => r.onclick = () => goAsk(r.dataset.q, r.dataset.db));
  $("#insights").innerHTML = s && s.insights.length ? s.insights.map(i => `
    <div class="insight" style="${vars(domainOf(i.db_id))}"><span class="pill domain">${esc(domainOf(i.db_id).label)}</span>
      <p>${esc(i.answer)}</p><small>${esc(i.question)} · ${ago(i.created_at)}</small></div>`).join("")
    : '<div class="empty">Insights appear here after your first answers.</div>';

  const by = s ? s.by_domain : {};
  const ids = Object.keys(DOMAINS);
  const total = ids.reduce((a, id) => a + (by[id] || 0), 0);
  const box = $("#domainChart").parentElement;
  if (!total) box.innerHTML = '<div class="empty">The distribution appears after your first questions.</div>';
  else if (typeof Chart === "undefined") box.innerHTML = '<div class="empty">Chart library not loaded (check your internet connection).</div>';
  else charts.push(new Chart($("#domainChart"), {type: "doughnut",
    data: {labels: ids.map(i => DOMAINS[i].label), datasets: [{data: ids.map(i => by[i] || 0), backgroundColor: ids.map(i => DOMAINS[i].accent), borderWidth: 0, borderRadius: 8, spacing: 4}]},
    options: {responsive: true, maintainAspectRatio: false, cutout: "68%", plugins: {legend: {position: "bottom", labels: {usePointStyle: true, pointStyle: "circle", padding: 18}}}}}));
}

// ---------- AI assistant ----------
const STAGES = [[1, "Understanding the question"], [2, "Identifying the relevant data domain"], [3, "Retrieving relevant tables and columns (RAG)"],
  [4, "Generating the SQL query"], [5, "Validating SQL safety (SELECT-only, read-only)"], [6, "Executing the query"],
  [7, "Analyzing the results"], [8, "Generating the explanation and visualization"]];

function viewAssistant(parts, params) {
  setTitle("AI Assistant");
  const startDb = DB_OPTIONS.includes(params.get("db")) ? params.get("db") : "all";
  view.innerHTML = `
    <div class="assistant-page">
      <section class="chat-center" id="chatCenter">
        <div class="chat-hello"><span class="hello-mark">${svg("spark", 26)}</span>
          <h2>What would you like to know?</h2>
          <p>Ask in plain language. I find the right tables, write a safe SQL query and explain the result.</p></div>
        <div class="chat-box">
          <textarea id="q" rows="1" placeholder="Ask a question about your data…"></textarea>
          <div class="chat-bar">
            ${dbSelect("db", startDb)}
            <div class="mode-switch" role="radiogroup" aria-label="Agent">
              <button type="button" role="radio" data-mode="normal" title="Fixed pipeline: retrieve, write SQL, check, run, answer">Normal</button>
              <button type="button" role="radio" data-mode="agentic" title="The LLM chooses which tools to call (MCP)">Agentic</button>
            </div>
            <label class="check" id="rerankBox" title="More precise, slower"><input type="checkbox" id="rerank"> Rerank tables</label>
            <button class="btn primary send" id="ask" aria-label="Ask" title="Ask (Enter)">${svg("arrow", 18)}</button>
          </div>
        </div>
        <div class="chips center" id="examples"></div>
      </section>
      <section class="pipeline hidden" id="pipeline" aria-live="polite"></section>
      <section class="results" id="results"></section>
    </div>`;
  const q = $("#q");
  const grow = () => { q.style.height = "auto"; q.style.height = Math.min(q.scrollHeight, 220) + "px"; };
  const renderExamples = () => {
    $("#examples").innerHTML = (EXAMPLES[$("#db").value] || []).map(x => `<button class="chip" type="button" data-q="${esc(x)}">${esc(x)}</button>`).join("");
    $$("#examples .chip").forEach(c => c.onclick = () => { q.value = c.dataset.q; grow(); submit(); });
  };
  let mode = ["normal", "agentic"].includes(params.get("mode")) ? params.get("mode") : savedMode();
  const setMode = m => {
    mode = m;
    $$(".mode-switch button").forEach(b => { const on = b.dataset.mode === m; b.classList.toggle("on", on); b.setAttribute("aria-checked", on); });
    $("#rerankBox").classList.toggle("hidden", m === "agentic");      // reranking only exists in the fixed pipeline
    try { localStorage.setItem("askMode", m); } catch (e) {}
  };
  $$(".mode-switch button").forEach(b => b.onclick = () => setMode(b.dataset.mode));
  setMode(mode);
  const submit = () => {
    const text = q.value.trim();
    if (text.length < 3) return;
    $("#chatCenter").classList.add("asked");
    runQuestion(text, $("#db").value, $("#rerank").checked, mode);
  };
  $("#db").onchange = renderExamples;
  $("#ask").onclick = submit;
  q.oninput = grow;
  q.onkeydown = e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); } };   // Shift+Enter = new line
  renderExamples();
  q.focus();
  if (params.get("q")) { q.value = params.get("q"); grow(); if (params.get("run")) submit(); }
}

function savedMode() { try { return localStorage.getItem("askMode") === "agentic" ? "agentic" : "normal"; } catch (e) { return "normal"; } }

// The steps show as a light grey "working" trail: each step appears when it starts; once the answer is there,
// the trail folds into one line that can be opened again.
function pipelineHead(label) {
  return `<button type="button" class="pl-head" id="plHead" aria-expanded="true"><span class="pl-spin"></span><span class="pl-title">${label}</span>
    <span class="pl-chev">${svg("arrow", 14)}</span></button><span id="pDomain" hidden></span><span id="pTables" hidden></span>`;
}
function finishPipeline(ok, seconds) {
  const box = $("#pipeline"); if (!box || box.classList.contains("finished")) return;
  const n = $$(".step.done, .step.error", box).filter(li => li.id !== "agentThink").length;
  const time = seconds != null ? ` in ${fmtMs(Math.round(seconds * 1000))}` : "";
  $(".pl-title", box).textContent = `${ok ? "Done" : "Stopped"}${time} · ${n} step${n === 1 ? "" : "s"}`;
  box.classList.add("finished");
  const head = $("#plHead");
  const fold = collapsed => { box.classList.toggle("collapsed", collapsed); head.setAttribute("aria-expanded", !collapsed); };
  head.onclick = () => fold(!box.classList.contains("collapsed"));
  fold(ok);                                  // after a failure the steps stay open, so the error can be read
}

// Agentic mode: the steps are not known in advance, the LLM chooses them; each tool call is added as it happens
function buildAgentPipeline() {
  const box = $("#pipeline"); box.classList.remove("hidden");
  box.className = "pipeline"; box.innerHTML = `${pipelineHead("The agent is working…")}
    <ol class="steps" id="agentSteps">
      <li class="step pending" data-stage="1"><span class="mark">1</span><div><div class="name">Understanding the question</div><div class="detail"></div></div><span class="ms"></span></li>
      <li class="step pending" data-stage="2"><span class="mark">2</span><div><div class="name">Identifying the relevant data domain</div><div class="detail"></div></div><span class="ms"></span></li>
    </ol>`;
}
function agentThinking(on) {
  const old = $("#agentThink"); if (old) old.remove();
  if (on) $("#agentSteps").insertAdjacentHTML("beforeend",
    '<li class="step running" id="agentThink"><span class="mark"></span><div><div class="name">The LLM is deciding what to do next…</div><div class="detail"></div></div><span class="ms"></span></li>');
}
const TOOL_LABEL = {find_tables: "Searches the tables (RAG)", table_ddl: "Reads the real table definitions", run_sql: "Runs a read-only SQL query", databases: "Lists the databases"};
function onToolCall(ev) {
  agentThinking(false);
  $("#agentSteps").insertAdjacentHTML("beforeend", `<li class="step running" data-call="${ev.step}"><span class="mark"></span>
    <div><div class="name">${esc(TOOL_LABEL[ev.tool] || ev.tool)} <span class="pill blue">${esc(ev.tool)}</span></div>
    <div class="detail">${esc(ev.args.slice(0, 220))}${ev.args.length > 220 ? "…" : ""}</div></div><span class="ms"></span></li>`);
}
function onToolResult(ev) {
  const li = $(`.step[data-call="${ev.step}"]`);
  if (li) {
    li.className = `step ${ev.ok ? "done" : "error"}`;
    $(".mark", li).textContent = ev.ok ? "✓" : "✕";
    $(".detail", li).insertAdjacentHTML("beforeend", `<div>${ev.ok ? "→ " : ""}${esc(ev.summary)}${ev.ok ? "" : " · the LLM can fix it and try again"}</div>`);
    $(".ms", li).textContent = fmtMs(ev.ms);
  }
  agentThinking(true);
}

function buildPipeline() {
  const box = $("#pipeline"); box.classList.remove("hidden");
  box.className = "pipeline"; box.innerHTML = `${pipelineHead("Working on your question…")}
    <ol class="steps">${STAGES.map(([id, name]) => `<li class="step pending" data-stage="${id}"><span class="mark">${id}</span>
      <div><div class="name">${name}</div><div class="detail"></div></div><span class="ms"></span></li>`).join("")}</ol>`;
}
const domainPill = (id, extra = "") => { const d = domainOf(id); return `<span class="pill domain" style="${vars(d)}">${svg(d.icon, 14)} ${esc(d.label)}${extra}</span>`; };
const tablePills = tables => tables.map(t => `<span class="pill ${t.via === "fk" ? "warn" : "blue"}" title="${esc(t.columns.join(", "))}">${esc(t.table)}${
  t.via === "fk" ? " · linked by foreign key" : t.relevance != null ? ` · ${(+t.relevance).toFixed(2)}` : ""}</span>`).join("");

function stageDetail(ev) {
  const d = ev.detail || {};
  switch (ev.id) {
    case 1: return `“${esc(d.question)}”`;
    case 2: return ev.status !== "done" ? "" : domainPill(d.db_id) + (d.mode === "auto" ? ` auto-detected · ${Math.round(d.confidence * 100)}% confidence` : " selected by you");
    case 3: return ev.status !== "done" ? "" : tablePills(d.tables);
    case 4: return ev.status === "running" ? (d.attempt > 1 ? `Retrying (attempt ${d.attempt})…` : "") : `Attempt ${d.attempt}: ${esc(d.sql.replace(/\s+/g, " ").slice(0, 120))}${d.sql.length > 120 ? "…" : ""}`;
    case 5: return ev.status === "error" ? `Refused: ${esc(d.error)}${d.will_retry ? " · asking the LLM to fix it" : ""}` : ev.status === "done" ? `Passed: ${esc(d.rule)}` : "";
    case 6: return ev.status === "error" ? `Failed: ${esc(d.error)}${d.will_retry ? " · asking the LLM to fix it" : ""}` : ev.status === "done" ? `${d.rows} row(s) returned${d.truncated ? " (first rows only)" : ""}` : "";
    case 7: return ev.status === "done" ? `${d.columns} column(s) profiled · ${d.kpis} KPI card(s) · chart: ${d.chart}` : ev.status === "skipped" ? "Skipped" : "";
    case 8: return ev.status === "done" ? `Explanation ready · chart: ${d.chart}` : ev.status === "error" ? esc(d.message) : "";
  }
  return "";
}
function onStage(ev) {
  if (ev.id === 4 && ev.status === "running" && (ev.detail || {}).attempt > 1) {      // a retry: steps 5 and 6 start again
    [5, 6, 7, 8].forEach(i => { const l = $(`.step[data-stage="${i}"]`); l.className = "step pending"; $(".detail", l).innerHTML = ""; $(".ms", l).textContent = ""; $(".mark", l).textContent = i; });
  }
  const li = $(`.step[data-stage="${ev.id}"]`);
  if (!li) return;
  li.className = `step ${ev.status}`;
  $(".mark", li).textContent = {done: "✓", error: "✕", skipped: "–", running: ""}[ev.status] ?? ev.id;
  $(".detail", li).innerHTML = stageDetail(ev);
  $(".ms", li).textContent = ev.ms != null ? fmtMs(ev.ms) : "";
  const d = ev.detail || {};
  if (ev.id === 2 && ev.status === "done") $("#pDomain").innerHTML = domainPill(d.db_id);
  if (ev.id === 3 && ev.status === "done") $("#pTables").innerHTML = `<span class="muted">Tables:</span> ${tablePills(d.tables)}`;
}

function runQuestion(question, db, rerank, mode = "normal") {
  cleanup();
  const agentic = mode === "agentic";
  agentic ? buildAgentPipeline() : buildPipeline();
  $("#results").innerHTML = "";
  const btn = $("#ask"); btn.disabled = true;
  let finished = false;
  const finish = () => { finished = true; btn.disabled = false; if (stream) { stream.close(); stream = null; } if (agentic) agentThinking(false); };
  stream = new EventSource("/api/ask/stream?" + new URLSearchParams({question, db, mode, rerank: rerank && !agentic ? "true" : "false"}));
  stream.addEventListener("stage", e => { const ev = JSON.parse(e.data); onStage(ev); if (agentic && ev.id === 2 && ev.status === "done") agentThinking(true); });
  stream.addEventListener("tool_call", e => onToolCall(JSON.parse(e.data)));
  stream.addEventListener("tool_result", e => onToolResult(JSON.parse(e.data)));
  stream.addEventListener("result", e => { finish(); const r = JSON.parse(e.data); finishPipeline(r.status === "success", r.seconds); renderResults(r); });
  stream.addEventListener("failure", e => {
    finish(); finishPipeline(false); const f = JSON.parse(e.data);
    $("#results").innerHTML = `<div class="card answer" style="--accent:var(--red)"><div class="answer-head"><span class="pill bad">Failed</span></div>
      <div class="text">${esc(f.message)}</div><p class="muted" style="margin-top:10px">${esc(f.hint)}</p></div>`;
  });
  stream.onerror = () => { if (!finished) { finish(); finishPipeline(false); $("#results").innerHTML = '<div class="card answer" style="--accent:var(--red)"><div class="text">The connection to the server was lost. Is the backend still running?</div></div>'; } };
}

function tableHtml(columns, rows) {
  const isNum = columns.map((_, i) => rows.length > 0 && rows.every(r => r[i] === null || typeof r[i] === "number"));
  return `<table><thead><tr>${columns.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${rows.map(r =>
    `<tr>${r.map((v, i) => `<td class="${isNum[i] ? "num" : ""}">${v === null ? '<span class="muted">NULL</span>' : fmt(v, columns[i])}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}
function toCsv(columns, rows) {
  const cell = v => { const s = v === null ? "" : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  return [columns, ...rows].map(r => r.map(cell).join(",")).join("\n");
}
function drawChart(canvas, chart, accent) {
  if (typeof Chart === "undefined") { canvas.parentElement.innerHTML = '<div class="empty">Chart library not loaded (check your internet connection).</div>'; return; }
  const palette = [accent, "#60A5FA", "#A5C3EE"];
  const horizontal = chart.type === "bar" && (chart.labels.length > 7 || Math.max(...chart.labels.map(l => l.length)) > 14);
  charts.push(new Chart(canvas, {type: chart.type,
    data: {labels: chart.labels, datasets: chart.series.map((s, i) => ({label: s.name, data: s.data,
      backgroundColor: chart.type === "bar" ? palette[i % 3] + "D9" : palette[i % 3] + "22", borderColor: palette[i % 3],
      borderWidth: 2, borderRadius: 6, tension: .3, fill: chart.type === "line" && i === 0, pointRadius: chart.type === "line" ? 3 : 0}))},
    options: {indexAxis: horizontal ? "y" : "x", responsive: true, maintainAspectRatio: false,
      plugins: {legend: {display: chart.series.length > 1}},
      scales: {x: {grid: {display: false}}, y: {grid: {color: "#EEF3FB"}, border: {display: false}, beginAtZero: true}}}}));
}

// The answer stays in the middle; its statistics and details open in a panel on the right, which can be toggled
function detailsWanted() { try { const v = localStorage.getItem("detailsOpen"); return v === null ? window.innerWidth >= 1200 : v === "1"; } catch (e) { return window.innerWidth >= 1200; } }
function setDetails(open, remember = true) {
  const panel = $("#detailPanel"); if (!panel) return;
  panel.classList.toggle("open", open);
  document.body.classList.toggle("details-open", open);
  panel.setAttribute("aria-hidden", !open);
  $$(".details-toggle").forEach(b => { b.setAttribute("aria-expanded", open); b.classList.toggle("on", open); });
  if (remember) try { localStorage.setItem("detailsOpen", open ? "1" : "0"); } catch (e) {}
}
function closeDetails() {
  const panel = $("#detailPanel"); if (panel) panel.remove();
  const tab = $("#detailTab"); if (tab) tab.remove();
  document.body.classList.remove("details-open", "has-details");
}
document.addEventListener("keydown", e => { if (e.key === "Escape" && $("#detailPanel.open")) setDetails(false); });

function renderResults(r) {
  const d = domainOf(r.domain.id), ok = r.status === "success";
  const agentic = r.mode === "agentic";
  const kpis = r.kpis.length ? `<div class="kpis">${r.kpis.map(k => `<div class="kpi"><small>${esc(k.label)}</small><strong>${fmt(k.value, k.label)}</strong>${k.hint ? `<span>${esc(k.hint)}</span>` : ""}</div>`).join("")}</div>` : "";
  const timings = Object.entries(r.stage_ms).sort((a, b) => a[0] - b[0]).map(([i, ms]) => `<div class="timing"><small>${isNaN(i) ? esc(i) : `${i}. ${STAGES[i - 1][1].split(" (")[0]}`}</small><b>${fmtMs(ms)}</b></div>`).join("");
  const chain = agentic && r.tool_calls && r.tool_calls.length ? `<section class="dp-section"><h3>Tools called by the LLM</h3>
    <div class="tool-chain">${r.tool_calls.map(c => `<span class="pill blue">${c.step}. ${esc(c.tool)}</span>`).join('<span class="muted">→</span>')}</div>
    <p class="muted dp-note">Called through the MCP server, in the order the LLM chose.</p></section>` : "";
  const glance = [["Rows", `${r.rows.length}${r.truncated ? "+" : ""}`], ["Tables used", r.tables.length],
                  [agentic ? "SQL runs" : "Attempts", r.attempts ?? "–"], ["Time", fmtMs(Math.round(r.seconds * 1000))]];

  // 1. the answer, alone in the middle
  $("#results").innerHTML = `
    <div class="card answer" style="${vars(d)};--accent:${ok ? d.accent : "var(--red)"}">
      <div class="answer-head"><span class="pill ${ok ? "ok" : "bad"}">${ok ? "Success" : "Failed"}</span>${domainPill(r.domain.id, r.domain.mode === "auto" ? ` · auto-detected (${Math.round(r.domain.confidence * 100)}%)` : "")}
        <span class="pill blue">${agentic ? "Agentic" : "Normal"}</span></div>
      <div class="text">${esc(r.answer)}</div>
      ${r.sources.length ? `<p class="answer-sources">Sources: ${r.sources.map(s => `<code>${esc(s)}</code>`).join(" ")}</p>` : ""}
      ${r.domain.mode === "auto" ? `<p class="muted" style="margin-top:10px">Wrong domain? Choose a data source above and ask again.</p>` : ""}
      <div class="answer-foot"><button class="btn small details-toggle" type="button" aria-controls="detailPanel">${svg("grid", 15)} Statistics &amp; details</button>
        <span class="muted">${r.rows.length}${r.truncated ? "+" : ""} row(s)${r.chart.type !== "none" ? " · chart" : ""} · ${fmtMs(Math.round(r.seconds * 1000))}</span></div>
    </div>`;

  // 2. everything else, in the panel on the right
  closeDetails();
  document.body.insertAdjacentHTML("beforeend", `
    <aside class="detail-panel" id="detailPanel" aria-label="Statistics and details of this answer" aria-hidden="true" style="${vars(d)}">
      <div class="dp-head"><div><h2>Statistics &amp; details</h2><p class="muted">${esc(r.question)}</p></div>
        <button class="menu-btn dp-close" type="button" aria-label="Close the details" title="Close (Esc)">✕</button></div>
      <section class="dp-section"><div class="glance">${glance.map(([l, v]) => `<div><small>${l}</small><b>${v}</b></div>`).join("")}</div>${kpis}</section>
      ${r.chart.type !== "none" ? `<section class="dp-section"><h3>Visualization <span class="muted">${esc(r.chart.x)}${r.chart.truncated ? " · first points only" : ""}</span></h3><div class="chart-box"><canvas id="resChart"></canvas></div></section>` : ""}
      ${r.rows.length ? `<section class="dp-section"><div class="card-head"><h3>Results <span class="muted">(${r.rows.length}${r.truncated ? "+" : ""} rows)</span></h3>
        <button class="btn small" id="csv">${svg("download", 15)} CSV</button></div><div class="table-wrap">${tableHtml(r.columns, r.rows)}</div></section>` : ""}
      ${chain}
      <section class="dp-section"><div class="card-head"><h3>Generated SQL</h3><button class="btn small" id="copySql">${svg("copy", 15)} Copy</button></div>
        <pre class="sql" id="sqlBox"></pre>
        ${r.failures.length ? `<div class="failures"><p class="muted">${r.failures.length} earlier attempt(s) were rejected and fixed:</p>${r.failures.map(f => `<p class="muted"><span class="pill bad">rejected</span> ${esc(f.error)}</p>`).join("")}</div>` : ""}</section>
      <section class="dp-section"><h3>Retrieved tables and columns <span class="muted">RAG transparency</span></h3>
        <div class="rt">${r.tables.map(t => `<div class="rt-item"><div class="rt-top"><b>${esc(t.table)}</b>${t.via === "fk"
          ? '<span class="pill warn">linked by a foreign key</span>'
          : t.via === "all" ? '<span class="pill">whole schema</span>'
          : `<span class="bar" title="similarity"><i style="width:${Math.max(4, Math.min(100, Math.round((t.relevance || 0) * 100)))}%"></i></span><span class="muted">${(+t.relevance).toFixed(3)}</span>`}</div>
          <div class="cols">${t.columns.map(c => `<span>${esc(c)}</span>`).join("")}</div>
          ${t.source ? `<div class="src">Source: ${esc(t.source)}</div>` : ""}</div>`).join("")}</div></section>
      <section class="dp-section"><div class="card-head"><h3>Execution</h3><span class="pill ${ok ? "ok" : "bad"}">${ok ? "Completed" : "Failed"} in ${fmtMs(Math.round(r.seconds * 1000))}</span></div>
        <div class="timings">${timings}</div></section>
    </aside>
    <button class="detail-tab details-toggle" id="detailTab" type="button" aria-controls="detailPanel" title="Statistics & details">${svg("grid", 16)}<span>Details</span></button>`);
  document.body.classList.add("has-details");
  $$(".details-toggle").forEach(b => b.onclick = () => setDetails(!$("#detailPanel").classList.contains("open")));
  $(".dp-close").onclick = () => setDetails(false);

  $("#sqlBox").textContent = r.sql || "-- no SQL was produced";
  $("#copySql").onclick = e => { navigator.clipboard && navigator.clipboard.writeText(r.sql || ""); e.currentTarget.lastChild.textContent = " Copied"; };
  const csv = $("#csv");
  if (csv) csv.onclick = () => { const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([toCsv(r.columns, r.rows)], {type: "text/csv"})); a.download = "result.csv"; a.click(); };
  if (r.chart.type !== "none") drawChart($("#resChart"), r.chart, d.accent);
  setDetails(detailsWanted(), false);
  $("#results").scrollIntoView({behavior: "smooth", block: "start"});
}

// ---------- database explorer ----------
async function viewExplorer(parts) {
  const current = DOMAINS[parts[1]] ? parts[1] : "financial";
  const d = domainOf(current);
  setTitle("Database Explorer");
  view.innerHTML = `<div class="tabs">${Object.entries(DOMAINS).map(([id, x]) => `<a class="tab ${id === current ? "active" : ""}" href="#/explorer/${id}" style="${vars(x)}">${svg(x.icon)} ${x.label}</a>`).join("")}</div>
    <div id="schema" style="${vars(d)}"><div class="skeleton"></div></div>`;
  const box = $("#schema");
  let s;
  try { s = await api(`/api/schema/${current}`); }
  catch (e) { box.innerHTML = `<div class="placeholder"><b>Schema has not been loaded yet.</b><p style="margin-top:6px">${esc(e.message)}</p></div>`; return; }
  const cols = s.tables.reduce((a, t) => a + t.columns.length, 0);
  box.innerHTML = `<div class="explorer-bar"><span class="pill domain">${s.tables.length} tables</span><span class="pill domain">${cols} columns</span>
      <span class="pill domain">${s.relationships.length} relationships</span><input id="filter" placeholder="Filter tables…" type="text"></div>
    <div class="tcards" id="tcards"></div>
    <div class="card" style="margin-top:20px"><h3>Relationships</h3><div class="rels">${s.relationships.length ? s.relationships.map(r =>
      `<span class="rel"><b>${esc(r.from_table)}</b>.${esc(r.from_column)} → <b>${esc(r.to_table)}</b>.${esc(r.to_column ?? "?")}</span>`).join("") : '<span class="muted">No foreign keys declared.</span>'}</div></div>`;
  const draw = filter => {
    const shown = s.tables.filter(t => t.name.toLowerCase().includes(filter.toLowerCase()));
    $("#tcards").innerHTML = shown.length ? shown.map((t, i) => {
      const fks = Object.fromEntries(t.foreign_keys.map(f => [f.column, `${f.ref_table}.${f.ref_column ?? "?"}`]));
      return `<details class="tcard" ${i < 3 && !filter ? "open" : ""}><summary><span>${esc(t.name)}</span>
        <span class="meta">${t.columns.length} columns · ${fmt(t.rows)} rows</span></summary>
        <table><thead><tr><th>Column</th><th>Type</th><th>Keys</th></tr></thead><tbody>${t.columns.map(c => `<tr><td>${esc(c.name)}</td>
          <td class="muted">${esc(c.type || "–")}</td><td>${c.pk ? '<span class="pill blue">PK</span> ' : ""}${fks[c.name] ? `<span class="pill warn">FK → ${esc(fks[c.name])}</span>` : ""}</td></tr>`).join("")}</tbody></table></details>`;
    }).join("") : '<div class="empty">No table matches.</div>';
  };
  draw(""); $("#filter").oninput = e => draw(e.target.value);
}

// ---------- history ----------
async function viewHistory() {
  setTitle("Query History");
  view.innerHTML = '<div class="card"><div id="hist"><div class="skeleton"></div></div></div>';
  let items;
  try { items = (await api("/api/history?limit=100")).items; }
  catch (e) { $("#hist").innerHTML = `<div class="placeholder">History is not available: ${esc(e.message)}</div>`; return; }
  $("#hist").innerHTML = items.length ? `<div class="table-wrap"><table><thead><tr><th>When</th><th>Domain</th><th>Question</th><th>Status</th><th>Rows</th><th>Time</th><th></th></tr></thead><tbody>${items.map(i => `
    <tr><td>${ago(i.created_at)}</td><td>${i.db_id ? domainPill(i.db_id) : "–"}</td><td style="white-space:normal;min-width:260px">${esc(i.question)}</td>
    <td><span class="pill ${i.status === "success" ? "ok" : "bad"}">${i.status}</span></td><td class="num">${i.row_count ?? "–"}</td>
    <td class="num">${i.seconds != null ? i.seconds + " s" : "–"}</td><td><button class="btn small rerun" data-q="${esc(i.question)}" data-db="${esc(i.selected)}">Ask again</button></td></tr>`).join("")}</tbody></table></div>`
    : '<div class="empty">No question yet.</div>';
  $$(".rerun").forEach(b => b.onclick = () => goAsk(b.dataset.q, b.dataset.db));
}

// ---------- start ----------
const NAV = {dashboard: ["grid", "Dashboard"], assistant: ["spark", "AI Assistant"], explorer: ["db", "Database Explorer"], history: ["clock", "Query History"]};
$$("#nav a").forEach(a => { const [i, t] = NAV[a.dataset.page]; a.innerHTML = `${svg(i)}<span>${t}</span>`; });
// Show / hide the menu: a slide-in drawer on small screens, a collapsible sidebar on large ones (remembered)
const MENU_ICON = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9 4v16"/></svg>';
$("#menuBtn").innerHTML = MENU_ICON;
$("#brandMark").innerHTML = MENU_ICON;
try { if (localStorage.getItem("navCollapsed") === "1") document.body.classList.add("nav-collapsed"); } catch (e) {}
const toggleMenu = () => {
  if (window.innerWidth <= 900) { $("#sidebar").classList.toggle("open"); return; }
  const collapsed = document.body.classList.toggle("nav-collapsed");
  try { localStorage.setItem("navCollapsed", collapsed ? "1" : "0"); } catch (e) {}
};
$("#brandMark").onclick = toggleMenu;     // the button next to "InsightIQ" hides the menu
$("#menuBtn").onclick = toggleMenu;       // shown only while the menu is hidden, to bring it back
// Opening the app always lands on the AI Assistant
if (!(location.hash || "").startsWith("#/assistant")) history.replaceState(null, "", "#/assistant");
window.addEventListener("hashchange", route);
loadHealth(); setInterval(loadHealth, 30000);
route();
})();
