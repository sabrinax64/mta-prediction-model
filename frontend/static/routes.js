// Route colors, grouping and delay classification.
// /api/routes is the source of truth for colors; this file provides MTA's official
// colors as a fallback and the family grouping order used by the route-chip bar.

export const MTA_FALLBACK = {
  "1": "#EE352E", "2": "#EE352E", "3": "#EE352E",
  "4": "#00933C", "5": "#00933C", "6": "#00933C", "6X": "#00933C",
  "7": "#B933AD", "7X": "#B933AD",
  "A": "#0039A6", "C": "#0039A6", "E": "#0039A6",
  "B": "#FF6319", "D": "#FF6319", "F": "#FF6319", "FX": "#FF6319", "M": "#FF6319",
  "G": "#6CBE45",
  "J": "#996633", "Z": "#996633",
  "L": "#A7A9AC",
  "N": "#FCCC0A", "Q": "#FCCC0A", "R": "#FCCC0A", "W": "#FCCC0A",
  "S": "#808183", "GS": "#808183", "FS": "#808183", "H": "#808183", "SF": "#808183", "SR": "#808183",
  "SI": "#0039A6", "SIR": "#0039A6",
};

// Canonical MTA ordering of color families (by trunk line).
const FAMILY_ORDER = ["#EE352E", "#00933C", "#B933AD", "#0039A6", "#FF6319", "#6CBE45", "#996633", "#A7A9AC", "#FCCC0A", "#808183"];

export function normalizeHex(c) {
  if (typeof c !== "string") return null;
  let s = c.trim();
  if (!s) return null;
  if (!s.startsWith("#")) s = "#" + s;
  if (/^#[0-9a-fA-F]{3}$/.test(s)) s = "#" + [...s.slice(1)].map((ch) => ch + ch).join("");
  return /^#[0-9a-fA-F]{6}$/.test(s) ? s.toUpperCase() : null;
}

/** Relative luminance for deciding bullet text color. */
export function luminance(hex) {
  const h = normalizeHex(hex);
  if (!h) return 0;
  const [r, g, b] = [1, 3, 5].map((i) => {
    const v = parseInt(h.slice(i, i + 2), 16) / 255;
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function textColorFor(hex) {
  return luminance(hex) > 0.4 ? "#000000" : "#FFFFFF";
}

/** Route registry built from /api/routes (array) plus anything seen in train state. */
export class RouteRegistry {
  constructor() {
    this.routes = new Map(); // route_id -> {route_id, name, color, text_color}
  }

  loadFromApi(list) {
    if (!Array.isArray(list)) return;
    for (const r of list) {
      if (!r || typeof r.route_id !== "string") continue;
      const color = normalizeHex(r.color) || MTA_FALLBACK[r.route_id] || "#808183";
      this.routes.set(r.route_id, {
        route_id: r.route_id,
        name: typeof r.name === "string" ? r.name : "",
        color,
        text_color: normalizeHex(r.text_color) || textColorFor(color),
      });
    }
  }

  /** Make sure a route seen in train state has an entry. Returns true if new. */
  ensure(routeId) {
    if (typeof routeId !== "string" || !routeId) return false;
    if (this.routes.has(routeId)) return false;
    const color = MTA_FALLBACK[routeId] || MTA_FALLBACK[routeId.replace(/X$/, "")] || "#808183";
    this.routes.set(routeId, { route_id: routeId, name: "", color, text_color: textColorFor(color) });
    return true;
  }

  get(routeId) {
    return this.routes.get(routeId) || {
      route_id: routeId ?? "?", name: "", color: "#808183", text_color: "#FFFFFF",
    };
  }

  color(routeId) {
    return this.get(routeId).color;
  }

  /** Routes grouped by color family, in MTA order; unknown families appended. */
  groups() {
    const byColor = new Map();
    for (const r of this.routes.values()) {
      const key = r.color;
      if (!byColor.has(key)) byColor.set(key, []);
      byColor.get(key).push(r);
    }
    const sortRoutes = (a, b) => {
      const an = /^\d+$/.test(a.route_id), bn = /^\d+$/.test(b.route_id);
      if (an && bn) return Number(a.route_id) - Number(b.route_id);
      if (an !== bn) return an ? -1 : 1;
      return a.route_id.localeCompare(b.route_id);
    };
    // Order families by MTA's canonical trunk order, keyed on the route ids in each
    // group (routes.txt colors vary slightly from MTA's published hexes).
    const rank = (routes) => {
      const ranks = routes.map((r) => FAMILY_ORDER.indexOf(MTA_FALLBACK[r.route_id] || MTA_FALLBACK[r.route_id.replace(/X$/, "")] || "")).filter((i) => i >= 0);
      return ranks.length ? Math.min(...ranks) : FAMILY_ORDER.length;
    };
    const out = [...byColor.entries()].map(([color, routes]) => ({ color, routes: routes.sort(sortRoutes), rank: rank(routes) }));
    out.sort((a, b) => a.rank - b.rank || a.color.localeCompare(b.color));
    return out.map(({ color, routes }) => ({ color, routes }));
  }
}

// Delay classification shared by the map halos, legend and panels.
// Thresholds: unknown (null) | on time (< 60s late, incl. early) | mild (60s..5min) | late (>= 5min)
export const DELAY_CLASSES = [
  { key: "ontime", label: "On time", hint: "less than 1 min late (or early)" },
  { key: "mild", label: "Mild", hint: "1 to 5 min late" },
  { key: "late", label: "Late", hint: "5 min or more late" },
  { key: "unknown", label: "Unknown", hint: "no schedule match" },
];

export function delayClass(sec) {
  if (typeof sec !== "number" || !Number.isFinite(sec)) return "unknown";
  if (sec < 60) return "ontime";
  if (sec < 300) return "mild";
  return "late";
}

// Halo colors validated with the dataviz validator (blue / yellow / red clear the
// CVD separation and normal-vision floors in both modes; green/red did not).
export const HALO_COLORS = {
  dark: { ontime: "#3987e5", mild: "#fab219", late: "#e66767", unknown: "#8b8a85" },
  light: { ontime: "#2a78d6", mild: "#eda100", late: "#d03b3b", unknown: "#898781" },
};
