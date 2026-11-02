// Mock backend (only loaded with ?mock=1). Produces data in the exact shapes of
// docs/mvp-contract.md, entirely client-side, so the UI can be reviewed without
// the backend. Options (query params):
//   mock=1            enable
//   interval=10       seconds between "poll cycles" (default 30)
//   empty=1           no accuracy data yet (collecting state)
//   fail=lines,stations,delays,accuracy,health   make those endpoints fail
//   flaky=1           drop the websocket every ~90s to exercise reconnect

import { MTA_FALLBACK, textColorFor } from "./routes.js";

// ---------- deterministic PRNG ----------
function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const rnd = mulberry32(20261102);
const pick = (arr) => arr[Math.floor(rnd() * arr.length)];
const gauss = () => {
  let u = 0, v = 0;
  while (u === 0) u = rnd();
  while (v === 0) v = rnd();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
};

// ---------- geography: named waypoints, approximate real coordinates ----------
// Each segment is a list of [name, lat, lon]. Routes are concatenations of segments
// so trunks are shared (and stations along them share stop_ids).
const SEG = {
  bway_upper: [["Van Cortlandt Park-242 St", 40.889, -73.898], ["231 St", 40.879, -73.905], ["Dyckman St", 40.861, -73.926], ["168 St", 40.841, -73.940], ["125 St", 40.816, -73.958], ["96 St", 40.794, -73.972]],
  bway_trunk: [["96 St", 40.794, -73.972], ["72 St", 40.779, -73.982], ["Times Sq-42 St", 40.756, -73.987], ["14 St", 40.737, -74.000], ["Chambers St", 40.715, -74.009], ["South Ferry", 40.702, -74.013]],
  lenox: [["149 St-Grand Concourse", 40.818, -73.927], ["135 St", 40.814, -73.941], ["96 St", 40.794, -73.972]],
  bronx_2: [["Wakefield-241 St", 40.903, -73.850], ["Gun Hill Rd", 40.878, -73.866], ["E 180 St", 40.842, -73.874], ["149 St-Grand Concourse", 40.818, -73.927]],
  bronx_5: [["Eastchester-Dyre Av", 40.888, -73.831], ["E 180 St", 40.842, -73.874]],
  bklyn_23: [["Chambers St", 40.715, -74.009], ["Wall St", 40.707, -74.009], ["Borough Hall", 40.693, -73.990], ["Atlantic Av-Barclays Ctr", 40.684, -73.978], ["Franklin Av", 40.671, -73.958], ["Utica Av", 40.669, -73.933], ["New Lots Av", 40.666, -73.884]],
  bklyn_2_flatbush: [["Franklin Av", 40.671, -73.958], ["Flatbush Av-Brooklyn College", 40.633, -73.948]],
  lex_north: [["Woodlawn", 40.886, -73.879], ["161 St-Yankee Stadium", 40.828, -73.926], ["125 St", 40.804, -73.938]],
  lex_trunk: [["125 St", 40.804, -73.938], ["86 St", 40.779, -73.956], ["59 St", 40.763, -73.968], ["Grand Central-42 St", 40.752, -73.977], ["14 St-Union Sq", 40.735, -73.990], ["Brooklyn Bridge-City Hall", 40.713, -74.004], ["Bowling Green", 40.705, -74.014]],
  lex_bklyn: [["Bowling Green", 40.705, -74.014], ["Borough Hall", 40.693, -73.990], ["Atlantic Av-Barclays Ctr", 40.684, -73.978], ["Franklin Av", 40.671, -73.958], ["Utica Av", 40.669, -73.933]],
  pelham: [["Pelham Bay Park", 40.853, -73.828], ["Hunts Point Av", 40.821, -73.890], ["125 St", 40.804, -73.938]],
  flushing: [["Flushing-Main St", 40.760, -73.830], ["74 St-Broadway", 40.747, -73.891], ["Queensboro Plaza", 40.751, -73.940], ["Grand Central-42 St", 40.752, -73.977], ["Times Sq-42 St", 40.756, -73.987], ["34 St-Hudson Yards", 40.756, -74.002]],
  av8_north: [["Inwood-207 St", 40.868, -73.920], ["168 St", 40.841, -73.940], ["125 St", 40.811, -73.952], ["59 St-Columbus Circle", 40.768, -73.982], ["42 St-Port Authority", 40.757, -73.990]],
  av8_trunk: [["42 St-Port Authority", 40.757, -73.990], ["14 St", 40.740, -74.002], ["Canal St", 40.721, -74.005], ["Chambers St-WTC", 40.713, -74.009]],
  fulton: [["Chambers St-WTC", 40.713, -74.009], ["High St", 40.699, -73.991], ["Jay St-MetroTech", 40.692, -73.987], ["Nostrand Av", 40.680, -73.950], ["Broadway Jct", 40.678, -73.905], ["Euclid Av", 40.675, -73.872]],
  rockaway: [["Euclid Av", 40.675, -73.872], ["Howard Beach-JFK", 40.660, -73.830], ["Far Rockaway", 40.603, -73.755]],
  queens_blvd: [["Jamaica Center", 40.702, -73.801], ["Forest Hills-71 Av", 40.721, -73.845], ["Jackson Hts-Roosevelt Av", 40.746, -73.891], ["Queens Plaza", 40.749, -73.937], ["Lexington Av-53 St", 40.757, -73.969], ["5 Av-53 St", 40.760, -73.975], ["7 Av", 40.763, -73.981]],
  e_tail: [["7 Av", 40.763, -73.981], ["42 St-Port Authority", 40.757, -73.990]],
  av6_from7: [["7 Av", 40.763, -73.981], ["47-50 Sts-Rockefeller Ctr", 40.759, -73.981]],
  concourse: [["Norwood-205 St", 40.875, -73.879], ["161 St-Yankee Stadium", 40.828, -73.926], ["145 St", 40.824, -73.944]],
  cpw: [["145 St", 40.824, -73.944], ["125 St", 40.811, -73.952], ["59 St-Columbus Circle", 40.768, -73.982], ["47-50 Sts-Rockefeller Ctr", 40.759, -73.981]],
  av6: [["47-50 Sts-Rockefeller Ctr", 40.759, -73.981], ["42 St-Bryant Pk", 40.754, -73.984], ["34 St-Herald Sq", 40.750, -73.988], ["W 4 St", 40.732, -74.000]],
  av6_bd: [["W 4 St", 40.732, -74.000], ["Broadway-Lafayette St", 40.725, -73.996], ["Grand St", 40.718, -73.994], ["Atlantic Av-Barclays Ctr", 40.684, -73.978]],
  brighton: [["Atlantic Av-Barclays Ctr", 40.684, -73.978], ["Prospect Park", 40.661, -73.962], ["Kings Hwy", 40.609, -73.958], ["Coney Island-Stillwell Av", 40.577, -73.981]],
  west_end: [["Atlantic Av-Barclays Ctr", 40.684, -73.978], ["36 St", 40.655, -74.004], ["Bay Pkwy", 40.602, -73.994], ["Coney Island-Stillwell Av", 40.577, -73.981]],
  sea_beach: [["36 St", 40.655, -74.004], ["New Utrecht Av", 40.624, -73.996], ["Coney Island-Stillwell Av", 40.577, -73.981]],
  av6_f: [["W 4 St", 40.732, -74.000], ["2 Av", 40.723, -73.990], ["Delancey St-Essex St", 40.718, -73.988], ["York St", 40.701, -73.987], ["Jay St-MetroTech", 40.692, -73.987], ["7 Av", 40.666, -73.980], ["Church Av", 40.644, -73.980], ["Coney Island-Stillwell Av", 40.577, -73.981]],
  m_tail: [["W 4 St", 40.732, -74.000], ["Delancey St-Essex St", 40.718, -73.988], ["Marcy Av", 40.708, -73.958], ["Myrtle Av", 40.697, -73.935], ["Metropolitan Av", 40.711, -73.889]],
  crosstown: [["Court Sq", 40.747, -73.946], ["Greenpoint Av", 40.731, -73.954], ["Metropolitan Av-Lorimer St", 40.713, -73.951], ["Bedford-Nostrand Avs", 40.690, -73.954], ["Hoyt-Schermerhorn", 40.688, -73.985], ["Church Av", 40.644, -73.980]],
  jamaica: [["Jamaica Center", 40.702, -73.801], ["Woodhaven Blvd", 40.694, -73.852], ["Broadway Jct", 40.678, -73.905], ["Myrtle Av", 40.697, -73.935], ["Marcy Av", 40.708, -73.958], ["Delancey St-Essex St", 40.718, -73.988], ["Chambers St", 40.713, -74.004], ["Broad St", 40.706, -74.011]],
  canarsie: [["8 Av", 40.740, -74.002], ["14 St-Union Sq", 40.735, -73.990], ["1 Av", 40.731, -73.982], ["Bedford Av", 40.717, -73.957], ["Lorimer St", 40.714, -73.950], ["Myrtle-Wyckoff Avs", 40.697, -73.912], ["Broadway Jct", 40.678, -73.905], ["Canarsie-Rockaway Pkwy", 40.646, -73.902]],
  astoria: [["Astoria-Ditmars Blvd", 40.775, -73.912], ["Queensboro Plaza", 40.751, -73.940], ["Lexington Av-59 St", 40.763, -73.968], ["57 St-7 Av", 40.765, -73.981]],
  av2: [["96 St", 40.784, -73.947], ["72 St", 40.769, -73.958], ["Lexington Av-63 St", 40.764, -73.966], ["57 St-7 Av", 40.765, -73.981]],
  bway_nq: [["57 St-7 Av", 40.765, -73.981], ["Times Sq-42 St", 40.755, -73.987], ["34 St-Herald Sq", 40.750, -73.988], ["14 St-Union Sq", 40.735, -73.990], ["Canal St", 40.719, -74.001]],
  bridge_nq: [["Canal St", 40.719, -74.001], ["Atlantic Av-Barclays Ctr", 40.684, -73.978]],
  bway_rw: [["Canal St", 40.719, -74.001], ["Cortlandt St", 40.711, -74.011], ["Whitehall St", 40.703, -74.013]],
  r_bklyn: [["Whitehall St", 40.703, -74.013], ["Court St", 40.694, -73.992], ["Atlantic Av-Barclays Ctr", 40.684, -73.978], ["36 St", 40.655, -74.004], ["Bay Ridge-95 St", 40.616, -74.031]],
  shuttle: [["Times Sq-42 St", 40.756, -73.987], ["Grand Central-42 St", 40.752, -73.977]],
  sir: [["St George", 40.644, -74.074], ["Great Kills", 40.551, -74.151], ["Tottenville", 40.513, -74.251]],
};

