/**
 * Safe DOM element builders and localised display formatters.
 * Never uses innerHTML with dynamic/API values to prevent XSS.
 */

import { categoryLabel, formatNumber, t } from "./i18n.js";

/**
 * Create a DOM element with attributes, event listeners, and children.
 * @param {string} tag
 * @param {Record<string, any> | null} attrs
 * @param {...any} children
 * @returns {HTMLElement}
 */
export function h(tag, attrs = null, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [key, val] of Object.entries(attrs)) {
      if (val === null || val === undefined || val === false) continue;
      if (key === "className") {
        el.className = String(val);
      } else if (key === "dataset" && typeof val === "object") {
        for (const [dk, dv] of Object.entries(val)) {
          el.dataset[dk] = String(dv);
        }
      } else if (key === "style" && typeof val === "object") {
        for (const [sk, sv] of Object.entries(val)) {
          el.style[sk] = String(sv);
        }
      } else if (key.startsWith("on") && typeof val === "function") {
        el.addEventListener(key.slice(2).toLowerCase(), val);
      } else if (val === true) {
        el.setAttribute(key, "");
      } else {
        el.setAttribute(key, String(val));
      }
    }
  }
  appendChildren(el, children);
  return el;
}

export function appendChildren(parent, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) {
      appendChildren(parent, child);
    } else if (child instanceof Node) {
      parent.appendChild(child);
    } else {
      parent.appendChild(document.createTextNode(String(child)));
    }
  }
}

export function clearEl(el) {
  while (el.firstChild) {
    el.removeChild(el.firstChild);
  }
}

export function fmtNum(val, digits = 0) {
  return formatNumber(val, digits);
}

export function fmtSim(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  return `${(Number(val) * 100).toFixed(1)}%`;
}

export function fmtScore(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  return Number(val).toFixed(2);
}

export function fmtWib(str) {
  if (!str) return "—";
  return String(str);
}

export function fmtTimeShort(str) {
  if (!str) return "—";
  const s = String(str);
  return s.length >= 16 ? s.slice(5, 16) : s;
}

export function formatPad(n) {
  return String(n).padStart(2, "0");
}

/**
 * Format a Date object as local YYYY-MM-DD string.
 * @param {Date} d
 * @returns {string}
 */
export function toDateInput(d) {
  return `${d.getFullYear()}-${formatPad(d.getMonth() + 1)}-${formatPad(d.getDate())}`;
}

/**
 * Build default WIB date range ending today.
 * @param {number} days
 * @returns {{fromDate: string, toDate: string}}
 */
export function defaultDateRange(days = 7) {
  const end = new Date();
  const start = new Date();
  start.setDate(end.getDate() - Math.max(0, days - 1));
  return { fromDate: toDateInput(start), toDate: toDateInput(end) };
}

export function toStartTs(dateStr) {
  if (!dateStr) return "";
  return `${dateStr} 00:00:00`;
}

export function toEndTs(dateStr) {
  if (!dateStr) return "";
  return `${dateStr} 23:59:59`;
}

export function strangerLabel(id) {
  if (id === null || id === undefined) return "—";
  return `tamu-${String(id).padStart(2, "0")}`;
}

export function categoryBadge(category) {
  const clsMap = {
    keluarga: "badge-ok",
    teman: "badge-accent",
    service: "badge-info",
    pengawasan: "badge-danger",
    diabaikan: "badge-neutral",
    tidak_dikenal: "badge-danger",
  };
  const cls = clsMap[category] || "badge-neutral";
  return h("span", { className: `badge ${cls}` }, categoryLabel(category));
}

