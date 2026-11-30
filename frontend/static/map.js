// Map: CARTO basemap (dark/light), subway lines from /api/lines, stations from
// /api/stations, and a custom canvas overlay for trains with smooth interpolation.
/* global L */

import { delayClass, HALO_COLORS } from "./routes.js";
import { clamp, nowSec, isNum } from "./format.js";

// Keyless basemaps. (CARTO's public raster endpoint now watermarks "API KEY REQUIRED".)
const TILE_ATTR = 'Tiles &copy; <a href="https://www.esri.com/">Esri</a> &mdash; Esri, HERE, Garmin, FAO, NOAA, USGS';
const TILES = {
  dark: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
  light: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}",
};
const TILE_OPTS = { attribution: TILE_ATTR, maxZoom: 18, maxNativeZoom: 16 };

const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

// ---------- geometry helpers (equirectangular, meters) ----------
const M_PER_DEG_LAT = 111320;
function toXY(lat, lon, lat0) {
  return [lon * M_PER_DEG_LAT * Math.cos((lat0 * Math.PI) / 180), lat * M_PER_DEG_LAT];
}

/** Project point p onto polyline pts (arrays of [lat,lon]); returns {dist, along, idx, t}. */
function projectOnto(pts, cum, p, lat0) {
  const [px, py] = toXY(p[0], p[1], lat0);
  let best = { dist: Infinity, along: 0 };
  for (let i = 0; i < pts.length - 1; i++) {
    const [ax, ay] = toXY(pts[i][0], pts[i][1], lat0);
    const [bx, by] = toXY(pts[i + 1][0], pts[i + 1][1], lat0);
    const dx = bx - ax, dy = by - ay;
    const len2 = dx * dx + dy * dy;
    const t = len2 ? clamp(((px - ax) * dx + (py - ay) * dy) / len2, 0, 1) : 0;
    const qx = ax + t * dx, qy = ay + t * dy;
    const d = Math.hypot(px - qx, py - qy);
    if (d < best.dist) best = { dist: d, along: cum[i] + t * (cum[i + 1] - cum[i]), idx: i, t };
  }
  return best;
}

/** Sub-path along the polyline between two "along" distances, as [lat,lon] points with cumulative dist. */
function subPath(pts, cum, a, b) {
  const reverse = a > b;
  if (reverse) [a, b] = [b, a];
  const out = [];
  const interp = (along) => {
    let i = 0;
    while (i < cum.length - 2 && cum[i + 1] < along) i++;
    const seg = cum[i + 1] - cum[i] || 1;
    const t = clamp((along - cum[i]) / seg, 0, 1);
    return [pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t, pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t];
  };
  out.push(interp(a));
  for (let i = 0; i < cum.length; i++) if (cum[i] > a && cum[i] < b) out.push(pts[i]);
  out.push(interp(b));
  if (reverse) out.reverse();
  const c = [0];
  for (let i = 1; i < out.length; i++) {
    const [ax, ay] = toXY(out[i - 1][0], out[i - 1][1], out[0][0]);
    const [bx, by] = toXY(out[i][0], out[i][1], out[0][0]);
    c.push(c[i - 1] + Math.hypot(bx - ax, by - ay));
  }
  return { pts: out, cum: c };
}

function pointAlong(path, frac) {
  const total = path.cum[path.cum.length - 1];
  if (!total) return path.pts[0];
  const target = frac * total;
  let i = 0;
  while (i < path.cum.length - 2 && path.cum[i + 1] < target) i++;
  const seg = path.cum[i + 1] - path.cum[i] || 1;
  const t = clamp((target - path.cum[i]) / seg, 0, 1);
  return [path.pts[i][0] + (path.pts[i + 1][0] - path.pts[i][0]) * t, path.pts[i][1] + (path.pts[i + 1][1] - path.pts[i][1]) * t];
}

