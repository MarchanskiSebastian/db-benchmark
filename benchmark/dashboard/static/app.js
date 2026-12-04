const ENGINE_ORDER = ["postgres", "mysql", "mongodb", "neo4j"];
const ENGINE_LABELS = { postgres: "PostgreSQL", mysql: "MySQL", mongodb: "MongoDB", neo4j: "Neo4j" };
const PARTS = [
  { key: "db", label: "Database engine" },
  { key: "driver", label: "Driver + DB network" },
  { key: "server", label: "Setup, cleanup, API" },
  { key: "http", label: "HTTP (browser ↔ API)" },
];
const METRIC_LABELS = {
  total_ms: "Round trip", server_ms: "API server", query_ms: "Query", db_ms: "DB engine",
};

const state = {
  engines: [], scenarios: [], status: {}, results: new Map(), running: false, stop: false, charts: {},
};

const $ = (sel) => document.querySelector(sel);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const label = (engine) => ENGINE_LABELS[engine] || engine;
const engineIndex = (engine) => {
  const known = ENGINE_ORDER.indexOf(engine);
  return known >= 0 ? known : ENGINE_ORDER.length + state.engines.map((e) => e.name)
    .filter((n) => !ENGINE_ORDER.includes(n)).indexOf(engine);
};
const engineColor = (engine) => css(`--engine-${(engineIndex(engine) % 8) + 1}`);
const sortEngines = (names) => [...names].sort((a, b) => engineIndex(a) - engineIndex(b));

function median(values) {
  const v = values.filter((x) => x !== null && x !== undefined).sort((a, b) => a - b);
  if (!v.length) return null;
  const mid = Math.floor(v.length / 2);
  return v.length % 2 ? v[mid] : (v[mid - 1] + v[mid]) / 2;
}

function fmt(ms) {
  if (ms === null || ms === undefined) return "–";
  if (ms >= 1000) return (ms / 1000).toFixed(2) + " s";
  if (ms >= 100) return ms.toFixed(0);
  if (ms >= 10) return ms.toFixed(1);
  return ms.toFixed(2);
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "style") node.style.cssText = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== false && v !== null && v !== undefined) node.setAttribute(k, v === true ? "" : v);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

/* ---------- setup panel ---------- */

function renderEngines() {
  const box = $("#engines");
  box.replaceChildren();
  for (const engine of sortEngines(state.engines.map((e) => e.name))) {
    const info = state.engines.find((e) => e.name === engine);
    const status = state.status[engine];
    const down = info.error || (status && !status.ok);
    const title = info.error || (status ? (status.ok ? `Connected. DB time: ${status.db_time}` : status.error) : "Checking…");
    box.append(el("label", { class: "chip" + (down ? " down" : ""), title },
      el("input", { type: "checkbox", value: engine, checked: !down, disabled: !!info.error }),
      el("span", { class: "swatch", style: `background:${engineColor(engine)}` }),
      label(engine),
      el("span", { class: "dot" + (status ? (status.ok ? " ok" : " err") : "") })));
  }
}

function renderScenarios() {
  const box = $("#scenarios");
  box.replaceChildren();
  const groups = [["create", "C"], ["read", "R"], ["update", "U"], ["delete", "D"], ["semi-structured", "J"]];
  for (const [op, prefix] of groups) {
    const items = state.scenarios.filter((s) => s.id[0] === prefix);
    if (!items.length) continue;
    const groupBox = el("input", { type: "checkbox", checked: true, "data-group": op });
    const group = el("div", { class: "group" },
      el("div", { class: "group-head" }, el("label", { class: "check" }, groupBox, op),
        el("span", { class: "muted" }, `${items.length}`)));
    for (const s of items) {
      group.append(el("label", { class: "scenario", title: `Available on: ${s.engines.map(label).join(", ")}` },
        el("input", { type: "checkbox", value: s.id, checked: true, "data-op": op }),
        el("span", { class: "id" }, s.id),
        el("span", {}, s.name, el("span", { class: "desc" }, s.description))));
    }
    groupBox.addEventListener("change", () => {
      group.querySelectorAll("input[data-op]").forEach((c) => { c.checked = groupBox.checked; });
      updateCount();
    });
    box.append(group);
  }
  box.addEventListener("change", updateCount);
  updateCount();
}

