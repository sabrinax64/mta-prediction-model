// Side panels: Live (per-route delays), Data quality, Scoreboard (MTA accuracy).
// Each render() rebuilds its pane from the current ctx; ticking values are
// refreshed by tick() without a rebuild.

import { el, sparkline, lineChart, divergingColumns, hbars, meter, stackedBar, legend, niceTicks } from "./charts.js";
import {
  isNum, DASH, fmtDelay, fmtSecShort, fmtPct, fmtInt, fmtCompact, fmtBytes, fmtDuration,
  fmtDateTime, fmtTime, fmtHorizon, fmtRelative, nowSec,
} from "./format.js";
import { delayClass } from "./routes.js";

export function bullet(registry, routeId, { size = "md" } = {}) {
  const r = registry.get(routeId);
  const id = String(routeId ?? "?");
  const express = /^.+X$/.test(id); // 6X / 7X / FX: MTA draws these as diamonds
  const label = express ? id.slice(0, -1) : id;
  return el("span", {
    class: `bullet bullet-${size}${label.length > 1 ? " bullet-wide" : ""}${express ? " bullet-express" : ""}`,
    style: `--bg:${r.color};--fg:${r.text_color}`,
    "aria-label": `Route ${label}${express ? " express" : ""}`,
    title: express ? `${label} express (${id})` : undefined,
    text: label,
  });
}

export function term(text, tip) {
  return el("span", { class: "term", tabindex: "0", role: "note", "data-tip": tip, "aria-label": `${text}: ${tip}` }, [text]);
}

function median(nums) {
  const a = nums.filter(isNum).sort((x, y) => x - y);
  if (!a.length) return null;
  const mid = Math.floor(a.length / 2);
  return a.length % 2 ? a[mid] : (a[mid - 1] + a[mid]) / 2;
}
function quantile(nums, q) {
  const a = nums.filter(isNum).sort((x, y) => x - y);
  if (!a.length) return null;
  const idx = (a.length - 1) * q;
  const lo = Math.floor(idx), hi = Math.ceil(idx);
  return a[lo] + (a[hi] - a[lo]) * (idx - lo);
}

function statusBlock(kind, text, detail) {
  return el("div", { class: `pane-status ${kind}` }, [
    el("div", { class: "pane-status-text", text }),
    detail ? el("div", { class: "pane-status-detail", text: detail }) : null,
  ]);
}

function statTile(label, value, { sub, cls = "" } = {}) {
  return el("div", { class: `tile ${cls}` }, [
    el("div", { class: "tile-label", text: label }),
    el("div", { class: "tile-value", text: value }),
    sub ? el("div", { class: "tile-sub", text: sub }) : null,
  ]);
}

function filteredTrains(ctx) {
  const trains = ctx.state?.trains || [];
  return ctx.filter ? trains.filter((t) => ctx.filter.has(t.route_id)) : trains;
}

