// Train detail drawer. show(train) opens; update(train|null) refreshes while open
// (null = the trip left the feed); hide() closes. Esc handled by app.js.

import { el } from "./charts.js";
import { bullet } from "./panels.js";
import { isNum, DASH, fmtTime, fmtRelative, fmtDelay, fmtDuration, STATUS_LABEL, DIRECTION_LABEL, nowSec } from "./format.js";
import { delayClass } from "./routes.js";

export function createDrawer({ root, registry, onClose, onLocate }) {
  let current = null;
  let gone = false;
  let open = false;

  function hide() {
    open = false;
    current = null;
    root.hidden = true;
    root.classList.remove("open");
    document.body.classList.remove("drawer-open");
  }

  function headsign(t) {
    const up = Array.isArray(t.upcoming) ? t.upcoming : [];
    const last = up.length ? up[up.length - 1] : null;
    const dir = DIRECTION_LABEL[t.direction] || (t.direction ? String(t.direction) : "");
    if (last?.name) return `${dir ? dir + " · " : ""}toward ${last.name}`;
    return dir || DASH;
  }

  function stopRow(s, { isNext = false } = {}) {
    const cls = delayClass(s?.delay_seconds);
    return el("li", { class: `stop-row${isNext ? " next" : ""}` }, [
      el("span", { class: `stop-dot delay-${cls}`, "aria-hidden": "true" }),
      el("div", { class: "stop-main" }, [
        el("div", { class: "stop-name", text: String(s?.name ?? s?.stop_id ?? "Unknown stop") }),
        el("div", { class: "stop-sub muted small" }, [
          `sched ${fmtTime(s?.scheduled_arrival)}`,
          isNum(s?.delay_seconds) ? "" : " · no schedule match",
        ]),
      ]),
      el("div", { class: "stop-times" }, [
        el("div", { class: "stop-eta num" }, [
          el("span", { class: "tick-time", dataset: { epoch: isNum(s?.predicted_arrival) ? String(s.predicted_arrival) : "" }, text: fmtTime(s?.predicted_arrival) }),
        ]),
        el("div", { class: `stop-delay small num delay-${cls}`, text: fmtDelay(s?.delay_seconds) }),
      ]),
    ]);
  }

  function render() {
    if (!current) return;
    const t = current;
    root.replaceChildren();
    const cls = delayClass(t.delay_seconds);
    const r = registry.get(t.route_id);
    const head = el("div", { class: "drawer-head" }, [
      bullet(registry, t.route_id, { size: "lg" }),
      el("div", { class: "drawer-title" }, [
        el("div", { class: "drawer-route", text: r.name || `Route ${t.route_id}` }),
        el("div", { class: "drawer-headsign muted", text: headsign(t) }),
      ]),
      el("button", { class: "icon-btn", type: "button", "aria-label": "Close train details", onclick: () => onClose?.() }, ["✕"]),
    ]);
    root.appendChild(head);

    if (gone) root.appendChild(el("div", { class: "pane-status empty small-pad" }, [el("div", { class: "pane-status-text", text: "This trip has left the feed; showing last known state." })]));

    const ns = t.next_stop || {};
    root.appendChild(el("div", { class: "drawer-status" }, [
      el("div", { class: `status-pill delay-${cls}` }, [el("span", { class: "delay-dot", "aria-hidden": "true" }), fmtDelay(t.delay_seconds, { zeroLabel: "on time" })]),
      el("div", { class: "muted", text: `${STATUS_LABEL[t.status] || "Status unknown"}` }),
      isNum(t.feed_delay) ? el("div", { class: "muted small", title: "The raw 'delay' field MTA put in the feed" }, [`feed_delay ${fmtDelay(t.feed_delay)}`]) : null,
    ]));

    root.appendChild(el("div", { class: "next-stop" }, [
      el("div", { class: "eyebrow", text: t.status === "STOPPED_AT" ? "At" : "Next stop" }),
      el("div", { class: "next-stop-name", text: String(ns.name ?? ns.stop_id ?? DASH) }),
      el("div", { class: "next-grid" }, [
        kv("Predicted", el("span", { class: "num" }, [fmtTime(ns.predicted_arrival), " ", el("span", { class: "muted tick-rel", dataset: { epoch: isNum(ns.predicted_arrival) ? String(ns.predicted_arrival) : "" }, text: isNum(ns.predicted_arrival) ? `(${fmtRelative(ns.predicted_arrival)})` : "" })])),
        kv("Scheduled", el("span", { class: "num", text: fmtTime(ns.scheduled_arrival) })),
        kv("Delay", el("span", { class: `num delay-${cls}`, text: fmtDelay(ns.delay_seconds) })),
        kv("From", el("span", { text: t.prev_stop?.name ? `${t.prev_stop.name}${isNum(t.segment_seconds) ? ` · ${fmtDuration(t.segment_seconds)} run` : ""}` : "unknown (no schedule match)" })),
      ]),
    ]));

    const up = Array.isArray(t.upcoming) ? t.upcoming : [];
    root.appendChild(el("div", { class: "eyebrow", text: `Upcoming stops${up.length ? ` (${up.length})` : ""}` }));
    if (!up.length) root.appendChild(el("div", { class: "muted small", text: "No further stops reported." }));
    else root.appendChild(el("ol", { class: "stop-list" }, up.map((s) => stopRow(s))));

    root.appendChild(el("div", { class: "drawer-foot" }, [
      el("code", { class: "trip-id", text: String(t.trip_id) }),
      el("button", {
        class: "btn small", type: "button", "aria-label": "Copy trip id",
        onclick: async (ev) => {
          const b = ev.currentTarget;
          try { await navigator.clipboard.writeText(String(t.trip_id)); b.textContent = "Copied"; }
          catch { b.textContent = "Copy failed"; }
          setTimeout(() => { b.textContent = "Copy"; }, 1500);
        },
      }, ["Copy"]),
      el("button", { class: "btn small", type: "button", onclick: () => onLocate?.(t.trip_id) }, ["Locate"]),
    ]));
  }

  function kv(k, v) {
    return el("div", { class: "kv-row" }, [el("div", { class: "kv-k", text: k }), el("div", { class: "kv-v" }, [v])]);
  }

  function tick() {
    if (!open) return;
    const now = nowSec();
    for (const n of root.querySelectorAll(".tick-rel")) {
      if (n.dataset.epoch) n.textContent = `(${fmtRelative(Number(n.dataset.epoch), now)})`;
    }
  }

  return {
    show(train) {
      if (!train) return;
      current = train; gone = false; open = true;
      root.hidden = false;
      root.classList.add("open");
      document.body.classList.add("drawer-open");
      render();
      root.querySelector(".icon-btn")?.focus({ preventScroll: true });
    },
    update(train) {
      if (!open) return;
      if (train) { current = train; gone = false; } else gone = true;
      render();
    },
    hide,
    tick,
    get isOpen() { return open; },
    get tripId() { return current?.trip_id ?? null; },
  };
}
