/**
 * Popup targets UI helpers: overview cards, target subpage (Info/Connection/Behavior),
 * data-driven probe renderer, and add-target wizard modal.
 *
 * Strictly CSP-safe and XSS-safe: uses dom.js (h / clearEl / textContent) only.
 * Zero innerHTML, zero external URLs, zero inline handlers.
 * Zero hardcoded target IDs or IP addresses.
 */

import { clearEl, h } from "../dom.js";
import { t } from "../i18n.js";
import { icon } from "../icons.js";

export const TARGET_ID_RE = /^[a-z0-9_][a-z0-9_-]{0,31}$/;
export const ADB_SERIAL_RE = /^[A-Za-z0-9._:\[\]-]{1,100}$/;
export const MAX_TARGETS = 16;
export const MAX_CANDIDATES = 8;

const APPEARANCE_ANIMATIONS = ["slide_left", "slide_right", "fade_in", "none"];
const APPEARANCE_POSITION_KEYS = [0, 1, 2, 3, 4];
const APPEARANCE_ALLOWED_PLACEHOLDERS = new Set(["name", "category", "time", "date", "site"]);
const APPEARANCE_HEX_COLOR_RE = /^#[0-9A-Fa-f]{6}$/;
const APPEARANCE_PLACEHOLDER_RE = /\{([^{}]*)\}/g;

const APPEARANCE_INT_BOUNDS = {
  position: [0, 4],
  padding: [0, 64],
  cornerRadius: [0, 40],
  width: [160, 960],
  height: [90, 540],
  duration_s: [0, 600],
  titleSize: [6, 48],
  messageSize: [0, 36],
};

function findUnknownAppearancePlaceholders(text) {
  const bad = [];
  const src = String(text || "");
  APPEARANCE_PLACEHOLDER_RE.lastIndex = 0;
  let match = APPEARANCE_PLACEHOLDER_RE.exec(src);
  while (match !== null) {
    const token = match[1].trim();
    if (!APPEARANCE_ALLOWED_PLACEHOLDERS.has(token)) {
      bad.push(`{${token}}`);
    }
    match = APPEARANCE_PLACEHOLDER_RE.exec(src);
  }
  return bad;
}

/**
 * Pure helper mirroring backend effective_popup_config(config, target).
 * Deep-clones baseCfg so neither baseCfg nor target is ever mutated.
 */
export function mergeAppearance(baseCfg, target) {
  const merged = JSON.parse(JSON.stringify(baseCfg || {}));
  if (!merged.layout || typeof merged.layout !== "object") merged.layout = {};
  if (!merged.groups || typeof merged.groups !== "object") merged.groups = {};
  if (!target || typeof target !== "object") return merged;
  const appearance = target.appearance;
  if (!appearance || typeof appearance !== "object") return merged;

  if (appearance.layout && typeof appearance.layout === "object") {
    for (const [key, val] of Object.entries(appearance.layout)) {
      if (val !== undefined) {
        merged.layout[key] = val;
      }
    }
  }

  if (appearance.groups && typeof appearance.groups === "object") {
    for (const [gKey, gPatch] of Object.entries(appearance.groups)) {
      if (
        Object.prototype.hasOwnProperty.call(merged.groups, gKey) &&
        gPatch &&
        typeof gPatch === "object"
      ) {
        merged.groups[gKey] = { ...merged.groups[gKey], ...gPatch };
        if (merged.groups[gKey].mode === "persist" || merged.groups[gKey].mode === "none") {
          merged.groups[gKey].duration_s = 0;
        }
      }
    }
  }

  return merged;
}

/**
 * Returns true if target has an active non-empty appearance override object.
 */
export function hasAppearanceOverrides(target) {
  if (!target || typeof target !== "object" || !target.appearance || typeof target.appearance !== "object") {
    return false;
  }
  const hasLayout = Boolean(target.appearance.layout && Object.keys(target.appearance.layout).length > 0);
  const hasGroups = Boolean(
    target.appearance.groups &&
      Object.values(target.appearance.groups).some((g) => g && typeof g === "object" && Object.keys(g).length > 0),
  );
  return hasLayout || hasGroups;
}

/**
 * Validate partial target.appearance overrides using the same rules as the shared editor.
 * Returns field errors keyed as `appearance.layout.<field>` / `appearance.groups.<gKey>.<field>`.
 */
export function validateAppearance(appearance, groupOrder = [], groupModes = {}) {
  const errors = {};
  if (appearance === null || appearance === undefined) return errors;
  if (typeof appearance !== "object") {
    errors.appearance = t("addon.popup_tv.targetErrSummary");
    return errors;
  }

  const checkInt = (field, val, min, max) => {
    const num = Number(val);
    if (val === "" || !Number.isFinite(num) || !Number.isInteger(num) || num < min || num > max) {
      errors[field] = t("addon.popup_tv.errIntRange", { min, max });
    }
  };
  const checkNum = (field, val, min, max) => {
    const num = Number(val);
    if (val === "" || !Number.isFinite(num) || num < min || num > max) {
      errors[field] = t("addon.popup_tv.errRange", { min, max });
    }
  };
  const checkColor = (field, val) => {
    const s = String(val || "").trim();
    if (s !== "" && !APPEARANCE_HEX_COLOR_RE.test(s)) {
      errors[field] = t("addon.popup_tv.errColor");
    }
  };

  if (appearance.layout && typeof appearance.layout === "object") {
    const l = appearance.layout;
    for (const [key, [min, max]] of Object.entries(APPEARANCE_INT_BOUNDS)) {
      if (Object.prototype.hasOwnProperty.call(l, key) && l[key] !== undefined) {
        checkInt(`appearance.layout.${key}`, l[key], min, max);
      }
    }
    if (Object.prototype.hasOwnProperty.call(l, "opacity") && l.opacity !== undefined) {
      checkNum("appearance.layout.opacity", l.opacity, 0.1, 1.0);
    }
    if (Object.prototype.hasOwnProperty.call(l, "animation") && l.animation !== undefined) {
      if (!APPEARANCE_ANIMATIONS.includes(l.animation)) {
        errors["appearance.layout.animation"] = t("addon.popup_tv.errAnimation");
      }
    }
    for (const colorKey of ["titleColor", "messageColor", "backgroundColor"]) {
      if (Object.prototype.hasOwnProperty.call(l, colorKey) && l[colorKey] !== undefined) {
        checkColor(`appearance.layout.${colorKey}`, l[colorKey]);
      }
    }
  }

  if (appearance.groups && typeof appearance.groups === "object") {
    for (const gKey of groupOrder) {
      const g = appearance.groups[gKey];
      if (!g || typeof g !== "object") continue;
      const mode = groupModes[gKey] || "once";
      if (Object.prototype.hasOwnProperty.call(g, "duration_s") && g.duration_s !== undefined && mode === "once") {
        checkInt(`appearance.groups.${gKey}.duration_s`, g.duration_s, 0, 600);
      }
      for (const field of ["title_en", "title_id", "message_en", "message_id"]) {
        if (!Object.prototype.hasOwnProperty.call(g, field) || g[field] === undefined) continue;
        const val = String(g[field] || "");
        const fullKey = `appearance.groups.${gKey}.${field}`;
        if (val.length > 200) {
          errors[fullKey] = t("addon.popup_tv.errMaxLen", { max: 200 });
          continue;
        }
        const badTokens = findUnknownAppearancePlaceholders(val);
        if (badTokens.length > 0) {
          errors[fullKey] = t("addon.popup_tv.errPlaceholder", { tokens: badTokens.join(", ") });
        }
      }
    }
  }

  return errors;
}

export function slugifyTargetId(raw) {
  let slug = String(raw || "")
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  if (!slug) return "";
  if (slug[0] === "-") {
    slug = slug.replace(/^-+/, "");
  }
  return slug.slice(0, 32);
}

export function isValidTargetId(raw) {
  return typeof raw === "string" && TARGET_ID_RE.test(raw);
}

export function isValidAdbSerial(raw) {
  if (raw === null || raw === undefined || String(raw).trim() === "") return true;
  return ADB_SERIAL_RE.test(String(raw).trim());
}