// ====================================================================
// Live panel
// ====================================================================
export function renderLive(root, ctx, { onSelectRoute, sortMode, onSortChange }) {
  root.replaceChildren();
  const { registry } = ctx;
  if (!ctx.state) {
    root.appendChild(ctx.stateError
      ? statusBlock("error", "Live state unavailable", ctx.stateError)
      : statusBlock("loading", "Waiting for first state snapshot…"));
    return;
  }
  const trains = filteredTrains(ctx);
  const delays = trains.map((t) => t.delay_seconds);
  const matched = delays.filter(isNum);
  const late = matched.filter((d) => d >= 300).length;
  const med = median(matched);

  root.appendChild(el("div", { class: "tiles" }, [
    statTile("Trains shown", fmtInt(trains.length), { sub: ctx.filter ? `of ${fmtInt(ctx.state.trains?.length)} total` : "all routes" }),
    statTile("Median delay", fmtDelay(med), { sub: `${fmtInt(matched.length)} with schedule match`, cls: `delay-${delayClass(med)}` }),
    statTile("Late ≥ 5 min", fmtInt(late), { sub: matched.length ? `${fmtPct(late / matched.length)} of matched` : "no matched trains" }),
    statTile("Unknown delay", fmtInt(trains.length - matched.length), { sub: "no schedule match" }),
  ]));

  // Per-route rows
  const byRoute = new Map();
  for (const t of trains) {
    if (!byRoute.has(t.route_id)) byRoute.set(t.route_id, []);
    byRoute.get(t.route_id).push(t);
  }
  const order = [];
  for (const g of registry.groups()) for (const r of g.routes) order.push(r.route_id);
  for (const rid of byRoute.keys()) if (!order.includes(rid)) order.push(rid);
  let rows = order.filter((rid) => byRoute.has(rid) || (!ctx.filter && ctx.delays?.routes?.[rid])).map((rid) => {
    const ts = byRoute.get(rid) || [];
    const ds = ts.map((t) => t.delay_seconds).filter(isNum);
    return { rid, count: ts.length, matched: ds.length, med: median(ds), p90: quantile(ds, 0.9) };
  });
  if (ctx.filter) rows = rows.filter((r) => ctx.filter.has(r.rid));
  if (sortMode === "delay") rows.sort((a, b) => (isNum(b.med) ? b.med : -Infinity) - (isNum(a.med) ? a.med : -Infinity));
  else if (sortMode === "count") rows.sort((a, b) => b.count - a.count);

  const head = el("div", { class: "section-head" }, [
    el("h3", { text: "By route" }),
    el("label", { class: "select-wrap" }, [
      el("span", { class: "sr-only", text: "Sort routes" }),
      el("select", {
        class: "select", "aria-label": "Sort routes", onchange: (e) => onSortChange?.(e.target.value),
      }, [
        el("option", { value: "route", text: "MTA order", selected: sortMode === "route" }),
        el("option", { value: "delay", text: "Most delayed", selected: sortMode === "delay" }),
        el("option", { value: "count", text: "Most trains", selected: sortMode === "count" }),
      ]),
    ]),
  ]);
  root.appendChild(head);

  const sparkNote = el("div", { class: "muted small pane-live-note" }, [
    ctx.delaysError ? `Sparklines unavailable: ${ctx.delaysError}` :
      !ctx.delays ? "Loading delay history…" :
        `Sparkline: median delay, last ${Math.round((nowSec() - (ctx.delays.since ?? nowSec())) / 60)} min. Now / p90 from the live snapshot.`,
  ]);
  root.appendChild(sparkNote);

  if (!rows.length) {
    root.appendChild(statusBlock("empty", "No trains in the current filter"));
    return;
  }
  const list = el("div", { class: "route-rows", role: "list" });
  for (const r of rows) {
    const series = ctx.delays?.routes?.[r.rid];
    const vals = Array.isArray(series) ? series.map((p) => (isNum(p?.median_delay) ? p.median_delay : null)) : [];
    const spark = vals.length >= 2
      ? sparkline(vals, { width: 110, height: 30, labels: (i) => fmtTime(series[i]?.t), format: fmtDelay })
      : el("div", { class: "viz viz-spark empty", style: "width:110px;height:30px", title: "No history yet" });
    const row = el("button", {
      class: "route-row", role: "listitem", type: "button",
      "aria-label": `Route ${r.rid}: ${r.count} trains, median delay ${fmtDelay(r.med)}`,
      onclick: () => onSelectRoute?.(r.rid),
    }, [
      bullet(registry, r.rid),
      el("div", { class: "route-row-main" }, [
        el("div", { class: "route-row-name", text: registry.get(r.rid).name || `Route ${r.rid}` }),
        el("div", { class: "route-row-sub muted" }, [
          `${fmtInt(r.count)} train${r.count === 1 ? "" : "s"}`,
          r.count ? ` · ${fmtInt(r.matched)} matched` : "",
        ]),
      ]),
      spark,
      el("div", { class: "route-row-stats" }, [
        el("div", { class: `route-row-med num delay-${delayClass(r.med)}` }, [
          el("span", { class: "delay-dot", "aria-hidden": "true" }), fmtDelay(r.med),
        ]),
        el("div", { class: "route-row-p90 muted num", text: `p90 ${isNum(r.p90) ? fmtDelay(r.p90) : DASH}` }),
      ]),
    ]);
    list.appendChild(row);
  }
  root.appendChild(list);
}

