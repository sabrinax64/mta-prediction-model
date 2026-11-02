// Hand-rolled SVG charts. Specs follow the dataviz skill: 2px lines, markers >= 8px
// with a surface ring, bars <= 24px with 4px rounded data-ends (square at baseline),
// hairline solid gridlines, text in text tokens (never series color), crosshair +
// tooltip on line charts and per-mark tooltip on bars. All labels go through
// textContent. Colors are CSS custom properties resolved by the stylesheet.

import { isNum, DASH } from "./format.js";

const SVG_NS = "http://www.w3.org/2000/svg";

export function svgEl(tag, attrs = {}, children = []) {
  const e = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) e.setAttribute(k, String(v));
  for (const c of children) if (c) e.appendChild(c);
  return e;
}

export function el(tag, attrs = {}, children = []) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k === "html") e.innerHTML = v; // only used with trusted static markup
    else if (k.startsWith("on") && typeof v === "function") e.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(e.dataset, v);
    else e.setAttribute(k, v === true ? "" : String(v));
  }
  const kids = Array.isArray(children) ? children : [children];
  for (const c of kids) {
    if (c === null || c === undefined || c === false) continue;
    e.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
  }
  return e;
}

/** Nice tick values covering [min,max] with ~n ticks; always includes 0 if in range. */
export function niceTicks(min, max, n = 4) {
  if (!isNum(min) || !isNum(max)) return [0];
  if (min === max) { min = Math.min(0, min); max = Math.max(0, max) || 1; }
  const span = max - min;
  const rough = span / n;
  const mag = 10 ** Math.floor(Math.log10(rough));
  const steps = [1, 2, 2.5, 5, 10];
  let step = mag * 10;
  for (const s of steps) if (rough <= s * mag) { step = s * mag; break; }
  const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step;
  const out = [];
  for (let v = lo; v <= hi + step / 2; v += step) out.push(+v.toFixed(6));
  return out;
}

// ---------- tooltip ----------
function makeTip(container) {
  let tip = container.querySelector(".viz-tip");
  if (!tip) {
    tip = el("div", { class: "viz-tip", role: "status", "aria-live": "polite" });
    tip.hidden = true;
    container.appendChild(tip);
  }
  return tip;
}

function showTip(container, tip, x, y, rows, title) {
  tip.replaceChildren();
  if (title) tip.appendChild(el("div", { class: "viz-tip-title", text: title }));
  for (const r of rows) {
    tip.appendChild(el("div", { class: "viz-tip-row" }, [
      r.color ? el("span", { class: `viz-key${r.dashed ? " dashed" : ""}`, style: `--k:${r.color}` }) : null,
      el("strong", { text: r.value }),
      el("span", { class: "viz-tip-name", text: r.name }),
    ]));
  }
  tip.hidden = false;
  const cw = container.clientWidth, tw = tip.offsetWidth, th = tip.offsetHeight;
  let left = x + 12;
  if (left + tw > cw - 4) left = Math.max(4, x - tw - 12);
  let top = y - th / 2;
  top = Math.max(4, Math.min(container.clientHeight - th - 4, top));
  tip.style.transform = `translate(${Math.round(left)}px, ${Math.round(top)}px)`;
}

function hideTip(tip) {
  if (tip) tip.hidden = true;
}

// ---------- sparkline ----------
/**
 * Minimal line, one series. values: array of numbers|null. Returns a container div
 * with svg + crosshair tooltip. `labels(i)` returns the x label for a point.
 */