function updateCount() {
  for (const groupBox of document.querySelectorAll("input[data-group]")) {
    const boxes = [...document.querySelectorAll(`input[data-op="${groupBox.dataset.group}"]`)];
    const on = boxes.filter((b) => b.checked).length;
    groupBox.checked = on === boxes.length;
    groupBox.indeterminate = on > 0 && on < boxes.length;
  }
  const n = selectedScenarios().length;
  $("#selected-count").textContent = `· ${n} of ${state.scenarios.length} selected`;
}

const selectedScenarios = () => [...document.querySelectorAll("input[data-op]:checked")].map((c) => c.value);
const selectedEngines = () => [...document.querySelectorAll("#engines input:checked")].map((c) => c.value);

/* ---------- running ---------- */

async function runOne(engine, scenario) {
  const start = performance.now();
  let body;
  try {
    const res = await fetch("/api/run", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ engine, scenario }), cache: "no-store",
    });
    body = await res.json();
  } catch (err) {
    body = { ok: false, error: `request failed: ${err.message}` };
  }
  return { ...body, total_ms: performance.now() - start };
}

async function run(scenarioIds) {
  const engines = selectedEngines();
  const runs = Math.max(1, parseInt($("#runs").value, 10) || 1);
  const warmup = Math.max(0, parseInt($("#warmup").value, 10) || 0);
  const jobs = [];
  for (const sid of scenarioIds) {
    const scenario = state.scenarios.find((s) => s.id === sid);
    for (const engine of sortEngines(engines)) if (scenario.engines.includes(engine)) jobs.push([sid, engine]);
  }
  if (!jobs.length) return setProgress(0, 0, "Nothing to run: pick at least one engine and scenario");

  setRunning(true);
  const total = jobs.length * (runs + warmup);
  let done = 0;
  for (const [sid, engine] of jobs) {
    if (state.stop) break;
    const measured = [];
    for (let i = 1 - warmup; i <= runs && !state.stop; i++) {
      setProgress(done, total, `${sid} · ${label(engine)} · ${i <= 0 ? "warm-up" : `run ${i}/${runs}`}`);
      const result = await runOne(engine, sid);
      done++;
      if (i > 0) measured.push({ ...result, run: i, engine, scenario: sid, timestamp: new Date().toISOString() });
    }
    if (measured.length) state.results.set(`${sid}|${engine}`, measured);
    renderResults();
  }
  setProgress(done, total, state.stop ? `Stopped after ${done} of ${total} requests` : `Done: ${total} requests`);
  setRunning(false);
}

function setRunning(on) {
  state.running = on;
  state.stop = false;
  $("#run-selected").disabled = on;
  $("#run-all").disabled = on;
  $("#stop").disabled = !on;
}

function setProgress(done, total, text) {
  const box = document.querySelector(".progress");
  box.hidden = false;
  box.querySelector(".bar").style.setProperty("--done", total ? `${(done / total) * 100}%` : "0%");
  $("#progress-text").textContent = text;
}

/* ---------- aggregation ---------- */

function summarize(runs) {
  const ok = runs.filter((r) => r.ok);
  const pick = (f) => median(ok.map(f));
  const queries = ok.map((r) => r.query_ms);
  const s = {
    runs: runs.length, failed: runs.length - ok.length, error: runs.find((r) => !r.ok)?.error,
    total_ms: pick((r) => r.total_ms), server_ms: pick((r) => r.server_ms), query_ms: pick((r) => r.query_ms),
    db_ms: pick((r) => r.db_ms), overhead_ms: pick((r) => r.setup_ms + r.cleanup_ms),
    http_ms: pick((r) => r.total_ms - r.server_ms), rows: ok.length ? ok[ok.length - 1].rows : null,
    min_ms: queries.length ? Math.min(...queries) : null, max_ms: queries.length ? Math.max(...queries) : null,
  };
  s.parts = {
    db: s.db_ms ?? 0,
    driver: Math.max((s.query_ms ?? 0) - (s.db_ms ?? 0), 0),
    server: Math.max((s.server_ms ?? 0) - (s.query_ms ?? 0), 0),
    http: Math.max(s.http_ms ?? 0, 0),
  };
  return s;
}