// ====================================================================
// Data quality panel
// ====================================================================
export function feedLevel(ageSec) {
  if (!isNum(ageSec)) return "unknown";
  if (ageSec <= 90) return "good";
  if (ageSec <= 180) return "warning";
  return "critical";
}
export function matchLevel(rate) {
  if (!isNum(rate)) return "unknown";
  if (rate >= 0.8) return "good";
  if (rate >= 0.6) return "warning";
  return "critical";
}
const LEVEL_ICON = { good: "●", warning: "▲", critical: "■", unknown: "?" };
const LEVEL_TEXT = { good: "healthy", warning: "degraded", critical: "stale", unknown: "unknown" };

export function renderQuality(root, ctx) {
  root.replaceChildren();
  const { registry } = ctx;
  const q = ctx.state?.quality;
  const h = ctx.health;

  // --- Match rate ---
  const sec1 = el("section", { class: "pane-section" }, [el("h3", {}, [term("Schedule match rate", "Share of live trains whose trip could be matched to the static GTFS schedule. Unmatched trains have no scheduled time, so no delay can be computed for them.")])]);
  if (!ctx.state) {
    sec1.appendChild(ctx.stateError ? statusBlock("error", "No state", ctx.stateError) : statusBlock("loading", "Waiting for state…"));
  } else {
    const rate = isNum(q?.match_rate) ? q.match_rate : (isNum(q?.matched) && isNum(q?.trains) && q.trains ? q.matched / q.trains : null);
    const lvl = matchLevel(rate);
    sec1.appendChild(el("div", { class: "hero-row" }, [
      el("div", { class: `hero num level-${lvl}` }, [
        el("span", { class: "level-icon", "aria-hidden": "true", text: LEVEL_ICON[lvl] }), fmtPct(rate, 1),
      ]),
      el("div", { class: "hero-sub muted" }, [
        `${fmtInt(q?.matched)} of ${fmtInt(q?.trains)} trains matched · `,
        el("span", { class: `level-text level-${lvl}`, text: lvl === "good" ? "good" : lvl === "warning" ? "low" : lvl === "critical" ? "very low" : "unknown" }),
      ]),
    ]));
    sec1.appendChild(meter({ fraction: rate, level: lvl, ariaLabel: `Match rate ${fmtPct(rate, 1)}` }));
    sec1.appendChild(el("div", { class: "tiles tiles-3" }, [
      statTile("Stale dropped", fmtInt(q?.stale_dropped), { sub: "predictions older than 60s" }),
      statTile("Outliers rejected", fmtInt(q?.outliers_rejected), { sub: "|delay| > 3h" }),
      statTile("Snapshot", fmtTime(ctx.state.generated_at), { sub: "generated (NY time)" }),
    ]));
  }
  root.appendChild(sec1);

  // --- Feed freshness ---
  const sec2 = el("section", { class: "pane-section" }, [el("h3", {}, [term("Feed freshness", "Age of each GTFS-RT feed header timestamp at the last poll, plus the time since that poll. Over 90s is degraded; over 3 min is stale.")])]);
  const ages = ctx.state?.feed_ages || h?.feed_ages;
  const gen = ctx.state?.generated_at ?? h?.last_poll_at;
  if (!ages || typeof ages !== "object" || !Object.keys(ages).length) {
    sec2.appendChild(statusBlock("empty", "No feed ages reported yet"));
  } else {
    const list = el("div", { class: "feed-list" });
    for (const [feed, age] of Object.entries(ages).sort()) {
      const row = el("div", { class: "feed-row", dataset: { feed, age: isNum(age) ? String(age) : "", gen: isNum(gen) ? String(gen) : "" } });
      row.appendChild(meter({ fraction: 0, level: "good", label: feed, valueText: DASH, ariaLabel: `${feed} feed age` }));
      list.appendChild(row);
    }
    sec2.appendChild(list);
    sec2.appendChild(el("div", { class: "muted small", text: "Bar fills toward 3 min (stale). Ages include time since the last poll." }));
  }
  root.appendChild(sec2);

  // --- Unmatched by route ---
  const sec3 = el("section", { class: "pane-section" }, [el("h3", {}, [term("Unmatched trains by route", "Live trains the matcher could not pair with a scheduled trip. A route that is always high here usually means a schedule or trip-id format problem for that route.")])]);
  const un = q?.unmatched_by_route;
  if (!un || typeof un !== "object" || !Object.keys(un).length) {
    sec3.appendChild(statusBlock("empty", ctx.state ? "Every train matched" : "No data yet"));
  } else {
    let rows = Object.entries(un).filter(([, v]) => isNum(v)).map(([rid, v]) => ({ rid, v }));
    if (ctx.filter) rows = rows.filter((r) => ctx.filter.has(r.rid));
    rows.sort((a, b) => b.v - a.v);
    sec3.appendChild(hbars(rows.slice(0, 14).map((r) => ({ label: bullet(registry, r.rid, { size: "sm" }), value: r.v, hint: `${r.rid}: ${r.v} unmatched` })), { format: fmtInt, ariaLabel: "Unmatched trains by route" }));
    if (rows.length > 14) sec3.appendChild(el("div", { class: "muted small", text: `+${rows.length - 14} more routes with unmatched trains` }));
  }
  root.appendChild(sec3);

  // --- Backend health ---
  const sec4 = el("section", { class: "pane-section" }, [el("h3", { text: "Backend health" })]);
  if (!h) {
    sec4.appendChild(ctx.healthError ? statusBlock("error", "/api/health unreachable", ctx.healthError) : statusBlock("loading", "Loading health…"));
  } else {
    const total = (isNum(h.polls_ok) ? h.polls_ok : 0) + (isNum(h.polls_failed) ? h.polls_failed : 0);
    const failRate = total ? (h.polls_failed || 0) / total : null;
    const okStatus = h.status === "ok";
    sec4.appendChild(el("div", { class: "kv" }, [
      kv("Status", el("span", { class: `level-text level-${okStatus ? "good" : "critical"}`, text: String(h.status ?? DASH) })),
      kv("Uptime", fmtDuration(h.uptime_s)),
      kv("Last poll", el("span", { class: "tick-rel", dataset: { epoch: isNum(h.last_poll_at) ? String(h.last_poll_at) : "" }, text: fmtRelative(h.last_poll_at) })),
      kv("Polls ok / failed", `${fmtInt(h.polls_ok)} / ${fmtInt(h.polls_failed)}${isNum(failRate) ? ` (${fmtPct(failRate, 1)} failed)` : ""}`),
      kv("Arrival events", fmtInt(h.arrival_events)),
      kv("Database size", fmtBytes(h.db_bytes)),
      kv("Static GTFS", h.static_gtfs ? `${String(h.static_gtfs.source ?? DASH)} · ${fmtInt(h.static_gtfs.trips)} trips` : DASH),
      kv("GTFS loaded", h.static_gtfs ? `${fmtDateTime(h.static_gtfs.loaded_at)} (${fmtRelative(h.static_gtfs.loaded_at)})` : DASH),
    ]));
  }
  root.appendChild(sec4);
}