export function sparkline(values, { width = 120, height = 32, labels, format = (v) => String(v), baseline = true } = {}) {
  const wrap = el("div", { class: "viz viz-spark", style: `width:${width}px;height:${height}px` });
  const nums = values.filter(isNum);
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, width, height, "aria-hidden": "true" });
  wrap.appendChild(svg);
  if (!nums.length || values.length < 2) {
    wrap.classList.add("empty");
    return wrap;
  }
  const pad = 5;
  let lo = Math.min(...nums, 0), hi = Math.max(...nums, 0);
  if (hi === lo) hi = lo + 1;
  const sx = (i) => pad + (i / (values.length - 1)) * (width - pad * 2);
  const sy = (v) => pad + (1 - (v - lo) / (hi - lo)) * (height - pad * 2);
  if (baseline && lo < 0 && hi > 0) {
    svg.appendChild(svgEl("line", { x1: 0, x2: width, y1: sy(0), y2: sy(0), class: "viz-baseline" }));
  }
  // Break the path at nulls.
  let d = "", pen = false;
  values.forEach((v, i) => {
    if (!isNum(v)) { pen = false; return; }
    d += `${pen ? "L" : "M"}${sx(i).toFixed(1)},${sy(v).toFixed(1)}`;
    pen = true;
  });
  svg.appendChild(svgEl("path", { d, class: "viz-line viz-spark-line" }));
  let lastIdx = -1;
  for (let i = values.length - 1; i >= 0; i--) if (isNum(values[i])) { lastIdx = i; break; }
  if (lastIdx >= 0) {
    svg.appendChild(svgEl("circle", { cx: sx(lastIdx), cy: sy(values[lastIdx]), r: 3.5, class: "viz-dot viz-spark-dot" }));
  }
  // Crosshair + tooltip.
  const cross = svgEl("line", { class: "viz-cross", y1: 0, y2: height, x1: 0, x2: 0, visibility: "hidden" });
  const hover = svgEl("circle", { r: 4, class: "viz-dot", visibility: "hidden" });
  svg.appendChild(cross); svg.appendChild(hover);
  const tip = makeTip(wrap);
  const onMove = (ev) => {
    const rect = wrap.getBoundingClientRect();
    const px = ((ev.clientX - rect.left) / rect.width) * width;
    let i = Math.round(((px - pad) / (width - pad * 2)) * (values.length - 1));
    i = Math.max(0, Math.min(values.length - 1, i));
    cross.setAttribute("x1", sx(i)); cross.setAttribute("x2", sx(i)); cross.setAttribute("visibility", "visible");
    if (isNum(values[i])) {
      hover.setAttribute("cx", sx(i)); hover.setAttribute("cy", sy(values[i])); hover.setAttribute("visibility", "visible");
    } else hover.setAttribute("visibility", "hidden");
    showTip(wrap, tip, (sx(i) / width) * rect.width, height / 2, [{ value: isNum(values[i]) ? format(values[i]) : DASH, name: labels ? labels(i) : "" }]);
  };
  const onLeave = () => { cross.setAttribute("visibility", "hidden"); hover.setAttribute("visibility", "hidden"); hideTip(tip); };
  wrap.addEventListener("pointermove", onMove);
  wrap.addEventListener("pointerleave", onLeave);
  return wrap;
}

// ---------- line chart (categorical x) ----------
/**
 * series: [{name, color (css value), values: number|null[], dashed?, marker?: 'circle'|'square'}]
 * xLabels: string[] (one per index). yFormat for ticks and tooltip.
 */