export function tgStatusBadge(status) {
  const map = {
    sent: ["tg.sent", "badge-ok"],
    suppressed: ["tg.suppressed", "badge-neutral"],
    pending: ["tg.pending", "badge-warn"],
    deciding: ["tg.deciding", "badge-info"],
    failed: ["tg.failed", "badge-danger"],
    dryrun: ["tg.dryrun", "badge-accent"],
  };
  const entry = map[status];
  const label = entry ? t(entry[0]) : status || "—";
  const cls = entry ? entry[1] : "badge-neutral";
  return h("span", { className: `badge ${cls}` }, label);
}

export function eventIdentityBadge(ev) {
  if (ev.match && ev.match.name) {
    return h(
      "div",
      { className: "flex-row" },
      h("span", { className: "badge badge-ok" }, t("identity.known")),
      h("strong", null, ev.match.name),
    );
  }
  if (ev.suggest && ev.suggest.name) {
    return h(
      "div",
      { className: "flex-row" },
      h("span", { className: "badge badge-warn" }, t("identity.suggest")),
      h("span", null, `${ev.suggest.name}?`),
    );
  }
  if (!ev.face_found) {
    return h("span", { className: "badge badge-neutral" }, t("identity.noFace"));
  }
  return h(
    "div",
    { className: "flex-row" },
    h("span", { className: "badge badge-danger" }, t("identity.unknown")),
    ev.stranger_id ? h("span", { className: "mono text-sm text-secondary" }, strangerLabel(ev.stranger_id)) : null,
  );
}

export function qualityChips(q) {
  if (!q || typeof q !== "object") {
    return h("span", { className: "text-muted text-sm" }, t("quality.none"));
  }
  const fields = [
    ["score", t("quality.score"), (v) => Number(v).toFixed(2)],
    ["px_h", t("quality.px_h"), (v) => `${Math.round(Number(v))} px`],
    ["frontal", t("quality.frontal"), (v) => Number(v).toFixed(2)],
    ["sharp", t("quality.sharp"), (v) => Number(v).toFixed(2)],
    ["conf", t("quality.conf"), (v) => Number(v).toFixed(2)],
  ];
  const row = h("div", { className: "chip-row" });
  let count = 0;
  for (const [key, label, fmt] of fields) {
    if (q[key] !== null && q[key] !== undefined && !Number.isNaN(Number(q[key]))) {
      row.appendChild(
        h("span", { className: "chip" }, `${label}: `, h("strong", null, fmt(q[key]))),
      );
      count += 1;
    }
  }
  if (count === 0) {
    return h("span", { className: "text-muted text-sm" }, t("quality.none"));
  }
  return row;
}

export function loadingBox(message = t("common.loading")) {
  return h(
    "div",
    { className: "loading-state", role: "status", "aria-live": "polite" },
    h("div", { className: "spinner", "aria-hidden": "true" }),
    h("p", { style: { margin: 0 } }, message),
  );
}

export function errorBox(message, onRetry = null) {
  return h(
    "div",
    { className: "error-state", role: "alert" },
    h("p", { style: { margin: 0, fontWeight: "600" } }, message || t("common.loadError")),
    onRetry
      ? h("button", { type: "button", className: "btn btn-sm", onClick: onRetry }, t("common.retry"))
      : null,
  );
}

export function emptyBox(message = t("common.empty")) {
  return h(
    "div",
    { className: "empty-state" },
    h("p", { style: { margin: 0 } }, message),
  );
}

/**
 * Create a thumbnail image that degrades gracefully to a placeholder on error.
 */
export function safeThumb(src, alt, className = "thumb", placeholderClass = "thumb-placeholder") {
  if (!src) {
    return h("div", { className: placeholderClass, "aria-label": alt }, "—");
  }
  const wrap = h("div", { style: { display: "contents" } });
  const img = h("img", {
    src,
    alt,
    className,
    loading: "lazy",
  });
  img.addEventListener("error", () => {
    const ph = h("div", { className: placeholderClass, "aria-label": alt }, "—");
    if (img.parentNode) {
      img.parentNode.replaceChild(ph, img);
    }
  });
  wrap.appendChild(img);
  return img;
}