function grouped() {
  const out = new Map();
  for (const [key, runs] of state.results) {
    const [sid, engine] = key.split("|");
    if (!out.has(sid)) out.set(sid, new Map());
    out.get(sid).set(engine, summarize(runs));
  }
  const order = state.scenarios.map((s) => s.id);
  return new Map([...out].sort((a, b) => order.indexOf(a[0]) - order.indexOf(b[0])));
}

/* ---------- charts and table ---------- */

function chartDefaults() {
  Chart.defaults.color = css("--text-2");
  Chart.defaults.borderColor = css("--grid");
  Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
}

const tooltip = {
  callbacks: { label: (ctx) => `${ctx.dataset.label}: ${ctx.raw === null ? "n/a" : fmt(ctx.raw) + " ms"}` },
};

function renderMedians(data, engines) {
  const metric = $("#metric").value;
  const labels = [...data.keys()];
  const datasets = engines.map((engine) => ({
    label: label(engine),
    data: labels.map((sid) => data.get(sid).get(engine)?.[metric] ?? null),
    backgroundColor: engineColor(engine), borderRadius: 4, borderSkipped: "start",
    borderColor: css("--surface"), borderWidth: { left: 1, right: 1 },
    categoryPercentage: 0.75, barPercentage: 0.9,
  }));
  const log = $("#log").checked;
  const options = {
    responsive: true, maintainAspectRatio: false, animation: false,
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { position: "top", align: "end", labels: { boxWidth: 10, boxHeight: 10, useBorderRadius: true, borderRadius: 3 } },
      tooltip: { ...tooltip, callbacks: { ...tooltip.callbacks, title: (items) => scenarioTitle(items[0].label) } },
    },
    scales: {
      x: { grid: { display: false } },
      y: { type: log ? "logarithmic" : "linear", beginAtZero: !log, title: { display: true, text: `${METRIC_LABELS[metric]} (ms)` } },
    },
  };
  replaceChart("medians", { type: "bar", data: { labels, datasets }, options });
}

function renderBreakdown(data, engines) {
  const select = $("#breakdown-scenario");
  const current = select.value;
  select.replaceChildren(el("option", { value: "*" }, "All run scenarios (sum of medians)"),
    ...[...data.keys()].map((sid) => el("option", { value: sid }, scenarioTitle(sid))));
  select.value = [...select.options].some((o) => o.value === current) ? current : "*";

  const sids = select.value === "*" ? [...data.keys()] : [select.value];
  const shown = engines.filter((e) => sids.some((sid) => data.get(sid).has(e)));
  const datasets = PARTS.map((part, i) => ({
    label: part.label,
    data: shown.map((engine) => sids.reduce((sum, sid) => sum + (data.get(sid).get(engine)?.parts[part.key] ?? 0), 0)),
    backgroundColor: css(`--part-${i + 1}`), borderColor: css("--surface"), borderWidth: 1,
    borderRadius: i === PARTS.length - 1 ? 4 : 0, borderSkipped: false, barPercentage: 0.7,
  }));
  replaceChart("breakdown", {
    type: "bar",
    data: { labels: shown.map(label), datasets },
    options: {
      indexAxis: "y", responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: "index", intersect: false },
      plugins: { legend: { position: "top", align: "end", labels: { boxWidth: 10, boxHeight: 10 } }, tooltip },
      scales: { x: { stacked: true, title: { display: true, text: "ms" } }, y: { stacked: true, grid: { display: false } } },
    },
  });
}

function replaceChart(name, config) {
  state.charts[name]?.destroy();
  state.charts[name] = new Chart($(`#chart-${name}`), config);
}

function scenarioTitle(sid) {
  const s = state.scenarios.find((x) => x.id === sid);
  return s ? `${sid} · ${s.name}` : sid;
}

