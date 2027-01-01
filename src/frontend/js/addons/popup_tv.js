/**
 * TV Popup add-on view (Phase 2D) — docs/reference/addons-profile.md.
 *
 * Strictly CSP-safe and XSS-safe: uses dom.js (h / textContent) only.
 * Zero innerHTML, zero external URLs, zero inline handlers.
 * Bilingual EN/ID via i18n.js + addons/popup_tv.{en,id}.js.
 */

import { api } from "../api.js";
import { clearEl, emptyBox, errorBox, h, loadingBox } from "../dom.js";
import { categoryLabel, getLang, t } from "../i18n.js";
import { icon } from "../icons.js";
import {
  hasAppearanceOverrides,
  mergeAppearance,
  openAddTargetWizard,
  renderTargetsOverviewCard,
  renderTargetSubpage,
  validateAppearance,
  validateTargetDraft,
} from "./popup_targets_ui.js";

const GROUP_ORDER = [
  "keluarga",
  "teman",
  "service",
  "tidak_dikenal",
  "pengawasan",
  "diabaikan",
];

const GROUP_DEFAULT_MODES = {
  keluarga: "once",
  teman: "once",
  service: "once",
  tidak_dikenal: "persist",
  pengawasan: "persist",
  diabaikan: "none",
};

const ANIMATIONS = ["slide_left", "slide_right", "fade_in", "none"];
const ALLOWED_PLACEHOLDERS = new Set(["name", "category", "time", "date", "site"]);
const HEX_COLOR_RE = /^#[0-9A-Fa-f]{6}$/;
const PLACEHOLDER_RE = /\{([^{}]*)\}/g;
const HEALTH_POLL_INTERVAL_MS = 15000;
const PAYLOAD_REFRESH_DEBOUNCE_MS = 280;

const POSITION_KEYS = [0, 1, 2, 3, 4];