// ---------- route shapes index (for interpolation along the line) ----------
class ShapeIndex {
  constructor() {
    this.byRoute = new Map(); // route_id -> [{pts, cum}]
    this.cache = new Map(); // key -> path | null
  }
  load(geojson) {
    this.byRoute.clear();
    this.cache.clear();
    for (const f of geojson?.features || []) {
      const rid = f?.properties?.route_id;
      const coords = f?.geometry?.type === "LineString" ? f.geometry.coordinates : null;
      if (!rid || !Array.isArray(coords) || coords.length < 2) continue;
      const pts = coords.filter((c) => Array.isArray(c) && isNum(c[0]) && isNum(c[1])).map((c) => [c[1], c[0]]);
      if (pts.length < 2) continue;
      const cum = [0];
      for (let i = 1; i < pts.length; i++) {
        const [ax, ay] = toXY(pts[i - 1][0], pts[i - 1][1], pts[0][0]);
        const [bx, by] = toXY(pts[i][0], pts[i][1], pts[0][0]);
        cum.push(cum[i - 1] + Math.hypot(bx - ax, by - ay));
      }
      if (!this.byRoute.has(rid)) this.byRoute.set(rid, []);
      this.byRoute.get(rid).push({ pts, cum });
    }
  }
  /** Path between two stops following the route shape, or null (fall back to straight line). */
  pathBetween(routeId, a, b) {
    const key = `${routeId}|${a.stop_id ?? a.lat + "," + a.lon}|${b.stop_id ?? b.lat + "," + b.lon}`;
    if (this.cache.has(key)) return this.cache.get(key);
    let best = null;
    for (const shape of this.byRoute.get(routeId) || []) {
      const pa = projectOnto(shape.pts, shape.cum, [a.lat, a.lon], shape.pts[0][0]);
      const pb = projectOnto(shape.pts, shape.cum, [b.lat, b.lon], shape.pts[0][0]);
      if (pa.dist > 250 || pb.dist > 250) continue;
      const score = pa.dist + pb.dist;
      if (!best || score < best.score) best = { score, path: subPath(shape.pts, shape.cum, pa.along, pb.along) };
    }
    // Sanity: path shouldn't be much longer than the straight line (wrong-branch guard).
    let result = null;
    if (best) {
      const [ax, ay] = toXY(a.lat, a.lon, a.lat), [bx, by] = toXY(b.lat, b.lon, a.lat);
      const straight = Math.hypot(bx - ax, by - ay);
      const along = best.path.cum[best.path.cum.length - 1];
      if (along <= Math.max(straight * 1.8, straight + 300)) result = best.path;
    }
    this.cache.set(key, result);
    return result;
  }
}

// ---------- train position model ----------
/** Target [lat,lon] for a train right now, and a flag whether it is moving. */
export function trainTarget(train, now, shapes) {
  const ns = train.next_stop;
  if (!ns || !isNum(ns.lat) || !isNum(ns.lon)) return null;
  const ps = train.prev_stop;
  const seg = train.segment_seconds;
  const arr = ns.predicted_arrival;
  if (train.status === "STOPPED_AT" || !ps || !isNum(ps.lat) || !isNum(ps.lon) || !isNum(seg) || seg <= 0 || !isNum(arr)) {
    return { pos: [ns.lat, ns.lon], frac: 1, moving: false };
  }
  const depart = arr - seg;
  let frac = clamp((now - depart) / seg, 0, 1);
  if (train.status === "INCOMING_AT") frac = Math.max(frac, 0.85);
  const path = shapes?.pathBetween(train.route_id, ps, ns);
  const pos = path ? pointAlong(path, frac) : [ps.lat + (ns.lat - ps.lat) * frac, ps.lon + (ns.lon - ps.lon) * frac];
  return { pos, frac, moving: frac < 1 };
}