function renderTable(data, engines) {
  const metric = $("#metric").value;
  const tbody = $("#table tbody");
  tbody.replaceChildren();
  const cols = ["total_ms", "http_ms", "server_ms", "overhead_ms", "query_ms", "db_ms"];
  for (const [sid, byEngine] of data) {
    const present = engines.filter((e) => byEngine.has(e));
    const values = present.map((e) => byEngine.get(e)[metric]).filter((v) => v !== null);
    const best = values.length > 1 ? Math.min(...values) : null;
    present.forEach((engine, i) => {
      const s = byEngine.get(engine);
      const row = el("tr", { class: i === 0 ? "first" : "" },
        el("td", {}, i === 0 ? scenarioTitle(sid) : ""),
        el("td", {}, el("span", { class: "engine-cell" },
          el("span", { class: "swatch", style: `background:${engineColor(engine)}` }), label(engine))),
        el("td", { class: "num" + (s.failed ? " fail" : ""), title: s.error || "" },
          s.failed ? `${s.runs - s.failed}/${s.runs} ⚠` : `${s.runs}`));
      for (const col of cols) {
        const isBest = col === metric && s[col] !== null && s[col] === best;
        row.append(el("td", { class: "num" + (isBest ? " best" : "") }, fmt(s[col])));
      }
      row.append(el("td", { class: "num" }, s.min_ms === null ? "–" : `${fmt(s.min_ms)} – ${fmt(s.max_ms)}`),
        el("td", { class: "num" }, s.rows ?? "–"));
      tbody.append(row);
    });
  }
  const notes = Object.entries(state.status).filter(([, v]) => v.ok)
    .map(([engine, v]) => `${label(engine)}: ${v.db_time}.`);
  $("#db-notes").textContent = notes.length ? `DB engine time: ${notes.join(" ")}` : "";
}

function renderResults() {
  const data = grouped();
  $("#results").hidden = data.size === 0;
  if (!data.size) return;
  const engines = sortEngines(new Set([...data.values()].flatMap((m) => [...m.keys()])));
  renderTable(data, engines);
  if (window.Chart) {
    chartDefaults();
    renderMedians(data, engines);
    renderBreakdown(data, engines);
  }
}

/* ---------- index study (saved CLI runs) ---------- */

async function loadStudy() {
  try {
    state.study = await (await fetch("/api/study", { cache: "no-store" })).json();
  } catch {
    state.study = { summary: [], hypothesis: [] };
  }
  const sizes = [...new Set(state.study.summary.map((r) => r.dataset_size))]
    .sort((a, b) => ["S", "M", "L", "XL"].indexOf(a) - ["S", "M", "L", "XL"].indexOf(b));
  const select = $("#study-size");
  const current = select.value;
  select.replaceChildren(...sizes.map((size) => el("option", { value: size }, `Size ${size}`)));
  if (sizes.includes(current)) select.value = current;
  renderStudy();
}

function renderStudy() {
  const study = state.study || { summary: [], hypothesis: [] };
  const size = $("#study-size").value;
  const rows = study.summary.filter((r) => r.dataset_size === size);
  $("#study-empty").hidden = rows.length > 0;
  $("#study-body").hidden = rows.length === 0;
  if (!rows.length) return;

  const hyp = $("#hypothesis tbody");
  hyp.replaceChildren(...study.hypothesis.filter((h) => h.dataset_size === size || h.hypothesis.startsWith("H3"))
    .map((h) => el("tr", {},
      el("td", {}, h.hypothesis), el("td", {}, label(h.engine)), el("td", {}, h.dataset_size),
      el("td", { class: "num" }, h.geomean_speedup === null ? "–" : `${h.geomean_speedup.toFixed(2)}×`),
      el("td", {}, el("span", { class: "verdict " + (h.verdict === "supported" ? "supported" : h.verdict === "not supported" ? "not" : "") }, h.verdict)),
      el("td", { class: "wrap" }, h.scenarios))));

  const engines = sortEngines(new Set(rows.map((r) => r.engine)));
  const sids = [...new Set(rows.map((r) => r.scenario_id))]
    .sort((a, b) => state.scenarios.findIndex((s) => s.id === a) - state.scenarios.findIndex((s) => s.id === b));
  const find = (sid, engine) => rows.find((r) => r.scenario_id === sid && r.engine === engine);

  const tbody = $("#study-table tbody");
  tbody.replaceChildren();
  for (const sid of sids) {
    engines.filter((e) => find(sid, e)).forEach((engine, i) => {
      const r = find(sid, engine);
      tbody.append(el("tr", { class: i === 0 ? "first" : "" },
        el("td", {}, i === 0 ? scenarioTitle(sid) : ""),
        el("td", {}, el("span", { class: "engine-cell" },
          el("span", { class: "swatch", style: `background:${engineColor(engine)}` }), label(engine))),
        el("td", { class: "num" }, `${r.n_noindex} / ${r.n_indexed}`),
        el("td", { class: "num" }, fmt(r.median_noindex)), el("td", { class: "num" }, fmt(r.median_indexed)),
        el("td", { class: "num" + (r.change !== "no significant change" ? " best" : "") },
          r.speedup === null ? "–" : `${r.speedup.toFixed(2)}×`),
        el("td", { class: "num" }, r.p_value_log === null ? "–" : r.p_value_log < 0.001 ? "<0.001" : r.p_value_log.toFixed(3)),
        el("td", {}, r.change)));
    });
  }

  if (!window.Chart) return;
  chartDefaults();
  replaceChart("speedup", {
    type: "bar",
    data: {
      labels: sids,
      datasets: engines.map((engine) => ({
        label: label(engine), data: sids.map((sid) => find(sid, engine)?.speedup ?? null),
        backgroundColor: engineColor(engine), borderRadius: 4, borderSkipped: "start",
        borderColor: css("--surface"), borderWidth: { left: 1, right: 1 },
        categoryPercentage: 0.75, barPercentage: 0.9, base: 1,
      })),
    },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "top", align: "end", labels: { boxWidth: 10, boxHeight: 10 } },
        tooltip: { callbacks: {
          title: (items) => scenarioTitle(items[0].label),
          label: (ctx) => `${ctx.dataset.label}: ${ctx.raw === null ? "n/a" : ctx.raw.toFixed(2) + "×"}`,
        } },
      },
      scales: {
        x: { grid: { display: false } },
        y: { type: "logarithmic", title: { display: true, text: "Speedup (×, above 1 = faster with indexes)" },
          ticks: { callback: (v) => [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].includes(v) ? `${v}×` : "" } },
      },
    },
  });
}