export function lineChart({ series, xLabels, yFormat = (v) => String(v), width = 600, height = 220, yLabel, ariaLabel, xTitle, ticks: tickFn }) {
  const wrap = el("div", { class: "viz viz-line-chart", role: "img", "aria-label": ariaLabel || "" });
  // viewBox matches the container's real width so text keeps its aspect ratio.
  const m = { top: 12, right: 16, bottom: xTitle ? 44 : 28, left: 44 };
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, class: "viz-svg" });
  wrap.appendChild(svg);
  const all = series.flatMap((s) => s.values.filter(isNum));
  if (!all.length || !xLabels.length) {
    wrap.classList.add("empty");
    wrap.appendChild(el("div", { class: "viz-empty", text: "No data" }));
    return wrap;
  }
  const ticks = (tickFn || niceTicks)(Math.min(0, ...all), Math.max(...all), 4);
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const n = xLabels.length;
  const iw = width - m.left - m.right, ih = height - m.top - m.bottom;
  const sx = (i) => m.left + (n === 1 ? iw / 2 : (i / (n - 1)) * iw);
  const sy = (v) => m.top + (1 - (v - lo) / (hi - lo || 1)) * ih;

  // grid + y ticks
  for (const t of ticks) {
    svg.appendChild(svgEl("line", { x1: m.left, x2: width - m.right, y1: sy(t), y2: sy(t), class: t === 0 ? "viz-baseline" : "viz-grid" }));
    const lbl = svgEl("text", { x: m.left - 8, y: sy(t), class: "viz-tick", "text-anchor": "end", dy: "0.35em" });
    lbl.textContent = yFormat(t);
    svg.appendChild(lbl);
  }
  // x labels
  xLabels.forEach((l, i) => {
    const t = svgEl("text", { x: sx(i), y: height - m.bottom + 18, class: "viz-tick", "text-anchor": i === 0 && n > 1 ? "start" : i === n - 1 && n > 1 ? "end" : "middle" });
    t.textContent = l;
    svg.appendChild(t);
  });
  if (xTitle) {
    const t = svgEl("text", { x: m.left + iw / 2, y: height - 6, class: "viz-tick viz-axis-title", "text-anchor": "middle" });
    t.textContent = xTitle;
    svg.appendChild(t);
  }
  if (yLabel) {
    const t = svgEl("text", { x: m.left - 8, y: m.top - 2, class: "viz-tick viz-axis-title", "text-anchor": "end" });
    t.textContent = yLabel;
    svg.appendChild(t);
  }
  // series
  for (const s of series) {
    let d = "", pen = false;
    s.values.forEach((v, i) => {
      if (!isNum(v)) { pen = false; return; }
      d += `${pen ? "L" : "M"}${sx(i).toFixed(1)},${sy(v).toFixed(1)}`;
      pen = true;
    });
    svg.appendChild(svgEl("path", { d, class: `viz-line${s.dashed ? " dashed" : ""}`, style: `stroke:${s.color}` }));
    s.values.forEach((v, i) => {
      if (!isNum(v)) return;
      if (s.marker === "square") {
        svg.appendChild(svgEl("rect", { x: sx(i) - 4, y: sy(v) - 4, width: 8, height: 8, class: "viz-dot", style: `fill:${s.color}` }));
      } else {
        svg.appendChild(svgEl("circle", { cx: sx(i), cy: sy(v), r: 4, class: "viz-dot", style: `fill:${s.color}` }));
      }
    });
  }
  // crosshair + tooltip
  const cross = svgEl("line", { class: "viz-cross", y1: m.top, y2: height - m.bottom, visibility: "hidden" });
  svg.appendChild(cross);
  const tip = makeTip(wrap);
  const hit = el("div", { class: "viz-hit", tabindex: "0", "aria-label": "Chart values; use arrow keys to move between points" });
  wrap.appendChild(hit);
  let focusIdx = -1;
  const showAt = (i, clientXFrac) => {
    cross.setAttribute("x1", sx(i)); cross.setAttribute("x2", sx(i)); cross.setAttribute("visibility", "visible");
    const rect = wrap.getBoundingClientRect();
    const px = clientXFrac !== undefined ? clientXFrac * rect.width : (sx(i) / width) * rect.width;
    showTip(wrap, tip, px, rect.height / 2, series.map((s) => ({
      color: s.color, dashed: s.dashed, name: s.name, value: isNum(s.values[i]) ? yFormat(s.values[i]) : DASH,
    })), xLabels[i]);
  };
  hit.addEventListener("pointermove", (ev) => {
    const rect = wrap.getBoundingClientRect();
    const px = ((ev.clientX - rect.left) / rect.width) * width;
    let i = Math.round(((px - m.left) / iw) * (n - 1));
    i = Math.max(0, Math.min(n - 1, i));
    showAt(i, (ev.clientX - rect.left) / rect.width);
  });
  hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); hideTip(tip); });
  hit.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowRight") focusIdx = Math.min(n - 1, focusIdx + 1);
    else if (ev.key === "ArrowLeft") focusIdx = Math.max(0, focusIdx - 1);
    else if (ev.key === "Escape") { focusIdx = -1; cross.setAttribute("visibility", "hidden"); hideTip(tip); return; }
    else return;
    ev.preventDefault();
    showAt(focusIdx);
  });
  hit.addEventListener("blur", () => { cross.setAttribute("visibility", "hidden"); hideTip(tip); });
  return wrap;
}

// ---------- diverging column chart ----------
/**
 * Columns around a zero baseline. values: number|null[]; posColor/negColor css values.
 */