const ROUTE_SEGS = {
  "1": ["bway_upper", "bway_trunk"],
  "2": ["bronx_2", "lenox", "bway_trunk", "bklyn_23", "bklyn_2_flatbush"],
  "3": ["lenox", "bway_trunk", "bklyn_23"],
  "4": ["lex_north", "lex_trunk", "lex_bklyn"],
  "5": ["bronx_5", "bronx_2", "lex_north", "lex_trunk", "lex_bklyn"],
  "6": ["pelham", "lex_trunk"],
  "7": ["flushing"],
  "A": ["av8_north", "av8_trunk", "fulton", "rockaway"],
  "C": ["av8_north", "av8_trunk", "fulton"],
  "E": ["queens_blvd", "e_tail", "av8_trunk"],
  "B": ["cpw", "av6", "av6_bd", "brighton"],
  "D": ["concourse", "cpw", "av6", "av6_bd", "west_end"],
  "F": ["queens_blvd", "av6_from7", "av6", "av6_f"],
  "M": ["queens_blvd", "av6_from7", "av6", "m_tail"],
  "G": ["crosstown"],
  "J": ["jamaica"],
  "Z": ["jamaica"],
  "L": ["canarsie"],
  "N": ["astoria", "bway_nq", "bridge_nq", "west_end"],
  "Q": ["av2", "bway_nq", "bridge_nq", "brighton"],
  "R": ["astoria", "bway_nq", "bway_rw", "r_bklyn"],
  "W": ["astoria", "bway_nq", "bway_rw"],
  "S": ["shuttle"],
  "SI": ["sir"],
};