/* ---------- export ---------- */

function downloadCsv() {
  const size = $("#size").value;
  const fields = ["engine", "dataset_size", "scenario_id", "run", "ok", "total_ms", "server_ms", "setup_ms",
    "query_ms", "db_ms", "cleanup_ms", "rows_affected", "error", "timestamp"];
  const lines = [fields.join(",")];
  for (const runs of state.results.values()) {
    for (const r of runs) {
      const row = { ...r, dataset_size: size, scenario_id: r.scenario, rows_affected: r.rows };
      lines.push(fields.map((f) => {
        const v = row[f];
        if (v === null || v === undefined) return "";
        if (typeof v === "number") return Number.isInteger(v) ? v : v.toFixed(3);
        return /[",\n]/.test(String(v)) ? `"${String(v).replaceAll('"', '""')}"` : v;
      }).join(","));
    }
  }
  const blob = new Blob([lines.join("\n") + "\n"], { type: "text/csv" });
  const stamp = new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
  const a = el("a", { href: URL.createObjectURL(blob), download: `dashboard_${size.toLowerCase()}_${stamp}.csv` });
  a.click();
  URL.revokeObjectURL(a.href);
}

/* ---------- theme and init ---------- */

function initTheme() {
  let saved = null;
  try { saved = localStorage.getItem("theme"); } catch { /* storage blocked */ }
  if (saved) document.documentElement.dataset.theme = saved;
  $("#theme").addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme
      ? document.documentElement.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.dataset.theme = dark ? "light" : "dark";
    try { localStorage.setItem("theme", document.documentElement.dataset.theme); } catch { /* ignore */ }
    renderEngines();
    renderResults();
    renderStudy();
  });
}

async function init() {
  initTheme();
  const data = await (await fetch("/api/scenarios")).json();
  state.engines = data.engines;
  state.scenarios = data.scenarios;
  renderEngines();
  renderScenarios();

  document.querySelectorAll("[data-select]").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll("input[data-op]").forEach((c) => { c.checked = b.dataset.select === "all"; });
    updateCount();
  }));
  $("#run-selected").addEventListener("click", () => run(selectedScenarios()));
  $("#run-all").addEventListener("click", () => run(state.scenarios.map((s) => s.id)));
  $("#stop").addEventListener("click", () => { state.stop = true; $("#stop").disabled = true; });
  $("#metric").addEventListener("change", renderResults);
  $("#log").addEventListener("change", renderResults);
  $("#breakdown-scenario").addEventListener("change", renderResults);
  $("#download").addEventListener("click", downloadCsv);
  $("#study-size").addEventListener("change", renderStudy);
  $("#study-reload").addEventListener("click", loadStudy);
  loadStudy();

  state.status = await (await fetch("/api/status")).json();
  renderEngines();
}

init();