export function divergingColumns({ values, xLabels, yFormat = (v) => String(v), posColor, negColor, posName = "positive", negName = "negative", width = 600, height = 180, ariaLabel, xTitle, ticks: tickFn }) {
  const wrap = el("div", { class: "viz viz-columns", role: "img", "aria-label": ariaLabel || "" });
  const m = { top: 12, right: 16, bottom: xTitle ? 44 : 28, left: 44 };
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, class: "viz-svg" });
  wrap.appendChild(svg);
  const nums = values.filter(isNum);
  if (!nums.length) {
    wrap.classList.add("empty");
    wrap.appendChild(el("div", { class: "viz-empty", text: "No data" }));
    return wrap;
  }
  const ticks = (tickFn || niceTicks)(Math.min(0, ...nums), Math.max(0, ...nums), 4);
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const n = values.length;
  const iw = width - m.left - m.right, ih = height - m.top - m.bottom;
  const band = iw / n;
  const bw = Math.min(24, band * 0.5);
  const sx = (i) => m.left + band * i + band / 2;
  const sy = (v) => m.top + (1 - (v - lo) / (hi - lo || 1)) * ih;
  for (const t of ticks) {
    svg.appendChild(svgEl("line", { x1: m.left, x2: width - m.right, y1: sy(t), y2: sy(t), class: t === 0 ? "viz-baseline" : "viz-grid" }));
    const lbl = svgEl("text", { x: m.left - 8, y: sy(t), class: "viz-tick", "text-anchor": "end", dy: "0.35em" });
    lbl.textContent = yFormat(t);
    svg.appendChild(lbl);
  }
  xLabels.forEach((l, i) => {
    const t = svgEl("text", { x: sx(i), y: height - m.bottom + 18, class: "viz-tick", "text-anchor": "middle" });
    t.textContent = l;
    svg.appendChild(t);
  });
  if (xTitle) {
    const t = svgEl("text", { x: m.left + iw / 2, y: height - 6, class: "viz-tick viz-axis-title", "text-anchor": "middle" });
    t.textContent = xTitle;
    svg.appendChild(t);
  }
  const tip = makeTip(wrap);
  const y0 = sy(0);
  values.forEach((v, i) => {
    if (!isNum(v)) {
      const t = svgEl("text", { x: sx(i), y: y0 - 6, class: "viz-tick", "text-anchor": "middle" });
      t.textContent = DASH;
      svg.appendChild(t);
      return;
    }
    const y1 = sy(v);
    const top = Math.min(y0, y1), h = Math.max(1, Math.abs(y1 - y0));
    const x = sx(i) - bw / 2, r = Math.min(4, h);
    // Rounded at the data end, square at the baseline.
    const path = v >= 0
      ? `M${x},${y0}V${top + r}Q${x},${top} ${x + r},${top}H${x + bw - r}Q${x + bw},${top} ${x + bw},${top + r}V${y0}Z`
      : `M${x},${y0}V${top + h - r}Q${x},${top + h} ${x + r},${top + h}H${x + bw - r}Q${x + bw},${top + h} ${x + bw},${top + h - r}V${y0}Z`;
    const bar = svgEl("path", { d: path, class: "viz-bar", style: `fill:${v >= 0 ? posColor : negColor}` });
    svg.appendChild(bar);
    const hit = svgEl("rect", { x: m.left + band * i, y: m.top, width: band, height: ih, class: "viz-bar-hit", tabindex: "0", role: "img" });
    const title = svgEl("title");
    title.textContent = `${xLabels[i]}: ${yFormat(v)}`;
    hit.appendChild(title);
    const show = () => {
      bar.classList.add("hover");
      const rect = wrap.getBoundingClientRect();
      showTip(wrap, tip, (sx(i) / width) * rect.width, (Math.min(y0, y1) / height) * rect.height, [{ color: v >= 0 ? posColor : negColor, value: yFormat(v), name: v >= 0 ? posName : negName }], xLabels[i]);
    };
    const hide = () => { bar.classList.remove("hover"); hideTip(tip); };
    hit.addEventListener("pointerenter", show);
    hit.addEventListener("pointerleave", hide);
    hit.addEventListener("focus", show);
    hit.addEventListener("blur", hide);
    svg.appendChild(hit);
  });
  return wrap;
}