const FEED_OF = {
  "1": "1234567S", "2": "1234567S", "3": "1234567S", "4": "1234567S", "5": "1234567S", "6": "1234567S", "7": "1234567S", "S": "1234567S",
  A: "ACE", C: "ACE", E: "ACE", B: "BDFM", D: "BDFM", F: "BDFM", M: "BDFM", G: "G", J: "JZ", Z: "JZ", L: "L", N: "NQRW", Q: "NQRW", R: "NQRW", W: "NQRW", SI: "SI",
};
const ROUTE_NAMES = {
  "1": "Broadway - 7 Avenue Local", "2": "7 Avenue Express", "3": "7 Avenue Express", "4": "Lexington Av Express", "5": "Lexington Av Express", "6": "Lexington Av Local", "7": "Flushing Local",
  A: "8 Avenue Express", C: "8 Avenue Local", E: "8 Avenue Local", B: "6 Avenue Express", D: "6 Avenue Express", F: "Queens Blvd Express/ 6 Av Local", M: "QNS BLVD-6th AVE/ Myrtle Local", G: "Brooklyn-Queens Crosstown", J: "Nassau St Local", Z: "Nassau St Express", L: "14 St-Canarsie Local", N: "Broadway Express", Q: "Broadway Express", R: "Broadway Local", W: "Broadway Local", S: "42 St Shuttle", SI: "Staten Island Railway",
};

