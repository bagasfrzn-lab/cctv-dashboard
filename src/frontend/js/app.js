/**
 * CCTV Dashboard SPA entry point.
 * Handles session bootstrap (GET /api/me), global 401 redirect, hash routing,
 * view lifecycle cleanup hooks, EN/ID language toggle, dynamic mode badge, and responsive nav shell.
 */

import { api, setUnauthorizedHandler } from "./api.js";
import { closeEventModal } from "./components/eventModal.js";
import { clearEl, h } from "./dom.js";
import { getLang, langToggleControl, onLangChange, registerLocale, setLang, STORAGE_KEY, t } from "./i18n.js";
import { icon } from "./icons.js";
import { hashForRoute, parseHashRoute, routeIdForSlug } from "./routes.js";
import { renderCamera } from "./views/camera.js";
import { renderConfig } from "./views/config.js";
import { renderEvents } from "./views/events.js";
import { renderLogin } from "./views/login.js";
import { renderLogs } from "./views/logs.js";
import { renderOverview } from "./views/overview.js";
import { renderPeople } from "./views/people.js";
import { renderReports } from "./views/reports.js";
import { renderStrangers } from "./views/strangers.js";

const ROUTES = [
  { id: "overview", labelKey: "nav.overview", iconName: "grid", render: renderOverview },
  { id: "camera", labelKey: "nav.camera", iconName: "camera", render: renderCamera },
  { id: "events", labelKey: "nav.events", iconName: "clock", render: renderEvents },
  { id: "people", labelKey: "nav.people", iconName: "users", render: renderPeople },
  { id: "strangers", labelKey: "nav.strangers", iconName: "userQuestion", render: renderStrangers },
  { id: "reports", labelKey: "nav.reports", iconName: "chart", render: renderReports },
  { id: "logs", labelKey: "nav.logs", iconName: "terminal", render: renderLogs },
  { id: "config", labelKey: "nav.config", iconName: "settings", render: renderConfig },
];

const CORE_ROUTE_MAP = new Map(ROUTES.map((r) => [r.id, r]));
const SAFE_ADDON_ID_RE = /^[a-z0-9_]+$/;
const addonRouteMap = new Map();
const addonAliasMap = new Map();
const addonModuleCache = new Map();
let loadedAddons = [];

const appRoot = document.getElementById("app");
let authenticated = false;
let shellRefs = null;
let activeCleanup = null;
let renderSeq = 0;
let lastLoginNoticeKey = "";
let currentWritesEnabled = null;
let modeBadgeSeq = 0;
let siteInfo = null;
let addonsLoadSeq = 0;

function getBrandTitle() {
  return siteInfo && typeof siteInfo.name === "string" && siteInfo.name.trim()
    ? siteInfo.name.trim()
    : t("app.brandTitle");
}

function getBrandSubtitle() {
  const lang = getLang();
  const raw =
    siteInfo && typeof siteInfo === "object"
      ? (lang === "id" ? siteInfo.subtitle_id : siteInfo.subtitle_en)
      : "";
  return typeof raw === "string" && raw.trim() ? raw.trim() : t("app.brandSub");
}

function getAddonsSectionLabel() {
  const key = "nav.addonsSection";
  const val = t(key);
  if (val !== key) return val;
  return getLang() === "id" ? "Add-on" : "Add-ons";
}

function getAddonTitle(addon) {
  const lang = getLang();
  const preferred = lang === "id" ? addon.title_id : addon.title_en;
  const fallback = lang === "id" ? addon.title_en : addon.title_id;
  return preferred || fallback || addon.id;
}