// ---------- map ----------
export function createMap({ container, registry, onTrainSelect, onHoverTrain }) {
  const map = L.map(container, {
    center: [40.74, -73.95],
    zoom: 12,
    zoomControl: false,
    attributionControl: true,
    preferCanvas: true,
    worldCopyJump: false,
  });
  L.control.zoom({ position: "bottomright" }).addTo(map);
  if (typeof ResizeObserver === "function") new ResizeObserver(() => map.invalidateSize({ animate: false })).observe(container);
  map.attributionControl.setPrefix(false);

  let theme = "dark";
  let tiles = L.tileLayer(TILES.dark, TILE_OPTS).addTo(map);

  const lineRenderer = L.canvas({ padding: 0.5 });
  const stationRenderer = L.canvas({ padding: 0.5 });
  const shapes = new ShapeIndex();
  let linesLayer = null;
  let stationsLayer = null;
  let stations = [];
  let filter = null; // Set of route ids or null (all)
  const show = { lines: true, stations: true, rings: true };
  let labelMode = "auto"; // "auto" | "letters" | "dots"

  const lineWeight = () => { const z = map.getZoom(); return z <= 11 ? 2 : z <= 13 ? 3 : z <= 15 ? 4.5 : 6; };
  const stationRadius = () => { const z = map.getZoom(); return z <= 12 ? 2 : z <= 13 ? 2.8 : z <= 15 ? 3.6 : 5; };
  const stationsVisible = () => show.stations && map.getZoom() >= 11;

  function styleLine(feature) {
    const rid = feature?.properties?.route_id;
    const active = !filter || filter.has(rid);
    return {
      color: registry.color(rid) || feature?.properties?.color || "#888",
      weight: lineWeight(),
      opacity: active ? 0.85 : 0.08,
      lineCap: "round", lineJoin: "round",
    };
  }

  function setLines(geojson) {
    try {
      if (linesLayer) map.removeLayer(linesLayer);
      shapes.load(geojson);
      linesLayer = L.geoJSON(geojson, { style: styleLine, renderer: lineRenderer, interactive: false });
      if (show.lines) linesLayer.addTo(map);
    } catch (e) {
      console.warn("lines layer failed", e);
    }
  }

  function stationActive(s) {
    if (!filter) return true;
    return Array.isArray(s.routes) && s.routes.some((r) => filter.has(r));
  }

  function setStations(list) {
    stations = Array.isArray(list) ? list.filter((s) => isNum(s?.lat) && isNum(s?.lon)) : [];
    rebuildStations();
  }

  function rebuildStations() {
    if (stationsLayer) { map.removeLayer(stationsLayer); stationsLayer = null; }
    if (!stations.length || !stationsVisible()) return;
    const r = stationRadius();
    const stroke = theme === "dark" ? "#0b0b0b" : "#ffffff";
    const fill = theme === "dark" ? "#d7d6d0" : "#3b3a37";
    const group = L.layerGroup();
    for (const s of stations) {
      if (!stationActive(s)) continue;
      const m = L.circleMarker([s.lat, s.lon], {
        renderer: stationRenderer, radius: r, color: stroke, weight: 1.5, fillColor: fill, fillOpacity: 1, interactive: r >= 2.8,
      });
      if (r >= 2.8) {
        const routes = Array.isArray(s.routes) ? s.routes.join(" ") : "";
        m.bindTooltip(`${String(s.name ?? "Station")}${routes ? ` · ${routes}` : ""}`, { direction: "top", offset: [0, -4], className: "station-tip", opacity: 1 });
      }
      group.addLayer(m);
    }
    stationsLayer = group.addTo(map);
  }

  map.on("zoomend", () => {
    if (linesLayer) linesLayer.setStyle(styleLine);
    rebuildStations();
  });

  // ---------- trains canvas overlay ----------
  const canvas = document.createElement("canvas");
  canvas.className = "train-canvas";
  canvas.setAttribute("aria-hidden", "true");
  container.appendChild(canvas);
  const ctx = canvas.getContext("2d");
  let dpr = 1, cw = 0, ch = 0;
  function resize() {
    dpr = Math.min(2, window.devicePixelRatio || 1);
    const size = map.getSize();
    cw = size.x; ch = size.y;
    canvas.width = Math.round(cw * dpr); canvas.height = Math.round(ch * dpr);
    canvas.style.width = `${cw}px`; canvas.style.height = `${ch}px`;
  }
  resize();
  map.on("resize", resize);
  let zooming = false;
  map.on("zoomstart", () => { zooming = true; canvas.style.opacity = "0"; });
  map.on("zoomend", () => { zooming = false; canvas.style.opacity = "1"; });

  // Train display state: trip_id -> {train, lat, lon, cls}
  const display = new Map();
  let trains = [];
  let selectedId = null, hoverId = null;
  let generatedAt = null;
  const spriteCache = new Map();

  function sprite(routeId, size, letters = true) {
    const key = `${routeId}|${size}|${dpr}|${letters ? 1 : 0}`;
    if (spriteCache.has(key)) return spriteCache.get(key);
    const r = registry.get(routeId);
    const c = document.createElement("canvas");
    const px = Math.ceil((size + 4) * dpr);
    c.width = px; c.height = px;
    const g = c.getContext("2d");
    g.scale(dpr, dpr);
    const cx = (size + 4) / 2, rad = size / 2;
    const express = /^.+X$/.test(String(routeId));
    g.beginPath();
    if (express) { // MTA express variants (6X, 7X, FX) are drawn as diamonds
      const d = rad * 1.18;
      g.moveTo(cx, cx - d); g.lineTo(cx + d, cx); g.lineTo(cx, cx + d); g.lineTo(cx - d, cx); g.closePath();
    } else {
      g.arc(cx, cx, rad, 0, Math.PI * 2);
    }
    g.fillStyle = r.color; g.fill();
    g.lineWidth = 1.5; g.strokeStyle = theme === "dark" ? "rgba(0,0,0,0.85)" : "rgba(255,255,255,0.95)"; g.stroke();
    const label = express ? String(routeId).slice(0, -1) : String(routeId);
    if (!letters) { spriteCache.set(key, c); return c; }
    const fontSize = label.length > 1 ? size * 0.5 : size * 0.62;
    g.font = `700 ${fontSize}px system-ui, -apple-system, "Segoe UI", sans-serif`;
    g.textAlign = "center"; g.textBaseline = "middle";
    g.fillStyle = r.text_color;
    g.fillText(label, cx, cx + fontSize * 0.05);
    spriteCache.set(key, c);
    return c;
  }

  function showLetters() {
    if (labelMode === "letters") return true;
    if (labelMode === "dots") return false;
    return map.getZoom() >= 14 || (!!filter && filter.size <= 2); // auto: only when zoomed in or focused on a couple routes
  }
  function bulletSize() {
    const z = map.getZoom();
    if (showLetters()) return z <= 11 ? 14 : z <= 13 ? 18 : 22;
    return z <= 11 ? 7 : z <= 13 ? 10 : 14; // plain colored dots
  }

  let lastFrame = performance.now();
  let rafId = 0;
  let dirty = true;

  function frame(ts) {
    rafId = requestAnimationFrame(frame);
    const dt = Math.min(0.1, (ts - lastFrame) / 1000);
    lastFrame = ts;
    if (zooming || document.hidden) return;
    const now = nowSec();
    const reduce = reducedMotion.matches;
    const letters = showLetters();
    const size = bulletSize();
    const k = 1 - Math.exp(-dt * 5); // exponential ease toward target
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cw, ch);
    const halo = HALO_COLORS[theme];
    const bounds = map.getBounds().pad(0.05);
    let anyMoving = false;
    const drawList = [];
    for (const d of display) {
      const [id, st] = d;
      const t = st.train;
      const tgt = trainTarget(t, now, shapes);
      if (!tgt) continue;
      if (reduce || st.lat === undefined) { st.lat = tgt.pos[0]; st.lon = tgt.pos[1]; }
      else {
        const dlat = tgt.pos[0] - st.lat, dlon = tgt.pos[1] - st.lon;
        if (Math.abs(dlat) + Math.abs(dlon) > 1e-7) { st.lat += dlat * k; st.lon += dlon * k; anyMoving = true; }
      }
      if (tgt.moving) anyMoving = true;
      if (filter && !filter.has(t.route_id)) continue;
      if (!bounds.contains([st.lat, st.lon])) { st.px = null; continue; }
      const p = map.latLngToContainerPoint([st.lat, st.lon]);
      st.px = p;
      drawList.push({ id, st, p });
    }
    // Draw unselected first, selected last so it sits on top.
    drawList.sort((a, b) => (a.id === selectedId) - (b.id === selectedId));
    for (const { id, st, p } of drawList) {
      const cls = delayClass(st.train.delay_seconds);
      const isSel = id === selectedId, isHover = id === hoverId;
      const rad = size / 2 + 3.5;
      if (show.rings || isSel) {
        ctx.beginPath();
        ctx.arc(p.x, p.y, rad, 0, Math.PI * 2);
        ctx.lineWidth = isSel ? 3 : (letters ? 2 : 1.75);
        ctx.strokeStyle = halo[cls];
        ctx.setLineDash(cls === "unknown" ? [3, 3] : []);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      if (isSel || isHover) {
        ctx.beginPath();
        ctx.arc(p.x, p.y, rad + 5, 0, Math.PI * 2);
        ctx.lineWidth = isSel ? 2 : 1;
        ctx.strokeStyle = theme === "dark" ? "rgba(255,255,255,0.9)" : "rgba(0,0,0,0.75)";
        ctx.stroke();
      }
      const sp = sprite(st.train.route_id, size, letters);
      const w = sp.width / dpr;
      ctx.drawImage(sp, p.x - w / 2, p.y - w / 2, w, w);
    }
    void anyMoving; void dirty;
  }

  function start() { if (!rafId) { lastFrame = performance.now(); rafId = requestAnimationFrame(frame); } }
  start();
  document.addEventListener("visibilitychange", () => { if (!document.hidden) start(); });

  function setTrains(list, genAt) {
    trains = Array.isArray(list) ? list.filter((t) => t && typeof t.trip_id === "string" && t.next_stop) : [];
    generatedAt = genAt;
    const seen = new Set();
    for (const t of trains) {
      seen.add(t.trip_id);
      registry.ensure(t.route_id);
      const st = display.get(t.trip_id);
      if (st) st.train = t;
      else display.set(t.trip_id, { train: t });
    }
    for (const id of [...display.keys()]) if (!seen.has(id)) display.delete(id);
    if (selectedId && !display.has(selectedId)) { /* keep selection id; drawer shows 'left feed' */ }
    dirty = true;
  }

  function nearestTrain(pt, maxDist) {
    let best = null, bd = maxDist;
    for (const [id, st] of display) {
      if (!st.px) continue;
      if (filter && !filter.has(st.train.route_id)) continue;
      const d = Math.hypot(st.px.x - pt.x, st.px.y - pt.y);
      if (d < bd) { bd = d; best = id; }
    }
    return best;
  }

  map.on("click", (ev) => {
    const id = nearestTrain(ev.containerPoint, bulletSize() / 2 + 8);
    selectedId = id;
    onTrainSelect?.(id ? display.get(id)?.train : null);
  });
  map.on("mousemove", (ev) => {
    const id = nearestTrain(ev.containerPoint, bulletSize() / 2 + 6);
    if (id !== hoverId) {
      hoverId = id;
      container.classList.toggle("over-train", !!id);
      onHoverTrain?.(id ? display.get(id)?.train : null, id ? display.get(id)?.px : null);
    } else if (id) {
      onHoverTrain?.(display.get(id)?.train, display.get(id)?.px);
    }
  });
  map.on("mouseout", () => { hoverId = null; container.classList.remove("over-train"); onHoverTrain?.(null); });

  function setTheme(t) {
    if (t === theme) return;
    theme = t;
    map.removeLayer(tiles);
    tiles = L.tileLayer(TILES[theme], TILE_OPTS).addTo(map);
    tiles.bringToBack();
    spriteCache.clear();
    rebuildStations();
  }

  function setFilter(set) {
    filter = set && set.size ? new Set(set) : null;
    if (linesLayer) linesLayer.setStyle(styleLine);
    rebuildStations();
  }

  /** Show/hide map layers: {lines, stations, rings}. Missing keys are left alone. */
  function setLabelMode(m) { labelMode = m === "letters" || m === "dots" ? m : "auto"; }

  function setLayers(next) {
    Object.assign(show, next);
    if (linesLayer) { if (show.lines) { if (!map.hasLayer(linesLayer)) linesLayer.addTo(map); } else map.removeLayer(linesLayer); }
    rebuildStations();
  }

  function select(tripId) {
    selectedId = tripId;
  }

  /** Visible (filtered) trains sorted by route then trip, for keyboard cycling. */
  function visibleTrainIds() {
    return [...display.keys()].filter((id) => !filter || filter.has(display.get(id).train.route_id)).sort();
  }

  function flyToTrain(tripId) {
    const st = display.get(tripId);
    if (st && isNum(st.lat)) map.panTo([st.lat, st.lon], { animate: !reducedMotion.matches });
  }

  return {
    map, setLines, setStations, setTrains, setTheme, setFilter, setLayers, setLabelMode, select, flyToTrain, visibleTrainIds,
    getTrain: (id) => display.get(id)?.train || null,
    get selectedId() { return selectedId; },
    get generatedAt() { return generatedAt; },
    trainCount: () => trains.length,
    shownCount: () => (filter ? trains.filter((t) => filter.has(t.route_id)).length : trains.length),
  };
}