export function isValidTargetBaseUrl(raw) {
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

export function validateTargetDraft(target, existingIds = [], { excludeId = null, checkId = true } = {}) {
  const fieldErrors = {};
  const name = String((target && target.name) || "").trim();
  if (!name || name.length > 64) {
    fieldErrors.name = t("addon.popup_tv.targetErrName");
  }

  if (checkId) {
    const id = String((target && target.id) || "").trim();
    if (!isValidTargetId(id)) {
      fieldErrors.id = t("addon.popup_tv.targetErrIdFormat");
    } else {
      const taken = existingIds.some((existing) => existing === id && existing !== excludeId);
      if (taken) {
        fieldErrors.id = t("addon.popup_tv.targetErrIdDuplicate");
      }
    }
  }

  const timeoutNum = Number(target && target.timeout_s);
  if (!Number.isFinite(timeoutNum) || timeoutNum < 0.5 || timeoutNum > 5.0) {
    fieldErrors.timeout_s = t("addon.popup_tv.targetErrTimeout");
  }

  const adbRaw = target && target.adb_serial !== null && target.adb_serial !== undefined
    ? String(target.adb_serial).trim()
    : "";
  if (adbRaw && !ADB_SERIAL_RE.test(adbRaw)) {
    fieldErrors.adb_serial = t("addon.popup_tv.targetErrAdbSerial");
  }

  const candidates = Array.isArray(target && target.candidates) ? target.candidates : [];
  if (candidates.length < 1 || candidates.length > MAX_CANDIDATES) {
    fieldErrors.candidates = t("addon.popup_tv.targetErrCandidatesEmpty");
  } else {
    candidates.forEach((cand, idx) => {
      if (!isValidTargetBaseUrl(cand && cand.url)) {
        fieldErrors[`candidates[${idx}].url`] = t("addon.popup_tv.targetErrCandidateUrl");
      }
      if (!isValidTargetBaseUrl(cand && cand.media_base)) {
        fieldErrors[`candidates[${idx}].media_base`] = t("addon.popup_tv.targetErrCandidateUrl");
      }
    });
  }

  return {
    valid: Object.keys(fieldErrors).length === 0,
    fieldErrors,
  };
}

function formatBoolOrUnknown(val) {
  if (val === true) return t("addon.popup_tv.yes");
  if (val === false) return t("addon.popup_tv.no");
  return t("addon.popup_tv.unknown");
}

function formatProbeValue(val) {
  if (val === null || val === undefined || val === "") return "—";
  if (typeof val === "boolean") return formatBoolOrUnknown(val);
  if (typeof val === "object") {
    try {
      return JSON.stringify(val);
    } catch {
      return String(val);
    }
  }
  return String(val);
}

function probeFieldLabel(key) {
  const i18nKey = `addon.popup_tv.probeField_${key}`;
  const translated = t(i18nKey);
  if (translated !== i18nKey) return translated;
  return String(key).replace(/_/g, " ");
}

function probePermLabel(key) {
  const i18nKey = `addon.popup_tv.probePerm_${key}`;
  const translated = t(i18nKey);
  if (translated !== i18nKey) return translated;
  return String(key).replace(/_/g, " ");
}

function depStatusBadgeClass(status) {
  const s = String(status || "unknown").toLowerCase();
  if (s === "ok") return "badge-ok";
  if (s === "warn") return "badge-warn";
  if (s === "missing") return "badge-danger";
  return "badge-neutral";
}

function healthBadgeInfo(health, loading) {
  if (!health && loading) {
    return { cls: "badge-neutral", dot: "dot-muted", label: t("addon.popup_tv.targetsStatusChecking") };
  }
  if (!health) {
    return { cls: "badge-neutral", dot: "dot-muted", label: t("addon.popup_tv.targetsStatusUnknown") };
  }
  if (health.error && health.reachable === undefined) {
    return { cls: "badge-danger", dot: "dot-danger", label: t("addon.popup_tv.targetsStatusError") };
  }
  if (health.reachable && health.screen_on && !health.dreaming) {
    return { cls: "badge-ok", dot: "dot-ok", label: t("addon.popup_tv.targetsStatusOnline") };
  }
  if (health.reachable) {
    return { cls: "badge-warn", dot: "dot-warn", label: t("addon.popup_tv.targetsStatusStandby") };
  }
  return { cls: "badge-danger", dot: "dot-danger", label: t("addon.popup_tv.targetsStatusOffline") };
}

function renderKeyValueGrid(entries) {
  const grid = h("div", { className: "addon-probe-kv-grid" });
  for (const [label, value, isMono = false] of entries) {
    grid.appendChild(
      h(
        "div",
        { className: "addon-probe-kv" },
        h("span", { className: "addon-probe-kv-key text-muted text-sm" }, label),
        h("span", { className: `addon-probe-kv-val text-sm${isMono ? " mono" : ""}` }, value),
      ),
    );
  }
  return grid;
}

/**
 * Data-driven renderer for POST /api/addons/popup_tv/targets/probe response.
 * Safely renders unknown extra fields without crashing.
 */
export function renderProbeResult(probe) {
  if (!probe || typeof probe !== "object") {
    return h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.targetProbeEmpty"));
  }

  const sections = [];

  // Summary header
  sections.push(
    h(
      "div",
      { className: "addon-probe-meta" },
      probe.probed_at
        ? h("span", { className: "chip mono" }, t("addon.popup_tv.targetProbeAt", { time: probe.probed_at }))
        : null,
      h(
        "span",
        { className: `badge ${probe.selected_url ? "badge-ok" : "badge-danger"} mono` },
        `${t("addon.popup_tv.targetSelectedUrl")}: ${probe.selected_url || t("addon.popup_tv.targetNoSelectedUrl")}`,
      ),
    ),
  );

  // 1. Dependencies checklist
  const deps = Array.isArray(probe.dependencies) ? probe.dependencies : [];
  if (deps.length > 0) {
    const depList = h("div", { className: "addon-probe-deps" });
    for (const dep of deps) {
      if (!dep || typeof dep !== "object") continue;
      const status = String(dep.status || "unknown").toLowerCase();
      const statusKey = `addon.popup_tv.probeStatus_${status}`;
      const statusLabel = t(statusKey) !== statusKey ? t(statusKey) : status;
      depList.appendChild(
        h(
          "div",
          { className: "addon-probe-dep-row" },
          h("span", { className: `badge ${depStatusBadgeClass(status)} mono` }, statusLabel),
          h("strong", { className: "text-sm" }, String(dep.label || dep.key || "—")),
          dep.detail
            ? h("span", { className: "text-muted text-sm mono addon-probe-dep-detail" }, String(dep.detail))
            : null,
        ),
      );
    }
    sections.push(
      h(
        "div",
        { className: "addon-probe-section" },
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.probeSectionDeps")),
        depList,
      ),
    );
  }

  // 2. Network candidates reachability
  const candidates = Array.isArray(probe.candidates) ? probe.candidates : [];
  if (candidates.length > 0) {
    const candList = h("div", { className: "addon-probe-candidates" });
    for (const cand of candidates) {
      if (!cand || typeof cand !== "object") continue;
      const ok = Boolean(cand.reachable);
      const isSelected = Boolean(probe.selected_url && cand.url === probe.selected_url);
      candList.appendChild(
        h(
          "div",
          { className: `addon-probe-cand-row${isSelected ? " is-selected" : ""}` },
          h(
            "div",
            { className: "flex-row", style: { flexWrap: "wrap", gap: "6px" } },
            h(
              "span",
              { className: `badge ${ok ? "badge-ok" : "badge-danger"}` },
              t(ok ? "addon.popup_tv.probeReachable" : "addon.popup_tv.probeUnreachable"),
            ),
            cand.status_code !== null && cand.status_code !== undefined
              ? h("span", { className: "chip mono" }, `HTTP ${cand.status_code}`)
              : null,
            cand.error
              ? h("span", { className: "text-sm text-danger mono" }, String(cand.error))
              : null,
          ),
          h(
            "div",
            { className: "addon-probe-cand-urls mono text-sm" },
            h("div", null, `${t("addon.popup_tv.targetCandidateUrlLabel")}: ${cand.url || "—"}`),
            h("div", { className: "text-muted" }, `${t("addon.popup_tv.targetCandidateMediaLabel")}: ${cand.media_base || "—"}`),
          ),
        ),
      );
    }
    sections.push(
      h(
        "div",
        { className: "addon-probe-section" },
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.probeSectionCandidates")),
        candList,
      ),
    );
  }

  // 3. Permissions summary
  if (probe.permissions && typeof probe.permissions === "object") {
    const permGrid = h("div", { className: "addon-probe-perms" });
    for (const [key, val] of Object.entries(probe.permissions)) {
      const cls = val === true ? "badge-ok" : val === false ? "badge-warn" : "badge-neutral";
      permGrid.appendChild(
        h(
          "div",
          { className: "addon-probe-perm-item" },
          h("span", { className: "text-sm" }, probePermLabel(key)),
          h("span", { className: `badge ${cls}` }, formatBoolOrUnknown(val)),
        ),
      );
    }
    sections.push(
      h(
        "div",
        { className: "addon-probe-section" },
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.probeSectionPerms")),
        permGrid,
      ),
    );
  }

  // 4. PiPup info (data-driven, preserves extra unknown keys)
  if (probe.pipup && typeof probe.pipup === "object") {
    const p = probe.pipup;
    const entries = [];
    for (const key of Object.keys(p)) {
      if (key === "permissions") continue;
      if (key === "device" && p.device && typeof p.device === "object") {
        const dev = p.device;
        const devParts = [dev.manufacturer, dev.model, dev.android ? `Android ${dev.android}` : null].filter(Boolean);
        entries.push([probeFieldLabel("device"), devParts.join(" · ") || "—", false]);
        continue;
      }
      if (key === "power" && p.power && typeof p.power === "object") {
        for (const [pk, pv] of Object.entries(p.power)) {
          entries.push([probeFieldLabel(pk), formatProbeValue(pv), false]);
        }
        continue;
      }
      entries.push([probeFieldLabel(key), formatProbeValue(p[key]), typeof p[key] === "string" || typeof p[key] === "number"]);
    }
    sections.push(
      h(
        "div",
        { className: "addon-probe-section" },
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.probeSectionPipup")),
        renderKeyValueGrid(entries),
      ),
    );
  } else {
    sections.push(
      h(
        "div",
        { className: "addon-probe-section" },
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.probeSectionPipup")),
        h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.probeNoPipup")),
      ),
    );
  }

  // 5. Android info (data-driven, includes screen resolution/density/HyperOS/PiPup version/wakefulness + extra keys)
  if (probe.android && typeof probe.android === "object") {
    const a = probe.android;
    const entries = [];
    const seen = new Set();
    const preferredOrder = [
      "brand",
      "model",
      "release",
      "sdk",
      "hyperos",
      "miui",
      "build_display",
      "abi",
      "pipup_version",
      "wakefulness",
      "ip_primary",
      "serial",
      "screen",
      "oom_score_adj",
    ];
    const allKeys = [...preferredOrder.filter((k) => k in a), ...Object.keys(a).filter((k) => !preferredOrder.includes(k))];
    for (const key of allKeys) {
      if (seen.has(key)) continue;
      seen.add(key);
      if (key === "screen" && a.screen && typeof a.screen === "object") {
        const s = a.screen;
        const res = s.width && s.height ? `${s.width}×${s.height}` : "—";
        entries.push([probeFieldLabel("resolution"), res, true]);
        entries.push([probeFieldLabel("density"), s.density !== null && s.density !== undefined ? String(s.density) : "—", true]);
        if (s.override_density !== null && s.override_density !== undefined) {
          entries.push([probeFieldLabel("override_density"), String(s.override_density), true]);
        }
        continue;
      }
      entries.push([
        probeFieldLabel(key),
        formatProbeValue(a[key]),
        key === "serial" || key === "ip_primary" || key === "build_display" || key === "pipup_version" || key === "abi",
      ]);
    }
    sections.push(
      h(
        "div",
        { className: "addon-probe-section" },
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.probeSectionAndroid")),
        renderKeyValueGrid(entries),
      ),
    );
  } else {
    sections.push(
      h(
        "div",
        { className: "addon-probe-section" },
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.probeSectionAndroid")),
        h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.probeNoAndroid")),
      ),
    );
  }

  // 6. Raw diagnostics (adb_error or any extra raw keys)
  if (probe.raw && typeof probe.raw === "object") {
    const rawEntries = Object.entries(probe.raw).filter(([, v]) => v !== null && v !== undefined && v !== "");
    if (rawEntries.length > 0) {
      sections.push(
        h(
          "div",
          { className: "addon-probe-section" },
          h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.probeSectionRaw")),
          ...rawEntries.map(([k, v]) =>
            h(
              "div",
              { className: "addon-health-error", role: "alert" },
              icon("alert", 15),
              h("strong", null, k === "adb_error" ? `${t("addon.popup_tv.probeAdbError")}:` : `${k}:`),
              h("span", { className: "addon-health-error-msg mono" }, formatProbeValue(v)),
            ),
          ),
        ),
      );
    }
  }

  return h("div", { className: "addon-probe-result stack" }, ...sections);
}

/**
 * Render the Targets Overview section card with per-target live status cards.
 */
export function renderTargetsOverviewCard({
  targets = [],
  healthByTarget = {},
  healthLoadingByTarget = {},
  writable = false,
  onAddTarget,
  onSelectTarget,
  onRefreshAll,
}) {
  const grid = h("div", { className: "addon-targets-grid" });

  if (!targets.length) {
    grid.appendChild(h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.targetsEmpty")));
  } else {
    for (const target of targets) {
      const tid = target.id;
      const health = healthByTarget[tid] || null;
      const hLoading = Boolean(healthLoadingByTarget[tid]);
      const status = healthBadgeInfo(health, hLoading);
      const candidates = Array.isArray(target.candidates) ? target.candidates : [];
      const firstUrl = candidates[0] && candidates[0].url ? candidates[0].url : "—";

      const metaBadges = [
        h("span", { className: "badge badge-neutral mono" }, tid),
        h("span", { className: `badge ${target.enabled ? "badge-ok" : "badge-neutral"}` }, t(target.enabled ? "addon.popup_tv.enabled" : "addon.popup_tv.disabled")),
        h("span", { className: "chip mono" }, t("addon.popup_tv.targetsKindBadge", { kind: target.kind || "pipup" })),
        hasAppearanceOverrides(target)
          ? h("span", { className: "badge badge-info" }, t("addon.popup_tv.previewTargetOverrideActive"))
          : null,
      ];

      const liveBadges = [
        h(
          "span",
          { className: `badge ${status.cls}` },
          h("span", { className: `dot ${status.dot}`, "aria-hidden": "true" }),
          status.label,
        ),
      ];
      if (health && health.reachable) {
        liveBadges.push(
          h(
            "span",
            { className: "chip" },
            t(health.screen_on ? "addon.popup_tv.targetsScreenOn" : "addon.popup_tv.targetsScreenOff"),
          ),
        );
        if (health.dreaming) {
          liveBadges.push(h("span", { className: "chip" }, t("addon.popup_tv.targetsDreaming")));
        }
      }
      if (health && health.cached) {
        liveBadges.push(h("span", { className: "badge badge-neutral" }, t("addon.popup_tv.targetsCached")));
      }

      grid.appendChild(
        h(
          "article",
          { className: "addon-target-card", "data-target-id": tid },
          h(
            "div",
            { className: "addon-target-card-head" },
            h(
              "div",
              { className: "addon-target-card-title-wrap" },
              h("h4", { className: "addon-target-card-title" }, target.name || tid),
              h("div", { className: "chip-row" }, ...metaBadges),
            ),
            h("div", { className: "chip-row" }, ...liveBadges),
          ),
          h(
            "div",
            { className: "addon-target-card-meta text-sm" },
            h("div", { className: "mono text-secondary addon-target-url-summary" }, `${t("addon.popup_tv.targetsCandidateCount", { count: candidates.length })} · ${firstUrl}`),
            health && health.checked_at
              ? h("div", { className: "text-muted mono" }, t("addon.popup_tv.targetsCheckedAt", { time: health.checked_at }))
              : null,
            health && health.last_popup_at
              ? h("div", { className: "text-muted mono" }, t("addon.popup_tv.targetsLastPopup", { time: health.last_popup_at }))
              : null,
          ),
          h(
            "div",
            { className: "addon-target-card-actions" },
            h(
              "button",
              {
                type: "button",
                className: "btn btn-sm",
                onClick: () => onSelectTarget(tid, "info"),
              },
              icon("eye", 14),
              t("addon.popup_tv.targetsInfoBtn"),
            ),
            h(
              "button",
              {
                type: "button",
                className: "btn btn-sm btn-primary",
                onClick: () => onSelectTarget(tid, "connection"),
              },
              icon("settings", 14),
              t("addon.popup_tv.targetsConfigureBtn"),
            ),
          ),
        ),
      );
    }
  }

  return h(
    "section",
    { className: "card stack", "aria-label": t("addon.popup_tv.targetsTitle") },
    h(
      "div",
      { className: "card-header", style: { marginBottom: 0 } },
      h(
        "div",
        null,
        h("h3", { className: "card-title" }, icon("server", 17), t("addon.popup_tv.targetsTitle")),
        h("p", { className: "section-subtitle" }, t("addon.popup_tv.targetsSubtitle")),
      ),
      h(
        "div",
        { className: "addon-header-actions" },
        h(
          "button",
          {
            type: "button",
            className: "btn btn-sm",
            onClick: onRefreshAll,
          },
          icon("refresh", 14),
          t("addon.popup_tv.targetsRefreshAll"),
        ),
        h(
          "button",
          {
            type: "button",
            className: "btn btn-sm btn-primary",
            disabled: targets.length >= MAX_TARGETS,
            onClick: onAddTarget,
            title: writable ? "" : t("addon.popup_tv.wizardReadOnlyNote"),
          },
          t("addon.popup_tv.targetsAddBtn"),
        ),
      ),
    ),
    grid,
  );
}

/**
 * Helper to build editable candidate rows (shared by Target Connection tab and Add-Target wizard).
 */
export function buildCandidatesEditor({
  candidates,
  disabled = false,
  fieldErrors = {},
  idPrefix = "cand",
  onChange,
}) {
  const wrap = h("div", { className: "addon-candidates-editor stack" });

  function renderRows() {
    clearEl(wrap);
    candidates.forEach((cand, idx) => {
      const urlErr = fieldErrors[`candidates[${idx}].url`] || "";
      const mediaErr = fieldErrors[`candidates[${idx}].media_base`] || "";
      const urlId = `${idPrefix}-cand-${idx}-url`;
      const mediaId = `${idPrefix}-cand-${idx}-media`;

      const urlInput = h("input", {
        type: "text",
        className: "input mono",
        id: urlId,
        value: String(cand.url || ""),
        placeholder: t("addon.popup_tv.targetCandidateUrlPlaceholder"),
        disabled,
      });
      urlInput.addEventListener("input", () => {
        cand.url = urlInput.value;
        if (onChange) onChange();
      });

      const mediaInput = h("input", {
        type: "text",
        className: "input mono",
        id: mediaId,
        value: String(cand.media_base || ""),
        placeholder: t("addon.popup_tv.targetCandidateMediaPlaceholder"),
        disabled,
      });
      mediaInput.addEventListener("input", () => {
        cand.media_base = mediaInput.value;
        if (onChange) onChange();
      });

      const removeBtn = h(
        "button",
        {
          type: "button",
          className: "btn btn-sm",
          disabled: disabled || candidates.length <= 1,
          "aria-label": `${t("addon.popup_tv.targetCandidateRemove")} ${idx + 1}`,
          onClick: () => {
            if (candidates.length <= 1) return;
            candidates.splice(idx, 1);
            renderRows();
            if (onChange) onChange();
          },
        },
        icon("close", 13),
        t("addon.popup_tv.targetCandidateRemove"),
      );

      wrap.appendChild(
        h(
          "div",
          { className: "addon-candidate-row" },
          h(
            "div",
            { className: "addon-candidate-row-head" },
            h("span", { className: "text-sm text-secondary" }, t("addon.popup_tv.targetCandidateRowTitle", { index: idx + 1 })),
            removeBtn,
          ),
          h(
            "div",
            { className: "addon-form-grid addon-form-grid-2" },
            h(
              "div",
              { className: "form-group", style: { marginBottom: 0 } },
              h("label", { className: "form-label", htmlFor: urlId }, t("addon.popup_tv.targetCandidateUrlLabel")),
              urlInput,
              urlErr ? h("div", { className: "addon-field-error", role: "alert" }, urlErr) : null,
            ),
            h(
              "div",
              { className: "form-group", style: { marginBottom: 0 } },
              h("label", { className: "form-label", htmlFor: mediaId }, t("addon.popup_tv.targetCandidateMediaLabel")),
              mediaInput,
              mediaErr ? h("div", { className: "addon-field-error", role: "alert" }, mediaErr) : null,
            ),
          ),
        ),
      );
    });

    if (fieldErrors.candidates) {
      wrap.appendChild(h("div", { className: "addon-field-error", role: "alert" }, fieldErrors.candidates));
    }

    wrap.appendChild(
      h(
        "div",
        null,
        h(
          "button",
          {
            type: "button",
            className: "btn btn-sm",
            disabled: disabled || candidates.length >= MAX_CANDIDATES,
            onClick: () => {
              if (candidates.length >= MAX_CANDIDATES) return;
              candidates.push({ url: "", media_base: "" });
              renderRows();
              if (onChange) onChange();
            },
          },
          t("addon.popup_tv.targetCandidateAdd"),
        ),
      ),
    );
  }

  renderRows();
  return wrap;
}

function ensureAppearanceObject(target) {
  if (!target.appearance || typeof target.appearance !== "object") {
    target.appearance = {};
  }
  return target.appearance;
}

function setLayoutOverrideField(target, key, value) {
  const app = ensureAppearanceObject(target);
  if (!app.layout || typeof app.layout !== "object") app.layout = {};
  app.layout[key] = value;
}

function clearLayoutOverrideField(target, key) {
  if (!target.appearance || typeof target.appearance !== "object" || !target.appearance.layout) return;
  delete target.appearance.layout[key];
  if (Object.keys(target.appearance.layout).length === 0) {
    delete target.appearance.layout;
  }
}

function setGroupOverrideField(target, gKey, key, value) {
  const app = ensureAppearanceObject(target);
  if (!app.groups || typeof app.groups !== "object") app.groups = {};
  if (!app.groups[gKey] || typeof app.groups[gKey] !== "object") app.groups[gKey] = {};
  app.groups[gKey][key] = value;
}

function clearGroupOverrideField(target, gKey, key) {
  if (
    !target.appearance ||
    typeof target.appearance !== "object" ||
    !target.appearance.groups ||
    !target.appearance.groups[gKey]
  ) {
    return;
  }
  delete target.appearance.groups[gKey][key];
  if (Object.keys(target.appearance.groups[gKey]).length === 0) {
    delete target.appearance.groups[gKey];
  }
  if (Object.keys(target.appearance.groups).length === 0) {
    delete target.appearance.groups;
  }
}

function renderTargetAppearanceTab({
  target,
  baseConfig,
  groupOrder = [],
  groupModes = {},
  disabled = false,
  onMutate,
  onRerender,
  appearancePreviewEl = null,
}) {
  const tid = target.id;
  const isOverrideMode = Boolean(target.appearance && typeof target.appearance === "object");
  const baseLayout = (baseConfig && baseConfig.layout) || {};
  const baseGroups = (baseConfig && baseConfig.groups) || {};
  const effCfg = mergeAppearance(baseConfig, target);
  const effLayout = effCfg.layout || {};
  const effGroups = effCfg.groups || {};
  const fieldErrors = isOverrideMode ? validateAppearance(target.appearance, groupOrder, groupModes) : {};
  const errorRefs = new Map();

  function refreshInlineErrors() {
    const nextErrors =
      target.appearance && typeof target.appearance === "object"
        ? validateAppearance(target.appearance, groupOrder, groupModes)
        : {};
    for (const [key, el] of errorRefs.entries()) {
      const msg = nextErrors[key];
      if (msg) {
        el.textContent = msg;
        el.style.display = "block";
      } else {
        el.textContent = "";
        el.style.display = "none";
      }
    }
  }

  function makeErrEl(key) {
    const msg = fieldErrors[key] || "";
    const el = h(
      "div",
      { className: "addon-field-error", role: "alert", style: { display: msg ? "block" : "none" } },
      msg,
    );
    errorRefs.set(key, el);
    return el;
  }

  function notifyEdit() {
    refreshInlineErrors();
    onMutate();
  }

  const inheritBtn = h(
    "button",
    {
      type: "button",
      className: `btn btn-sm addon-appearance-mode-btn${!isOverrideMode ? " is-active btn-primary" : ""}`,
      "aria-pressed": !isOverrideMode ? "true" : "false",
      disabled,
      onClick: () => {
        if (disabled || !isOverrideMode) return;
        target.appearance = null;
        onMutate();
        onRerender();
      },
    },
    t("addon.popup_tv.targetAppearanceInherit"),
  );

  const overrideBtn = h(
    "button",
    {
      type: "button",
      className: `btn btn-sm addon-appearance-mode-btn${isOverrideMode ? " is-active btn-primary" : ""}`,
      "aria-pressed": isOverrideMode ? "true" : "false",
      disabled,
      onClick: () => {
        if (disabled || isOverrideMode) return;
        target.appearance = {};
        onMutate();
        onRerender();
      },
    },
    t("addon.popup_tv.targetAppearanceOverride"),
  );

  const modeCard = h(
    "div",
    { className: "addon-override-section" },
    h(
      "div",
      { className: "addon-override-section-head" },
      h(
        "div",
        null,
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.targetAppearanceModeLabel")),
        h(
          "p",
          { className: "text-muted text-sm", style: { margin: "4px 0 0" } },
          t(isOverrideMode ? "addon.popup_tv.targetAppearanceOverrideDesc" : "addon.popup_tv.targetAppearanceInheritDesc"),
        ),
      ),
      h("div", { className: "addon-appearance-mode-bar" }, inheritBtn, overrideBtn),
    ),
  );

  const children = [modeCard];
  if (appearancePreviewEl) {
    children.push(appearancePreviewEl);
  }

  if (!isOverrideMode) {
    return h("div", { className: "stack", role: "tabpanel" }, ...children);
  }

  const layoutOverride =
    target.appearance && target.appearance.layout && typeof target.appearance.layout === "object"
      ? target.appearance.layout
      : {};
  const hasAnyLayoutOverride = Object.keys(layoutOverride).length > 0;

  function renderFieldHead(labelText, htmlFor, isOverridden, onReset) {
    return h(
      "div",
      { className: "addon-override-field-head" },
      h("label", { className: "form-label", htmlFor }, labelText),
      h(
        "div",
        { className: "addon-override-field-meta" },
        h(
          "span",
          { className: `badge ${isOverridden ? "badge-info" : "badge-neutral"}` },
          t(isOverridden ? "addon.popup_tv.targetAppearanceBadgeOverridden" : "addon.popup_tv.targetAppearanceBadgeInherited"),
        ),
        isOverridden && !disabled
          ? h(
              "button",
              {
                type: "button",
                className: "btn btn-sm addon-override-reset-btn",
                onClick: onReset,
              },
              t("addon.popup_tv.targetAppearanceFieldReset"),
            )
          : null,
      ),
    );
  }

  function layoutNumField(prop, label, min, max) {
    const id = `addon-target-${tid}-layout-${prop}`;
    const overridden = Object.prototype.hasOwnProperty.call(layoutOverride, prop);
    const val = overridden ? layoutOverride[prop] : effLayout[prop];
    const sharedVal = baseLayout[prop];
    const input = h("input", {
      type: "number",
      className: "input mono",
      id,
      min: String(min),
      max: String(max),
      step: "1",
      value: val !== undefined && val !== null ? String(val) : "",
      disabled,
    });
    input.addEventListener("input", () => {
      setLayoutOverrideField(target, prop, input.value === "" ? "" : Number(input.value));
      notifyEdit();
      if (!overridden) {
        input.closest(".addon-override-field")?.classList.add("is-overridden");
      }
    });
    return h(
      "div",
      { className: `form-group addon-override-field${overridden ? " is-overridden" : ""}`, style: { marginBottom: 0 } },
      renderFieldHead(label, id, overridden, () => {
        clearLayoutOverrideField(target, prop);
        onMutate();
        onRerender();
      }),
      input,
      h("span", { className: "text-muted text-sm mono" }, t("addon.popup_tv.targetAppearanceEffective", { val: sharedVal ?? "—" })),
      makeErrEl(`appearance.layout.${prop}`),
    );
  }

  function layoutColorField(prop, label) {
    const id = `addon-target-${tid}-layout-${prop}`;
    const overridden = Object.prototype.hasOwnProperty.call(layoutOverride, prop);
    const val = String(overridden ? layoutOverride[prop] : effLayout[prop] || "");
    const sharedVal = String(baseLayout[prop] || "");
    const swatch = h("span", { className: "addon-color-swatch" });
    const syncSwatch = (colorStr) => {
      const s = String(colorStr || "").trim();
      if (APPEARANCE_HEX_COLOR_RE.test(s)) {
        swatch.style.backgroundColor = s;
        swatch.classList.remove("addon-swatch-empty");
      } else {
        swatch.style.backgroundColor = "transparent";
        swatch.classList.add("addon-swatch-empty");
      }
    };
    syncSwatch(val);

    const input = h("input", {
      type: "text",
      className: "input mono",
      id,
      maxlength: "7",
      value: val,
      placeholder: t("addon.popup_tv.colorPlaceholder"),
      disabled,
    });
    input.addEventListener("input", () => {
      setLayoutOverrideField(target, prop, input.value);
      syncSwatch(input.value);
      notifyEdit();
      if (!overridden) {
        input.closest(".addon-override-field")?.classList.add("is-overridden");
      }
    });
    return h(
      "div",
      { className: `form-group addon-override-field${overridden ? " is-overridden" : ""}`, style: { marginBottom: 0 } },
      renderFieldHead(label, id, overridden, () => {
        clearLayoutOverrideField(target, prop);
        onMutate();
        onRerender();
      }),
      h("div", { className: "addon-color-wrap" }, swatch, input),
      h("span", { className: "text-muted text-sm mono" }, t("addon.popup_tv.targetAppearanceEffective", { val: sharedVal || "—" })),
      makeErrEl(`appearance.layout.${prop}`),
    );
  }

  // Position select
  const posId = `addon-target-${tid}-layout-position`;
  const posOverridden = Object.prototype.hasOwnProperty.call(layoutOverride, "position");
  const posVal = posOverridden ? layoutOverride.position : effLayout.position;
  const posSelect = h(
    "select",
    { className: "select", id: posId, disabled },
    ...APPEARANCE_POSITION_KEYS.map((p) =>
      h("option", { value: String(p), selected: Number(posVal) === p }, t(`addon.popup_tv.pos${p}`)),
    ),
  );
  posSelect.addEventListener("change", () => {
    setLayoutOverrideField(target, "position", Number(posSelect.value));
    onMutate();
    onRerender();
  });

  // Animation select
  const animId = `addon-target-${tid}-layout-animation`;
  const animOverridden = Object.prototype.hasOwnProperty.call(layoutOverride, "animation");
  const animVal = animOverridden ? layoutOverride.animation : effLayout.animation;
  const animSelect = h(
    "select",
    { className: "select", id: animId, disabled },
    ...APPEARANCE_ANIMATIONS.map((a) =>
      h("option", { value: a, selected: animVal === a }, t(`addon.popup_tv.anim_${a}`)),
    ),
  );
  animSelect.addEventListener("change", () => {
    setLayoutOverrideField(target, "animation", animSelect.value);
    onMutate();
    onRerender();
  });

  // Opacity slider
  const opId = `addon-target-${tid}-layout-opacity`;
  const opOverridden = Object.prototype.hasOwnProperty.call(layoutOverride, "opacity");
  const opVal = opOverridden ? Number(layoutOverride.opacity) : Number(effLayout.opacity ?? 0.6);
  const opReadout = h("span", { className: "mono addon-range-value" }, Number.isFinite(opVal) ? opVal.toFixed(2) : "—");
  const opInput = h("input", {
    type: "range",
    className: "addon-range",
    id: opId,
    min: "0.1",
    max: "1.0",
    step: "0.05",
    value: String(Number.isFinite(opVal) ? opVal : 0.6),
    disabled,
  });
  opInput.addEventListener("input", () => {
    const v = Number(opInput.value);
    setLayoutOverrideField(target, "opacity", v);
    opReadout.textContent = v.toFixed(2);
    notifyEdit();
    if (!opOverridden) {
      opInput.closest(".addon-override-field")?.classList.add("is-overridden");
    }
  });

  // Dismiss screensaver select (Inherit / On / Off)
  const dsId = `addon-target-${tid}-layout-dismiss`;
  const dsOverridden = Object.prototype.hasOwnProperty.call(layoutOverride, "dismiss_screensaver");
  const dsCurrentMode = dsOverridden ? (layoutOverride.dismiss_screensaver ? "on" : "off") : "inherit";
  const dsSharedLabel = t(baseLayout.dismiss_screensaver ? "addon.popup_tv.on" : "addon.popup_tv.off");
  const dsSelect = h(
    "select",
    { className: "select", id: dsId, disabled },
    h("option", { value: "inherit", selected: dsCurrentMode === "inherit" }, t("addon.popup_tv.targetAppearanceBoolInherit", { val: dsSharedLabel })),
    h("option", { value: "on", selected: dsCurrentMode === "on" }, t("addon.popup_tv.on")),
    h("option", { value: "off", selected: dsCurrentMode === "off" }, t("addon.popup_tv.off")),
  );
  dsSelect.addEventListener("change", () => {
    if (dsSelect.value === "inherit") {
      clearLayoutOverrideField(target, "dismiss_screensaver");
    } else {
      setLayoutOverrideField(target, "dismiss_screensaver", dsSelect.value === "on");
    }
    onMutate();
    onRerender();
  });

  const layoutSection = h(
    "div",
    { className: "addon-override-section" },
    h(
      "div",
      { className: "addon-override-section-head" },
      h(
        "div",
        null,
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.targetAppearanceLayoutTitle")),
        h("p", { className: "text-muted text-sm", style: { margin: "4px 0 0" } }, t("addon.popup_tv.targetAppearanceLayoutHint")),
      ),
      hasAnyLayoutOverride && !disabled
        ? h(
            "button",
            {
              type: "button",
              className: "btn btn-sm",
              onClick: () => {
                if (target.appearance) delete target.appearance.layout;
                onMutate();
                onRerender();
              },
            },
            t("addon.popup_tv.targetAppearanceResetAllLayout"),
          )
        : null,
    ),
    h(
      "div",
      { className: "addon-form-grid addon-form-grid-3" },
      h(
        "div",
        { className: `form-group addon-override-field${posOverridden ? " is-overridden" : ""}`, style: { marginBottom: 0 } },
        renderFieldHead(t("addon.popup_tv.positionLabel"), posId, posOverridden, () => {
          clearLayoutOverrideField(target, "position");
          onMutate();
          onRerender();
        }),
        posSelect,
        h("span", { className: "text-muted text-sm mono" }, t("addon.popup_tv.targetAppearanceEffective", { val: t(`addon.popup_tv.pos${baseLayout.position ?? 0}`) })),
        makeErrEl("appearance.layout.position"),
      ),
      h(
        "div",
        { className: `form-group addon-override-field${animOverridden ? " is-overridden" : ""}`, style: { marginBottom: 0 } },
        renderFieldHead(t("addon.popup_tv.animationLabel"), animId, animOverridden, () => {
          clearLayoutOverrideField(target, "animation");
          onMutate();
          onRerender();
        }),
        animSelect,
        h("span", { className: "text-muted text-sm mono" }, t("addon.popup_tv.targetAppearanceEffective", { val: t(`addon.popup_tv.anim_${baseLayout.animation || "none"}`) })),
        makeErrEl("appearance.layout.animation"),
      ),
      h(
        "div",
        { className: `form-group addon-override-field${opOverridden ? " is-overridden" : ""}`, style: { marginBottom: 0 } },
        renderFieldHead(t("addon.popup_tv.opacityLabel"), opId, opOverridden, () => {
          clearLayoutOverrideField(target, "opacity");
          onMutate();
          onRerender();
        }),
        h("div", { className: "addon-range-row" }, opInput, opReadout),
        h("span", { className: "text-muted text-sm mono" }, t("addon.popup_tv.targetAppearanceEffective", { val: Number(baseLayout.opacity ?? 0.6).toFixed(2) })),
        makeErrEl("appearance.layout.opacity"),
      ),
    ),
    h(
      "div",
      { className: "addon-form-grid addon-form-grid-4" },
      layoutNumField("width", t("addon.popup_tv.widthLabel"), 160, 960),
      layoutNumField("height", t("addon.popup_tv.heightLabel"), 90, 540),
      layoutNumField("cornerRadius", t("addon.popup_tv.cornerRadiusLabel"), 0, 40),
      layoutNumField("padding", t("addon.popup_tv.paddingLabel"), 0, 64),
    ),
    h(
      "div",
      { className: "addon-form-grid addon-form-grid-3" },
      layoutNumField("duration_s", t("addon.popup_tv.durationLabel"), 0, 600),
      layoutNumField("titleSize", t("addon.popup_tv.titleSizeLabel"), 6, 48),
      layoutNumField("messageSize", t("addon.popup_tv.messageSizeLabel"), 0, 36),
    ),
    h(
      "div",
      { className: "addon-form-grid addon-form-grid-3" },
      layoutColorField("titleColor", t("addon.popup_tv.titleColorLabel")),
      layoutColorField("messageColor", t("addon.popup_tv.messageColorLabel")),
      layoutColorField("backgroundColor", t("addon.popup_tv.backgroundColorLabel")),
    ),
    h(
      "div",
      { className: `form-group addon-override-field${dsOverridden ? " is-overridden" : ""}`, style: { marginBottom: 0, maxWidth: "360px" } },
      renderFieldHead(t("addon.popup_tv.dismissScreensaverLabel"), dsId, dsOverridden, () => {
        clearLayoutOverrideField(target, "dismiss_screensaver");
        onMutate();
        onRerender();
      }),
      dsSelect,
      h("span", { className: "text-muted text-sm" }, t("addon.popup_tv.dismissScreensaverHint")),
    ),
  );
  children.push(layoutSection);

  // Per-group partial overrides
  const groupsOverride =
    target.appearance && target.appearance.groups && typeof target.appearance.groups === "object"
      ? target.appearance.groups
      : {};
  const groupCardsWrap = h("div", { className: "addon-groups-grid" });

  for (const gKey of groupOrder) {
    const baseG = baseGroups[gKey] || {};
    const effG = effGroups[gKey] || {};
    const gPatch = groupsOverride[gKey] && typeof groupsOverride[gKey] === "object" ? groupsOverride[gKey] : {};
    const hasGroupOverride = Object.keys(gPatch).length > 0;
    const mode = groupModes[gKey] || effG.mode || "once";
    const isOnce = mode === "once";
    const modeBadgeCls = mode === "persist" ? "badge-warn" : mode === "none" ? "badge-neutral" : "badge-info";

    // Enabled select (Inherit / On / Off)
    const enId = `addon-target-${tid}-group-${gKey}-enabled`;
    const enOverridden = Object.prototype.hasOwnProperty.call(gPatch, "enabled");
    const enCurrentMode = enOverridden ? (gPatch.enabled ? "on" : "off") : "inherit";
    const enSharedLabel = t(baseG.enabled ? "addon.popup_tv.on" : "addon.popup_tv.off");
    const enSelect = h(
      "select",
      { className: "select", id: enId, disabled },
      h("option", { value: "inherit", selected: enCurrentMode === "inherit" }, t("addon.popup_tv.targetAppearanceBoolInherit", { val: enSharedLabel })),
      h("option", { value: "on", selected: enCurrentMode === "on" }, t("addon.popup_tv.on")),
      h("option", { value: "off", selected: enCurrentMode === "off" }, t("addon.popup_tv.off")),
    );
    enSelect.addEventListener("change", () => {
      if (enSelect.value === "inherit") {
        clearGroupOverrideField(target, gKey, "enabled");
      } else {
        setGroupOverrideField(target, gKey, "enabled", enSelect.value === "on");
      }
      onMutate();
      onRerender();
    });

    // Duration input
    const durId = `addon-target-${tid}-group-${gKey}-dur`;
    const durOverridden = Object.prototype.hasOwnProperty.call(gPatch, "duration_s");
    const durVal = isOnce ? (durOverridden ? gPatch.duration_s : effG.duration_s ?? 0) : 0;
    const durInput = h("input", {
      type: "number",
      className: "input mono",
      id: durId,
      min: "0",
      max: "600",
      step: "1",
      value: durVal !== undefined && durVal !== null ? String(durVal) : "",
      disabled: disabled || !isOnce,
    });
    durInput.addEventListener("input", () => {
      setGroupOverrideField(target, gKey, "duration_s", durInput.value === "" ? "" : Number(durInput.value));
      notifyEdit();
      if (!durOverridden) {
        durInput.closest(".addon-override-field")?.classList.add("is-overridden");
      }
    });

    const tplField = (field, label) => {
      const fId = `addon-target-${tid}-group-${gKey}-${field}`;
      const fOverridden = Object.prototype.hasOwnProperty.call(gPatch, field);
      const val = String(fOverridden ? gPatch[field] : effG[field] || "");
      const sharedVal = String(baseG[field] || "");
      const input = h("input", {
        type: "text",
        className: "input",
        id: fId,
        maxlength: "200",
        value: val,
        placeholder: t("addon.popup_tv.groupTemplatePlaceholder"),
        disabled,
      });
      input.addEventListener("input", () => {
        setGroupOverrideField(target, gKey, field, input.value);
        notifyEdit();
        if (!fOverridden) {
          input.closest(".addon-override-field")?.classList.add("is-overridden");
        }
      });
      return h(
        "div",
        { className: `form-group addon-override-field${fOverridden ? " is-overridden" : ""}`, style: { marginBottom: 0 } },
        renderFieldHead(label, fId, fOverridden, () => {
          clearGroupOverrideField(target, gKey, field);
          onMutate();
          onRerender();
        }),
        input,
        h("span", { className: "text-muted text-sm" }, t("addon.popup_tv.targetAppearanceEffective", { val: sharedVal || "—" })),
        makeErrEl(`appearance.groups.${gKey}.${field}`),
      );
    };

    groupCardsWrap.appendChild(
      h(
        "div",
        { className: `addon-group-card addon-override-group-card${hasGroupOverride ? " is-overridden" : ""}` },
        h(
          "div",
          { className: "addon-group-head" },
          h(
            "div",
            { className: "flex-row", style: { flexWrap: "wrap", gap: "8px" } },
            h("strong", null, t(`addon.popup_tv.group_${gKey}`)),
            h("span", { className: `badge ${modeBadgeCls} mono` }, t("addon.popup_tv.modeBadge", { mode: t(`addon.popup_tv.mode_${mode}`) })),
            h(
              "span",
              { className: `badge ${hasGroupOverride ? "badge-info" : "badge-neutral"}` },
              t(hasGroupOverride ? "addon.popup_tv.targetAppearanceBadgeOverridden" : "addon.popup_tv.targetAppearanceBadgeInherited"),
            ),
          ),
          hasGroupOverride && !disabled
            ? h(
                "button",
                {
                  type: "button",
                  className: "btn btn-sm",
                  onClick: () => {
                    if (target.appearance && target.appearance.groups) {
                      delete target.appearance.groups[gKey];
                      if (Object.keys(target.appearance.groups).length === 0) {
                        delete target.appearance.groups;
                      }
                    }
                    onMutate();
                    onRerender();
                  },
                },
                t("addon.popup_tv.targetAppearanceResetAllGroup"),
              )
            : null,
        ),
        h(
          "div",
          { className: "addon-form-grid addon-form-grid-2" },
          h(
            "div",
            { className: `form-group addon-override-field${enOverridden ? " is-overridden" : ""}`, style: { marginBottom: 0 } },
            renderFieldHead(t("addon.popup_tv.groupEnabledLabel"), enId, enOverridden, () => {
              clearGroupOverrideField(target, gKey, "enabled");
              onMutate();
              onRerender();
            }),
            enSelect,
          ),
          h(
            "div",
            { className: `form-group addon-override-field${durOverridden ? " is-overridden" : ""}`, style: { marginBottom: 0 } },
            renderFieldHead(t("addon.popup_tv.groupDurationLabel"), durId, durOverridden, () => {
              clearGroupOverrideField(target, gKey, "duration_s");
              onMutate();
              onRerender();
            }),
            durInput,
            !isOnce
              ? h("span", { className: "text-muted text-sm" }, t("addon.popup_tv.groupDurationPersistHint"))
              : h("span", { className: "text-muted text-sm mono" }, t("addon.popup_tv.targetAppearanceEffective", { val: baseG.duration_s ?? 0 })),
            makeErrEl(`appearance.groups.${gKey}.duration_s`),
          ),
        ),
        h(
          "div",
          { className: "addon-form-grid addon-form-grid-2" },
          tplField("title_en", t("addon.popup_tv.titleEnLabel")),
          tplField("title_id", t("addon.popup_tv.titleIdLabel")),
        ),
        h(
          "div",
          { className: "addon-form-grid addon-form-grid-2" },
          tplField("message_en", t("addon.popup_tv.messageEnLabel")),
          tplField("message_id", t("addon.popup_tv.messageIdLabel")),
        ),
      ),
    );
  }

  children.push(
    h(
      "div",
      { className: "addon-override-section" },
      h(
        "div",
        { className: "addon-override-section-head" },
        h(
          "div",
          null,
          h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.targetAppearanceGroupsTitle")),
          h("p", { className: "text-muted text-sm", style: { margin: "4px 0 0" } }, t("addon.popup_tv.targetAppearanceGroupsHint")),
        ),
      ),
      h(
        "div",
        { className: "alert alert-info", style: { marginBottom: 0 } },
        icon("alert", 15),
        h("span", null, t("addon.popup_tv.placeholdersHelp")),
      ),
      groupCardsWrap,
    ),
  );

  return h("div", { className: "stack", role: "tabpanel" }, ...children);
}

/**
 * Render the Target detail subpage with tabs: Info, Connection, Behavior, Appearance.
 */
export function renderTargetSubpage({
  target,
  activeTab = "info",
  onTabChange,
  onBack,
  writable = false,
  isTargetUnsaved = false,
  probeState = { loading: false, error: "", result: null },
  onProbe,
  health = null,
  healthLoading = false,
  onRefreshHealth,
  onMutate,
  onRerender,
  onTestTarget,
  testSending = false,
  canDelete = false,
  onDelete,
  makeToggle,
  baseConfig = null,
  groupOrder = [],
  groupModes = {},
  appearancePreviewEl = null,
}) {
  const ro = !writable;
  const tid = target.id;
  const hStatus = healthBadgeInfo(health, healthLoading);

  const tabDefs = [
    { id: "info", label: t("addon.popup_tv.targetTabInfo") },
    { id: "connection", label: t("addon.popup_tv.targetTabConnection") },
    { id: "behavior", label: t("addon.popup_tv.targetTabBehavior") },
    { id: "appearance", label: t("addon.popup_tv.targetTabAppearance") },
  ];

  const tabsBar = h(
    "div",
    { className: "addon-subpage-tabs", role: "tablist", "aria-label": target.name || tid },
    ...tabDefs.map((tab) => {
      const selected = activeTab === tab.id;
      return h(
        "button",
        {
          type: "button",
          role: "tab",
          className: `btn btn-sm addon-subpage-tab${selected ? " is-active btn-primary" : ""}`,
          "aria-selected": selected ? "true" : "false",
          onClick: () => onTabChange(tab.id),
        },
        tab.label,
      );
    }),
  );

  // Target health strip
  const healthStrip = h(
    "div",
    { className: "addon-target-health-strip" },
    h(
      "div",
      { className: "flex-row", style: { flexWrap: "wrap", gap: "8px" } },
      h(
        "span",
        { className: `badge ${hStatus.cls}` },
        h("span", { className: `dot ${hStatus.dot}`, "aria-hidden": "true" }),
        hStatus.label,
      ),
      health && health.reachable
        ? h("span", { className: "chip" }, t(health.screen_on ? "addon.popup_tv.targetsScreenOn" : "addon.popup_tv.targetsScreenOff"))
        : null,
      health && health.dreaming
        ? h("span", { className: "chip" }, t("addon.popup_tv.targetsDreaming"))
        : null,
      health && health.cached
        ? h("span", { className: "badge badge-neutral" }, t("addon.popup_tv.targetsCached"))
        : null,
      health && health.checked_at
        ? h("span", { className: "text-muted text-sm mono" }, t("addon.popup_tv.targetsCheckedAt", { time: health.checked_at }))
        : null,
      health && health.last_popup_at
        ? h("span", { className: "text-muted text-sm mono" }, t("addon.popup_tv.targetsLastPopup", { time: health.last_popup_at }))
        : null,
    ),
    h(
      "button",
      {
        type: "button",
        className: "btn btn-sm",
        disabled: Boolean(healthLoading),
        onClick: onRefreshHealth,
      },
      icon("refresh", 14),
      t("addon.popup_tv.targetHealthRefresh"),
    ),
  );

  // Tab body
  let tabBody = null;
  if (activeTab === "info") {
    let probeContent;
    if (probeState.loading) {
      probeContent = h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.targetProbeLoading"));
    } else if (probeState.error) {
      probeContent = h(
        "div",
        { className: "alert alert-danger", role: "alert", style: { marginBottom: 0 } },
        icon("alert", 15),
        h("span", null, t("addon.popup_tv.targetProbeFailed", { message: probeState.error })),
      );
    } else if (probeState.result) {
      probeContent = renderProbeResult(probeState.result);
    } else {
      probeContent = h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.targetProbeEmpty"));
    }

    tabBody = h(
      "div",
      { className: "stack", role: "tabpanel" },
      h(
        "div",
        { className: "flex-row", style: { justifyContent: "space-between", flexWrap: "wrap", gap: "8px" } },
        h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.wizardProbeNote")),
        h(
          "button",
          {
            type: "button",
            className: "btn btn-sm btn-primary",
            disabled: Boolean(probeState.loading),
            onClick: onProbe,
          },
          icon("refresh", 14),
          t(probeState.loading ? "addon.popup_tv.targetProbeRefreshing" : "addon.popup_tv.targetProbeBtn"),
        ),
      ),
      isTargetUnsaved
        ? h(
            "div",
            { className: "alert alert-info", style: { marginBottom: 0 } },
            icon("alert", 15),
            h("span", null, t("addon.popup_tv.targetUnsavedProbeHint")),
          )
        : null,
      probeContent,
    );
  } else if (activeTab === "connection") {
    const nameInput = h("input", {
      type: "text",
      className: "input",
      id: `addon-target-${tid}-name`,
      value: String(target.name || ""),
      maxlength: "64",
      placeholder: t("addon.popup_tv.targetNamePlaceholder"),
      disabled: ro,
    });
    nameInput.addEventListener("input", () => {
      target.name = nameInput.value;
      onMutate();
    });

    const timeoutInput = h("input", {
      type: "number",
      className: "input mono",
      id: `addon-target-${tid}-timeout`,
      min: "0.5",
      max: "5.0",
      step: "0.1",
      value: String(target.timeout_s ?? 1.5),
      disabled: ro,
    });
    timeoutInput.addEventListener("input", () => {
      target.timeout_s = timeoutInput.value === "" ? "" : Number(timeoutInput.value);
      onMutate();
    });

    const adbInput = h("input", {
      type: "text",
      className: "input mono",
      id: `addon-target-${tid}-adb`,
      value: target.adb_serial || "",
      maxlength: "100",
      placeholder: t("addon.popup_tv.targetAdbSerialPlaceholder"),
      disabled: ro,
    });
    adbInput.addEventListener("input", () => {
      const val = adbInput.value.trim();
      target.adb_serial = val === "" ? null : val;
      onMutate();
    });

    const candEditor = buildCandidatesEditor({
      candidates: target.candidates,
      disabled: ro,
      idPrefix: `target-${tid}`,
      onChange: onMutate,
    });

    tabBody = h(
      "div",
      { className: "stack", role: "tabpanel" },
      makeToggle(
        t("addon.popup_tv.targetEnabledLabel"),
        target.enabled,
        ro,
        (val) => {
          target.enabled = val;
          onMutate();
        },
        t("addon.popup_tv.targetEnabledHint"),
      ),
      h(
        "div",
        { className: "addon-form-grid addon-form-grid-2" },
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: `addon-target-${tid}-name` }, t("addon.popup_tv.targetNameLabel")),
          nameInput,
        ),
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label" }, t("addon.popup_tv.targetIdLabel")),
          h("input", { type: "text", className: "input mono", value: tid, disabled: true }),
        ),
      ),
      h(
        "div",
        { className: "addon-form-grid addon-form-grid-2" },
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: `addon-target-${tid}-timeout` }, t("addon.popup_tv.targetTimeoutLabel")),
          timeoutInput,
          h("span", { className: "text-muted text-sm" }, t("addon.popup_tv.targetTimeoutHint")),
        ),
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: `addon-target-${tid}-adb` }, t("addon.popup_tv.targetAdbSerialLabel")),
          adbInput,
          h("span", { className: "text-muted text-sm" }, t("addon.popup_tv.targetAdbSerialHint")),
        ),
      ),
      h(
        "div",
        { className: "stack", style: { gap: "8px" } },
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.targetCandidatesTitle")),
        h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.targetCandidatesHint")),
        candEditor,
      ),
    );
  } else if (activeTab === "appearance") {
    tabBody = renderTargetAppearanceTab({
      target,
      baseConfig,
      groupOrder,
      groupModes,
      disabled: ro,
      onMutate,
      onRerender: onRerender || (() => onTabChange("appearance")),
      appearancePreviewEl,
    });
  } else {
    tabBody = h(
      "div",
      { className: "stack", role: "tabpanel" },
      makeToggle(
        t("addon.popup_tv.targetAllowDreamingLabel"),
        target.allow_dreaming,
        ro,
        (val) => {
          target.allow_dreaming = val;
          onMutate();
        },
        t("addon.popup_tv.targetAllowDreamingHint"),
      ),
      makeToggle(
        t("addon.popup_tv.targetWakeWhenOffLabel"),
        target.wake_when_off,
        ro,
        (val) => {
          target.wake_when_off = val;
          onMutate();
        },
        t("addon.popup_tv.targetWakeWhenOffHint"),
      ),
    );
  }

  return h(
    "section",
    { className: "card stack addon-subpage" },
    h(
      "div",
      { className: "addon-subpage-top" },
      h(
        "button",
        {
          type: "button",
          className: "btn btn-sm",
          onClick: onBack,
        },
        icon("arrowLeft", 14),
        t("addon.popup_tv.targetBack"),
      ),
      h(
        "div",
        { className: "addon-header-actions" },
        h(
          "button",
          {
            type: "button",
            className: "btn btn-sm btn-primary",
            disabled: ro || Boolean(testSending),
            onClick: onTestTarget,
          },
          icon("tv", 14),
          t(testSending ? "addon.popup_tv.testSending" : "addon.popup_tv.targetTestBtn"),
        ),
        h(
          "button",
          {
            type: "button",
            className: "btn btn-sm",
            disabled: ro || !canDelete,
            title: !canDelete ? t("addon.popup_tv.targetRemoveLastHint") : "",
            onClick: onDelete,
          },
          t("addon.popup_tv.targetRemoveBtn"),
        ),
      ),
    ),
    h(
      "div",
      { className: "flex-row", style: { flexWrap: "wrap", gap: "8px" } },
      h("h3", { className: "card-title", style: { margin: 0 } }, target.name || tid),
      h("span", { className: "badge badge-neutral mono" }, tid),
      h("span", { className: "chip mono" }, t("addon.popup_tv.targetsKindBadge", { kind: target.kind || "pipup" })),
      h("span", { className: `badge ${target.enabled ? "badge-ok" : "badge-neutral"}` }, t(target.enabled ? "addon.popup_tv.enabled" : "addon.popup_tv.disabled")),
      h(
        "span",
        { className: `badge ${hasAppearanceOverrides(target) ? "badge-info" : "badge-neutral"}` },
        t(hasAppearanceOverrides(target) ? "addon.popup_tv.previewTargetOverrideActive" : "addon.popup_tv.previewTargetInherited"),
      ),
    ),
    healthStrip,
    tabsBar,
    tabBody,
  );
}