// ---------- build stations & route paths ----------
function haversineM(a, b) {
  const R = 6371000, toR = Math.PI / 180;
  const dLat = (b[0] - a[0]) * toR, dLon = (b[1] - a[1]) * toR;
  const s = Math.sin(dLat / 2) ** 2 + Math.cos(a[0] * toR) * Math.cos(b[0] * toR) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(s));
}

const stationsById = new Map(); // stop_id -> {stop_id,name,lat,lon,routes:Set}
const stationIdByKey = new Map(); // "name|lat|lon" -> stop_id
let stationCounter = 100;
const STREET_NAMES = ["St", "Av", "Blvd", "Pkwy", "Pl"];

function stationFor(name, lat, lon) {
  const key = `${name}|${lat.toFixed(4)}|${lon.toFixed(4)}`;
  let id = stationIdByKey.get(key);
  if (!id) {
    id = `M${stationCounter++}`;
    stationIdByKey.set(key, id);
    stationsById.set(id, { stop_id: id, name, lat: +lat.toFixed(5), lon: +lon.toFixed(5), routes: new Set() });
  }
  return stationsById.get(id);
}

// Stations along a segment: named waypoints plus synthetic stops every ~900m.
const segStations = new Map();
function buildSegment(segName) {
  if (segStations.has(segName)) return segStations.get(segName);
  const wps = SEG[segName];
  const out = [];
  let synthetic = 0;
  for (let i = 0; i < wps.length; i++) {
    const [name, lat, lon] = wps[i];
    out.push(stationFor(name, lat, lon));
    if (i === wps.length - 1) break;
    const [, lat2, lon2] = wps[i + 1];
    const dist = haversineM([lat, lon], [lat2, lon2]);
    const n = Math.max(0, Math.round(dist / 900) - 1);
    for (let k = 1; k <= n; k++) {
      const f = k / (n + 1);
      // A tiny deterministic wobble so intermediate stops don't sit on a ruler line.
      const wob = (((i * 7 + k * 13) % 5) - 2) * 0.0004;
      const slat = lat + (lat2 - lat) * f + wob, slon = lon + (lon2 - lon) * f - wob;
      synthetic += 1;
      const streetNo = 10 + ((segName.length * 17 + i * 23 + k * 11) % 180);
      out.push(stationFor(`${streetNo} ${STREET_NAMES[(i + k) % STREET_NAMES.length]} (${segName.replace(/_/g, " ")} ${synthetic})`, slat, slon));
    }
  }
  segStations.set(segName, out);
  return out;
}