function cloneJson(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function defaultConfigShape() {
  const groups = {};
  for (const key of GROUP_ORDER) {
    groups[key] = {
      enabled: key !== "diabaikan",
      mode: GROUP_DEFAULT_MODES[key] || "once",
      duration_s: GROUP_DEFAULT_MODES[key] === "once" ? 30 : 0,
      title_en: "",
      title_id: "",
      message_en: "",
      message_id: "",
    };
  }
  return {
    version: 2,
    updated_at: null,
    enabled: true,
    provider: { type: "pipup", base_url: "" },
    layout: {
      position: 0,
      opacity: 0.6,
      padding: 0,
      animation: "slide_left",
      cornerRadius: 12,
      width: 320,
      height: 180,
      duration_s: 30,
      titleSize: 11,
      messageSize: 11,
      titleColor: "",
      messageColor: "",
      backgroundColor: "",
      dismiss_screensaver: true,
    },
    groups,
    targets: [],
  };
}

function normalizeTarget(item) {
  const src = item && typeof item === "object" ? item : {};
  const candidates = Array.isArray(src.candidates)
    ? src.candidates
        .filter((c) => c && typeof c === "object")
        .map((c) => ({
          url: typeof c.url === "string" ? c.url : "",
          media_base: typeof c.media_base === "string" ? c.media_base : "",
        }))
    : [];
  const timeoutRaw = Number(src.timeout_s);
  const adbRaw = typeof src.adb_serial === "string" ? src.adb_serial.trim() : "";
  return {
    id: typeof src.id === "string" ? src.id.trim() : "",
    name: typeof src.name === "string" ? src.name : "",
    kind: "pipup",
    enabled: src.enabled !== undefined ? Boolean(src.enabled) : true,
    candidates,
    timeout_s: Number.isFinite(timeoutRaw) && timeoutRaw > 0 ? timeoutRaw : 1.5,
    allow_dreaming: Boolean(src.allow_dreaming),
    wake_when_off: Boolean(src.wake_when_off),
    adb_serial: adbRaw || null,
    appearance: src.appearance && typeof src.appearance === "object" ? cloneJson(src.appearance) : null,
  };
}

function normalizeConfig(raw, defaults) {
  const base = defaults ? cloneJson(defaults) : defaultConfigShape();
  if (!raw || typeof raw !== "object") return base;

  base.version = Number(raw.version) || 2;
  base.updated_at = raw.updated_at || null;
  base.enabled = raw.enabled !== undefined ? Boolean(raw.enabled) : base.enabled;

  if (raw.provider && typeof raw.provider === "object") {
    base.provider = {
      type: raw.provider.type || "pipup",
      base_url: typeof raw.provider.base_url === "string" ? raw.provider.base_url : base.provider.base_url,
    };
  }

  if (raw.layout && typeof raw.layout === "object") {
    base.layout = {
      ...base.layout,
      ...raw.layout,
    };
  }

  if (raw.groups && typeof raw.groups === "object") {
    const nextGroups = {};
    for (const key of GROUP_ORDER) {
      const defG = base.groups[key] || {
        enabled: true,
        mode: GROUP_DEFAULT_MODES[key] || "once",
        duration_s: 0,
        title_en: "",
        title_id: "",
        message_en: "",
        message_id: "",
      };
      const srcG = raw.groups[key] && typeof raw.groups[key] === "object" ? raw.groups[key] : {};
      const mode = srcG.mode || defG.mode || GROUP_DEFAULT_MODES[key] || "once";
      nextGroups[key] = {
        enabled: srcG.enabled !== undefined ? Boolean(srcG.enabled) : Boolean(defG.enabled),
        mode,
        duration_s: mode === "once" ? Number(srcG.duration_s ?? defG.duration_s ?? 0) : 0,
        title_en: typeof srcG.title_en === "string" ? srcG.title_en : String(defG.title_en || ""),
        title_id: typeof srcG.title_id === "string" ? srcG.title_id : String(defG.title_id || ""),
        message_en: typeof srcG.message_en === "string" ? srcG.message_en : String(defG.message_en || ""),
        message_id: typeof srcG.message_id === "string" ? srcG.message_id : String(defG.message_id || ""),
      };
    }
    base.groups = nextGroups;
  }

  if (Array.isArray(raw.targets) && raw.targets.length > 0) {
    base.targets = raw.targets.map(normalizeTarget);
  } else if (Array.isArray(base.targets) && base.targets.length > 0) {
    base.targets = base.targets.map(normalizeTarget);
  } else if (base.provider && base.provider.base_url) {
    base.targets = [
      normalizeTarget({
        id: "default",
        name: "Default",
        kind: "pipup",
        enabled: true,
        candidates: [{ url: base.provider.base_url, media_base: base.provider.base_url }],
        timeout_s: 2.0,
        allow_dreaming: true,
        wake_when_off: false,
        adb_serial: null,
        appearance: null,
      }),
    ];
  } else {
    base.targets = [];
  }

  return base;
}

function stableStringify(val) {
  if (val === null || typeof val !== "object") return JSON.stringify(val);
  if (Array.isArray(val)) return `[${val.map(stableStringify).join(",")}]`;
  const keys = Object.keys(val).filter((k) => k !== "updated_at").sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${stableStringify(val[k])}`).join(",")}}`;
}

function isValidBaseUrl(raw) {
  const value = String(raw || "").trim();
  if (!value) return false;
  if (value.includes("?") || value.includes("#")) return false;
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    return false;
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
  if (!parsed.hostname) return false;
  if (parsed.username || parsed.password) return false;
  const afterScheme = value.slice(parsed.protocol.length + 2);
  if (afterScheme.includes("/") || afterScheme.includes("\\")) return false;
  if (parsed.pathname && parsed.pathname !== "/") return false;
  return true;
}

function findUnknownPlaceholders(text) {
  const bad = [];
  const src = String(text || "");
  PLACEHOLDER_RE.lastIndex = 0;
  let match = PLACEHOLDER_RE.exec(src);
  while (match !== null) {
    const token = match[1].trim();
    if (!ALLOWED_PLACEHOLDERS.has(token)) {
      bad.push(`{${token}}`);
    }
    match = PLACEHOLDER_RE.exec(src);
  }
  return bad;
}

function validateConfig(cfg) {
  const errors = {};

  if (!isValidBaseUrl(cfg.provider && cfg.provider.base_url)) {
    errors["provider.base_url"] = t("addon.popup_tv.errUrl");
  }

  const l = cfg.layout || {};
  const checkInt = (field, val, min, max) => {
    const num = Number(val);
    if (!Number.isFinite(num) || !Number.isInteger(num) || num < min || num > max) {
      errors[field] = t("addon.popup_tv.errIntRange", { min, max });
    }
  };
  const checkNum = (field, val, min, max) => {
    const num = Number(val);
    if (!Number.isFinite(num) || num < min || num > max) {
      errors[field] = t("addon.popup_tv.errRange", { min, max });
    }
  };
  const checkColor = (field, val) => {
    const s = String(val || "").trim();
    if (s !== "" && !HEX_COLOR_RE.test(s)) {
      errors[field] = t("addon.popup_tv.errColor");
    }
  };

  checkInt("layout.position", l.position, 0, 4);
  checkNum("layout.opacity", l.opacity, 0.1, 1.0);
  checkInt("layout.padding", l.padding, 0, 64);
  checkInt("layout.cornerRadius", l.cornerRadius, 0, 40);
  checkInt("layout.width", l.width, 160, 960);
  checkInt("layout.height", l.height, 90, 540);
  checkInt("layout.duration_s", l.duration_s, 0, 600);
  checkInt("layout.titleSize", l.titleSize, 6, 48);
  checkInt("layout.messageSize", l.messageSize, 0, 36);
  checkColor("layout.titleColor", l.titleColor);
  checkColor("layout.messageColor", l.messageColor);
  checkColor("layout.backgroundColor", l.backgroundColor);

  if (!ANIMATIONS.includes(l.animation)) {
    errors["layout.animation"] = t("addon.popup_tv.errAnimation");
  }

  const groups = cfg.groups || {};
  for (const key of GROUP_ORDER) {
    const g = groups[key];
    if (!g) continue;
    if (g.mode === "once") {
      checkInt(`groups.${key}.duration_s`, g.duration_s, 0, 600);
    }
    for (const field of ["title_en", "title_id", "message_en", "message_id"]) {
      const val = String(g[field] || "");
      const fullKey = `groups.${key}.${field}`;
      if (val.length > 200) {
        errors[fullKey] = t("addon.popup_tv.errMaxLen", { max: 200 });
        continue;
      }
      const badTokens = findUnknownPlaceholders(val);
      if (badTokens.length > 0) {
        errors[fullKey] = t("addon.popup_tv.errPlaceholder", { tokens: badTokens.join(", ") });
      }
    }
  }

  const targets = Array.isArray(cfg.targets) ? cfg.targets : [];
  const existingIds = targets.map((item) => String((item && item.id) || "").trim());
  targets.forEach((item, idx) => {
    const check = validateTargetDraft(item, existingIds, { excludeId: null, checkId: false });
    for (const [k, msg] of Object.entries(check.fieldErrors)) {
      errors[`targets[${idx}].${k}`] = msg;
    }
    if (item && item.appearance !== null && item.appearance !== undefined) {
      const appErrors = validateAppearance(item.appearance, GROUP_ORDER, GROUP_DEFAULT_MODES);
      for (const [k, msg] of Object.entries(appErrors)) {
        errors[`targets[${idx}].${k}`] = msg;
      }
    }
  });
  const seenIds = new Set();
  targets.forEach((item, idx) => {
    const tid = String((item && item.id) || "").trim();
    if (!tid) {
      errors[`targets[${idx}].id`] = t("addon.popup_tv.targetErrIdFormat");
    } else if (seenIds.has(tid)) {
      errors[`targets[${idx}].id`] = t("addon.popup_tv.targetErrIdDuplicate");
    } else {
      seenIds.add(tid);
    }
  });

  return errors;
}

function interpolatePreview(template, vars) {
  return String(template || "").replace(/\{(\w+)\}/g, (match, name) =>
    Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match,
  );
}

function currentPreviewTimeVars() {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return {
    time: `${pad(now.getHours())}:${pad(now.getMinutes())}`,
    date: `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`,
  };
}

function sanitizeAppearance(appearance) {
  if (!appearance || typeof appearance !== "object") return null;
  const out = {};
  if (appearance.layout && typeof appearance.layout === "object") {
    const layoutOut = {};
    for (const [key, val] of Object.entries(appearance.layout)) {
      if (val === undefined) continue;
      if (key === "opacity") {
        const num = Number(val);
        layoutOut[key] = Number.isFinite(num) ? Math.round(num * 100) / 100 : val;
      } else if (key === "animation") {
        layoutOut[key] = String(val);
      } else if (key === "dismiss_screensaver") {
        layoutOut[key] = Boolean(val);
      } else if (key === "titleColor" || key === "messageColor" || key === "backgroundColor") {
        layoutOut[key] = String(val || "").trim();
      } else {
        layoutOut[key] = val === "" ? "" : Number(val);
      }
    }
    if (Object.keys(layoutOut).length > 0) {
      out.layout = layoutOut;
    }
  }
  if (appearance.groups && typeof appearance.groups === "object") {
    const groupsOut = {};
    for (const gKey of GROUP_ORDER) {
      const g = appearance.groups[gKey];
      if (!g || typeof g !== "object") continue;
      const gOut = {};
      if (g.enabled !== undefined) gOut.enabled = Boolean(g.enabled);
      if (g.mode !== undefined) gOut.mode = String(g.mode);
      if (g.duration_s !== undefined) {
        const mode = g.mode || GROUP_DEFAULT_MODES[gKey] || "once";
        gOut.duration_s = mode === "once" ? (g.duration_s === "" ? "" : Number(g.duration_s)) : 0;
      }
      for (const field of ["title_en", "title_id", "message_en", "message_id"]) {
        if (g[field] !== undefined) gOut[field] = String(g[field] || "");
      }
      if (Object.keys(gOut).length > 0) {
        groupsOut[gKey] = gOut;
      }
    }
    if (Object.keys(groupsOut).length > 0) {
      out.groups = groupsOut;
    }
  }
  return out;
}

function buildPayloadConfig(draft) {
  const clean = cloneJson(draft);
  clean.version = 2;
  clean.provider = {
    type: "pipup",
    base_url: String((clean.provider && clean.provider.base_url) || "").trim(),
  };
  clean.layout = {
    position: Number(clean.layout.position),
    opacity: Math.round(Number(clean.layout.opacity) * 100) / 100,
    padding: Number(clean.layout.padding),
    animation: String(clean.layout.animation),
    cornerRadius: Number(clean.layout.cornerRadius),
    width: Number(clean.layout.width),
    height: Number(clean.layout.height),
    duration_s: Number(clean.layout.duration_s),
    titleSize: Number(clean.layout.titleSize),
    messageSize: Number(clean.layout.messageSize),
    titleColor: String(clean.layout.titleColor || "").trim(),
    messageColor: String(clean.layout.messageColor || "").trim(),
    backgroundColor: String(clean.layout.backgroundColor || "").trim(),
    dismiss_screensaver: Boolean(clean.layout.dismiss_screensaver),
  };
  for (const key of GROUP_ORDER) {
    const g = clean.groups[key];
    if (!g) continue;
    const mode = g.mode || GROUP_DEFAULT_MODES[key] || "once";
    clean.groups[key] = {
      enabled: Boolean(g.enabled),
      mode,
      duration_s: mode === "once" ? Number(g.duration_s) : 0,
      title_en: String(g.title_en || ""),
      title_id: String(g.title_id || ""),
      message_en: String(g.message_en || ""),
      message_id: String(g.message_id || ""),
    };
  }
  if (Array.isArray(clean.targets)) {
    clean.targets = clean.targets.map((item) => {
      const normalized = normalizeTarget(item);
      normalized.candidates = normalized.candidates.map((c) => ({
        url: String(c.url || "").trim(),
        media_base: String(c.media_base || "").trim(),
      }));
      normalized.name = String(normalized.name || "").trim();
      normalized.timeout_s = Number(normalized.timeout_s);
      normalized.appearance = sanitizeAppearance(normalized.appearance);
      return normalized;
    });
  }
  return clean;
}

function createToastManager(wrap) {
  let timer = null;
  function clear() {
    if (timer) {
      window.clearTimeout(timer);
      timer = null;
    }
    clearEl(wrap);
  }
  function show(message, tone = "ok", rawDetail = "") {
    clear();
    const cls = tone === "error" ? "p2b-toast-error" : tone === "warn" ? "p2b-toast-warn" : "p2b-toast-ok";
    const closeBtn = h(
      "button",
      {
        type: "button",
        className: "icon-btn p2b-toast-close",
        "aria-label": t("addon.popup_tv.dismissToast"),
        onClick: clear,
      },
      icon("close", 14),
    );
    const body = h(
      "div",
      { className: "p2b-toast-body" },
      h("span", { className: "p2b-toast-msg" }, message),
      rawDetail ? h("span", { className: "p2b-toast-raw mono" }, rawDetail) : null,
    );
    wrap.appendChild(
      h("div", { className: `p2b-toast ${cls}`, role: tone === "error" ? "alert" : "status" }, body, closeBtn),
    );
    if (tone !== "error") {
      timer = window.setTimeout(clear, 5000);
    }
  }
  return { show, clear };
}

function openConfirmModal({
  onConfirm,
  onClose,
  titleKey = "addon.popup_tv.confirmTitle",
  bodyKey = "addon.popup_tv.confirmBody",
  titleText = null,
  bodyText = null,
  confirmKey = "addon.popup_tv.confirmSaveBtn",
  loadingKey = "addon.popup_tv.saving",
}) {
  const modalRoot = document.getElementById("modal-root") || document.body;
  clearEl(modalRoot);

  const errorEl = h("div", { className: "alert alert-danger", role: "alert", style: { display: "none" } });
  const confirmBtn = h(
    "button",
    { type: "button", className: "btn btn-primary" },
    t(confirmKey),
  );
  const cancelBtn = h(
    "button",
    { type: "button", className: "btn" },
    t("addon.popup_tv.cancel"),
  );

  let closed = false;
  function close() {
    if (closed) return;
    closed = true;
    document.removeEventListener("keydown", onKeyDown);
    clearEl(modalRoot);
    if (onClose) onClose();
  }

  function onKeyDown(e) {
    if (e.key === "Escape") close();
  }
  document.addEventListener("keydown", onKeyDown);

  cancelBtn.addEventListener("click", close);

  confirmBtn.addEventListener("click", async () => {
    confirmBtn.disabled = true;
    cancelBtn.disabled = true;
    confirmBtn.textContent = t(loadingKey);
    errorEl.style.display = "none";
    try {
      const ok = await onConfirm((msg) => {
        errorEl.textContent = msg;
        errorEl.style.display = "flex";
      });
      if (ok) {
        close();
      }
    } finally {
      confirmBtn.disabled = false;
      cancelBtn.disabled = false;
      confirmBtn.textContent = t(confirmKey);
    }
  });

  const backdrop = h("div", {
    className: "modal-backdrop",
    onClick: (e) => {
      if (e.target === backdrop) close();
    },
  });

  const dialog = h(
    "div",
    {
      className: "modal p2b-modal",
      role: "dialog",
      "aria-modal": "true",
      "aria-labelledby": "popup-tv-confirm-title",
    },
    h(
      "div",
      { className: "modal-header" },
      h("h2", { id: "popup-tv-confirm-title", className: "modal-title" }, titleText || t(titleKey)),
      h(
        "button",
        {
          type: "button",
          className: "icon-btn",
          "aria-label": t("addon.popup_tv.confirmCloseAria"),
          onClick: close,
        },
        icon("close", 16),
      ),
    ),
    h(
      "div",
      { className: "modal-body stack" },
      errorEl,
      h("p", { style: { margin: 0, lineHeight: "1.55" } }, bodyText || t(bodyKey)),
    ),
    h("div", { className: "p2b-modal-footer" }, cancelBtn, confirmBtn),
  );

  backdrop.appendChild(dialog);
  modalRoot.appendChild(backdrop);
  confirmBtn.focus();

  return close;
}

export async function renderAddon(container, ctx = {}) {
  let disposed = false;
  let closeModal = null;

  clearEl(container);
  container.appendChild(loadingBox(t("addon.popup_tv.loading")));

  const state = {
    writable: false,
    savedConfig: null,
    defaults: null,
    draft: null,
    groupMeta: [],
    errors: {},
    previewTargetId: null,
    previewGroup: "teman",
    previewName: "Budi",
    previewLang: getLang(),
    payloadOpen: false,
    payloadLoading: false,
    payloadResult: null,
    payloadError: "",
    testSending: false,
    auditEntries: [],
    auditLoading: true,
    auditError: "",
    health: null,
    healthLoading: true,
    healthError: "",
    selectedTargetId: null,
    selectedTargetTab: "info",
    targetHealthById: {},
    targetHealthLoadingById: {},
    probeByTargetId: {},
    siteName: (ctx && ctx.siteInfo && ctx.siteInfo.name) || t("app.brandTitle"),
  };

  let healthTimer = null;
  let healthInFlight = false;
  let payloadDebounceTimer = null;
  let payloadPendingRefetch = false;

  function stopPayloadDebounce() {
    if (payloadDebounceTimer !== null) {
      window.clearTimeout(payloadDebounceTimer);
      payloadDebounceTimer = null;
    }
  }

  function schedulePayloadRefresh() {
    if (disposed || !state.payloadOpen || !state.payloadResult || !state.draft) return;
    stopPayloadDebounce();
    payloadDebounceTimer = window.setTimeout(() => {
      payloadDebounceTimer = null;
      if (disposed || !state.payloadOpen || !state.payloadResult) return;
      if (state.payloadLoading) {
        payloadPendingRefetch = true;
        return;
      }
      fetchPayloadPreview();
    }, PAYLOAD_REFRESH_DEBOUNCE_MS);
  }

  function stopHealthPolling() {
    if (healthTimer !== null) {
      window.clearInterval(healthTimer);
      healthTimer = null;
    }
  }

  async function loadHealth(force = false) {
    if (disposed || healthInFlight) return;
    healthInFlight = true;
    state.healthLoading = true;
    renderHealthSection();
    try {
      const data = await api.addonPopupHealth({ fresh: force === true });
      if (disposed) return;
      state.health = data || null;
      state.healthError = "";
    } catch (err) {
      if (err && err.status === 401) return;
      if (disposed) return;
      state.health = null;
      state.healthError = (err && err.message) || "";
    } finally {
      healthInFlight = false;
      if (!disposed) {
        state.healthLoading = false;
        renderHealthSection();
      }
    }
  }

  async function loadTargetHealth(targetId, force = false) {
    if (disposed || !targetId) return;
    if (state.targetHealthLoadingById[targetId]) return;
    state.targetHealthLoadingById[targetId] = true;
    renderTargetsOverviewMount();
    if (state.selectedTargetId === targetId) renderPage();
    try {
      const data = await api.addonPopupHealth({ fresh: force === true, target: targetId });
      if (disposed) return;
      state.targetHealthById[targetId] = data || null;
    } catch (err) {
      if (err && err.status === 401) return;
      if (disposed) return;
      state.targetHealthById[targetId] = { error: (err && err.message) || "error" };
    } finally {
      state.targetHealthLoadingById[targetId] = false;
      if (!disposed) {
        renderTargetsOverviewMount();
        if (state.selectedTargetId === targetId) renderPage();
      }
    }
  }

  async function loadAllTargetsHealth(force = false) {
    if (disposed || !state.draft || !Array.isArray(state.draft.targets)) return;
    const savedIds = new Set(
      ((state.savedConfig && Array.isArray(state.savedConfig.targets) ? state.savedConfig.targets : [])).map((x) => x.id),
    );
    const jobs = state.draft.targets
      .filter((item) => item && item.id && savedIds.has(item.id))
      .map((item) => loadTargetHealth(item.id, force));
    await Promise.allSettled(jobs);
  }

  function isTargetSaved(targetId) {
    if (!state.savedConfig || !Array.isArray(state.savedConfig.targets)) return false;
    return state.savedConfig.targets.some((item) => item && item.id === targetId);
  }

  async function probeSavedTarget(targetId) {
    if (disposed || !targetId) return;
    state.probeByTargetId[targetId] = { loading: true, error: "", result: null };
    if (state.selectedTargetId === targetId) renderPage();
    try {
      const target = (state.draft.targets || []).find((x) => x && x.id === targetId);
      const useSaved = isTargetSaved(targetId);
      const payload = useSaved
        ? { target_id: targetId }
        : {
            candidates: (target && Array.isArray(target.candidates) ? target.candidates : []).map((c) => ({
              url: String(c.url || "").trim(),
              media_base: String(c.media_base || "").trim(),
            })),
            ...(target && target.adb_serial ? { adb_serial: String(target.adb_serial).trim() } : {}),
          };
      const res = await api.addonPopupTargetProbe(payload);
      if (disposed) return;
      state.probeByTargetId[targetId] = { loading: false, error: "", result: res || null };
    } catch (err) {
      if (err && err.status === 401) return;
      if (disposed) return;
      state.probeByTargetId[targetId] = { loading: false, error: (err && err.message) || "", result: null };
    } finally {
      if (!disposed && state.selectedTargetId === targetId) {
        renderPage();
      }
    }
  }

  function startHealthPolling() {
    stopHealthPolling();
    if (disposed || document.hidden) return;
    loadHealth();
    loadAllTargetsHealth(false);
    healthTimer = window.setInterval(() => {
      if (!disposed && !document.hidden) {
        loadHealth();
        loadAllTargetsHealth(false);
      }
    }, HEALTH_POLL_INTERVAL_MS);
  }

  function onVisibilityChange() {
    if (disposed) return;
    if (document.hidden) {
      stopHealthPolling();
    } else {
      startHealthPolling();
    }
  }

  document.addEventListener("visibilitychange", onVisibilityChange);

  async function loadInitial() {
    clearEl(container);
    container.appendChild(loadingBox(t("addon.popup_tv.loading")));
    try {
      const data = await api.addonPopupConfig();
      if (disposed) return;
      state.writable = Boolean(data && data.writable);
      state.defaults = data && data.defaults ? cloneJson(data.defaults) : defaultConfigShape();
      state.savedConfig = normalizeConfig(data && data.config, state.defaults);
      state.draft = cloneJson(state.savedConfig);
      state.groupMeta = Array.isArray(data && data.groups) ? data.groups : [];
      state.errors = {};
      if (!state.draft.groups[state.previewGroup]) {
        state.previewGroup = GROUP_ORDER[0];
      }
      renderPage();
      startHealthPolling();
      loadAudit();
    } catch (err) {
      if (disposed) return;
      clearEl(container);
      container.appendChild(
        errorBox(t("addon.popup_tv.loadFailed", { message: err.message || "" }), loadInitial),
      );
    }
  }

  async function loadAudit() {
    state.auditLoading = true;
    state.auditError = "";
    renderAuditSection();
    try {
      const res = await api.addonPopupAudit(20);
      if (disposed) return;
      const list = Array.isArray(res)
        ? res
        : Array.isArray(res && res.items)
          ? res.items
          : Array.isArray(res && res.entries)
            ? res.entries
            : [];
      state.auditEntries = list.slice(0, 20);
    } catch (err) {
      if (disposed) return;
      state.auditError = err.message || "";
    } finally {
      if (!disposed) {
        state.auditLoading = false;
        renderAuditSection();
      }
    }
  }

  // Mutable DOM refs for live updates without full page re-renders
  const refs = {
    toastWrap: null,
    toast: null,
    dirtyBadge: null,
    saveBtn: null,
    discardBtn: null,
    resetBtn: null,
    errorSummary: null,
    previewStage: null,
    previewOverlay: null,
    previewMedia: null,
    previewMediaLabel: null,
    previewHeader: null,
    previewTitle: null,
    previewMsg: null,
    previewDisabledTag: null,
    previewMeta: null,
    previewSizeReadout: null,
    previewTargetBadge: null,
    previewOverrideBadge: null,
    payloadPanel: null,
    payloadToggleBtn: null,
    payloadBody: null,
    payloadHint: null,
    payloadPre: null,
    payloadNotes: null,
    payloadErrorEl: null,
    payloadFetchBtn: null,
    testBtn: null,
    healthBody: null,
    healthRefreshBtn: null,
    targetsMount: null,
    auditBody: null,
    fieldErrors: new Map(),
    swatches: new Map(),
    opacityReadout: null,
    groupInputs: new Map(),
  };

  function isDirty() {
    if (!state.savedConfig || !state.draft) return false;
    return stableStringify(state.savedConfig) !== stableStringify(state.draft);
  }

  function updateFieldErrorDisplay() {
    const count = Object.keys(state.errors).length;
    if (refs.errorSummary) {
      if (count > 0) {
        refs.errorSummary.textContent = t("addon.popup_tv.validationSummary", { count });
        refs.errorSummary.style.display = "flex";
      } else {
        refs.errorSummary.style.display = "none";
      }
    }
    for (const [field, el] of refs.fieldErrors.entries()) {
      const msg = state.errors[field];
      if (msg) {
        el.textContent = msg;
        el.style.display = "block";
      } else {
        el.textContent = "";
        el.style.display = "none";
      }
    }
  }

  function updateDirtyControls() {
    const dirty = isDirty();
    if (refs.dirtyBadge) {
      refs.dirtyBadge.className = `badge ${dirty ? "badge-warn" : "badge-ok"}`;
      refs.dirtyBadge.textContent = t(dirty ? "addon.popup_tv.dirtyBadge" : "addon.popup_tv.savedBadge");
    }
    if (refs.discardBtn) {
      refs.discardBtn.disabled = !state.writable || !dirty;
    }
    if (refs.payloadHint) {
      refs.payloadHint.style.display = dirty ? "flex" : "none";
    }
  }

  function updateSwatch(field, val) {
    const sw = refs.swatches.get(field);
    if (!sw) return;
    const s = String(val || "").trim();
    if (HEX_COLOR_RE.test(s)) {
      sw.style.backgroundColor = s;
      sw.classList.remove("addon-swatch-empty");
    } else {
      sw.style.backgroundColor = "transparent";
      sw.classList.add("addon-swatch-empty");
    }
  }

  function resolveActivePreviewTarget() {
    const targets = state.draft && Array.isArray(state.draft.targets) ? state.draft.targets : [];
    if (!targets.length) return null;
    if (state.selectedTargetId) {
      const sub = targets.find((x) => x && x.id === state.selectedTargetId);
      if (sub) return sub;
    }
    if (state.previewTargetId) {
      const sel = targets.find((x) => x && x.id === state.previewTargetId);
      if (sel) return sel;
    }
    return targets.find((x) => x && x.enabled) || targets[0] || null;
  }

  function updateLivePreview() {
    if (!refs.previewOverlay || !state.draft) return;
    const activeTarget = resolveActivePreviewTarget();
    const cfg = mergeAppearance(state.draft, activeTarget);
    const layout = cfg.layout || {};
    const groupKey = state.previewGroup;
    const g = (cfg.groups && cfg.groups[groupKey]) || { mode: "once", enabled: true };
    const mode = g.mode || GROUP_DEFAULT_MODES[groupKey] || "once";

    if (refs.previewTargetBadge) {
      const tName = activeTarget ? (activeTarget.name || activeTarget.id) : "";
      refs.previewTargetBadge.textContent = tName
        ? t("addon.popup_tv.previewTargetBadge", { name: tName })
        : "";
      refs.previewTargetBadge.style.display = tName ? "inline-flex" : "none";
    }
    if (refs.previewOverrideBadge) {
      const overridden = hasAppearanceOverrides(activeTarget);
      refs.previewOverrideBadge.className = `badge ${overridden ? "badge-info" : "badge-neutral"}`;
      refs.previewOverrideBadge.textContent = t(
        overridden ? "addon.popup_tv.previewTargetOverrideActive" : "addon.popup_tv.previewTargetInherited",
      );
      refs.previewOverrideBadge.style.display = activeTarget ? "inline-flex" : "none";
    }

    const pos = Math.max(0, Math.min(4, Math.round(Number(layout.position) || 0)));
    const opacity = Math.max(0.1, Math.min(1.0, Number(layout.opacity) || 0.6));
    const widthPx = Math.max(160, Math.min(960, Number(layout.width) || 320));
    const heightPx = Math.max(90, Math.min(540, Number(layout.height) || 180));
    const radiusPx = Math.max(0, Math.min(40, Number(layout.cornerRadius) || 0));
    const paddingPx = Math.max(0, Math.min(64, Number(layout.padding) || 0));
    const titleSize = Math.max(6, Math.min(48, Number(layout.titleSize) || 11));
    const msgSize = Math.max(0, Math.min(36, Number(layout.messageSize) || 11));

    const bgColor = HEX_COLOR_RE.test(String(layout.backgroundColor || "").trim())
      ? String(layout.backgroundColor).trim()
      : "#0f172a";
    const titleColor = HEX_COLOR_RE.test(String(layout.titleColor || "").trim())
      ? String(layout.titleColor).trim()
      : "#f8fafc";
    const msgColor = HEX_COLOR_RE.test(String(layout.messageColor || "").trim())
      ? String(layout.messageColor).trim()
      : "#cbd5e1";

    // Scale relative to a 1280x720 virtual TV screen
    const wPct = Math.max(16, Math.min(72, (widthPx / 1280) * 100));
    const scaledPad = Math.max(6, Math.min(28, Math.round(paddingPx * 0.45) + 8));
    const scaledRadius = Math.max(0, Math.min(24, Math.round(radiusPx * 0.65)));
    const scaledTitle = Math.max(10, Math.min(26, Math.round(titleSize * 0.95)));
    const scaledMsg = Math.max(0, Math.min(20, Math.round(msgSize * 0.85)));

    const ov = refs.previewOverlay;
    ov.className = `addon-tv-overlay addon-pos-${pos}`;
    ov.style.width = `calc(${wPct.toFixed(1)}% + ${scaledPad * 2}px)`;
    ov.style.height = "auto";
    ov.style.opacity = String(opacity);
    ov.style.borderRadius = `${scaledRadius}px`;
    ov.style.padding = `${scaledPad}px`;
    ov.style.backgroundColor = bgColor;

    if (refs.previewMedia) {
      refs.previewMedia.style.aspectRatio = `${widthPx} / ${heightPx}`;
    }
    if (refs.previewMediaLabel) {
      refs.previewMediaLabel.textContent = `media.web ${widthPx}×${heightPx}`;
    }

    const tvTime = currentPreviewTimeVars();
    const vars = {
      name: state.previewName || t("addon.popup_tv.previewNamePlaceholder"),
      category: categoryLabel(groupKey),
      time: tvTime.time,
      date: tvTime.date,
      site: state.siteName,
    };

    const lang = state.previewLang === "id" ? "id" : "en";
    const rawTitle = lang === "id" ? (g.title_id || g.title_en) : (g.title_en || g.title_id);
    const rawMsg = lang === "id" ? (g.message_id || g.message_en) : (g.message_en || g.message_id);

    const renderedTitle = interpolatePreview(rawTitle || t("addon.popup_tv.previewDefaultTitle"), vars);
    const renderedMsg = interpolatePreview(rawMsg || "", vars);

    refs.previewTitle.textContent = renderedTitle;
    refs.previewTitle.style.color = titleColor;
    refs.previewTitle.style.fontSize = `${scaledTitle}px`;

    if (msgSize > 0 && renderedMsg) {
      refs.previewMsg.textContent = renderedMsg;
      refs.previewMsg.style.color = msgColor;
      refs.previewMsg.style.fontSize = `${scaledMsg}px`;
      refs.previewMsg.style.display = "block";
    } else {
      refs.previewMsg.textContent = "";
      refs.previewMsg.style.display = "none";
    }

    let disabledReason = "";
    if (!cfg.enabled) {
      disabledReason = t("addon.popup_tv.disabledOverlay");
    } else if (mode === "none") {
      disabledReason = t("addon.popup_tv.groupModeNoneOverlay");
    } else if (!g.enabled) {
      disabledReason = t("addon.popup_tv.groupDisabledOverlay", { group: groupKey });
    }

    if (disabledReason) {
      ov.classList.add("is-muted");
      refs.previewDisabledTag.textContent = disabledReason;
      refs.previewDisabledTag.style.display = "inline-flex";
    } else {
      refs.previewDisabledTag.style.display = "none";
    }

    refs.previewSizeReadout.textContent = t("addon.popup_tv.previewSizeReadout", {
      w: widthPx,
      h: heightPx,
      opacity: opacity.toFixed(2),
      radius: radiusPx,
    });

    const posLabel = t(`addon.popup_tv.pos${pos}`);
    const animLabel = t(`addon.popup_tv.anim_${layout.animation || "none"}`);
    let durLabel = `${Number(g.duration_s || layout.duration_s || 0)}s`;
    if (mode === "persist") durLabel = t("addon.popup_tv.previewMetaPersist");
    if (mode === "none") durLabel = t("addon.popup_tv.previewMetaNone");

    clearEl(refs.previewMeta);
    refs.previewMeta.appendChild(h("span", { className: "chip" }, t("addon.popup_tv.previewMetaPos", { pos: posLabel })));
    refs.previewMeta.appendChild(h("span", { className: "chip" }, t("addon.popup_tv.previewMetaAnim", { anim: animLabel })));
    refs.previewMeta.appendChild(h("span", { className: "chip" }, t("addon.popup_tv.previewMetaDur", { dur: durLabel })));
  }

  function renderPayloadContent() {
    if (!refs.payloadPanel) return;
    refs.payloadPanel.style.display = state.payloadOpen ? "flex" : "none";
    refs.payloadToggleBtn.textContent = t(
      state.payloadOpen ? "addon.popup_tv.payloadToggleHide" : "addon.popup_tv.payloadToggleShow",
    );
    refs.payloadFetchBtn.disabled = state.payloadLoading;
    refs.payloadFetchBtn.textContent = t(
      state.payloadLoading ? "addon.popup_tv.payloadFetching" : "addon.popup_tv.payloadFetch",
    );
    if (state.payloadError) {
      refs.payloadErrorEl.textContent = t("addon.popup_tv.payloadFailed", { message: state.payloadError });
      refs.payloadErrorEl.style.display = "flex";
    } else {
      refs.payloadErrorEl.style.display = "none";
    }
    if (!state.payloadResult) {
      refs.payloadPre.textContent = t("addon.popup_tv.payloadEmpty");
      clearEl(refs.payloadNotes);
      return;
    }
    if (state.payloadResult.payload === null || state.payloadResult.payload === undefined) {
      refs.payloadPre.textContent = t("addon.popup_tv.payloadDisabledNote");
    } else {
      refs.payloadPre.textContent = JSON.stringify(state.payloadResult.payload, null, 2);
    }
    clearEl(refs.payloadNotes);
    const notes = Array.isArray(state.payloadResult.notes) ? state.payloadResult.notes : [];
    if (notes.length > 0) {
      refs.payloadNotes.appendChild(h("span", { className: "text-muted text-sm" }, `${t("addon.popup_tv.payloadNotes")}: `));
      for (const note of notes) {
        refs.payloadNotes.appendChild(h("span", { className: "chip" }, String(note)));
      }
    }
  }

  async function fetchPayloadPreview() {
    if (disposed || !state.draft) return;
    if (state.payloadLoading) {
      payloadPendingRefetch = true;
      return;
    }
    stopPayloadDebounce();
    state.payloadLoading = true;
    state.payloadError = "";
    renderPayloadContent();
    try {
      const activeTarget = resolveActivePreviewTarget();
      const body = {
        group: state.previewGroup,
        name: state.previewName || "Budi",
        language: state.previewLang,
        config: buildPayloadConfig(state.draft),
      };
      if (activeTarget && activeTarget.id) {
        body.target_id = activeTarget.id;
      }
      const res = await api.addonPopupPreview(body);
      if (disposed) return;
      state.payloadResult = res || { payload: null, notes: [] };
    } catch (err) {
      if (disposed) return;
      state.payloadError = err.message || "";
    } finally {
      if (!disposed) {
        state.payloadLoading = false;
        renderPayloadContent();
        if (payloadPendingRefetch && state.payloadOpen && state.payloadResult) {
          payloadPendingRefetch = false;
          fetchPayloadPreview();
        } else {
          payloadPendingRefetch = false;
        }
      }
    }
  }

  function renderHealthSection() {
    if (!refs.healthBody) return;
    clearEl(refs.healthBody);

    if (refs.healthRefreshBtn) {
      refs.healthRefreshBtn.disabled = Boolean(state.healthLoading);
      const labelEl = refs.healthRefreshBtn.querySelector(".addon-health-refresh-label");
      if (labelEl) {
        labelEl.textContent = t(
          state.healthLoading ? "addon.popup_tv.healthRefreshing" : "addon.popup_tv.healthRefresh",
        );
      }
    }

    const data = state.health;
    if (!data && state.healthLoading) {
      refs.healthBody.appendChild(
        h(
          "div",
          { className: "addon-health-row" },
          h(
            "span",
            { className: "badge badge-neutral" },
            h("span", { className: "dot dot-muted" }),
            t("addon.popup_tv.healthLoading"),
          ),
        ),
      );
      return;
    }

    if (!data && state.healthError) {
      refs.healthBody.appendChild(
        h(
          "div",
          { className: "addon-health-row" },
          h(
            "span",
            { className: "badge badge-danger" },
            h("span", { className: "dot dot-danger" }),
            t("addon.popup_tv.healthOffline"),
          ),
          h(
            "span",
            { className: "text-sm text-danger" },
            t("addon.popup_tv.healthLoadFailed", { message: state.healthError }),
          ),
        ),
      );
      return;
    }

    const reachable = Boolean(data && data.reachable);
    const screenOn = Boolean(data && data.screen_on);
    const dreaming = Boolean(data && data.dreaming);
    const visible = Boolean(data && data.visible);

    let statusCls = "badge-danger";
    let dotCls = "dot-danger";
    let statusLabel = t("addon.popup_tv.healthOffline");
    if (reachable && screenOn && !dreaming) {
      statusCls = "badge-ok";
      dotCls = "dot-ok";
      statusLabel = t("addon.popup_tv.healthOnline");
    } else if (reachable) {
      statusCls = "badge-warn";
      dotCls = "dot-warn";
      statusLabel = t("addon.popup_tv.healthStandby");
    }

    const topRow = h(
      "div",
      { className: "addon-health-row" },
      h(
        "span",
        { className: `badge ${statusCls}` },
        h("span", { className: `dot ${dotCls}`, "aria-hidden": "true" }),
        statusLabel,
      ),
      reachable && visible
        ? h("span", { className: "badge badge-info" }, t("addon.popup_tv.healthVisible"))
        : null,
      h(
        "div",
        { className: "addon-health-meta" },
        h(
          "span",
          { className: "addon-health-kv" },
          h("span", { className: "text-muted text-sm" }, `${t("addon.popup_tv.healthLastPopup")}: `),
          h("span", { className: "mono text-sm" }, (data && data.last_popup_at) || "—"),
        ),
        h(
          "span",
          { className: "addon-health-kv" },
          h("span", { className: "text-muted text-sm" }, `${t("addon.popup_tv.healthCheckedAt")}: `),
          h("span", { className: "mono text-sm" }, (data && data.checked_at) || "—"),
          data && data.cached
            ? h("span", { className: "badge badge-neutral" }, t("addon.popup_tv.healthCached"))
            : null,
        ),
      ),
    );

    refs.healthBody.appendChild(topRow);

    if (!reachable) {
      refs.healthBody.appendChild(
        h(
          "p",
          { className: "text-muted text-sm addon-health-hint", style: { margin: "6px 0 0" } },
          t("addon.popup_tv.healthOfflineHint"),
        ),
      );
    }

    const lastErr = data && data.last_error && typeof data.last_error === "object" ? data.last_error : null;
    if (lastErr && data.last_error_active !== false) {
      const errParts = [];
      if (lastErr.type) errParts.push(String(lastErr.type));
      if (lastErr.message) errParts.push(String(lastErr.message));
      const errDetail = errParts.join(": ") || "—";
      refs.healthBody.appendChild(
        h(
          "div",
          { className: "addon-health-error", role: "alert" },
          icon("alert", 15),
          h("strong", null, `${t("addon.popup_tv.healthLastError")}:`),
          h("span", { className: "addon-health-error-msg" }, errDetail),
          lastErr.ts ? h("span", { className: "mono text-sm text-muted" }, String(lastErr.ts)) : null,
        ),
      );
    }
  }

  function renderAuditSection() {
    if (!refs.auditBody) return;
    clearEl(refs.auditBody);
    if (state.auditLoading) {
      refs.auditBody.appendChild(h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.auditLoading")));
      return;
    }
    if (state.auditError) {
      refs.auditBody.appendChild(
        errorBox(t("addon.popup_tv.auditFailed", { message: state.auditError }), loadAudit),
      );
      return;
    }
    if (state.auditEntries.length === 0) {
      refs.auditBody.appendChild(emptyBox(t("addon.popup_tv.auditEmpty")));
      return;
    }

    const tbody = h("tbody");
    for (const entry of state.auditEntries) {
      const ok = String(entry.result || "").toLowerCase() === "ok";
      tbody.appendChild(
        h(
          "tr",
          null,
          h("td", { className: "mono text-sm" }, entry.ts || "—"),
          h("td", null, h("span", { className: "badge badge-neutral mono" }, entry.action || "—")),
          h("td", null, h("span", { className: `badge ${ok ? "badge-ok" : "badge-danger"}` }, entry.result || "—")),
          h("td", { className: "text-sm text-secondary" }, entry.note || "—"),
        ),
      );
    }

    const table = h(
      "div",
      { className: "table-wrap" },
      h(
        "table",
        { className: "table" },
        h(
          "thead",
          null,
          h(
            "tr",
            null,
            h("th", null, t("addon.popup_tv.auditColTime")),
            h("th", null, t("addon.popup_tv.auditColAction")),
            h("th", null, t("addon.popup_tv.auditColResult")),
            h("th", null, t("addon.popup_tv.auditColNote")),
          ),
        ),
        tbody,
      ),
    );
    refs.auditBody.appendChild(table);
  }

  function registerErrorEl(field) {
    const el = h("div", { className: "addon-field-error", role: "alert", style: { display: "none" } });
    refs.fieldErrors.set(field, el);
    return el;
  }

  function makeToggle(label, checked, disabled, onChange, hint = "") {
    const input = h("input", {
      type: "checkbox",
      className: "addon-switch-input",
      checked: Boolean(checked),
      disabled: Boolean(disabled),
    });
    const statusText = h("span", { className: "addon-switch-state text-sm" }, t(checked ? "addon.popup_tv.on" : "addon.popup_tv.off"));
    input.addEventListener("change", () => {
      statusText.textContent = t(input.checked ? "addon.popup_tv.on" : "addon.popup_tv.off");
      onChange(input.checked);
    });
    return h(
      "div",
      { className: "addon-toggle-row" },
      h(
        "div",
        { className: "addon-toggle-copy" },
        h("span", { className: "form-label" }, label),
        hint ? h("span", { className: "text-muted text-sm" }, hint) : null,
      ),
      h(
        "label",
        { className: `addon-switch${disabled ? " is-disabled" : ""}` },
        input,
        h("span", { className: "addon-switch-track" }),
        statusText,
      ),
    );
  }

  function applyServerValidationErrors(err) {
    if (err && err.status === 400 && err.data && Array.isArray(err.data.errors)) {
      const next = {};
      for (const item of err.data.errors) {
        if (item && item.field) {
          next[String(item.field)] = String(item.error || "Invalid value");
        }
      }
      state.errors = next;
      updateFieldErrorDisplay();
      return true;
    }
    return false;
  }

  function handleTestClick() {
    if (!state.writable) {
      refs.toast.show(t("addon.popup_tv.saveDisabled"), "warn");
      return;
    }
    if (state.testSending) return;
    const activeTarget = resolveActivePreviewTarget();
    const targetName = activeTarget ? (activeTarget.name || activeTarget.id) : "";
    closeModal = openConfirmModal({
      titleText: targetName ? t("addon.popup_tv.targetTestConfirmTitle", { name: targetName }) : null,
      bodyText: targetName ? t("addon.popup_tv.targetTestConfirmBody", { name: targetName }) : null,
      titleKey: "addon.popup_tv.testConfirmTitle",
      bodyKey: "addon.popup_tv.testConfirmBody",
      confirmKey: "addon.popup_tv.testConfirmBtn",
      loadingKey: "addon.popup_tv.testSending",
      onClose: () => {
        closeModal = null;
      },
      onConfirm: async (showModalError) => {
        state.testSending = true;
        if (refs.testBtn) {
          refs.testBtn.disabled = true;
          refs.testBtn.textContent = t("addon.popup_tv.testSending");
        }
        try {
          const body = {
            group: state.previewGroup,
            name: state.previewName || "Budi",
            language: state.previewLang,
            duration_s: 8,
            config: buildPayloadConfig(state.draft),
          };
          if (activeTarget && activeTarget.id) {
            body.target_id = activeTarget.id;
          }
          const res = await api.addonPopupTest(body);
          if (disposed) return true;
          const groupLabel = t(`addon.popup_tv.group_${state.previewGroup}`);
          refs.toast.show(
            targetName
              ? t("addon.popup_tv.targetTestSuccess", { name: targetName, group: groupLabel })
              : t("addon.popup_tv.testSuccess", { group: groupLabel }),
            "ok",
            res && res.status_code ? `HTTP ${res.status_code}` : "",
          );
          loadAudit();
          return true;
        } catch (err) {
          if (disposed) return true;
          const msg = t("addon.popup_tv.testFailed", { message: err.message || "" });
          showModalError(msg);
          refs.toast.show(msg, "error", err.message || "");
          return false;
        } finally {
          state.testSending = false;
          if (refs.testBtn && refs.testBtn.isConnected) {
            refs.testBtn.disabled = !state.writable;
            refs.testBtn.textContent = t("addon.popup_tv.testBtn");
          }
        }
      },
    });
  }

  function handleSaveClick() {
    if (!state.writable) {
      refs.toast.show(t("addon.popup_tv.saveDisabled"), "warn");
      return;
    }
    const payload = buildPayloadConfig(state.draft);
    const localErrors = validateConfig(payload);
    state.errors = localErrors;
    updateFieldErrorDisplay();
    if (Object.keys(localErrors).length > 0) {
      refs.toast.show(t("addon.popup_tv.validationSummary", { count: Object.keys(localErrors).length }), "error");
      return;
    }

    closeModal = openConfirmModal({
      onClose: () => {
        closeModal = null;
      },
      onConfirm: async (showModalError) => {
        try {
          const res = await api.addonPopupSave(payload);
          if (disposed) return true;
          state.savedConfig = normalizeConfig(res && res.config ? res.config : payload, state.defaults);
          state.draft = cloneJson(state.savedConfig);
          state.errors = {};
          renderPage();
          refs.toast.show(t("addon.popup_tv.saveSuccess"), "ok");
          loadAudit();
          return true;
        } catch (err) {
          if (disposed) return true;
          const mapped = applyServerValidationErrors(err);
          const msg = t("addon.popup_tv.saveFailed", { message: err.message || "" });
          showModalError(msg);
          refs.toast.show(msg, "error", mapped ? "" : err.message || "");
          return false;
        }
      },
    });
  }

  function renderTargetsOverviewMount() {
    if (!refs.targetsMount || !state.draft || state.selectedTargetId) return;
    clearEl(refs.targetsMount);
    const targets = Array.isArray(state.draft.targets) ? state.draft.targets : [];
    refs.targetsMount.appendChild(
      renderTargetsOverviewCard({
        targets,
        healthByTarget: state.targetHealthById,
        healthLoadingByTarget: state.targetHealthLoadingById,
        writable: state.writable,
        onRefreshAll: () => loadAllTargetsHealth(true),
        onSelectTarget: (tid, tab) => {
          state.selectedTargetId = tid;
          state.selectedTargetTab = tab || "info";
          renderPage();
          if (state.selectedTargetTab === "info") {
            probeSavedTarget(tid);
          }
          if (isTargetSaved(tid)) {
            loadTargetHealth(tid, false);
          }
        },
        onAddTarget: () => {
          const existingIds = (state.draft.targets || []).map((x) => x.id);
          closeModal = openAddTargetWizard({
            existingIds,
            writable: state.writable,
            makeToggle,
            onProbe: (payload) => api.addonPopupTargetProbe(payload),
            onAdd: (newTarget) => {
              if (!Array.isArray(state.draft.targets)) state.draft.targets = [];
              state.draft.targets.push(newTarget);
              renderPage();
              updateDirtyControls();
              refs.toast.show(t("addon.popup_tv.targetsAddedToast", { name: newTarget.name }), "ok");
            },
            onClose: () => {
              closeModal = null;
            },
          });
        },
      }),
    );
  }

  function handleTargetTestClick(target) {
    if (!target) return;
    if (!state.writable) {
      refs.toast.show(t("addon.popup_tv.saveDisabled"), "warn");
      return;
    }
    if (state.testSending) return;
    const tName = target.name || target.id;
    closeModal = openConfirmModal({
      titleText: t("addon.popup_tv.targetTestConfirmTitle", { name: tName }),
      bodyText: t("addon.popup_tv.targetTestConfirmBody", { name: tName }),
      confirmKey: "addon.popup_tv.testConfirmBtn",
      loadingKey: "addon.popup_tv.testSending",
      onClose: () => {
        closeModal = null;
      },
      onConfirm: async (showModalError) => {
        state.testSending = true;
        try {
          const res = await api.addonPopupTest({
            target_id: target.id,
            group: state.previewGroup,
            name: state.previewName || "Budi",
            language: state.previewLang,
            duration_s: 8,
            config: buildPayloadConfig(state.draft),
          });
          if (disposed) return true;
          refs.toast.show(
            t("addon.popup_tv.targetTestSuccess", {
              name: tName,
              group: t(`addon.popup_tv.group_${state.previewGroup}`),
            }),
            "ok",
            res && res.status_code ? `HTTP ${res.status_code}` : "",
          );
          loadAudit();
          return true;
        } catch (err) {
          if (disposed) return true;
          const msg = t("addon.popup_tv.testFailed", { message: err.message || "" });
          showModalError(msg);
          refs.toast.show(msg, "error", err.message || "");
          return false;
        } finally {
          state.testSending = false;
          if (!disposed && state.selectedTargetId === target.id) {
            renderPage();
          }
        }
      },
    });
  }

  function renderPage() {
    if (disposed || !state.draft) return;
    refs.fieldErrors.clear();
    refs.swatches.clear();
    refs.groupInputs.clear();
    clearEl(container);

    const cfg = state.draft;
    const ro = !state.writable;

    const toastWrap = h("div", { className: "p2b-toast-wrap" });
    refs.toastWrap = toastWrap;
    refs.toast = createToastManager(toastWrap);

    const dirtyBadge = h("span", { className: "badge badge-ok" }, t("addon.popup_tv.savedBadge"));
    refs.dirtyBadge = dirtyBadge;

    const saveBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-primary",
        disabled: ro,
        onClick: handleSaveClick,
      },
      t("addon.popup_tv.save"),
    );
    refs.saveBtn = saveBtn;

    const discardBtn = h(
      "button",
      {
        type: "button",
        className: "btn",
        disabled: ro || !isDirty(),
        onClick: () => {
          state.draft = cloneJson(state.savedConfig);
          state.errors = {};
          if (state.selectedTargetId && !(state.draft.targets || []).some((x) => x.id === state.selectedTargetId)) {
            state.selectedTargetId = null;
          }
          renderPage();
          schedulePayloadRefresh();
          refs.toast.show(t("addon.popup_tv.discardSuccess"), "ok");
        },
      },
      t("addon.popup_tv.discard"),
    );
    refs.discardBtn = discardBtn;

    const resetBtn = h(
      "button",
      {
        type: "button",
        className: "btn",
        disabled: ro,
        onClick: () => {
          state.draft = normalizeConfig(state.defaults, state.defaults);
          state.errors = {};
          if (state.selectedTargetId && !(state.draft.targets || []).some((x) => x.id === state.selectedTargetId)) {
            state.selectedTargetId = null;
          }
          renderPage();
          schedulePayloadRefresh();
          refs.toast.show(t("addon.popup_tv.resetSuccess"), "warn");
        },
      },
      t("addon.popup_tv.resetDefaults"),
    );
    refs.resetBtn = resetBtn;

    const header = h(
      "div",
      { className: "section-header" },
      h(
        "div",
        null,
        h(
          "div",
          { className: "flex-row", style: { flexWrap: "wrap", gap: "8px" } },
          h("h2", { className: "section-title" }, t("addon.popup_tv.title")),
          dirtyBadge,
          h(
            "span",
            { className: `badge ${ro ? "badge-neutral" : "badge-ok"}` },
            t(ro ? "addon.popup_tv.readOnlyTitle" : "addon.popup_tv.writableTitle"),
          ),
        ),
        h("p", { className: "section-subtitle" }, t("addon.popup_tv.subtitle")),
        cfg.updated_at
          ? h("p", { className: "text-muted text-sm", style: { margin: "4px 0 0" } }, t("addon.popup_tv.updatedAt", { time: cfg.updated_at }))
          : null,
      ),
      h("div", { className: "addon-header-actions" }, discardBtn, resetBtn, saveBtn),
    );

    const errorSummary = h("div", { className: "alert alert-danger", role: "alert", style: { display: "none" } });
    refs.errorSummary = errorSummary;

    const roBanner = ro
      ? h(
          "div",
          { className: "alert alert-warn", role: "status" },
          icon("eye", 16),
          h(
            "div",
            null,
            h("strong", null, t("addon.popup_tv.readOnlyTitle")),
            h("div", { className: "text-sm", style: { marginTop: "2px" } }, t("addon.popup_tv.readOnlyDesc")),
          ),
        )
      : null;

    // Helper to build the target-aware live visual mock + payload preview panel
    function buildPreviewSection({ showTargetSelector = true, embedded = false } = {}) {
      const targetList = Array.isArray(cfg.targets) ? cfg.targets : [];
      const activePreviewTarget = resolveActivePreviewTarget();

      const previewTargetSelect = showTargetSelector && targetList.length > 0
        ? h(
            "select",
            {
              className: "select",
              id: "addon-preview-target",
              "aria-label": t("addon.popup_tv.previewTargetLabel"),
            },
            ...targetList.map((item) =>
              h(
                "option",
                {
                  value: item.id,
                  selected: activePreviewTarget && item.id === activePreviewTarget.id,
                },
                item.name || item.id,
              ),
            ),
          )
        : null;
      if (previewTargetSelect) {
        previewTargetSelect.addEventListener("change", () => {
          state.previewTargetId = previewTargetSelect.value;
          updateLivePreview();
          schedulePayloadRefresh();
        });
      }

      const previewGroupSelect = h(
        "select",
        {
          className: "select",
          id: embedded ? "addon-target-preview-group" : "addon-preview-group",
          "aria-label": t("addon.popup_tv.previewGroupLabel"),
        },
        ...GROUP_ORDER.map((gKey) =>
          h("option", { value: gKey, selected: gKey === state.previewGroup }, t(`addon.popup_tv.group_${gKey}`)),
        ),
      );
      previewGroupSelect.addEventListener("change", () => {
        state.previewGroup = previewGroupSelect.value;
        updateLivePreview();
        schedulePayloadRefresh();
      });

      const previewNameInput = h("input", {
        type: "text",
        className: "input",
        id: embedded ? "addon-target-preview-name" : "addon-preview-name",
        value: state.previewName,
        placeholder: t("addon.popup_tv.previewNamePlaceholder"),
      });
      previewNameInput.addEventListener("input", () => {
        state.previewName = previewNameInput.value;
        updateLivePreview();
        schedulePayloadRefresh();
      });

      const previewLangSelect = h(
        "select",
        {
          className: "select",
          id: embedded ? "addon-target-preview-lang" : "addon-preview-lang",
          "aria-label": t("addon.popup_tv.previewLangLabel"),
        },
        h("option", { value: "en", selected: state.previewLang === "en" }, "EN"),
        h("option", { value: "id", selected: state.previewLang === "id" }, "ID"),
      );
      previewLangSelect.addEventListener("change", () => {
        state.previewLang = previewLangSelect.value;
        updateLivePreview();
        schedulePayloadRefresh();
      });

      const previewTargetBadge = h("span", { className: "badge badge-neutral mono", style: { display: "none" } });
      const previewOverrideBadge = h("span", { className: "badge badge-neutral", style: { display: "none" } });
      refs.previewTargetBadge = previewTargetBadge;
      refs.previewOverrideBadge = previewOverrideBadge;

      const previewMediaLabel = h("span", { className: "addon-tv-overlay-media-label mono" });
      const previewMedia = h("div", { className: "addon-tv-overlay-media" }, previewMediaLabel);
      const previewTitle = h("div", { className: "addon-tv-overlay-title" });
      const previewMsg = h("div", { className: "addon-tv-overlay-msg" });
      const previewHeader = h(
        "div",
        { className: "addon-tv-overlay-header" },
        previewTitle,
        previewMsg,
      );
      const previewDisabledTag = h("div", { className: "addon-tv-overlay-muted-tag", style: { display: "none" } });
      const previewOverlay = h(
        "div",
        { className: "addon-tv-overlay addon-pos-0" },
        previewMedia,
        previewHeader,
        previewDisabledTag,
      );
      const previewSizeReadout = h("span", { className: "addon-tv-screen-readout mono" });
      const previewStage = h(
        "div",
        { className: "addon-tv-screen", "aria-label": t("addon.popup_tv.previewScreenLabel") },
        h("div", { className: "addon-tv-screen-label" }, t("addon.popup_tv.previewScreenLabel")),
        previewOverlay,
        previewSizeReadout,
      );
      const previewMeta = h("div", { className: "chip-row" });

      refs.previewStage = previewStage;
      refs.previewOverlay = previewOverlay;
      refs.previewMedia = previewMedia;
      refs.previewMediaLabel = previewMediaLabel;
      refs.previewHeader = previewHeader;
      refs.previewTitle = previewTitle;
      refs.previewMsg = previewMsg;
      refs.previewDisabledTag = previewDisabledTag;
      refs.previewMeta = previewMeta;
      refs.previewSizeReadout = previewSizeReadout;

      const payloadToggleBtn = h(
        "button",
        {
          type: "button",
          className: "btn btn-sm",
          onClick: () => {
            state.payloadOpen = !state.payloadOpen;
            if (!state.payloadOpen) {
              stopPayloadDebounce();
              renderPayloadContent();
              return;
            }
            renderPayloadContent();
            if (state.payloadResult) {
              fetchPayloadPreview();
            }
          },
        },
        t("addon.popup_tv.payloadToggleShow"),
      );
      const payloadFetchBtn = h(
        "button",
        {
          type: "button",
          className: "btn btn-sm btn-primary",
          onClick: fetchPayloadPreview,
        },
        t("addon.popup_tv.payloadFetch"),
      );
      const payloadHint = h(
        "div",
        { className: "alert alert-info", style: { display: isDirty() ? "flex" : "none", marginBottom: 0 } },
        icon("alert", 15),
        h("span", null, t("addon.popup_tv.payloadUnsavedHint")),
      );
      const payloadErrorEl = h("div", { className: "alert alert-danger", style: { display: "none", marginBottom: 0 } });
      const payloadPre = h("pre", { className: "addon-payload-pre mono" }, t("addon.popup_tv.payloadEmpty"));
      const payloadNotes = h("div", { className: "chip-row" });
      const payloadPanel = h(
        "div",
        { className: "addon-payload-panel", style: { display: state.payloadOpen ? "flex" : "none" } },
        h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.payloadSubtitle")),
        payloadHint,
        h("div", { className: "addon-payload-actions" }, payloadFetchBtn),
        payloadErrorEl,
        payloadPre,
        payloadNotes,
      );

      refs.payloadToggleBtn = payloadToggleBtn;
      refs.payloadFetchBtn = payloadFetchBtn;
      refs.payloadHint = payloadHint;
      refs.payloadErrorEl = payloadErrorEl;
      refs.payloadPre = payloadPre;
      refs.payloadNotes = payloadNotes;
      refs.payloadPanel = payloadPanel;

      const testBtn = !embedded
        ? h(
            "button",
            {
              type: "button",
              className: "btn btn-sm btn-primary",
              disabled: ro || state.testSending,
              onClick: handleTestClick,
            },
            icon("tv", 15),
            t("addon.popup_tv.testBtn"),
          )
        : null;
      refs.testBtn = testBtn;

      const controlsGridCls = previewTargetSelect
        ? "addon-preview-controls addon-preview-controls-4"
        : "addon-preview-controls";

      const controls = h(
        "div",
        { className: controlsGridCls },
        previewTargetSelect
          ? h(
              "div",
              { className: "form-group", style: { marginBottom: 0 } },
              h("label", { className: "form-label", htmlFor: "addon-preview-target" }, t("addon.popup_tv.previewTargetLabel")),
              previewTargetSelect,
            )
          : null,
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h(
            "label",
            { className: "form-label", htmlFor: embedded ? "addon-target-preview-group" : "addon-preview-group" },
            t("addon.popup_tv.previewGroupLabel"),
          ),
          previewGroupSelect,
        ),
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h(
            "label",
            { className: "form-label", htmlFor: embedded ? "addon-target-preview-name" : "addon-preview-name" },
            t("addon.popup_tv.previewNameLabel"),
          ),
          previewNameInput,
        ),
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h(
            "label",
            { className: "form-label", htmlFor: embedded ? "addon-target-preview-lang" : "addon-preview-lang" },
            t("addon.popup_tv.previewLangLabel"),
          ),
          previewLangSelect,
        ),
      );

      const headerRow = h(
        "div",
        { className: "card-header", style: { marginBottom: 0 } },
        h(
          "div",
          null,
          h(
            "div",
            { className: "flex-row", style: { flexWrap: "wrap", gap: "8px" } },
            h("h3", { className: "card-title" }, icon("tv", 17), t("addon.popup_tv.previewTitle")),
            previewTargetBadge,
            previewOverrideBadge,
          ),
          h("p", { className: "section-subtitle" }, t("addon.popup_tv.previewSubtitle")),
        ),
        h("div", { className: "addon-header-actions" }, testBtn, payloadToggleBtn),
      );

      return h(
        embedded ? "div" : "section",
        { className: embedded ? "addon-target-preview-wrap" : "card stack" },
        headerRow,
        controls,
        previewStage,
        previewMeta,
        payloadPanel,
      );
    }

    // Target detail subpage (in-page state; preserves top save/discard bar)
    const activeTarget = state.selectedTargetId
      ? (Array.isArray(cfg.targets) ? cfg.targets : []).find((item) => item && item.id === state.selectedTargetId)
      : null;
    if (activeTarget) {
      const tid = activeTarget.id;
      const savedTargets = state.savedConfig && Array.isArray(state.savedConfig.targets) ? state.savedConfig.targets : [];
      const savedMatch = savedTargets.find((item) => item && item.id === tid);
      const isTargetUnsaved = !savedMatch || stableStringify(savedMatch) !== stableStringify(activeTarget);
      const probeState = state.probeByTargetId[tid] || { loading: false, error: "", result: null };
      const isAppearanceTab = (state.selectedTargetTab || "info") === "appearance";
      const appearancePreviewEl = isAppearanceTab
        ? buildPreviewSection({ showTargetSelector: false, embedded: true })
        : null;
      const subpage = renderTargetSubpage({
        target: activeTarget,
        activeTab: state.selectedTargetTab || "info",
        onTabChange: (tab) => {
          state.selectedTargetTab = tab;
          renderPage();
          if (tab === "info" && !state.probeByTargetId[tid]) {
            probeSavedTarget(tid);
          }
          if (tab === "appearance") {
            schedulePayloadRefresh();
          }
        },
        onBack: () => {
          state.selectedTargetId = null;
          renderPage();
          schedulePayloadRefresh();
          loadAllTargetsHealth(false);
        },
        writable: state.writable,
        isTargetUnsaved,
        probeState,
        onProbe: () => probeSavedTarget(tid),
        health: state.targetHealthById[tid] || null,
        healthLoading: Boolean(state.targetHealthLoadingById[tid]),
        onRefreshHealth: () => loadTargetHealth(tid, true),
        onMutate: () => {
          updateDirtyControls();
          updateLivePreview();
          schedulePayloadRefresh();
        },
        onRerender: () => {
          renderPage();
          schedulePayloadRefresh();
        },
        onTestTarget: () => handleTargetTestClick(activeTarget),
        testSending: state.testSending,
        canDelete: (cfg.targets || []).length > 1,
        onDelete: () => {
          if (!state.writable || (cfg.targets || []).length <= 1) return;
          const idx = cfg.targets.findIndex((x) => x && x.id === tid);
          if (idx === -1) return;
          const removedName = cfg.targets[idx].name || tid;
          cfg.targets.splice(idx, 1);
          state.selectedTargetId = null;
          if (state.previewTargetId === tid) state.previewTargetId = null;
          renderPage();
          refs.toast.show(t("addon.popup_tv.targetsRemovedToast", { name: removedName }), "warn");
        },
        makeToggle,
        baseConfig: cfg,
        groupOrder: GROUP_ORDER,
        groupModes: GROUP_DEFAULT_MODES,
        appearancePreviewEl,
      });
      container.appendChild(
        h(
          "div",
          { className: "stack addon-page" },
          toastWrap,
          header,
          roBanner,
          errorSummary,
          subpage,
        ),
      );
      updateDirtyControls();
      updateFieldErrorDisplay();
      if (isAppearanceTab) {
        updateLivePreview();
        renderPayloadContent();
      }
      return;
    }

    // 0. Default Target Health Card (works in read-only mode, zero writes)
    const healthRefreshBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-sm",
        onClick: () => loadHealth(true),
      },
      icon("refresh", 14),
      h("span", { className: "addon-health-refresh-label" }, t("addon.popup_tv.healthRefresh")),
    );
    refs.healthRefreshBtn = healthRefreshBtn;

    const healthBody = h("div", { className: "addon-health-body" });
    refs.healthBody = healthBody;

    const healthCard = h(
      "section",
      { className: "card addon-health-card", "aria-label": t("addon.popup_tv.healthAria") },
      h(
        "div",
        { className: "card-header", style: { marginBottom: "8px" } },
        h(
          "div",
          null,
          h("h3", { className: "card-title" }, icon("tv", 17), t("addon.popup_tv.healthTitle")),
          h("p", { className: "section-subtitle" }, t("addon.popup_tv.healthSubtitle")),
        ),
        healthRefreshBtn,
      ),
      healthBody,
    );

    // 1. Live Visual Preview + Payload Preview (target-aware)
    const previewCard = buildPreviewSection({ showTargetSelector: true, embedded: false });

    // 2. Provider & Global Status Card
    const baseUrlInput = h("input", {
      type: "text",
      className: "input mono",
      id: "addon-provider-base-url",
      value: (cfg.provider && cfg.provider.base_url) || "",
      placeholder: t("addon.popup_tv.baseUrlPlaceholder"),
      disabled: ro,
    });
    baseUrlInput.addEventListener("input", () => {
      cfg.provider.base_url = baseUrlInput.value;
      updateDirtyControls();
      schedulePayloadRefresh();
    });

    const providerCard = h(
      "section",
      { className: "card stack" },
      h(
        "div",
        { className: "card-header", style: { marginBottom: 0 } },
        h(
          "div",
          null,
          h("h3", { className: "card-title" }, icon("server", 17), t("addon.popup_tv.providerTitle")),
          h("p", { className: "section-subtitle" }, t("addon.popup_tv.providerSubtitle")),
        ),
      ),
      makeToggle(
        t("addon.popup_tv.globalEnabledLabel"),
        cfg.enabled,
        ro,
        (val) => {
          cfg.enabled = val;
          updateDirtyControls();
          updateLivePreview();
          schedulePayloadRefresh();
        },
        t("addon.popup_tv.globalEnabledHint"),
      ),
      h(
        "div",
        { className: "addon-form-grid addon-form-grid-2" },
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label" }, t("addon.popup_tv.providerTypeLabel")),
          h("input", {
            type: "text",
            className: "input mono",
            value: (cfg.provider && cfg.provider.type) || "pipup",
            disabled: true,
          }),
        ),
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: "addon-provider-base-url" }, t("addon.popup_tv.baseUrlLabel")),
          baseUrlInput,
          h("span", { className: "text-muted text-sm" }, t("addon.popup_tv.baseUrlHint")),
          registerErrorEl("provider.base_url"),
        ),
      ),
    );

    // 3. Layout Card
    const l = cfg.layout;

    const posSelect = h(
      "select",
      { className: "select", id: "addon-layout-position", disabled: ro },
      ...POSITION_KEYS.map((p) =>
        h("option", { value: String(p), selected: Number(l.position) === p }, t(`addon.popup_tv.pos${p}`)),
      ),
    );
    posSelect.addEventListener("change", () => {
      l.position = Number(posSelect.value);
      updateDirtyControls();
      updateLivePreview();
      schedulePayloadRefresh();
    });

    const animSelect = h(
      "select",
      { className: "select", id: "addon-layout-animation", disabled: ro },
      ...ANIMATIONS.map((a) =>
        h("option", { value: a, selected: l.animation === a }, t(`addon.popup_tv.anim_${a}`)),
      ),
    );
    animSelect.addEventListener("change", () => {
      l.animation = animSelect.value;
      updateDirtyControls();
      updateLivePreview();
      schedulePayloadRefresh();
    });

    const opacityInput = h("input", {
      type: "range",
      className: "addon-range",
      id: "addon-layout-opacity",
      min: "0.1",
      max: "1.0",
      step: "0.05",
      value: String(l.opacity),
      disabled: ro,
    });
    const opacityReadout = h("span", { className: "mono addon-range-value" }, Number(l.opacity).toFixed(2));
    refs.opacityReadout = opacityReadout;
    opacityInput.addEventListener("input", () => {
      const v = Number(opacityInput.value);
      l.opacity = v;
      opacityReadout.textContent = v.toFixed(2);
      updateDirtyControls();
      updateLivePreview();
      schedulePayloadRefresh();
    });

    function numField(fieldKey, id, label, min, max, step = 1) {
      const prop = fieldKey.split(".")[1];
      const input = h("input", {
        type: "number",
        className: "input mono",
        id,
        min: String(min),
        max: String(max),
        step: String(step),
        value: String(l[prop]),
        disabled: ro,
      });
      input.addEventListener("input", () => {
        l[prop] = input.value === "" ? "" : Number(input.value);
        updateDirtyControls();
        updateLivePreview();
        schedulePayloadRefresh();
      });
      return h(
        "div",
        { className: "form-group", style: { marginBottom: 0 } },
        h("label", { className: "form-label", htmlFor: id }, label),
        input,
        registerErrorEl(fieldKey),
      );
    }

    function colorField(fieldKey, id, label) {
      const prop = fieldKey.split(".")[1];
      const swatch = h("span", { className: "addon-color-swatch" });
      refs.swatches.set(fieldKey, swatch);
      const input = h("input", {
        type: "text",
        className: "input mono",
        id,
        maxlength: "7",
        value: String(l[prop] || ""),
        placeholder: t("addon.popup_tv.colorPlaceholder"),
        disabled: ro,
      });
      input.addEventListener("input", () => {
        l[prop] = input.value;
        updateSwatch(fieldKey, input.value);
        updateDirtyControls();
        updateLivePreview();
        schedulePayloadRefresh();
      });
      updateSwatch(fieldKey, l[prop]);
      return h(
        "div",
        { className: "form-group", style: { marginBottom: 0 } },
        h("label", { className: "form-label", htmlFor: id }, label),
        h("div", { className: "addon-color-wrap" }, swatch, input),
        registerErrorEl(fieldKey),
      );
    }

    const layoutCard = h(
      "section",
      { className: "card stack" },
      h(
        "div",
        { className: "card-header", style: { marginBottom: 0 } },
        h(
          "div",
          null,
          h("h3", { className: "card-title" }, icon("settings", 17), t("addon.popup_tv.layoutTitle")),
          h("p", { className: "section-subtitle" }, t("addon.popup_tv.layoutSubtitle")),
        ),
      ),
      h(
        "div",
        { className: "addon-form-grid addon-form-grid-3" },
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: "addon-layout-position" }, t("addon.popup_tv.positionLabel")),
          posSelect,
          registerErrorEl("layout.position"),
        ),
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: "addon-layout-animation" }, t("addon.popup_tv.animationLabel")),
          animSelect,
          registerErrorEl("layout.animation"),
        ),
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: "addon-layout-opacity" }, t("addon.popup_tv.opacityLabel")),
          h("div", { className: "addon-range-row" }, opacityInput, opacityReadout),
          registerErrorEl("layout.opacity"),
        ),
      ),
      h(
        "div",
        { className: "addon-form-grid addon-form-grid-4" },
        numField("layout.width", "addon-layout-width", t("addon.popup_tv.widthLabel"), 160, 960),
        numField("layout.height", "addon-layout-height", t("addon.popup_tv.heightLabel"), 90, 540),
        numField("layout.cornerRadius", "addon-layout-radius", t("addon.popup_tv.cornerRadiusLabel"), 0, 40),
        numField("layout.padding", "addon-layout-padding", t("addon.popup_tv.paddingLabel"), 0, 64),
      ),
      h(
        "div",
        { className: "addon-form-grid addon-form-grid-3" },
        numField("layout.duration_s", "addon-layout-duration", t("addon.popup_tv.durationLabel"), 0, 600),
        numField("layout.titleSize", "addon-layout-title-size", t("addon.popup_tv.titleSizeLabel"), 6, 48),
        numField("layout.messageSize", "addon-layout-msg-size", t("addon.popup_tv.messageSizeLabel"), 0, 36),
      ),
      h(
        "div",
        { className: "addon-form-grid addon-form-grid-3" },
        colorField("layout.titleColor", "addon-layout-title-color", t("addon.popup_tv.titleColorLabel")),
        colorField("layout.messageColor", "addon-layout-msg-color", t("addon.popup_tv.messageColorLabel")),
        colorField("layout.backgroundColor", "addon-layout-bg-color", t("addon.popup_tv.backgroundColorLabel")),
      ),
      h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.colorHint")),
      makeToggle(
        t("addon.popup_tv.dismissScreensaverLabel"),
        l.dismiss_screensaver,
        ro,
        (val) => {
          l.dismiss_screensaver = val;
          updateDirtyControls();
          schedulePayloadRefresh();
        },
        t("addon.popup_tv.dismissScreensaverHint"),
      ),
    );

    // 4. Groups Card
    const groupCardsWrap = h("div", { className: "addon-groups-grid" });
    for (const gKey of GROUP_ORDER) {
      const g = cfg.groups[gKey];
      if (!g) continue;
      const mode = g.mode || GROUP_DEFAULT_MODES[gKey] || "once";
      const isOnce = mode === "once";
      const modeBadgeCls = mode === "persist" ? "badge-warn" : mode === "none" ? "badge-neutral" : "badge-info";

      const durInput = h("input", {
        type: "number",
        className: "input mono",
        id: `addon-group-${gKey}-dur`,
        min: "0",
        max: "600",
        step: "1",
        value: isOnce ? String(g.duration_s) : "0",
        disabled: ro || !isOnce,
      });
      durInput.addEventListener("input", () => {
        g.duration_s = durInput.value === "" ? "" : Number(durInput.value);
        updateDirtyControls();
        updateLivePreview();
        schedulePayloadRefresh();
      });

      function tplInput(field, label) {
        const fullKey = `groups.${gKey}.${field}`;
        const inputId = `addon-group-${gKey}-${field}`;
        const input = h("input", {
          type: "text",
          className: "input",
          id: inputId,
          maxlength: "200",
          value: String(g[field] || ""),
          placeholder: t("addon.popup_tv.groupTemplatePlaceholder"),
          disabled: ro,
        });
        input.addEventListener("input", () => {
          g[field] = input.value;
          updateDirtyControls();
          updateLivePreview();
          schedulePayloadRefresh();
        });
        return h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: inputId }, label),
          input,
          registerErrorEl(fullKey),
        );
      }

      groupCardsWrap.appendChild(
        h(
          "div",
          { className: "addon-group-card" },
          h(
            "div",
            { className: "addon-group-head" },
            h(
              "div",
              { className: "flex-row", style: { flexWrap: "wrap", gap: "8px" } },
              h("strong", null, t(`addon.popup_tv.group_${gKey}`)),
              h("span", { className: `badge ${modeBadgeCls} mono` }, t("addon.popup_tv.modeBadge", { mode: t(`addon.popup_tv.mode_${mode}`) })),
            ),
            makeToggle(
              t("addon.popup_tv.groupEnabledLabel"),
              g.enabled,
              ro,
              (val) => {
                g.enabled = val;
                updateDirtyControls();
                updateLivePreview();
                schedulePayloadRefresh();
              },
            ),
          ),
          h(
            "div",
            { className: "addon-form-grid addon-form-grid-3" },
            h(
              "div",
              { className: "form-group", style: { marginBottom: 0 } },
              h("label", { className: "form-label", htmlFor: `addon-group-${gKey}-dur` }, t("addon.popup_tv.groupDurationLabel")),
              durInput,
              !isOnce ? h("span", { className: "text-muted text-sm" }, t("addon.popup_tv.groupDurationPersistHint")) : null,
              registerErrorEl(`groups.${gKey}.duration_s`),
            ),
            tplInput("title_en", t("addon.popup_tv.titleEnLabel")),
            tplInput("title_id", t("addon.popup_tv.titleIdLabel")),
          ),
          h(
            "div",
            { className: "addon-form-grid addon-form-grid-2" },
            tplInput("message_en", t("addon.popup_tv.messageEnLabel")),
            tplInput("message_id", t("addon.popup_tv.messageIdLabel")),
          ),
        ),
      );
    }

    const groupsCard = h(
      "section",
      { className: "card stack" },
      h(
        "div",
        { className: "card-header", style: { marginBottom: 0 } },
        h(
          "div",
          null,
          h("h3", { className: "card-title" }, icon("users", 17), t("addon.popup_tv.groupsTitle")),
          h("p", { className: "section-subtitle" }, t("addon.popup_tv.groupsSubtitle")),
        ),
      ),
      h(
        "div",
        { className: "alert alert-info", style: { marginBottom: 0 } },
        icon("alert", 15),
        h("span", null, t("addon.popup_tv.placeholdersHelp")),
      ),
      groupCardsWrap,
    );

    // 5. Audit History Card
    const auditBody = h("div", { className: "addon-audit-body" });
    refs.auditBody = auditBody;
    const auditCard = h(
      "section",
      { className: "card stack" },
      h(
        "div",
        { className: "card-header", style: { marginBottom: 0 } },
        h(
          "div",
          null,
          h("h3", { className: "card-title" }, icon("clock", 17), t("addon.popup_tv.auditTitle")),
          h("p", { className: "section-subtitle" }, t("addon.popup_tv.auditSubtitle")),
        ),
        h(
          "button",
          { type: "button", className: "btn btn-sm", onClick: loadAudit },
          icon("refresh", 14),
          t("addon.popup_tv.refresh"),
        ),
      ),
      auditBody,
    );

    const targetsMount = h("div");
    refs.targetsMount = targetsMount;

    container.appendChild(
      h(
        "div",
        { className: "stack addon-page" },
        toastWrap,
        header,
        roBanner,
        errorSummary,
        targetsMount,
        healthCard,
        previewCard,
        providerCard,
        layoutCard,
        groupsCard,
        auditCard,
      ),
    );

    renderTargetsOverviewMount();
    updateDirtyControls();
    updateFieldErrorDisplay();
    updateLivePreview();
    renderPayloadContent();
    renderHealthSection();
    renderAuditSection();
  }

  await loadInitial();

  return () => {
    disposed = true;
    stopHealthPolling();
    stopPayloadDebounce();
    document.removeEventListener("visibilitychange", onVisibilityChange);
    if (closeModal) {
      closeModal();
      closeModal = null;
    }
    if (refs.toast) {
      refs.toast.clear();
    }
  };
}

export default renderAddon;
