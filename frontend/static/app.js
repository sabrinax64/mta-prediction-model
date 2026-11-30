// Entry point: wires API, map, panels, drawer, header status and route filter.

import { createApi } from "./api.js";
import { RouteRegistry, DELAY_CLASSES, delayClass } from "./routes.js";
import { createMap } from "./map.js";
import { renderLive, renderQuality, tickQuality, renderScoreboard, bullet, feedLevel, matchLevel } from "./panels.js";
import { createDrawer } from "./drawer.js";
import { el } from "./charts.js";
import { isNum, nowSec, fmtDuration, fmtInt, fmtPct, fmtDelay } from "./format.js";

const $ = (id) => document.getElementById(id);

// ---------- theme ----------
const mql = matchMedia("(prefers-color-scheme: dark)");
function currentTheme() {
  const t = document.documentElement.getAttribute("data-theme");
  return t === "light" || t === "dark" ? t : (mql.matches ? "dark" : "light");
}
function applyThemeUi() {
  const t = currentTheme();
  $("themeIcon").textContent = t === "dark" ? "☾" : "☀";
  $("themeToggle").setAttribute("aria-label", `Switch to ${t === "dark" ? "light" : "dark"} theme`);
  mapCtl?.setTheme(t);
}
$("themeToggle").addEventListener("click", () => {
  const next = currentTheme() === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try { localStorage.setItem("mta-theme", next); } catch { /* ignore */ }
  applyThemeUi();
});
mql.addEventListener("change", applyThemeUi);

// ---------- view options (persisted) ----------
const VIEW_KEY = "mta-view";
const PRESETS = {
  minimal:  { panel: false, routeBar: false, legend: false, lines: true, stations: false, rings: false, details: false },
  standard: { panel: true,  routeBar: true,  legend: true,  lines: true, stations: true,  rings: true,  details: false },
  full:     { panel: true,  routeBar: true,  legend: true,  lines: true, stations: true,  rings: true,  details: true },
};
const view = { ...PRESETS.standard, labels: "auto" };
try {
  const saved = JSON.parse(localStorage.getItem(VIEW_KEY) || "null");
  if (saved && typeof saved === "object") for (const k of Object.keys(PRESETS.standard)) if (typeof saved[k] === "boolean") view[k] = saved[k];
  if (["auto", "letters", "dots"].includes(saved?.labels)) view.labels = saved.labels;
} catch { /* storage unavailable */ }
if (matchMedia("(max-width: 800px)").matches) view.panel = false;

function applyView({ persist = true } = {}) {
  const b = document.body;
  b.classList.toggle("no-routebar", !view.routeBar);
  b.classList.toggle("no-legend", !view.legend);
  b.classList.toggle("simple", !view.details);
  $("chips").hidden = !view.routeBar;
  $("legend").hidden = !view.legend;
  for (const cb of document.querySelectorAll("#viewMenu [data-opt]")) cb.checked = !!view[cb.dataset.opt];
  for (const pb of document.querySelectorAll("#viewMenu [data-preset]")) {
    const p = PRESETS[pb.dataset.preset];
    pb.setAttribute("aria-pressed", Object.keys(p).every((k) => p[k] === view[k]) ? "true" : "false");
  }
  for (const lb of document.querySelectorAll("#viewMenu [data-labels]")) lb.setAttribute("aria-pressed", lb.dataset.labels === view.labels ? "true" : "false");
  expandPanel(view.panel, { fromView: true });
  mapCtl?.setLabelMode(view.labels);
  mapCtl?.setLayers({ lines: view.lines, stations: view.stations, rings: view.rings });
  setTimeout(() => mapCtl?.map.invalidateSize(), 50);
  if (persist) { try { localStorage.setItem(VIEW_KEY, JSON.stringify(view)); } catch { /* ignore */ } }
}
function setViewMenu(open) {
  $("viewMenu").hidden = !open;
  $("viewBtn").setAttribute("aria-expanded", open ? "true" : "false");
}
$("viewBtn").addEventListener("click", (ev) => { ev.stopPropagation(); setViewMenu($("viewMenu").hidden); });
document.addEventListener("click", (ev) => { if (!ev.target.closest(".view-wrap")) setViewMenu(false); });
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && !$("viewMenu").hidden) { setViewMenu(false); $("viewBtn").focus(); } });
$("viewMenu").addEventListener("change", (ev) => {
  const k = ev.target.dataset?.opt;
  if (!k) return;
  view[k] = ev.target.checked;
  applyView();
});
$("viewMenu").addEventListener("click", (ev) => {
  const lb = ev.target.closest("[data-labels]");
  if (lb) { view.labels = lb.dataset.labels; applyView(); return; }
  const pb = ev.target.closest("[data-preset]");
  if (!pb) return;
  Object.assign(view, PRESETS[pb.dataset.preset]);
  applyView();
});