const routeStops = new Map(); // route_id -> [station]
for (const [rid, segs] of Object.entries(ROUTE_SEGS)) {
  const stops = [];
  for (const s of segs) {
    for (const st of buildSegment(s)) {
      if (stops.length && stops[stops.length - 1].stop_id === st.stop_id) continue;
      stops.push(st);
    }
  }
  for (const st of stops) st.routes.add(rid);
  routeStops.set(rid, stops);
}

// Scheduled running time between consecutive stops: ~32 km/h + 25s dwell.
function runSeconds(a, b) {
  return Math.round(haversineM([a.lat, a.lon], [b.lat, b.lon]) / 8.9 + 25);
}

// ---------- trains ----------
const DELAY_BIAS = { A: 90, F: 70, "6": 40, L: 5, "7": 20, G: 60, R: 110, SI: 0, S: 0 };
const trains = [];
let tripCounter = 0;

function spawnTrain(rid, dir, pos) {
  const stops = routeStops.get(rid);
  const bias = DELAY_BIAS[rid] ?? 35;
  const unmatched = rnd() < 0.12;
  const t = {
    trip_id: `${String(100000 + tripCounter++).padStart(6, "0")}_${rid}..${dir}${Math.floor(rnd() * 90 + 10)}R`,
    route_id: rid,
    dir, // "N" = toward index 0, "S" = toward last index
    pos, // fractional index along stops (0..len-1)
    delay: unmatched ? null : Math.round(Math.max(-120, bias + gauss() * 120 + (rnd() < 0.08 ? 600 + rnd() * 900 : 0))),
    unmatched,
    noVehicle: rnd() < 0.03,
    dwellUntil: 0,
    speedFactor: 0.85 + rnd() * 0.3,
  };
  void stops;
  return t;
}

for (const [rid, stops] of routeStops) {
  const perDir = rid === "S" ? 1 : rid === "SI" ? 2 : Math.max(3, Math.round(stops.length / 3.2));
  for (const dir of ["N", "S"]) {
    for (let i = 0; i < perDir; i++) {
      trains.push(spawnTrain(rid, dir, rnd() * (stops.length - 1)));
    }
  }
}
// ~400 trains target: trim or pad.
while (trains.length > 420) trains.splice(Math.floor(rnd() * trains.length), 1);

function advanceTrains(dtSec) {
  for (const t of trains) {
    const stops = routeStops.get(t.route_id);
    const n = stops.length;
    let remaining = dtSec * t.speedFactor;
    while (remaining > 0) {
      const i = Math.floor(t.pos);
      const f = t.pos - i;
      const dirSign = t.dir === "S" ? 1 : -1;
      const a = stops[i], b = stops[Math.min(n - 1, i + 1)];
      const seg = i >= n - 1 ? 60 : runSeconds(a, b);
      const fracLeft = dirSign > 0 ? (1 - f) : (f === 0 ? 1 : f);
      const secLeft = fracLeft * seg;
      if (secLeft > remaining) {
        t.pos += dirSign * (remaining / seg);
        remaining = 0;
      } else {
        remaining -= secLeft + 25; // dwell
        t.pos = dirSign > 0 ? Math.min(n - 1, i + 1) : Math.max(0, f === 0 ? i - 1 : i);
        if (t.pos >= n - 1 - 1e-9 || t.pos <= 1e-9) {
          // Terminal: turn around, new trip id.
          t.dir = t.dir === "S" ? "N" : "S";
          t.trip_id = `${String(100000 + tripCounter++).padStart(6, "0")}_${t.route_id}..${t.dir}${Math.floor(rnd() * 90 + 10)}R`;
          if (!t.unmatched && rnd() < 0.5) t.delay = Math.round(Math.max(-120, (DELAY_BIAS[t.route_id] ?? 35) + gauss() * 100));
          remaining = 0;
        }
      }
      if (remaining < 0) remaining = 0;
    }
    // Drift delay slowly.
    if (t.delay != null && rnd() < 0.3) t.delay = Math.round(Math.max(-180, t.delay + gauss() * 15));
  }
}