function kv(k, v) {
  return el("div", { class: "kv-row" }, [el("div", { class: "kv-k", text: k }), el("div", { class: "kv-v num" }, [typeof v === "string" ? v : v])]);
}

/** Update ticking elements (feed ages, relative times) without re-rendering. */
export function tickQuality(root) {
  const now = nowSec();
  for (const row of root.querySelectorAll(".feed-row")) {
    const age = Number(row.dataset.age), gen = Number(row.dataset.gen);
    const m = row.querySelector(".viz-meter");
    if (!m) continue;
    if (!row.dataset.age) { m.querySelector(".viz-meter-value").textContent = "unknown"; m.className = "viz-meter level-unknown"; continue; }
    const effective = age + (row.dataset.gen ? Math.max(0, now - gen) : 0);
    const lvl = feedLevel(effective);
    m.className = `viz-meter level-${lvl}`;
    m.querySelector(".viz-meter-fill").style.width = `${Math.min(100, (effective / 180) * 100).toFixed(1)}%`;
    const val = m.querySelector(".viz-meter-value");
    val.replaceChildren(el("span", { class: "level-icon", "aria-hidden": "true", text: LEVEL_ICON[lvl] }), `${fmtDuration(effective)} · ${LEVEL_TEXT[lvl]}`);
    m.setAttribute("aria-valuenow", String(Math.min(100, Math.round((effective / 180) * 100))));
  }
  for (const n of root.querySelectorAll(".tick-rel")) {
    const e = Number(n.dataset.epoch);
    if (n.dataset.epoch) n.textContent = fmtRelative(e, now);
  }
}