// ---------- state ----------
const registry = new RouteRegistry();
const ctx = {
  registry, filter: null,
  state: null, stateError: null,
  health: null, healthError: null,
  delays: null, delaysError: null,
  accuracy: null, accuracyError: null,
};
const ui = {
  tab: "live",
  liveSort: "route",
  days: 7,
  horizon: 300,
  routeSort: { key: "route", dir: "desc" },
  conn: { state: "connecting", attempt: 0, retryInMs: 0 },
  dirty: { live: true, quality: true, score: true },
};
let mapCtl = null;
let api = null;

// ---------- toast ----------
let toastTimer = 0;
function toast(msg, ms = 4000) {
  const t = $("toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, ms);
}

// ---------- legend ----------
function buildLegend() {
  const list = $("legendList");
  list.replaceChildren();
  for (const c of DELAY_CLASSES) {
    list.appendChild(el("li", { class: "legend-item" }, [
      el("span", { class: `legend-ring ring-${c.key}`, "aria-hidden": "true" }),
      el("span", { class: "legend-label", text: c.label }),
      el("span", { class: "legend-hint-inline muted", text: c.hint }),
    ]));
  }
}

// ---------- route chips ----------
function buildChips() {
  const nav = $("chips");
  nav.querySelector(".chips-loading")?.remove();
  for (const n of nav.querySelectorAll(".chip-group")) n.remove();
  for (const g of registry.groups()) {
    const grp = el("div", { class: "chip-group", role: "group", "aria-label": `Routes ${g.routes.map((r) => r.route_id).join(" ")}` });
    for (const r of g.routes) {
      const b = el("button", {
        class: "chip chip-route", type: "button", "data-route": r.route_id, "aria-pressed": "false",
        title: r.name ? `${r.route_id} — ${r.name}` : `Route ${r.route_id}`,
        onclick: (ev) => toggleRoute(r.route_id, ev.shiftKey),
      }, [bullet(registry, r.route_id, { size: "chip" })]);
      grp.appendChild(b);
    }
    nav.appendChild(grp);
  }
  syncChips();
}
function syncChips() {
  const f = ctx.filter;
  for (const b of document.querySelectorAll("#chips .chip")) {
    const rid = b.dataset.route;
    const on = rid === "*" ? !f : !!(f && f.has(rid));
    b.classList.toggle("active", on);
    b.classList.toggle("dim", rid !== "*" && !!f && !on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  }
}
function toggleRoute(rid, additive) {
  const f = ctx.filter ? new Set(ctx.filter) : new Set();
  if (!ctx.filter) f.add(rid); // first click isolates
  else if (f.has(rid)) f.delete(rid);
  else f.add(rid);
  void additive;
  setFilter(f.size ? f : null);
}
function setFilter(f) {
  ctx.filter = f;
  syncChips();
  mapCtl?.setFilter(f);
  markAllDirty();
  updateHeader();
}
$("chips").addEventListener("click", (ev) => {
  const b = ev.target.closest(".chip-all");
  if (b) setFilter(null);
});

// ---------- tabs ----------
const TABS = ["live", "quality", "score"];
function setTab(name) {
  ui.tab = name;
  for (const t of TABS) {
    const btn = $(`tab-${t}`), pane = $(`pane-${t}`);
    const on = t === name;
    btn.setAttribute("aria-selected", on ? "true" : "false");
    btn.tabIndex = on ? 0 : -1;
    pane.hidden = !on;
  }
  renderPanels();
}
for (const t of TABS) {
  $(`tab-${t}`).addEventListener("click", () => { setTab(t); expandPanel(true); });
}
document.querySelector(".tabs").addEventListener("keydown", (ev) => {
  const i = TABS.indexOf(ui.tab);
  if (ev.key === "ArrowRight" || ev.key === "ArrowLeft") {
    const n = (i + (ev.key === "ArrowRight" ? 1 : -1) + TABS.length) % TABS.length;
    setTab(TABS[n]); $(`tab-${TABS[n]}`).focus(); ev.preventDefault();
  }
});
function expandPanel(expanded, { fromView = false } = {}) {
  if (!fromView && view.panel !== expanded) { view.panel = expanded; applyView(); return; }
  document.body.classList.toggle("panel-collapsed", !expanded);
  $("panelToggle").setAttribute("aria-expanded", expanded ? "true" : "false");
  $("panelCollapse").setAttribute("aria-label", expanded ? "Collapse panel" : "Expand panel");
  $("panelCollapse").querySelector("span").textContent = expanded ? "⌄" : "⌃";
  setTimeout(() => mapCtl?.map.invalidateSize(), 250);
}
$("panelToggle").addEventListener("click", () => expandPanel(document.body.classList.contains("panel-collapsed")));
$("panelCollapse").addEventListener("click", () => expandPanel(document.body.classList.contains("panel-collapsed")));

// ---------- panels ----------
function markAllDirty() { ui.dirty = { live: true, quality: true, score: true }; scheduleRender(); }
let renderQueued = false;
function scheduleRender() {
  if (renderQueued) return;
  renderQueued = true;
  requestAnimationFrame(() => { renderQueued = false; renderPanels(); });
}
function renderPanels() {
  const t = ui.tab;
  if (!ui.dirty[t]) return;
  ui.dirty[t] = false;
  const pane = $(`pane-${t}`);
  const scroll = pane.scrollTop;
  if (t === "live") renderLive(pane, ctx, { onSelectRoute: (rid) => setFilter(ctx.filter?.size === 1 && ctx.filter.has(rid) ? null : new Set([rid])), sortMode: ui.liveSort, onSortChange: (m) => { ui.liveSort = m; ui.dirty.live = true; renderPanels(); } });
  else if (t === "quality") { renderQuality(pane, ctx); tickQuality(pane); }
  else renderScoreboard(pane, ctx, {
    days: ui.days, onDaysChange: (d) => { ui.days = d; loadAccuracy(); },
    horizon: ui.horizon, onHorizonChange: (h) => { ui.horizon = h; ui.dirty.score = true; renderPanels(); },
    sort: ui.routeSort, onSortChange: (s) => { ui.routeSort = s; ui.dirty.score = true; renderPanels(); },
  });
  pane.scrollTop = scroll;
}

// ---------- header ----------
function healthAssessment() {
  const reasons = [];
  let level = "good";
  const bump = (lvl, why) => { reasons.push(why); if (lvl === "critical" || (lvl === "warning" && level === "good")) level = lvl; };
  const now = nowSec();
  if (ui.conn.state === "reconnecting") bump(ui.conn.attempt >= 3 ? "critical" : "warning", `live feed reconnecting (attempt ${ui.conn.attempt})`);
  if (ui.conn.state === "offline") bump("critical", "live feed offline");
  if (!ctx.state) { if (ctx.stateError) bump("critical", `no state: ${ctx.stateError}`); else return { level: "unknown", reasons: ["waiting for first snapshot"] }; }
  else {
    const age = now - (ctx.state.generated_at ?? now);
    if (age > 300) bump("critical", `snapshot is ${fmtDuration(age)} old`);
    else if (age > 90) bump("warning", `snapshot is ${fmtDuration(age)} old`);
    const q = ctx.state.quality || {};
    const rate = isNum(q.match_rate) ? q.match_rate : (q.trains ? (q.matched || 0) / q.trains : null);
    const ml = matchLevel(rate);
    if (ml === "critical") bump("critical", `match rate ${fmtPct(rate)}`);
    else if (ml === "warning") bump("warning", `match rate ${fmtPct(rate)}`);
    const ages = Object.entries(ctx.state.feed_ages || {});
    const stale = ages.filter(([, a]) => feedLevel(isNum(a) ? a + Math.max(0, age) : null) === "critical");
    const degraded = ages.filter(([, a]) => feedLevel(isNum(a) ? a + Math.max(0, age) : null) === "warning");
    if (stale.length && stale.length >= Math.ceil(ages.length / 2)) bump("critical", `${stale.length} of ${ages.length} feeds stale`);
    else if (stale.length) bump("warning", `stale feed: ${stale.map(([f]) => f).join(", ")}`);
    if (degraded.length) bump("warning", `slow feed: ${degraded.map(([f]) => f).join(", ")}`);
    if (!ctx.state.trains?.length) bump("critical", "no trains in snapshot");
  }
  if (ctx.health) {
    if (ctx.health.status !== "ok") bump("critical", `backend status ${String(ctx.health.status)}`);
    const total = (ctx.health.polls_ok || 0) + (ctx.health.polls_failed || 0);
    if (total > 10 && (ctx.health.polls_failed || 0) / total > 0.1) bump("warning", `${fmtPct((ctx.health.polls_failed || 0) / total)} of polls failed`);
  } else if (ctx.healthError) bump("warning", `/api/health: ${ctx.healthError}`);
  return { level, reasons };
}

function updateHeader() {
  const conn = $("connPill");
  conn.dataset.state = ui.conn.state;
  const txt = { connecting: "connecting", live: api?.mode === "mock" ? "live (mock)" : "live", reconnecting: `reconnecting${ui.conn.attempt ? ` #${ui.conn.attempt}` : ""}`, offline: "offline" }[ui.conn.state] || ui.conn.state;
  $("connText").textContent = txt;

  const ha = healthAssessment();
  const hp = $("healthPill");
  hp.dataset.level = ha.level;
  $("healthText").textContent = { good: "data healthy", warning: "data degraded", critical: "data unhealthy", unknown: "data health —" }[ha.level];
  $("healthTextShort").textContent = { good: "healthy", warning: "degraded", critical: "unhealthy", unknown: "health" }[ha.level];
  $("healthReason").textContent = ha.reasons.length ? ha.reasons.join(" · ") : "all feeds fresh, match rate good, backend ok";
  hp.title = $("healthReason").textContent;

  if (mapCtl && ctx.state) {
    const shown = mapCtl.shownCount(), total = mapCtl.trainCount();
    $("shownCount").textContent = ctx.filter ? `${fmtInt(shown)} of ${fmtInt(total)} trains` : `${fmtInt(total)} trains`;
  }
  tickHeader();
}
function tickHeader() {
  const gen = ctx.state?.generated_at;
  const el_ = $("updatedAge");
  if (!isNum(gen)) { el_.textContent = "updated —"; el_.dataset.level = ""; return; }
  const age = Math.max(0, Math.round(nowSec() - gen));
  el_.textContent = `updated ${age < 1 ? "now" : fmtDuration(age) + " ago"}`;
  el_.dataset.level = age > 300 ? "critical" : age > 90 ? "warning" : "";
}
$("healthPill").addEventListener("click", () => { setTab("quality"); expandPanel(true); });

// ---------- hover tip over map ----------
const hoverTip = $("hoverTip");
function showHover(train, px) {
  if (!train || !px) { hoverTip.hidden = true; return; }
  hoverTip.replaceChildren(
    bullet(registry, train.route_id, { size: "sm" }),
    el("span", { class: "hover-name", text: `${train.status === "STOPPED_AT" ? "at" : "→"} ${train.next_stop?.name ?? "?"}` }),
    el("span", { class: `hover-delay num delay-${delayClass(train.delay_seconds)}`, text: fmtDelay(train.delay_seconds) }),
  );
  hoverTip.hidden = false;
  const wrap = document.querySelector(".map-wrap").getBoundingClientRect();
  let x = px.x + 14, y = px.y - 14;
  if (x + hoverTip.offsetWidth > wrap.width - 8) x = px.x - hoverTip.offsetWidth - 14;
  hoverTip.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
}

// ---------- data loading ----------
function errMsg(e) { return e?.message ? String(e.message) : String(e); }

function applyState(s) {
  if (!s || typeof s !== "object") return;
  ctx.state = s; ctx.stateError = null;
  let newRoutes = false;
  for (const t of s.trains || []) if (t && registry.ensure(t.route_id)) newRoutes = true;
  if (newRoutes) buildChips();
  mapCtl.setTrains(s.trains, s.generated_at);
  if (drawer.isOpen) drawer.update(mapCtl.getTrain(drawer.tripId));
  markAllDirty();
  updateHeader();
}

async function loadState() {
  try { applyState(await api.getState()); }
  catch (e) { if (!ctx.state) { ctx.stateError = errMsg(e); markAllDirty(); updateHeader(); } }
}
async function loadRoutes() {
  try { registry.loadFromApi(await api.getRoutes()); }
  catch (e) { toast(`Routes unavailable (${errMsg(e)}); using built-in MTA colors.`); }
  buildChips();
}
async function loadLines() {
  try { mapCtl.setLines(await api.getLines()); }
  catch (e) { toast(`Line shapes unavailable: ${errMsg(e)}. Trains still shown.`, 6000); }
}
async function loadStations() {
  try { mapCtl.setStations(await api.getStations()); }
  catch (e) { toast(`Stations unavailable: ${errMsg(e)}.`, 6000); }
}
async function loadDelays() {
  try { ctx.delays = await api.getDelays(180); ctx.delaysError = null; }
  catch (e) { ctx.delaysError = errMsg(e); }
  ui.dirty.live = true; scheduleRender();
}
async function loadHealth() {
  try { ctx.health = await api.getHealth(); ctx.healthError = null; }
  catch (e) { ctx.healthError = errMsg(e); }
  ui.dirty.quality = true; scheduleRender(); updateHeader();
}
let accuracyReq = 0;
async function loadAccuracy() {
  const req = ++accuracyReq;
  $("pane-score").classList.add("refreshing");
  try {
    const a = await api.getAccuracy(ui.days);
    if (req !== accuracyReq) return;
    ctx.accuracy = a; ctx.accuracyError = null;
  } catch (e) {
    if (req !== accuracyReq) return;
    ctx.accuracyError = errMsg(e);
  }
  $("pane-score").classList.remove("refreshing");
  ui.dirty.score = true; scheduleRender();
}

// ---------- drawer ----------
const drawer = createDrawer({
  root: $("drawer"), registry,
  onClose: () => { drawer.hide(); mapCtl.select(null); },
  onLocate: (id) => mapCtl.flyToTrain(id),
});
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && drawer.isOpen) { drawer.hide(); mapCtl.select(null); }
});