function trainToWire(t, now) {
  const stops = routeStops.get(t.route_id);
  const n = stops.length;
  const i = Math.floor(t.pos);
  const f = t.pos - i;
  const dirSign = t.dir === "S" ? 1 : -1;
  let prevIdx, nextIdx, fracDone;
  if (f < 1e-6) {
    // exactly at a station
    prevIdx = i - dirSign; nextIdx = i; fracDone = 1;
  } else if (dirSign > 0) {
    prevIdx = i; nextIdx = i + 1; fracDone = f;
  } else {
    prevIdx = i + 1; nextIdx = i; fracDone = 1 - f;
  }
  nextIdx = Math.max(0, Math.min(n - 1, nextIdx));
  const next = stops[nextIdx];
  const prev = prevIdx >= 0 && prevIdx < n ? stops[prevIdx] : null;
  const seg = prev ? runSeconds(prev, next) : null;
  const secLeft = prev ? Math.round((1 - fracDone) * seg) : 0;
  const atStation = fracDone >= 0.999;
  const status = t.noVehicle ? "UNKNOWN" : atStation ? "STOPPED_AT" : fracDone > 0.88 ? "INCOMING_AT" : "IN_TRANSIT_TO";
  const predicted = now + Math.max(0, secLeft) + (atStation ? 0 : Math.round(gauss() * 4));
  const delay = t.delay;
  const dsuffix = t.dir;
  const stopObj = (s, withTimes, pred) => {
    const o = { stop_id: `${s.stop_id}${dsuffix}`, name: s.name, lat: s.lat, lon: s.lon };
    if (withTimes) {
      o.predicted_arrival = pred;
      o.scheduled_arrival = delay == null ? null : pred - delay;
      o.delay_seconds = delay;
    }
    return o;
  };
  const upcoming = [];
  let cum = predicted;
  for (let k = 1; k <= 8; k++) {
    const idx = nextIdx + dirSign * k;
    if (idx < 0 || idx >= n) break;
    cum += runSeconds(stops[idx - dirSign], stops[idx]) + 25;
    const o = stopObj(stops[idx], true, cum);
    if (delay != null && k > 2 && rnd() < 0.2) { o.delay_seconds = null; o.scheduled_arrival = null; }
    upcoming.push(o);
  }
  const matched = !t.unmatched;
  return {
    trip_id: t.trip_id,
    route_id: t.route_id,
    direction: t.dir,
    status,
    next_stop: stopObj(next, true, predicted),
    prev_stop: matched && prev ? stopObj(prev, false) : null,
    segment_seconds: matched && prev ? seg : null,
    delay_seconds: delay,
    feed_delay: t.route_id === "L" && delay != null && delay !== 0 ? delay : null,
    upcoming,
  };
}

// ---------- state ----------
const FEEDS = ["1234567S", "ACE", "BDFM", "G", "JZ", "L", "NQRW", "SI"];
let lastGenerated = Math.floor(Date.now() / 1000);
let pollsOk = 412, pollsFailed = 3;
const startedAt = Math.floor(Date.now() / 1000) - 3600 * 29;

function feedAges(now) {
  const ages = {};
  for (const f of FEEDS) {
    if (f === "SI") ages[f] = 420 + ((now - startedAt) % 60); // stale on purpose
    else if (f === "BDFM") ages[f] = 95 + Math.floor(rnd() * 20); // borderline
    else ages[f] = 6 + Math.floor(rnd() * 30);
  }
  return ages;
}