function resolveRoute(routeId) {
  const raw = typeof routeId === "string" ? routeId.replace(/^#\/?/, "").trim().toLowerCase() : "";
  const addonAlias = addonAliasMap.get(raw);
  if (addonAlias) {
    return addonRouteMap.get(addonAlias) || null;
  }
  const canonical = routeIdForSlug(routeId);
  if (!canonical) return null;
  return CORE_ROUTE_MAP.get(canonical) || addonRouteMap.get(canonical) || null;
}

function syncDocumentMeta() {
  document.documentElement.lang = getLang();
  if (siteInfo && typeof siteInfo.name === "string" && siteInfo.name.trim()) {
    document.title = siteInfo.name.trim();
  } else {
    document.title = t("app.title");
  }
}

function hasPersistedLang() {
  try {
    const val = window.localStorage.getItem(STORAGE_KEY);
    return val === "en" || val === "id";
  } catch {
    return false;
  }
}

async function fetchSiteInfo() {
  try {
    const data = await api.siteInfo();
    if (data && typeof data === "object") {
      siteInfo = data;
      if (!hasPersistedLang() && (data.language === "en" || data.language === "id")) {
        setLang(data.language);
      }
    }
  } catch {
    // Fail-safe: silently fall back to built-in i18n brand defaults.
  }
  syncDocumentMeta();
}

async function importAddonBundle(addon) {
  const id = String(addon.id || "");
  if (!SAFE_ADDON_ID_RE.test(id)) {
    console.warn(`Skipping add-on with unsafe id: ${id}`);
    return null;
  }
  if (addonModuleCache.has(id)) {
    return addonModuleCache.get(id);
  }
  try {
    const [enMod, idMod, viewMod] = await Promise.all([
      import(`./addons/${id}.en.js`).catch((err) => {
        console.warn(`Failed to load English locale for add-on "${id}":`, err);
        return null;
      }),
      import(`./addons/${id}.id.js`).catch((err) => {
        console.warn(`Failed to load Indonesian locale for add-on "${id}":`, err);
        return null;
      }),
      import(`./addons/${id}.js`),
    ]);

    if (enMod && enMod.default) registerLocale("en", enMod.default);
    if (idMod && idMod.default) registerLocale("id", idMod.default);

    const renderFn =
      typeof viewMod.renderAddon === "function"
        ? viewMod.renderAddon
        : typeof viewMod.default === "function"
          ? viewMod.default
          : null;

    if (!renderFn) {
      console.warn(`Add-on "${id}" does not export renderAddon or a default function; skipping.`);
      return null;
    }

    addonModuleCache.set(id, renderFn);
    return renderFn;
  } catch (err) {
    console.warn(`Failed to load add-on "${id}"; skipping.`, err);
    return null;
  }
}

async function loadAddons() {
  const seq = ++addonsLoadSeq;
  try {
    const list = await api.addonsList();
    if (seq !== addonsLoadSeq || !authenticated) return;
    const items = Array.isArray(list) ? list : Array.isArray(list && list.addons) ? list.addons : [];
    const nextLoaded = [];
    const nextRouteMap = new Map();
    const nextAliasMap = new Map();

    for (const item of items) {
      if (!item || typeof item !== "object" || !item.id) continue;
      const id = String(item.id).trim();
      if (!SAFE_ADDON_ID_RE.test(id)) {
        console.warn(`Ignoring unknown/invalid add-on id from /api/addons: ${id}`);
        continue;
      }
      const renderFn = await importAddonBundle(item);
      if (seq !== addonsLoadSeq || !authenticated) return;
      if (!renderFn) continue;

      const routeId = `addon/${id}`;
      const addonMeta = {
        id,
        routeId,
        title_en: typeof item.title_en === "string" ? item.title_en : id,
        title_id: typeof item.title_id === "string" ? item.title_id : id,
        icon: typeof item.icon === "string" && item.icon ? item.icon : "tv",
        render: renderFn,
      };
      nextLoaded.push(addonMeta);
      nextRouteMap.set(routeId, addonMeta);
      nextAliasMap.set(id, routeId);
    }

    addonRouteMap.clear();
    addonAliasMap.clear();
    for (const [k, v] of nextRouteMap.entries()) addonRouteMap.set(k, v);
    for (const [k, v] of nextAliasMap.entries()) addonAliasMap.set(k, v);
    loadedAddons = nextLoaded;
    renderSidebarAddons();
  } catch (err) {
    console.warn("Failed to load add-ons list from /api/addons:", err);
  }
}

function renderSidebarAddons() {
  if (!shellRefs || !shellRefs.addonNavGroup) return;
  const { addonNavGroup, navButtons, navLabels } = shellRefs;

  for (const [id] of Array.from(navButtons.entries())) {
    if (id.startsWith("addon/")) {
      navButtons.delete(id);
      navLabels.delete(id);
    }
  }
  clearEl(addonNavGroup);

  if (loadedAddons.length === 0) {
    addonNavGroup.style.display = "none";
    return;
  }

  addonNavGroup.style.display = "flex";
  const sectionLabel = h("div", { className: "nav-section-divider" }, getAddonsSectionLabel());
  shellRefs.addonSectionLabel = sectionLabel;
  addonNavGroup.appendChild(sectionLabel);

  const activeId = currentRouteId();
  for (const addon of loadedAddons) {
    const labelEl = h("span", null, getAddonTitle(addon));
    const active = activeId === addon.routeId;
    const btn = h(
      "button",
      {
        type: "button",
        className: `nav-item${active ? " active" : ""}`,
        "aria-current": active ? "page" : "false",
        onClick: () => navigate(addon.routeId),
      },
      icon(addon.icon || "tv", 17),
      labelEl,
    );
    navButtons.set(addon.routeId, btn);
    navLabels.set(addon.routeId, labelEl);
    addonNavGroup.appendChild(btn);
  }
}

function runActiveCleanup() {
  if (typeof activeCleanup === "function") {
    const fn = activeCleanup;
    activeCleanup = null;
    try {
      fn();
    } catch {
      // Never block navigation or logout if a view cleanup throws.
    }
  } else {
    activeCleanup = null;
  }
}

function currentRouteId() {
  const parsed = parseHashRoute(window.location.hash);
  if (parsed && (CORE_ROUTE_MAP.has(parsed) || addonRouteMap.has(parsed))) {
    return parsed;
  }
  const raw = window.location.hash.replace(/^#\/?/, "").trim().toLowerCase();
  const addonAlias = addonAliasMap.get(raw);
  if (addonAlias && addonRouteMap.has(addonAlias)) {
    return addonAlias;
  }
  return "overview";
}

function updateModeBadges() {
  if (!shellRefs) return;
  const { sidebarModePill, topbarModePill } = shellRefs;
  const pills = [sidebarModePill, topbarModePill];
  for (const pill of pills) {
    if (!pill) continue;
    if (currentWritesEnabled === null) {
      pill.style.display = "none";
      pill.className = "mode-pill";
      clearEl(pill);
      continue;
    }
    const writeOn = currentWritesEnabled === true;
    pill.style.display = "inline-flex";
    pill.className = `mode-pill ${writeOn ? "mode-pill-write" : "mode-pill-ro"}`;
    clearEl(pill);
    pill.appendChild(icon(writeOn ? "shield" : "eye", 13));
    pill.appendChild(h("span", null, t(writeOn ? "app.modeWriteEnabled" : "app.modeReadOnly")));
  }
}

async function refreshModeBadge() {
  if (!authenticated || !shellRefs) return;
  const seq = ++modeBadgeSeq;
  try {
    const data = await api.settingsCurrent();
    if (!authenticated || seq !== modeBadgeSeq) return;
    currentWritesEnabled = data && typeof data.writes_enabled === "boolean" ? data.writes_enabled : null;
  } catch {
    if (!authenticated || seq !== modeBadgeSeq) return;
    currentWritesEnabled = null;
  }
  updateModeBadges();
}

function showLogin(noticeKey = "") {
  runActiveCleanup();
  authenticated = false;
  shellRefs = null;
  currentWritesEnabled = null;
  loadedAddons = [];
  addonRouteMap.clear();
  addonAliasMap.clear();
  lastLoginNoticeKey = noticeKey;
  closeEventModal();
  renderLogin(appRoot, {
    notice: noticeKey ? t(noticeKey) : "",
    siteInfo,
    onSuccess: async () => {
      authenticated = true;
      lastLoginNoticeKey = "";
      mountShell();
      refreshModeBadge();
      await loadAddons();
      if (authenticated && shellRefs) {
        navigate(currentRouteId(), { replaceHash: true });
      }
    },
  });
}

setUnauthorizedHandler(() => {
  if (authenticated) {
    showLogin("app.sessionExpired");
  } else {
    showLogin("");
  }
});

async function handleLogout() {
  runActiveCleanup();
  try {
    await api.logout();
  } catch {
    // Clear UI state regardless of network error.
  }
  showLogin("");
}

function navigate(routeId, { replaceHash = false } = {}) {
  if (!authenticated || !shellRefs) return;
  const route = resolveRoute(routeId) || ROUTES[0];
  const resolvedId = route.routeId || route.id;
  const targetHash = hashForRoute(resolvedId, getLang());
  const titleText = route.labelKey ? t(route.labelKey) : getAddonTitle(route);

  if (replaceHash || window.location.hash !== targetHash) {
    window.history.replaceState(null, "", targetHash);
  }

  runActiveCleanup();
  closeEventModal();
  refreshModeBadge();
  shellRefs.shell.classList.remove("nav-open");
  shellRefs.menuBtn.setAttribute("aria-expanded", "false");
  shellRefs.pageTitle.textContent = titleText;

  for (const [id, btn] of shellRefs.navButtons.entries()) {
    const active = id === resolvedId;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-current", active ? "page" : "false");
  }

  const seq = ++renderSeq;
  const result = route.render(shellRefs.content, { navigate, siteInfo });
  if (typeof result === "function") {
    activeCleanup = result;
  } else if (result && typeof result.then === "function") {
    result
      .then((cleanup) => {
        if (typeof cleanup !== "function") return;
        if (seq === renderSeq && authenticated) {
          activeCleanup = cleanup;
        } else {
          try {
            cleanup();
          } catch {
            // Ignore stale cleanup errors.
          }
        }
      })
      .catch(() => {
        // View handles its own error rendering.
      });
  }

  window.scrollTo({ top: 0, behavior: "instant" });
}

function updateShellLocale() {
  if (!shellRefs) return;
  const route = resolveRoute(currentRouteId()) || ROUTES[0];
  shellRefs.navList.setAttribute("aria-label", t("app.navAria"));
  shellRefs.brandTitle.textContent = getBrandTitle();
  shellRefs.brandSub.textContent = getBrandSubtitle();
  shellRefs.menuBtn.setAttribute("aria-label", t("app.openMenu"));
  shellRefs.pageTitle.textContent = route.labelKey ? t(route.labelKey) : getAddonTitle(route);
  updateModeBadges();
  shellRefs.sidebarLogoutText.textContent = t("app.logout");
  shellRefs.topbarLogoutText.textContent = t("app.logout");
  shellRefs.topbarLogoutBtn.setAttribute("aria-label", t("app.logout"));

  for (const r of ROUTES) {
    const labelEl = shellRefs.navLabels.get(r.id);
    if (labelEl) labelEl.textContent = t(r.labelKey);
  }
  if (shellRefs.addonSectionLabel) {
    shellRefs.addonSectionLabel.textContent = getAddonsSectionLabel();
  }
  for (const addon of loadedAddons) {
    const labelEl = shellRefs.navLabels.get(addon.routeId);
    if (labelEl) labelEl.textContent = getAddonTitle(addon);
  }

  const newToggle = langToggleControl();
  if (shellRefs.langToggle.parentNode) {
    shellRefs.langToggle.parentNode.replaceChild(newToggle, shellRefs.langToggle);
  }
  shellRefs.langToggle = newToggle;
}

function mountShell() {
  clearEl(appRoot);

  const navButtons = new Map();
  const navLabels = new Map();
  const navList = h("nav", { className: "sidebar-nav", "aria-label": t("app.navAria") });

  for (const r of ROUTES) {
    const labelEl = h("span", null, t(r.labelKey));
    const btn = h(
      "button",
      {
        type: "button",
        className: "nav-item",
        onClick: () => navigate(r.id),
      },
      icon(r.iconName, 17),
      labelEl,
    );
    navButtons.set(r.id, btn);
    navLabels.set(r.id, labelEl);
    navList.appendChild(btn);
  }

  const addonNavGroup = h("div", {
    className: "sidebar-addon-group",
    style: { display: "none", flexDirection: "column", gap: "4px" },
  });
  navList.appendChild(addonNavGroup);

  const brandTitle = h("div", { className: "brand-title" }, getBrandTitle());
  const brandSub = h("div", { className: "brand-sub" }, getBrandSubtitle());
  const sidebarModePill = h("div", { className: "mode-pill", style: { display: "none" } });
  const sidebarLogoutText = h("span", null, t("app.logout"));

  const logoutBtn = h(
    "button",
    {
      type: "button",
      className: "btn btn-block",
      onClick: handleLogout,
    },
    icon("logout", 15),
    sidebarLogoutText,
  );

  const sidebar = h(
    "aside",
    { className: "sidebar", id: "sidebar" },
    h(
      "div",
      { className: "sidebar-header" },
      h("div", { className: "brand-mark" }, icon("shield", 20)),
      h("div", null, brandTitle, brandSub),
    ),
    navList,
    h(
      "div",
      { className: "sidebar-footer" },
      sidebarModePill,
      logoutBtn,
    ),
  );

  const backdrop = h("div", { className: "sidebar-backdrop" });
  const menuBtn = h(
    "button",
    {
      type: "button",
      className: "icon-btn mobile-menu-btn",
      "aria-label": t("app.openMenu"),
      "aria-expanded": "false",
      "aria-controls": "sidebar",
    },
    icon("menu", 18),
  );

  const pageTitle = h("h1", { className: "page-title" }, t("nav.overview"));
  const topbarModePill = h("span", { className: "mode-pill", style: { display: "none" } });
  const topbarLogoutText = h("span", null, t("app.logout"));
  const langToggle = langToggleControl();

  const topbarLogoutBtn = h(
    "button",
    {
      type: "button",
      className: "btn btn-sm btn-ghost",
      "aria-label": t("app.logout"),
      onClick: handleLogout,
    },
    icon("logout", 15),
    topbarLogoutText,
  );

  const topbar = h(
    "header",
    { className: "topbar" },
    h("div", { className: "topbar-left" }, menuBtn, pageTitle),
    h(
      "div",
      { className: "topbar-right" },
      langToggle,
      topbarModePill,
      topbarLogoutBtn,
    ),
  );

  const content = h("main", { className: "content", id: "main-content" });
  const mainArea = h("div", { className: "main-area" }, topbar, content);
  const shell = h("div", { className: "shell" }, sidebar, backdrop, mainArea);

  function toggleMenu(open) {
    shell.classList.toggle("nav-open", open);
    menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
  }

  menuBtn.addEventListener("click", () => toggleMenu(!shell.classList.contains("nav-open")));
  backdrop.addEventListener("click", () => toggleMenu(false));

  shellRefs = {
    shell,
    content,
    pageTitle,
    navList,
    navButtons,
    navLabels,
    addonNavGroup,
    addonSectionLabel: null,
    menuBtn,
    brandTitle,
    brandSub,
    sidebarModePill,
    topbarModePill,
    sidebarLogoutText,
    topbarLogoutText,
    topbarLogoutBtn,
    langToggle,
  };
  appRoot.appendChild(shell);
}

onLangChange(() => {
  syncDocumentMeta();
  if (!authenticated) {
    showLogin(lastLoginNoticeKey);
    return;
  }
  updateShellLocale();
  navigate(currentRouteId(), { replaceHash: true });
});

window.addEventListener("hashchange", () => {
  if (authenticated && shellRefs) {
    navigate(currentRouteId(), { replaceHash: true });
  }
});

async function bootstrap() {
  await fetchSiteInfo();
  try {
    await api.me();
    authenticated = true;
    mountShell();
    refreshModeBadge();
    await loadAddons();
    if (authenticated && shellRefs) {
      navigate(currentRouteId(), { replaceHash: true });
    }
  } catch {
    showLogin("");
  }
}

bootstrap();
