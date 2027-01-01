/**
 * Pure language-aware hash routing module.
 * Intentionally has ZERO DOM (window/document) or i18n imports so Node can
 * import and unit-test it directly.
 */

export const CORE_ROUTE_IDS = [
  "overview",
  "camera",
  "events",
  "people",
  "strangers",
  "reports",
  "logs",
  "config",
];

export const ROUTE_SLUGS = {
  overview: { en: "overview", id: "ringkasan" },
  camera: { en: "camera", id: "kamera" },
  events: { en: "events", id: "kejadian" },
  people: { en: "people", id: "orang-dikenal" },
  strangers: { en: "unknown", id: "tamu" },
  reports: { en: "reports", id: "laporan" },
  logs: { en: "logs", id: "log" },
  config: { en: "config", id: "konfigurasi" },
};

export const ROUTE_ALIASES = {
  overview: "overview",
  ringkasan: "overview",
  camera: "camera",
  kamera: "camera",
  events: "events",
  kejadian: "events",
  people: "people",
  "orang-dikenal": "people",
  "people-known": "people",
  unknown: "strangers",
  tamu: "strangers",
  strangers: "strangers",
  reports: "reports",
  laporan: "reports",
  logs: "logs",
  log: "logs",
  config: "config",
  settings: "config",
  konfigurasi: "config",
};

const SAFE_ADDON_ROUTE_RE = /^addon\/[a-z0-9_]+$/;

function normalizeRawSlug(input) {
  if (typeof input !== "string") return "";
  return input.trim().replace(/^#+/, "").replace(/^\/+/, "").trim().toLowerCase();
}

export function routeIdForSlug(slug) {
  const normalized = normalizeRawSlug(slug);
  if (!normalized) return null;
  if (normalized === "addon/popup") return "addon/popup_tv";
  if (SAFE_ADDON_ROUTE_RE.test(normalized)) return normalized;
  if (Object.prototype.hasOwnProperty.call(ROUTE_ALIASES, normalized)) {
    return ROUTE_ALIASES[normalized];
  }
  return null;
}

export function slugForRoute(routeId, lang = "en") {
  const targetLang = lang === "id" ? "id" : "en";
  const resolved = routeIdForSlug(routeId);
  if (resolved && SAFE_ADDON_ROUTE_RE.test(resolved)) {
    return resolved;
  }
  if (resolved && Object.prototype.hasOwnProperty.call(ROUTE_SLUGS, resolved)) {
    return ROUTE_SLUGS[resolved][targetLang];
  }
  return ROUTE_SLUGS.overview[targetLang];
}

export function hashForRoute(routeId, lang = "en") {
  return `#${slugForRoute(routeId, lang)}`;
}

export function parseHashRoute(hash) {
  return routeIdForSlug(hash);
}