function buildState(now) {
  const wire = trains.map((t) => trainToWire(t, now));
  const matched = wire.filter((t) => t.delay_seconds != null).length;
  const unmatched_by_route = {};
  for (const t of wire) if (t.delay_seconds == null) unmatched_by_route[t.route_id] = (unmatched_by_route[t.route_id] || 0) + 1;
  return {
    generated_at: now,
    feed_ages: feedAges(now),
    quality: {
      trains: wire.length,
      matched,
      match_rate: wire.length ? +(matched / wire.length).toFixed(3) : null,
      stale_dropped: 2 + Math.floor(rnd() * 4),
      outliers_rejected: rnd() < 0.7 ? 1 : 0,
      unmatched_by_route,
    },
    trains: wire,
  };
}

// ---------- stats ----------
function buildDelays(minutes, now) {
  const since = now - minutes * 60;
  const routes = {};
  for (const rid of routeStops.keys()) {
    const pts = [];
    let med = (DELAY_BIAS[rid] ?? 35) + gauss() * 20;
    const nTrains = trains.filter((t) => t.route_id === rid).length;
    for (let t = since; t <= now; t += 30) {
      med = Math.max(-60, med + gauss() * 8 + (rnd() < 0.01 ? gauss() * 120 : 0));
      // p90 is at least the median, with a bump for the known-late routes.
      const p90 = Math.max(med, med + 60 + Math.abs(gauss()) * 90 + (rid === "A" ? 120 : 0));
      const n_matched = Math.max(0, Math.round(nTrains * (0.75 + rnd() * 0.2)));
      pts.push({ t, n_trains: nTrains, n_matched, median_delay: Math.round(med), p90_delay: Math.round(p90) });
    }
    if (rid === "SI") pts.length = Math.floor(pts.length * 0.4); // feed went stale a while ago
    if (rid === "W") for (const p of pts) if (rnd() < 0.3) { p.median_delay = null; p.p90_delay = null; p.n_matched = 0; }
    routes[rid] = pts;
  }
  return { routes, since };
}

const HORIZONS = [60, 180, 300, 600, 900, 1200];
function buildAccuracy(days, empty) {
  if (empty) return { arrivals_total: 0, collecting_since: startedAt, actual_sources: { stopped_at: 0, inferred: 0 }, by_horizon: [], by_route: [] };
  const total = 18234 * Math.min(1, days / 7);
  const by_horizon = HORIZONS.map((h, i) => {
    const mae = Math.round(18 + i * 22 + i * i * 4);
    return {
      horizon_s: h,
      n: Math.round(total * (0.26 - i * 0.03)),
      mta_mae_s: mae,
      mta_median_abs_err_s: Math.round(mae * 0.62),
      mta_p90_abs_err_s: Math.round(mae * 2.3),
      mta_bias_s: Math.round(-4 + i * 7 + gauss() * 3),
      schedule_mae_s: Math.round(110 + i * 12),
    };
  });
  const by_route = [];
  for (const rid of routeStops.keys()) {
    const routeBias = ((DELAY_BIAS[rid] ?? 35) - 35) / 3;
    const share = rid === "W" ? 0.0007 : rid === "SI" ? 0.0003 : rid === "S" ? 0.004 : 0.03 + rnd() * 0.04;
    for (const [i, h] of HORIZONS.entries()) {
      const n = Math.max(1, Math.round(total * share * (0.26 - i * 0.03)));
      const mae = Math.max(8, Math.round(18 + i * 22 + i * i * 4 + routeBias * (1 + i * 0.4) + gauss() * 6));
      by_route.push({ route_id: rid, horizon_s: h, n, mta_mae_s: mae, schedule_mae_s: Math.round(100 + i * 14 + Math.abs(routeBias) * 2) });
    }
  }
  return {
    arrivals_total: Math.round(total),
    collecting_since: startedAt,
    actual_sources: { stopped_at: Math.round(total * 0.6), inferred: Math.round(total * 0.4) },
    by_horizon,
    by_route,
  };
}

