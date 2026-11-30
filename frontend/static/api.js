// API client against docs/mvp-contract.md. Real mode talks to the same origin;
// mock mode (?mock=1) is provided by mock.js and implements this same interface.

export class ApiError extends Error {
  constructor(message, { status, url } = {}) {
    super(message);
    this.status = status;
    this.url = url;
  }
}

const BACKEND = String((typeof window !== "undefined" && window.MTA_BACKEND) || "").replace(/\/+$/, "");

async function getJson(path, { timeoutMs = 15000 } = {}) {
  const url = BACKEND + path;
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const res = await fetch(url, { signal: ctl.signal, headers: { Accept: "application/json" } });
    if (!res.ok) throw new ApiError(`HTTP ${res.status} from ${url}`, { status: res.status, url });
    return await res.json();
  } catch (e) {
    if (e instanceof ApiError) throw e;
    throw new ApiError(e?.name === "AbortError" ? `Timed out fetching ${url}` : `Network error fetching ${url}`, { url });
  } finally {
    clearTimeout(t);
  }
}

/**
 * Live connection with exponential backoff. `onStatus` receives
 * {state: 'connecting'|'live'|'reconnecting'|'offline', attempt, retryInMs}.
 */
export function connectLive({ onMessage, onStatus, wsUrl, maxDelayMs = 30000 }) {
  let ws = null, attempt = 0, closed = false, timer = null;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const url = wsUrl || (BACKEND ? `${BACKEND.replace(/^http/, "ws")}/ws/live` : `${proto}://${location.host}/ws/live`);

  function schedule() {
    if (closed) return;
    attempt += 1;
    const base = Math.min(maxDelayMs, 1000 * 2 ** Math.min(attempt, 6));
    const delay = Math.round(base * (0.7 + Math.random() * 0.6));
    onStatus?.({ state: "reconnecting", attempt, retryInMs: delay });
    timer = setTimeout(open, delay);
  }

  function open() {
    if (closed) return;
    onStatus?.({ state: attempt ? "reconnecting" : "connecting", attempt, retryInMs: 0 });
    try {
      ws = new WebSocket(url);
    } catch {
      schedule();
      return;
    }
    ws.onopen = () => {
      attempt = 0;
      onStatus?.({ state: "live", attempt: 0, retryInMs: 0 });
    };
    ws.onmessage = (ev) => {
      let data;
      try { data = JSON.parse(ev.data); } catch { return; }
      if (data && typeof data === "object") onMessage?.(data);
    };
    ws.onerror = () => { try { ws.close(); } catch { /* noop */ } };
    ws.onclose = () => { ws = null; schedule(); };
  }

  open();
  return {
    close() {
      closed = true;
      clearTimeout(timer);
      try { ws?.close(); } catch { /* noop */ }
      onStatus?.({ state: "offline", attempt, retryInMs: 0 });
    },
  };
}

export function createRealApi() {
  return {
    mode: "real",
    getState: () => getJson("/api/state"),
    getRoutes: () => getJson("/api/routes"),
    getLines: () => getJson("/api/lines", { timeoutMs: 30000 }),
    getStations: () => getJson("/api/stations"),
    getDelays: (minutes = 180) => getJson(`/api/stats/delays?minutes=${encodeURIComponent(minutes)}`),
    getAccuracy: (days = 7) => getJson(`/api/stats/accuracy?days=${encodeURIComponent(days)}`),
    getHealth: () => getJson("/api/health"),
    connectLive,
  };
}

export async function createApi() {
  const params = new URLSearchParams(location.search);
  if (params.get("mock") === "1") {
    const mod = await import("./mock.js");
    return mod.createMockApi(params);
  }
  return createRealApi();
}