// ---------- horizontal bars (HTML) ----------
/**
 * rows: [{label: Node|string, value: number, hint?: string}], one hue (nominal categories).
 */
export function hbars(rows, { format = (v) => String(v), color, ariaLabel } = {}) {
  const wrap = el("div", { class: "viz viz-hbars", role: "list", "aria-label": ariaLabel || "" });
  const max = Math.max(1, ...rows.map((r) => (isNum(r.value) ? r.value : 0)));
  for (const r of rows) {
    const pct = isNum(r.value) ? (r.value / max) * 100 : 0;
    const row = el("div", { class: "viz-hbar-row", role: "listitem", title: r.hint || "" }, [
      el("div", { class: "viz-hbar-label" }, typeof r.label === "string" ? [el("span", { text: r.label })] : [r.label]),
      el("div", { class: "viz-hbar-track" }, [
        el("div", { class: "viz-hbar-fill", style: `width:${pct.toFixed(1)}%;${color ? `background:${color}` : ""}` }),
      ]),
      el("div", { class: "viz-hbar-value num", text: isNum(r.value) ? format(r.value) : DASH }),
    ]);
    wrap.appendChild(row);
  }
  return wrap;
}

// ---------- meter ----------
/**
 * Severity meter. fraction 0..1 (null -> indeterminate), level in good|warning|critical|unknown.
 */
export function meter({ fraction, level = "good", label, valueText, ariaLabel }) {
  const pct = isNum(fraction) ? Math.max(0, Math.min(1, fraction)) * 100 : 0;
  return el("div", { class: `viz-meter level-${level}`, role: "meter", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": isNum(fraction) ? pct.toFixed(0) : null, "aria-label": ariaLabel || label || "" }, [
    label ? el("div", { class: "viz-meter-head" }, [el("span", { class: "viz-meter-label", text: label }), el("span", { class: "viz-meter-value num", text: valueText ?? DASH })]) : null,
    el("div", { class: "viz-meter-track" }, [el("div", { class: "viz-meter-fill", style: `width:${pct.toFixed(1)}%` })]),
  ]);
}

// ---------- stacked part-to-whole bar (HTML) ----------
export function stackedBar(segments, { format = (v) => String(v), ariaLabel } = {}) {
  const total = segments.reduce((a, s) => a + (isNum(s.value) ? s.value : 0), 0);
  const wrap = el("div", { class: "viz viz-stack", role: "img", "aria-label": ariaLabel || "" });
  const bar = el("div", { class: "viz-stack-bar" });
  for (const s of segments) {
    const pct = total ? ((isNum(s.value) ? s.value : 0) / total) * 100 : 0;
    const seg = el("div", { class: "viz-stack-seg", style: `width:${pct.toFixed(2)}%;background:${s.color}`, title: `${s.name}: ${format(s.value)} (${pct.toFixed(0)}%)` });
    bar.appendChild(seg);
  }
  wrap.appendChild(bar);
  const legend = el("div", { class: "viz-legend" });
  for (const s of segments) {
    const pct = total ? ((isNum(s.value) ? s.value : 0) / total) * 100 : 0;
    legend.appendChild(el("span", { class: "viz-legend-item" }, [
      el("span", { class: "viz-swatch", style: `--k:${s.color}` }),
      el("span", { class: "viz-legend-name", text: s.name }),
      el("strong", { class: "num", text: `${format(s.value)}` }),
      el("span", { class: "muted num", text: total ? ` ${pct.toFixed(0)}%` : "" }),
    ]));
  }
  wrap.appendChild(legend);
  return wrap;
}

/** Legend row for a chart: items [{name, color, dashed?, shape:'line'|'rect'}] */
export function legend(items) {
  const lg = el("div", { class: "viz-legend", role: "list" });
  for (const it of items) {
    lg.appendChild(el("span", { class: "viz-legend-item", role: "listitem" }, [
      el("span", { class: `${it.shape === "rect" ? "viz-swatch" : "viz-key"}${it.dashed ? " dashed" : ""}`, style: `--k:${it.color}` }),
      el("span", { class: "viz-legend-name", text: it.name }),
    ]));
  }
  return lg;
}