function buildHealth(now) {
  return {
    status: "ok",
    uptime_s: now - startedAt,
    last_poll_at: lastGenerated,
    polls_ok: pollsOk,
    polls_failed: pollsFailed,
    feed_ages: feedAges(now),
    arrival_events: 18234,
    db_bytes: 52428800 + (now - startedAt) * 120,
    static_gtfs: { source: "supplemented", loaded_at: startedAt - 1800, trips: 24000 },
  };
}

function buildLines() {
  const features = [];
  for (const [rid, stops] of routeStops) {
    const color = MTA_FALLBACK[rid];
    const coords = stops.map((s) => [s.lon, s.lat]);
    features.push({ type: "Feature", properties: { route_id: rid, color }, geometry: { type: "LineString", coordinates: coords } });
  }
  return { type: "FeatureCollection", features };
}

const delay = (ms) => new Promise((r) => setTimeout(r, ms));

export function createMockApi(params) {
  const interval = Math.max(2, Number(params.get("interval")) || 30);
  const empty = params.get("empty") === "1";
  const failing = new Set((params.get("fail") || "").split(",").filter(Boolean));
  const flaky = params.get("flaky") === "1";
  let state = buildState(lastGenerated);

  const fail = (name) => {
    if (failing.has(name)) throw new Error(`mock: ${name} failed on purpose`);
  };

  function tick() {
    const now = Math.floor(Date.now() / 1000);
    advanceTrains(Math.max(1, now - lastGenerated));
    lastGenerated = now;
    pollsOk += 1;
    state = buildState(now);
    return state;
  }

  return {
    mode: "mock",
    async getState() { await delay(120); return state; },
    async getRoutes() {
      await delay(80);
      return Object.keys(ROUTE_SEGS).map((rid) => ({
        route_id: rid, name: ROUTE_NAMES[rid] || "", color: MTA_FALLBACK[rid],
        text_color: textColorFor(MTA_FALLBACK[rid]),
      }));
    },
    async getLines() { await delay(250); fail("lines"); return buildLines(); },
    async getStations() {
      await delay(200); fail("stations");
      return [...stationsById.values()].map((s) => ({ stop_id: s.stop_id, name: s.name, lat: s.lat, lon: s.lon, routes: [...s.routes] }));
    },
    async getDelays(minutes = 180) { await delay(300); fail("delays"); return buildDelays(minutes, Math.floor(Date.now() / 1000)); },
    async getAccuracy(days = 7) { await delay(350); fail("accuracy"); return buildAccuracy(days, empty); },
    async getHealth() { await delay(90); fail("health"); return buildHealth(Math.floor(Date.now() / 1000)); },
    connectLive({ onMessage, onStatus }) {
      let closed = false, timer = null, flakyTimer = null;
      onStatus?.({ state: "connecting", attempt: 0, retryInMs: 0 });
      const start = () => {
        if (closed) return;
        onStatus?.({ state: "live", attempt: 0, retryInMs: 0 });
        timer = setInterval(() => onMessage?.(tick()), interval * 1000);
        if (flaky) {
          flakyTimer = setTimeout(() => {
            clearInterval(timer);
            let attempt = 0;
            const retry = () => {
              attempt += 1;
              const wait = Math.min(8000, 1000 * 2 ** attempt);
              onStatus?.({ state: "reconnecting", attempt, retryInMs: wait });
              setTimeout(() => (attempt < 3 ? retry() : start()), wait);
            };
            retry();
          }, 90000);
        }
      };
      setTimeout(start, 400);
      return {
        close() { closed = true; clearInterval(timer); clearTimeout(flakyTimer); onStatus?.({ state: "offline", attempt: 0, retryInMs: 0 }); },
      };
    },
  };
}