// ====================================================================
// Scoreboard panel
// ====================================================================
const HORIZON_ORDER = [60, 180, 300, 600, 900, 1200];

/** Ticks for a seconds axis: computed in whole minutes once the range exceeds 2 min. */
function secondsTicks(min, max, n = 4) {
  if (Math.max(Math.abs(min), Math.abs(max)) >= 120) return niceTicks(min / 60, max / 60, n).map((v) => Math.round(v * 60));
  return niceTicks(min, max, n);
}

export function renderScoreboard(root, ctx, opts) {
  const { days, onDaysChange, horizon, onHorizonChange, sort, onSortChange } = opts;
  root.replaceChildren();
  const { registry } = ctx;
  const a = ctx.accuracy;

  root.appendChild(el("div", { class: "section-head" }, [
    el("div", { class: "muted small" }, ["Benchmark: how close MTA's own predictions land to actual arrivals. A model must beat these numbers."]),
    el("label", { class: "select-wrap" }, [
      el("span", { class: "sr-only", text: "Window" }),
      el("select", { class: "select", "aria-label": "Scoring window", onchange: (e) => onDaysChange?.(Number(e.target.value)) },
        [1, 7, 30].map((d) => el("option", { value: String(d), text: `Last ${d} day${d > 1 ? "s" : ""}`, selected: d === days }))),
    ]),
  ]));

  if (!a) {
    root.appendChild(ctx.accuracyError ? statusBlock("error", "Scoreboard unavailable", ctx.accuracyError) : statusBlock("loading", "Loading accuracy stats…"));
    return;
  }
  const total = isNum(a.arrivals_total) ? a.arrivals_total : 0;
  const byH = Array.isArray(a.by_horizon) ? a.by_horizon.filter((r) => isNum(r?.horizon_s)) : [];
  const byR = Array.isArray(a.by_route) ? a.by_route.filter((r) => typeof r?.route_id === "string" && isNum(r.horizon_s)) : [];

  root.appendChild(el("div", { class: "collect-line" }, [
    el("span", { class: "num strong", text: fmtCompact(total) }), " arrivals scored",
    isNum(a.collecting_since) ? ` · collecting since ${fmtDateTime(a.collecting_since)}` : "",
  ]));

  if (!total || !byH.length) {
    root.appendChild(el("div", { class: "pane-status empty big" }, [
      el("div", { class: "pane-status-text", text: "Collecting ground truth…" }),
      el("div", { class: "pane-status-detail" }, [
        `Each train arrival becomes one scored row. ${total ? `${fmtInt(total)} so far` : "None yet"}${isNum(a.collecting_since) ? ` since ${fmtDateTime(a.collecting_since)}` : ""}. The first charts appear once a handful of arrivals have been recorded; trust them from a few hundred.`,
      ]),
    ]));
    return;
  }

  // ---- Error by horizon ----
  const chartW = Math.max(300, (root.clientWidth || 440) - 28);
  const hRows = HORIZON_ORDER.map((h) => byH.find((r) => r.horizon_s === h)).filter(Boolean)
    .concat(byH.filter((r) => !HORIZON_ORDER.includes(r.horizon_s)).sort((x, y) => x.horizon_s - y.horizon_s));
  const xLabels = hRows.map((r) => fmtHorizon(r.horizon_s));
  const series = [
    { name: "MTA MAE", color: "var(--series-1)", values: hRows.map((r) => r.mta_mae_s) },
    { name: "MTA median abs error", color: "var(--series-3)", values: hRows.map((r) => r.mta_median_abs_err_s) },
    { name: "MTA p90 abs error", color: "var(--series-2)", values: hRows.map((r) => r.mta_p90_abs_err_s) },
    { name: "Static schedule MAE (baseline)", color: "var(--series-ref)", dashed: true, marker: "square", values: hRows.map((r) => r.schedule_mae_s) },
  ];
  const sec1 = el("section", { class: "pane-section" }, [
    el("h3", {}, [term("Prediction error by horizon", "Horizon = how far ahead the prediction was made (predicted arrival minus poll time). MAE = mean absolute error in seconds between MTA's predicted arrival and the actual arrival. Lower is better. The dashed line is the error you would get by trusting the static timetable instead.")]),
    legend(series.map((s) => ({ name: s.name, color: s.color, dashed: s.dashed }))),
    lineChart({ series, xLabels, yFormat: fmtSecShort, width: chartW, height: Math.round(chartW * 0.42), ticks: secondsTicks, ariaLabel: "Absolute prediction error by horizon", xTitle: "prediction horizon" }),
  ]);
  const tbl = el("table", { class: "data-table" }, [
    el("thead", {}, [el("tr", {}, ["Horizon", "n", "MTA MAE", "Median", "p90", "Bias", "Schedule MAE"].map((t) => el("th", { text: t })))]),
    el("tbody", {}, hRows.map((r) => el("tr", {}, [
      el("td", { text: fmtHorizon(r.horizon_s) }),
      el("td", { class: "num", text: fmtInt(r.n) }),
      el("td", { class: "num", text: fmtSecShort(r.mta_mae_s) }),
      el("td", { class: "num", text: fmtSecShort(r.mta_median_abs_err_s) }),
      el("td", { class: "num", text: fmtSecShort(r.mta_p90_abs_err_s) }),
      el("td", { class: "num", text: isNum(r.mta_bias_s) ? (r.mta_bias_s > 0 ? "+" : "") + fmtSecShort(r.mta_bias_s) : DASH }),
      el("td", { class: "num", text: fmtSecShort(r.schedule_mae_s) }),
    ]))),
  ]);
  sec1.appendChild(el("details", { class: "table-view" }, [el("summary", { text: "Table view" }), tbl]));
  root.appendChild(sec1);

  // ---- Bias by horizon ----
  const sec2 = el("section", { class: "pane-section" }, [
    el("h3", {}, [term("Bias by horizon", "Bias = mean(actual arrival − predicted arrival). Positive means trains arrived later than MTA said (MTA too optimistic); negative means earlier. Zero bias with a large MAE means the errors scatter both ways.")]),
    legend([{ name: "arrived later than predicted (optimistic)", color: "var(--div-pos)", shape: "rect" }, { name: "arrived earlier (pessimistic)", color: "var(--div-neg)", shape: "rect" }]),
    divergingColumns({
      values: hRows.map((r) => r.mta_bias_s), xLabels, yFormat: (v) => (v > 0 ? "+" : "") + fmtSecShort(v),
      posColor: "var(--div-pos)", negColor: "var(--div-neg)", posName: "later than predicted", negName: "earlier than predicted",
      width: chartW, height: Math.round(chartW * 0.34), ticks: secondsTicks, ariaLabel: "Prediction bias by horizon", xTitle: "prediction horizon",
    }),
  ]);
  root.appendChild(sec2);

  // ---- Actual sources ----
  const src = a.actual_sources || {};
  const sec3 = el("section", { class: "pane-section" }, [
    el("h3", {}, [term("How actual arrivals were observed", "stopped_at: the vehicle feed reported the train STOPPED_AT that stop (high quality). inferred: the train was seen past the stop without a STOPPED_AT observation (30s polling can miss short dwells), so the arrival time is estimated from the last prediction (lower quality).")]),
    stackedBar([
      { name: "stopped_at (observed)", value: isNum(src.stopped_at) ? src.stopped_at : 0, color: "var(--series-1)" },
      { name: "inferred (estimated)", value: isNum(src.inferred) ? src.inferred : 0, color: "var(--series-2)" },
    ], { format: fmtInt, ariaLabel: "Actual arrival sources" }),
  ]);
  root.appendChild(sec3);

  // ---- Per-route table ----
  const horizons = [...new Set(byR.map((r) => r.horizon_s))].sort((x, y) => x - y);
  const hSel = horizons.includes(horizon) ? horizon : (horizons.includes(300) ? 300 : horizons[0]);
  let rows = byR.filter((r) => r.horizon_s === hSel);
  if (ctx.filter) rows = rows.filter((r) => ctx.filter.has(r.route_id));
  for (const r of rows) r.gain = isNum(r.mta_mae_s) && isNum(r.schedule_mae_s) && r.schedule_mae_s > 0 ? 1 - r.mta_mae_s / r.schedule_mae_s : null;
  const cmp = {
    route: (x, y) => x.route_id.localeCompare(y.route_id, undefined, { numeric: true }),
    n: (x, y) => (y.n ?? -1) - (x.n ?? -1),
    mae: (x, y) => (y.mta_mae_s ?? -1) - (x.mta_mae_s ?? -1),
    sched: (x, y) => (y.schedule_mae_s ?? -1) - (x.schedule_mae_s ?? -1),
    gain: (x, y) => (y.gain ?? -9) - (x.gain ?? -9),
  };
  rows.sort(cmp[sort.key] || cmp.route);
  if (sort.dir === "asc") rows.reverse();
  const th = (key, label, tip) => {
    const active = sort.key === key;
    return el("th", { scope: "col", "aria-sort": active ? (sort.dir === "asc" ? "ascending" : "descending") : "none" }, [
      el("button", { class: `th-btn${active ? " active" : ""}`, type: "button", onclick: () => onSortChange?.({ key, dir: active && sort.dir === "desc" ? "asc" : "desc" }), title: tip || "" }, [
        label, el("span", { class: "sort-ind", "aria-hidden": "true", text: active ? (sort.dir === "asc" ? " ▴" : " ▾") : "" }),
      ]),
    ]);
  };
  const sec4 = el("section", { class: "pane-section" }, [
    el("div", { class: "section-head" }, [
      el("h3", {}, [term("Per route", "MTA MAE vs the static-schedule MAE for each route at one horizon. Gain = how much better MTA is than the timetable (1 − MTA/schedule). Rows with n < 30 are too thin to trust.")]),
      el("label", { class: "select-wrap" }, [
        el("span", { class: "sr-only", text: "Horizon" }),
        el("select", { class: "select", "aria-label": "Horizon for per-route table", onchange: (e) => onHorizonChange?.(Number(e.target.value)) },
          horizons.map((h) => el("option", { value: String(h), text: `${fmtHorizon(h)} horizon`, selected: h === hSel }))),
      ]),
    ]),
  ]);
  if (!rows.length) {
    sec4.appendChild(statusBlock("empty", "No per-route rows for this horizon/filter"));
  } else {
    sec4.appendChild(el("div", { class: "table-scroll" }, [
      el("table", { class: "data-table route-table" }, [
        el("thead", {}, [el("tr", {}, [th("route", "Route"), th("n", "n", "Scored arrivals"), th("mae", "MTA MAE"), th("sched", "Schedule MAE"), th("gain", "Gain", "1 − MTA MAE / schedule MAE; higher = MTA beats the timetable by more")])]),
        el("tbody", {}, rows.map((r) => {
          const low = !isNum(r.n) || r.n < 30;
          return el("tr", { class: low ? "low-n" : "" }, [
            el("td", {}, [bullet(registry, r.route_id, { size: "sm" })]),
            el("td", { class: "num" }, [fmtInt(r.n), low ? el("span", { class: "warn-badge", title: "Fewer than 30 scored arrivals: low sample", "aria-label": "low sample" }, ["▲ low n"]) : null]),
            el("td", { class: "num", text: fmtSecShort(r.mta_mae_s) }),
            el("td", { class: "num", text: fmtSecShort(r.schedule_mae_s) }),
            el("td", { class: `num ${isNum(r.gain) ? (r.gain >= 0 ? "pos" : "neg") : ""}`, text: isNum(r.gain) ? `${r.gain >= 0 ? "+" : "−"}${Math.abs(r.gain * 100).toFixed(0)}%` : DASH }),
          ]);
        })),
      ]),
    ]));
  }
  root.appendChild(sec4);
}