/**
 * Open the Add-Target wizard modal.
 * Supports read-only probing before appending a validated unique target to draft config.
 */
export function openAddTargetWizard({
  existingIds = [],
  writable = false,
  onProbe,
  onAdd,
  onClose,
  makeToggle,
}) {
  const modalRoot = document.getElementById("modal-root") || document.body;
  clearEl(modalRoot);

  const draft = {
    name: "",
    id: "",
    kind: "pipup",
    enabled: true,
    candidates: [{ url: "", media_base: "" }],
    timeout_s: 1.5,
    allow_dreaming: false,
    wake_when_off: false,
    adb_serial: "",
    appearance: null,
  };

  let idManuallyEdited = false;
  let fieldErrors = {};
  let probing = false;
  let probeResult = null;
  let probeError = "";
  let closed = false;

  const formErrorBanner = h("div", { className: "alert alert-danger", role: "alert", style: { display: "none" } });
  const probeContainer = h("div", { className: "addon-wizard-probe-area" });
  const candidatesWrap = h("div");

  const nameErrorEl = h("div", { className: "addon-field-error", role: "alert", style: { display: "none" } });
  const idErrorEl = h("div", { className: "addon-field-error", role: "alert", style: { display: "none" } });
  const timeoutErrorEl = h("div", { className: "addon-field-error", role: "alert", style: { display: "none" } });
  const adbErrorEl = h("div", { className: "addon-field-error", role: "alert", style: { display: "none" } });

  function renderFieldErrors() {
    const show = (el, msg) => {
      if (msg) {
        el.textContent = msg;
        el.style.display = "block";
      } else {
        el.textContent = "";
        el.style.display = "none";
      }
    };
    show(nameErrorEl, fieldErrors.name);
    show(idErrorEl, fieldErrors.id);
    show(timeoutErrorEl, fieldErrors.timeout_s);
    show(adbErrorEl, fieldErrors.adb_serial);

    if (Object.keys(fieldErrors).length > 0) {
      formErrorBanner.textContent = t("addon.popup_tv.targetErrSummary");
      formErrorBanner.style.display = "flex";
    } else {
      formErrorBanner.style.display = "none";
    }
  }

  function renderCandidates() {
    clearEl(candidatesWrap);
    candidatesWrap.appendChild(
      buildCandidatesEditor({
        candidates: draft.candidates,
        disabled: false,
        fieldErrors,
        idPrefix: "wizard",
        onChange: () => {
          // Keep values synced
        },
      }),
    );
  }

  function renderProbeArea() {
    clearEl(probeContainer);
    if (probing) {
      probeContainer.appendChild(h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.targetProbeLoading")));
      return;
    }
    if (probeError) {
      probeContainer.appendChild(
        h(
          "div",
          { className: "alert alert-danger", role: "alert", style: { marginBottom: 0 } },
          icon("alert", 15),
          h("span", null, t("addon.popup_tv.targetProbeFailed", { message: probeError })),
        ),
      );
      return;
    }
    if (probeResult) {
      probeContainer.appendChild(renderProbeResult(probeResult));
    }
  }

  const nameInput = h("input", {
    type: "text",
    className: "input",
    id: "wizard-target-name",
    maxlength: "64",
    placeholder: t("addon.popup_tv.targetNamePlaceholder"),
  });
  const idInput = h("input", {
    type: "text",
    className: "input mono",
    id: "wizard-target-id",
    maxlength: "32",
    placeholder: t("addon.popup_tv.targetIdPlaceholder"),
  });

  nameInput.addEventListener("input", () => {
    draft.name = nameInput.value;
    if (!idManuallyEdited) {
      draft.id = slugifyTargetId(draft.name);
      idInput.value = draft.id;
    }
  });
  idInput.addEventListener("input", () => {
    idManuallyEdited = true;
    draft.id = idInput.value.trim().toLowerCase();
  });

  const timeoutInput = h("input", {
    type: "number",
    className: "input mono",
    id: "wizard-target-timeout",
    min: "0.5",
    max: "5.0",
    step: "0.1",
    value: String(draft.timeout_s),
  });
  timeoutInput.addEventListener("input", () => {
    draft.timeout_s = timeoutInput.value === "" ? "" : Number(timeoutInput.value);
  });

  const adbInput = h("input", {
    type: "text",
    className: "input mono",
    id: "wizard-target-adb",
    maxlength: "100",
    placeholder: t("addon.popup_tv.targetAdbSerialPlaceholder"),
  });
  adbInput.addEventListener("input", () => {
    draft.adb_serial = adbInput.value.trim();
  });

  const probeBtn = h(
    "button",
    { type: "button", className: "btn" },
    t("addon.popup_tv.wizardProbeBtn"),
  );
  const cancelBtn = h(
    "button",
    { type: "button", className: "btn" },
    t("addon.popup_tv.cancel"),
  );
  const addBtn = h(
    "button",
    { type: "button", className: "btn btn-primary", disabled: !writable },
    t("addon.popup_tv.wizardAddBtn"),
  );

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

  probeBtn.addEventListener("click", async () => {
    const check = validateTargetDraft(
      { ...draft, name: draft.name || "probe", id: draft.id || "probe" },
      existingIds,
      { checkId: false },
    );
    const probeFieldErrors = {};
    for (const [k, v] of Object.entries(check.fieldErrors)) {
      if (k === "adb_serial" || k === "candidates" || k.startsWith("candidates[")) {
        probeFieldErrors[k] = v;
      }
    }
    fieldErrors = probeFieldErrors;
    renderFieldErrors();
    renderCandidates();
    if (Object.keys(probeFieldErrors).length > 0) return;

    probing = true;
    probeError = "";
    probeBtn.disabled = true;
    probeBtn.textContent = t("addon.popup_tv.wizardProbing");
    renderProbeArea();
    try {
      const payload = {
        candidates: draft.candidates.map((c) => ({
          url: String(c.url || "").trim(),
          media_base: String(c.media_base || "").trim(),
        })),
      };
      if (draft.adb_serial) {
        payload.adb_serial = draft.adb_serial;
      }
      probeResult = await onProbe(payload);
    } catch (err) {
      probeResult = null;
      probeError = (err && err.message) || "";
    } finally {
      probing = false;
      probeBtn.disabled = false;
      probeBtn.textContent = t("addon.popup_tv.wizardProbeBtn");
      renderProbeArea();
    }
  });

  addBtn.addEventListener("click", () => {
    if (!writable) return;
    const normalized = {
      id: String(draft.id || "").trim(),
      name: String(draft.name || "").trim(),
      kind: "pipup",
      enabled: true,
      candidates: draft.candidates.map((c) => ({
        url: String(c.url || "").trim(),
        media_base: String(c.media_base || "").trim(),
      })),
      timeout_s: Number(draft.timeout_s),
      allow_dreaming: Boolean(draft.allow_dreaming),
      wake_when_off: Boolean(draft.wake_when_off),
      adb_serial: draft.adb_serial ? String(draft.adb_serial).trim() : null,
      appearance: null,
    };
    const check = validateTargetDraft(normalized, existingIds, { checkId: true });
    fieldErrors = check.fieldErrors;
    renderFieldErrors();
    renderCandidates();
    if (!check.valid) return;
    onAdd(normalized);
    close();
  });

  renderCandidates();
  renderProbeArea();

  const backdrop = h("div", {
    className: "modal-backdrop",
    onClick: (e) => {
      if (e.target === backdrop) close();
    },
  });

  const dialog = h(
    "div",
    {
      className: "modal p2b-modal addon-wizard-modal",
      role: "dialog",
      "aria-modal": "true",
      "aria-labelledby": "addon-wizard-title",
    },
    h(
      "div",
      { className: "modal-header" },
      h(
        "div",
        null,
        h("h2", { id: "addon-wizard-title", className: "modal-title" }, t("addon.popup_tv.wizardTitle")),
        h("p", { className: "section-subtitle", style: { margin: "2px 0 0" } }, t("addon.popup_tv.wizardSubtitle")),
      ),
      h(
        "button",
        {
          type: "button",
          className: "icon-btn",
          "aria-label": t("addon.popup_tv.wizardCloseAria"),
          onClick: close,
        },
        icon("close", 16),
      ),
    ),
    h(
      "div",
      { className: "modal-body stack addon-wizard-body" },
      !writable
        ? h(
            "div",
            { className: "alert alert-warn", style: { marginBottom: 0 } },
            icon("eye", 15),
            h("span", null, t("addon.popup_tv.wizardReadOnlyNote")),
          )
        : null,
      formErrorBanner,
      h(
        "div",
        { className: "addon-form-grid addon-form-grid-2" },
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: "wizard-target-name" }, t("addon.popup_tv.targetNameLabel")),
          nameInput,
          nameErrorEl,
        ),
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: "wizard-target-id" }, t("addon.popup_tv.targetIdLabel")),
          idInput,
          h("span", { className: "text-muted text-sm" }, t("addon.popup_tv.targetIdHint")),
          idErrorEl,
        ),
      ),
      h(
        "div",
        { className: "stack", style: { gap: "8px" } },
        h("h4", { className: "addon-probe-section-title" }, t("addon.popup_tv.targetCandidatesTitle")),
        h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.targetCandidatesHint")),
        candidatesWrap,
      ),
      h(
        "div",
        { className: "addon-form-grid addon-form-grid-2" },
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: "wizard-target-timeout" }, t("addon.popup_tv.targetTimeoutLabel")),
          timeoutInput,
          h("span", { className: "text-muted text-sm" }, t("addon.popup_tv.targetTimeoutHint")),
          timeoutErrorEl,
        ),
        h(
          "div",
          { className: "form-group", style: { marginBottom: 0 } },
          h("label", { className: "form-label", htmlFor: "wizard-target-adb" }, t("addon.popup_tv.targetAdbSerialLabel")),
          adbInput,
          h("span", { className: "text-muted text-sm" }, t("addon.popup_tv.targetAdbSerialHint")),
          adbErrorEl,
        ),
      ),
      makeToggle(
        t("addon.popup_tv.targetAllowDreamingLabel"),
        draft.allow_dreaming,
        false,
        (val) => {
          draft.allow_dreaming = val;
        },
        t("addon.popup_tv.targetAllowDreamingHint"),
      ),
      makeToggle(
        t("addon.popup_tv.targetWakeWhenOffLabel"),
        draft.wake_when_off,
        false,
        (val) => {
          draft.wake_when_off = val;
        },
        t("addon.popup_tv.targetWakeWhenOffHint"),
      ),
      h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("addon.popup_tv.wizardProbeNote")),
      probeContainer,
    ),
    h("div", { className: "p2b-modal-footer addon-wizard-footer" }, probeBtn, cancelBtn, addBtn),
  );

  backdrop.appendChild(dialog);
  modalRoot.appendChild(backdrop);
  nameInput.focus();

  return close;
}