// ---------- boot ----------
async function boot() {
  buildLegend();
  api = await createApi();
  if (api.mode === "mock") { $("modeBadge").hidden = false; document.title = "MTA Subway Tracker (mock)"; }

  mapCtl = createMap({
    container: $("map"), registry,
    onTrainSelect: (train) => { if (train) drawer.show(train); else if (drawer.isOpen) { drawer.hide(); } },
    onHoverTrain: showHover,
  });
  applyThemeUi();
  applyView({ persist: false });

  // Keyboard train cycling on the map container.
  $("map").addEventListener("keydown", (ev) => {
    if (ev.key !== "[" && ev.key !== "]" && ev.key !== "Enter") return;
    const ids = mapCtl.visibleTrainIds();
    if (!ids.length) return;
    if (ev.key === "Enter") { const t = mapCtl.getTrain(mapCtl.selectedId); if (t) drawer.show(t); return; }
    const i = ids.indexOf(mapCtl.selectedId);
    const n = ev.key === "]" ? (i + 1) % ids.length : (i - 1 + ids.length) % ids.length;
    mapCtl.select(ids[n]);
    mapCtl.flyToTrain(ids[n]);
    drawer.show(mapCtl.getTrain(ids[n]));
    $("map").focus();
    ev.preventDefault();
  });

  await loadRoutes();
  loadLines(); loadStations();
  await loadState();
  loadDelays(); loadHealth(); loadAccuracy();

  api.connectLive({
    onMessage: applyState,
    onStatus: (s) => { ui.conn = s; updateHeader(); },
  });

  setInterval(loadDelays, 60000);
  setInterval(loadHealth, 30000);
  setInterval(loadAccuracy, 120000);
  // Fallback: if the socket has not delivered for a while, poll /api/state.
  setInterval(() => {
    const age = ctx.state ? nowSec() - ctx.state.generated_at : Infinity;
    if (ui.conn.state !== "live" || age > 120) loadState();
  }, 30000);
  setInterval(() => {
    tickHeader();
    drawer.tick();
    if (ui.tab === "quality") tickQuality($("pane-quality"));
    // Health level can change purely with time (ages grow).
    if (ctx.state) updateHeader();
  }, 1000);

  // Small hook for review tooling (screenshots, console poking). Not used by the UI.
  window.__mta = {
    setTab, expandPanel, setFilter, view, applyView,
    openTrain(i = 0) {
      const ids = mapCtl.visibleTrainIds();
      const id = ids[Math.min(i, ids.length - 1)];
      if (!id) return null;
      mapCtl.select(id); mapCtl.flyToTrain(id); drawer.show(mapCtl.getTrain(id));
      return id;
    },
    get ctx() { return ctx; },
  };
}

boot().catch((e) => {
  console.error(e);
  toast(`Failed to start: ${errMsg(e)}`, 10000);
});
