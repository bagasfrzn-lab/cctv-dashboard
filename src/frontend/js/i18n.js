/**
 * Vanilla ES-module i18n loader (EN default / ID).
 * Merges core dictionaries with per-view extension files (config, overview)
 * so parallel tasks (T7/T8) never conflict on en.js / id.js.
 */

import cameraEn from "./locales/camera.en.js";
import cameraId from "./locales/camera.id.js";
import configEn from "./locales/config.en.js";
import configId from "./locales/config.id.js";
import coreEn from "./locales/en.js";
import coreId from "./locales/id.js";
import overviewEn from "./locales/overview.en.js";
import overviewId from "./locales/overview.id.js";

export const SUPPORTED_LANGS = ["en", "id"];
export const DEFAULT_LANG = "en";
export const STORAGE_KEY = "cctv_lang";

const DICTS = {
  en: { ...coreEn, ...configEn, ...overviewEn, ...cameraEn },
  id: { ...coreId, ...configId, ...overviewId, ...cameraId },
};

const listeners = new Set();

function isSupported(lang) {
  return SUPPORTED_LANGS.includes(lang);
}

/**
 * Merge additional translation keys into a language dictionary at runtime.
 * @param {string} lang
 * @param {Record<string, string>} dict
 */
export function registerLocale(lang, dict) {
  if (!isSupported(lang) || !dict || typeof dict !== "object") return;
  Object.assign(DICTS[lang], dict);
}

/**
 * Read active language from localStorage, falling back to DEFAULT_LANG ("en").
 * @returns {"en" | "id"}
 */
export function getLang() {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (isSupported(stored)) return stored;
  } catch {
    // Ignore storage access errors (private browsing / restricted contexts).
  }
  return DEFAULT_LANG;
}

/**
 * Update active language, persist to localStorage, sync <html lang>, and notify subscribers.
 * @param {string} lang
 * @returns {"en" | "id"}
 */
export function setLang(lang) {
  const next = isSupported(lang) ? lang : DEFAULT_LANG;
  const prev = getLang();
  try {
    window.localStorage.setItem(STORAGE_KEY, next);
  } catch {
    // Ignore storage access errors.
  }
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.lang = next;
  }
  if (next !== prev) {
    for (const fn of Array.from(listeners)) {
      try {
        fn(next);
      } catch {
        // Keep other listeners running if one throws.
      }
    }
  }
  return next;
}

/**
 * Subscribe to language changes. Returns an unsubscribe function.
 * @param {(lang: "en" | "id") => void} listener
 * @returns {() => void}
 */
export function onLangChange(listener) {
  if (typeof listener !== "function") return () => {};
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * Translate a key using the active language, falling back to English, then key itself.
 * Supports `{var}` placeholder interpolation.
 * @param {string} key
 * @param {Record<string, any>} [vars]
 * @returns {string}
 */
export function t(key, vars = {}) {
  const lang = getLang();
  const raw =
    (DICTS[lang] && Object.prototype.hasOwnProperty.call(DICTS[lang], key)
      ? DICTS[lang][key]
      : undefined) ??
    (Object.prototype.hasOwnProperty.call(DICTS[DEFAULT_LANG], key)
      ? DICTS[DEFAULT_LANG][key]
      : key);

  if (!vars || typeof vars !== "object") return String(raw);
  return String(raw).replace(/\{(\w+)\}/g, (match, name) =>
    Object.prototype.hasOwnProperty.call(vars, name) && vars[name] !== undefined && vars[name] !== null
      ? String(vars[name])
      : match,
  );
}

/**
 * Map raw API category values to localised display labels (keep raw value for logic).
 * @param {string | null | undefined} category
 * @returns {string}
 */
export function categoryLabel(category) {
  if (!category) return "—";
  const key = `category.${category}`;
  const lang = getLang();
  if (DICTS[lang] && Object.prototype.hasOwnProperty.call(DICTS[lang], key)) {
    return DICTS[lang][key];
  }
  if (Object.prototype.hasOwnProperty.call(DICTS[DEFAULT_LANG], key)) {
    return DICTS[DEFAULT_LANG][key];
  }
  return String(category);
}

/**
 * Format a numeric value using the active locale (en-US or id-ID).
 * @param {number | string | null | undefined} val
 * @param {number} [digits]
 * @returns {string}
 */
export function formatNumber(val, digits = 0) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const locale = getLang() === "id" ? "id-ID" : "en-US";
  return Number(val).toLocaleString(locale, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

/**
 * Reusable accessible EN | ID segmented language toggle control.
 * @returns {HTMLElement}
 */
export function langToggleControl() {
  const active = getLang();
  const group = document.createElement("div");
  group.className = "lang-toggle";
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", t("app.langSwitchAria"));

  for (const code of SUPPORTED_LANGS) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `lang-toggle-btn${code === active ? " active" : ""}`;
    btn.setAttribute("data-lang", code);
    btn.setAttribute("aria-pressed", code === active ? "true" : "false");
    btn.textContent = code === "en" ? t("app.langEn") : t("app.langId");
    btn.addEventListener("click", () => {
      if (getLang() !== code) {
        setLang(code);
      }
    });
    group.appendChild(btn);
  }

  return group;
}

// Sync <html lang> immediately when module loads.
if (typeof document !== "undefined" && document.documentElement) {
  document.documentElement.lang = getLang();
}
