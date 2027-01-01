/**
 * Config view — Phase 1.1 (read-only) + Phase 2A (guarded editable settings store).
 * Preserves full Phase 1.1 read-only behavior when `writes_enabled` is false/absent.
 * When `writes_enabled` is true:
 * - Items with `editable: true` render active range sliders + numeric inputs (two-way bound)
 * - Items with `editable: false` remain strictly disabled / read-only
 * - Sticky action bar tracks pending changes & affected services
 * - Preview & Apply modal sends POST /api/settings/apply with X-CCTV-CSRF: 1
 * - Collapsible History & Rollback section loads GET /api/settings/history and sends
 *   POST /api/settings/rollback with X-CCTV-CSRF: 1 after confirmation.
 */

import { api } from "../api.js";
import { clearEl, emptyBox, errorBox, h, loadingBox } from "../dom.js";
import { formatNumber, getLang, t } from "../i18n.js";
import { icon } from "../icons.js";

const SVG_NS = "http://www.w3.org/2000/svg";

const CATEGORY_ORDER = [
  "face",
  "notifications",
  "visits",
  "tv",
  "capture",
  "detection",
  "storage",
];

const SERVICE_UNIT_ORDER = ["cctv-bot.service", "cctv-motion.service"];

function toServiceUnit(service) {
  if (!service) return null;
  const s = String(service);
  if (s.endsWith(".service")) return s;
  return `${s}.service`;
}

function sortServices(services) {
  const unique = Array.from(new Set(services.filter(Boolean).map(toServiceUnit)));
  return unique.sort((a, b) => {
    const ia = SERVICE_UNIT_ORDER.indexOf(a);
    const ib = SERVICE_UNIT_ORDER.indexOf(b);
    if (ia === -1 && ib === -1) return a.localeCompare(b);
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });
}

function localizedField(item, base) {
  const lang = getLang();
  const primary = item[`${base}_${lang}`];
  if (primary !== undefined && primary !== null && String(primary).trim() !== "") {
    return String(primary);
  }
  const fallback = item[`${base}_en`] ?? item[base] ?? "";
  return String(fallback);
}

function localizedUnit(unit) {
  if (!unit) return "";
  const key = `config.unit.${unit}`;
  const translated = t(key);
  return translated === key ? String(unit) : translated;
}

function decimalPlaces(step) {
  if (typeof step !== "number" || !Number.isFinite(step)) return 0;
  const str = String(step);
  const idx = str.indexOf(".");
  return idx === -1 ? 0 : str.length - idx - 1;
}

function formatNumericWithUnit(value, item) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const digits = decimalPlaces(item.step);
  const formatted = formatNumber(value, digits);
  const unit = localizedUnit(item.unit);
  return unit ? `${formatted} ${unit}` : formatted;
}

function isNumericItem(item) {
  return item.type === "number" || item.type === "time" || item.type === "count";
}

function normalizeNumber(raw, item) {
  const num = typeof raw === "number" ? raw : Number.parseFloat(String(raw));
  if (!Number.isFinite(num)) return null;
  const min = Number(item.min);
  const max = Number(item.max);
  const step = Number(item.step);
  const clamped = Math.min(max, Math.max(min, num));
  if (!Number.isFinite(step) || step <= 0) {
    return clamped;
  }
  const digits = decimalPlaces(step);
  const steps = Math.round((clamped - min) / step);
  const snapped = Math.min(max, Math.max(min, min + steps * step));
  return Number(snapped.toFixed(digits));
}

function valuesEqual(a, b) {
  if (a === b) return true;
  const na = Number(a);
  const nb = Number(b);
  if (Number.isFinite(na) && Number.isFinite(nb)) {
    return Math.abs(na - nb) < 1e-9;
  }
  return String(a) === String(b);
}

function formatNumericInputValue(value, item) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "";
  const digits = decimalPlaces(item.step);
  return Number(value).toFixed(digits);
}

function formatSettingValue(value, item) {
  if (isNumericItem(item)) {
    return formatNumericWithUnit(value, item);
  }
  if (item.type === "select" && Array.isArray(item.options)) {
    const lang = getLang();
    const matched = item.options.find((opt) => opt.value === value);
    if (matched) {
      return String(matched[`label_${lang}`] || matched.label_en || matched.value);
    }
    return String(value ?? "—");
  }
  if (item.type === "polygon") {
    const pts = Array.isArray(item.value) ? item.value : value;
    const count = Array.isArray(pts) ? pts.length : 0;
    return t("config.polygonPointsSummary", { count });
  }
  const unit = localizedUnit(item.unit);
  const val = value === null || value === undefined ? "—" : String(value);
  return unit && val !== "—" ? `${val} ${unit}` : val;
}

function formatHistoryValue(val) {
  if (val === null || val === undefined) return "—";
  if (typeof val === "object") {
    try {
      return JSON.stringify(val);
    } catch {
      return String(val);
    }
  }
  return String(val);
}

function buildPolygonPreview(points) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 1 1");
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("class", "cfg-roi-svg");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", t("config.polygonPreviewAria"));

  for (const pos of [0.25, 0.5, 0.75]) {
    const vLine = document.createElementNS(SVG_NS, "line");
    vLine.setAttribute("x1", String(pos));
    vLine.setAttribute("y1", "0");
    vLine.setAttribute("x2", String(pos));
    vLine.setAttribute("y2", "1");
    vLine.setAttribute("class", "cfg-roi-grid");
    vLine.setAttribute("vector-effect", "non-scaling-stroke");
    svg.appendChild(vLine);

    const hLine = document.createElementNS(SVG_NS, "line");
    hLine.setAttribute("x1", "0");
    hLine.setAttribute("y1", String(pos));
    hLine.setAttribute("x2", "1");
    hLine.setAttribute("y2", String(pos));
    hLine.setAttribute("class", "cfg-roi-grid");
    hLine.setAttribute("vector-effect", "non-scaling-stroke");
    svg.appendChild(hLine);
  }

  const ptsAttr = points.map((pt) => `${pt[0]},${pt[1]}`).join(" ");
  const poly = document.createElementNS(SVG_NS, "polygon");
  poly.setAttribute("points", ptsAttr);
  poly.setAttribute("class", "cfg-roi-polygon");
  poly.setAttribute("vector-effect", "non-scaling-stroke");
  svg.appendChild(poly);

  return svg;
}

export async function renderConfig(container) {
  clearEl(container);
  container.appendChild(loadingBox(t("config.loading")));

  let disposed = false;
  let activeModalCleanup = null;
  let toastTimer = null;

  function closeModal() {
    if (activeModalCleanup) {
      activeModalCleanup();
      activeModalCleanup = null;
    }
  }

  function clearToastTimer() {
    if (toastTimer !== null) {
      window.clearTimeout(toastTimer);
      toastTimer = null;
    }
  }

  function cleanup() {
    disposed = true;
    closeModal();
    clearToastTimer();
  }

  const state = {
    data: null,
    writesEnabled: false,
    allSettings: [],
    pendingChanges: new Map(),
    fieldErrors: new Map(),
    openKeys: new Set(),
    query: "",
    showAdvanced: false,
    historyOpen: false,
    historyItems: [],
    historyLoading: false,
    historyError: null,
    historyUnavailable: false,
    toast: null,
  };

  // Live DOM refs so slider dragging & validation updates never rebuild the tree.
  const cardRefs = new Map();
  let bannerSlot = null;
  let toastSlot = null;
  let sectionsRoot = null;
  let countLabel = null;
  let advancedBtn = null;
  let actionBarSlot = null;
  let historySlot = null;

  function getItemByKey(key) {
    return state.allSettings.find((s) => s.key === key) || null;
  }

  function getEffectiveValue(item) {
    if (state.pendingChanges.has(item.key)) {
      return state.pendingChanges.get(item.key);
    }
    return item.current;
  }

  function getAffectedServices(keys) {
    const services = [];
    for (const key of keys) {
      const item = getItemByKey(key);
      if (item && item.service) {
        services.push(item.service);
      }
    }
    return sortServices(services);
  }

  function setToast(type, title, detail = "", rawDetail = "", autoHideMs = 0) {
    clearToastTimer();
    state.toast = { type, title, detail, rawDetail };
    renderToast();
    if (autoHideMs > 0) {
      toastTimer = window.setTimeout(() => {
        if (!disposed) {
          state.toast = null;
          renderToast();
        }
      }, autoHideMs);
    }
  }

  function clearToast() {
    clearToastTimer();
    state.toast = null;
    renderToast();
  }

  function renderToast() {
    if (!toastSlot) return;
    clearEl(toastSlot);
    if (!state.toast) return;

    const { type, title, detail, rawDetail } = state.toast;
    const cls =
      type === "ok"
        ? "alert cfg-toast cfg-toast-ok"
        : type === "warn"
          ? "alert alert-warn cfg-toast"
          : "alert alert-danger cfg-toast";

    const dismissBtn = h(
      "button",
      {
        type: "button",
        className: "icon-btn cfg-toast-close",
        "aria-label": t("config.toastCloseAria"),
        onClick: clearToast,
      },
      icon("close", 15),
    );

    toastSlot.appendChild(
      h(
        "div",
        { className: cls, role: type === "danger" ? "alert" : "status", "aria-live": "polite" },
        icon(type === "ok" ? "shield" : "alert", 18),
        h(
          "div",
          { className: "cfg-toast-body" },
          h("strong", null, title),
          detail ? h("div", { className: "cfg-toast-detail" }, detail) : null,
          rawDetail ? h("div", { className: "cfg-toast-raw mono" }, rawDetail) : null,
        ),
        dismissBtn,
      ),
    );
  }

  function renderBanner() {
    if (!bannerSlot) return;
    clearEl(bannerSlot);
    const data = state.data;

    if (!state.writesEnabled) {
      bannerSlot.appendChild(
        h(
          "div",
          { className: "alert alert-info cfg-banner", role: "note" },
          icon("lock", 18),
          h(
            "div",
            null,
            h("strong", null, t("config.writesDisabledBannerTitle")),
            h("div", { className: "cfg-banner-desc" }, t("config.writesDisabledBannerDesc")),
            data && data.snapshot_date
              ? h(
                  "div",
                  { className: "cfg-banner-meta mono" },
                  t("config.snapshotLabel", { date: String(data.snapshot_date) }),
                )
              : null,
          ),
        ),
      );
      return;
    }

    const metaParts = [];
    if (data && data.snapshot_date) {
      metaParts.push(t("config.snapshotLabel", { date: String(data.snapshot_date) }));
    }
    if (data && data.store_version !== null && data.store_version !== undefined) {
      metaParts.push(t("config.storeVersionLabel", { version: String(data.store_version) }));
    }

    bannerSlot.appendChild(
      h(
        "div",
        { className: "alert alert-warn cfg-banner cfg-banner-writable", role: "note" },
        icon("settings", 18),
        h(
          "div",
          null,
          h("strong", null, t("config.editableBannerTitle")),
          h("div", { className: "cfg-banner-desc" }, t("config.editableBannerDesc")),
          metaParts.length > 0
            ? h("div", { className: "cfg-banner-meta mono" }, metaParts.join(" · "))
            : null,
        ),
      ),
    );
  }

  function syncCardVisuals(key) {
    const ref = cardRefs.get(key);
    const item = getItemByKey(key);
    if (!ref || !item) return;

    const isDirty = state.pendingChanges.has(key);
    const errMsg = state.fieldErrors.get(key) || "";
    const effective = getEffectiveValue(item);

    ref.details.classList.toggle("cfg-item-dirty", isDirty);
    ref.details.classList.toggle("cfg-item-error", Boolean(errMsg));

    if (ref.changedChip) {
      ref.changedChip.hidden = !isDirty;
    }
    if (ref.valueBadge) {
      ref.valueBadge.textContent = formatSettingValue(effective, item);
      ref.valueBadge.classList.toggle("cfg-value-dirty", isDirty);
    }
    if (ref.currentText) {
      ref.currentText.textContent = `${t("config.currentLabel")}: ${formatNumericWithUnit(effective, item)}`;
    }
    if (ref.resetBtn) {
      ref.resetBtn.hidden = !isDirty;
    }
    if (ref.errorSlot) {
      clearEl(ref.errorSlot);
      if (errMsg) {
        ref.errorSlot.hidden = false;
        ref.errorSlot.appendChild(icon("alert", 14));
        ref.errorSlot.appendChild(
          h(
            "span",
            null,
            h("strong", null, `${t("config.fieldErrorHeading")}: `),
            errMsg,
          ),
        );
      } else {
        ref.errorSlot.hidden = true;
      }
    }
  }

  function renderActionBar() {
    if (!actionBarSlot) return;
    clearEl(actionBarSlot);
    if (!state.writesEnabled || state.pendingChanges.size === 0) {
      return;
    }

    const keys = Array.from(state.pendingChanges.keys());
    const count = keys.length;
    const services = getAffectedServices(keys);
    const countText =
      count === 1
        ? t("config.dirtyCountOne", { count })
        : t("config.dirtyCountMany", { count });

    const discardBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-sm",
        onClick: discardAllChanges,
      },
      t("config.discardBtn"),
    );

    const previewBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-primary btn-sm",
        onClick: openApplyModal,
      },
      t("config.previewApplyBtn"),
    );

    actionBarSlot.appendChild(
      h(
        "div",
        { className: "cfg-action-bar", role: "region", "aria-label": countText },
        h(
          "div",
          { className: "cfg-action-info" },
          h("span", { className: "cfg-action-count" }, countText),
          services.length > 0
            ? h(
                "span",
                { className: "cfg-action-services mono" },
                t("config.dirtyServices", { services: services.join(", ") }),
              )
            : null,
        ),
        h("div", { className: "cfg-action-buttons" }, discardBtn, previewBtn),
      ),
    );
  }

  function discardAllChanges() {
    const keys = Array.from(state.pendingChanges.keys());
    state.pendingChanges.clear();
    state.fieldErrors.clear();
    for (const key of keys) {
      const ref = cardRefs.get(key);
      const item = getItemByKey(key);
      if (ref && item) {
        if (ref.slider) ref.slider.value = String(item.current);
        if (ref.numberInput) ref.numberInput.value = formatNumericInputValue(item.current, item);
      }
      syncCardVisuals(key);
    }
    for (const key of Array.from(cardRefs.keys())) {
      syncCardVisuals(key);
    }
    renderActionBar();
  }

  function setFieldValue(item, rawVal, { syncSlider = true, syncNumber = true, snap = true } = {}) {
    const value = snap ? normalizeNumber(rawVal, item) : Number(rawVal);
    if (value === null || !Number.isFinite(value)) return;

    if (valuesEqual(value, item.current)) {
      state.pendingChanges.delete(item.key);
    } else {
      state.pendingChanges.set(item.key, value);
    }

    if (state.fieldErrors.has(item.key)) {
      state.fieldErrors.delete(item.key);
    }

    const ref = cardRefs.get(item.key);
    if (ref) {
      if (syncSlider && ref.slider) {
        ref.slider.value = String(value);
      }
      if (syncNumber && ref.numberInput) {
        ref.numberInput.value = formatNumericInputValue(value, item);
      }
    }

    syncCardVisuals(item.key);
    renderActionBar();
  }

  function applyValidationErrors(errors) {
    state.fieldErrors.clear();
    if (Array.isArray(errors)) {
      for (const entry of errors) {
        if (entry && entry.key && entry.error) {
          state.fieldErrors.set(String(entry.key), String(entry.error));
          state.openKeys.add(String(entry.key));
        }
      }
    }
    for (const [key, ref] of cardRefs.entries()) {
      if (state.fieldErrors.has(key) && ref.details) {
        ref.details.open = true;
      }
      syncCardVisuals(key);
    }
  }

  async function reloadSettings() {
    const fresh = await api.settingsCurrent();
    if (disposed) return;
    state.data = fresh;
    state.writesEnabled = Boolean(fresh && fresh.writes_enabled === true);
    state.allSettings = Array.isArray(fresh && fresh.settings) ? fresh.settings : [];
    renderBanner();
    updateList();
    renderActionBar();
  }

  async function loadHistory() {
    state.historyLoading = true;
    state.historyError = null;
    state.historyUnavailable = false;
    renderHistory();
    try {
      const res = await api.settingsHistory(50);
      if (disposed) return;
      state.historyItems = Array.isArray(res && res.items) ? res.items : [];
      state.historyError = null;
      state.historyUnavailable = false;
    } catch (err) {
      if (disposed) return;
      if (err.status === 401) return;
      if (err.status === 404) {
        state.historyItems = [];
        state.historyUnavailable = true;
        state.historyError = null;
      } else {
        state.historyError = err.message || "";
      }
    } finally {
      if (!disposed) {
        state.historyLoading = false;
        renderHistory();
      }
    }
  }

  function openModalShell(title, bodyNodes, footerNodes, { isBusy = () => false } = {}) {
    closeModal();
    const root = document.getElementById("modal-root");
    if (!root) return null;

    const closeBtn = h(
      "button",
      {
        type: "button",
        className: "icon-btn",
        "aria-label": t("config.applyModalCloseAria"),
        onClick: () => {
          if (!isBusy()) closeModal();
        },
      },
      icon("close", 18),
    );

    const dialog = h(
      "div",
      {
        className: "modal cfg-modal",
        role: "dialog",
        "aria-modal": "true",
        "aria-label": title,
      },
      h(
        "div",
        { className: "modal-header" },
        h("h2", { className: "modal-title" }, title),
        closeBtn,
      ),
      h("div", { className: "modal-body" }, bodyNodes),
      h("div", { className: "cfg-modal-footer" }, footerNodes),
    );

    const backdrop = h("div", { className: "modal-backdrop" }, dialog);
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop && !isBusy()) {
        closeModal();
      }
    });

    const keyHandler = (e) => {
      if (e.key === "Escape" && !isBusy()) {
        closeModal();
      }
    };
    window.addEventListener("keydown", keyHandler);

    root.appendChild(backdrop);
    closeBtn.focus();

    activeModalCleanup = () => {
      window.removeEventListener("keydown", keyHandler);
      clearEl(root);
    };

    return { closeBtn, dialog };
  }

  function openApplyModal() {
    if (!state.writesEnabled || state.pendingChanges.size === 0) return;

    const entries = Array.from(state.pendingChanges.entries()).map(([key, nextVal]) => ({
      key,
      item: getItemByKey(key),
      oldVal: getItemByKey(key)?.current,
      nextVal,
    }));
    const affectedServices = getAffectedServices(entries.map((e) => e.key));
    let submitting = false;

    const errorsSlot = h("div", { className: "cfg-modal-errors", hidden: true, role: "alert" });

    const tableBody = h("tbody");
    for (const entry of entries) {
      const label = entry.item ? localizedField(entry.item, "label") : entry.key;
      const oldText = entry.item ? formatSettingValue(entry.oldVal, entry.item) : String(entry.oldVal);
      const newText = entry.item ? formatSettingValue(entry.nextVal, entry.item) : String(entry.nextVal);
      tableBody.appendChild(
        h(
          "tr",
          null,
          h(
            "td",
            null,
            h("div", { className: "cfg-diff-label" }, label),
            h("code", { className: "cfg-key" }, entry.key),
          ),
          h("td", { className: "mono cfg-diff-old" }, oldText),
          h("td", { className: "mono cfg-diff-new" }, newText),
        ),
      );
    }

    const diffTable = h(
      "div",
      { className: "cfg-diff-wrap" },
      h(
        "table",
        { className: "cfg-diff-table" },
        h(
          "thead",
          null,
          h(
            "tr",
            null,
            h("th", null, t("config.applyColSetting")),
            h("th", null, t("config.applyColOld")),
            h("th", null, t("config.applyColNew")),
          ),
        ),
        tableBody,
      ),
    );

    const restartBox = h(
      "div",
      { className: "alert alert-warn cfg-modal-warning" },
      icon("alert", 18),
      h(
        "div",
        null,
        h("strong", null, t("config.applyRestartHeading")),
        affectedServices.length > 0
          ? h(
              "div",
              { className: "chip-row cfg-service-chips" },
              affectedServices.map((svc) => h("span", { className: "chip mono" }, svc)),
            )
          : null,
        h("p", { className: "cfg-modal-warning-text" }, t("config.applyRestartWarning")),
      ),
    );

    const cancelBtn = h(
      "button",
      {
        type: "button",
        className: "btn",
        onClick: () => {
          if (!submitting) closeModal();
        },
      },
      t("config.applyCancelBtn"),
    );

    const confirmBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-primary",
      },
      t("config.applyConfirmBtn"),
    );

    function showModalErrors(errors, detailFallback) {
      clearEl(errorsSlot);
      errorsSlot.hidden = false;
      errorsSlot.appendChild(h("div", { className: "cfg-modal-errors-title" }, t("config.applyValidationTitle")));
      const list = h("ul", { className: "cfg-modal-errors-list" });
      if (Array.isArray(errors) && errors.length > 0) {
        for (const err of errors) {
          const itemKey = err && err.key ? String(err.key) : "";
          const errText = err && err.error ? String(err.error) : "";
          list.appendChild(
            h(
              "li",
              null,
              itemKey ? h("code", { className: "cfg-key" }, itemKey) : null,
              itemKey ? ": " : "",
              errText,
            ),
          );
        }
      } else if (detailFallback) {
        list.appendChild(h("li", null, String(detailFallback)));
      }
      errorsSlot.appendChild(list);
    }

    const modalRefs = openModalShell(
      t("config.applyModalTitle"),
      [
        h("p", { className: "cfg-modal-intro" }, t("config.applyModalIntro")),
        diffTable,
        restartBox,
        errorsSlot,
      ],
      [cancelBtn, confirmBtn],
      { isBusy: () => submitting },
    );

    confirmBtn.addEventListener("click", async () => {
      if (submitting) return;
      submitting = true;
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      if (modalRefs && modalRefs.closeBtn) modalRefs.closeBtn.disabled = true;
      confirmBtn.textContent = t("config.applySubmittingBtn");
      errorsSlot.hidden = true;

      const payload = {};
      for (const [k, v] of state.pendingChanges.entries()) {
        payload[k] = v;
      }

      try {
        const res = await api.settingsApply(payload);
        if (disposed) return;

        const changedCount =
          res && Array.isArray(res.changed) ? res.changed.length : entries.length;
        const restarted = res && Array.isArray(res.restarted) ? res.restarted : [];
        const backupId = res && res.backup_id ? String(res.backup_id) : "—";

        closeModal();
        state.pendingChanges.clear();
        state.fieldErrors.clear();

        const detail =
          restarted.length > 0
            ? t("config.applySuccessDetail", {
                count: changedCount,
                services: restarted.join(", "),
                backupId,
              })
            : t("config.applySuccessNoRestart", {
                count: changedCount,
                backupId,
              });

        setToast("ok", t("config.applySuccessTitle"), detail, "", 10000);
        await Promise.allSettled([reloadSettings(), loadHistory()]);
      } catch (err) {
        if (disposed) return;
        if (err.status === 401) {
          closeModal();
          return;
        }
        if (err.status === 400) {
          const apiErrors = err.data && Array.isArray(err.data.errors) ? err.data.errors : [];
          applyValidationErrors(apiErrors);
          showModalErrors(apiErrors, err.message);
          submitting = false;
          confirmBtn.disabled = false;
          cancelBtn.disabled = false;
          if (modalRefs && modalRefs.closeBtn) modalRefs.closeBtn.disabled = false;
          confirmBtn.textContent = t("config.applyConfirmBtn");
          return;
        }
        if (err.status === 403) {
          closeModal();
          setToast("danger", t("config.applyForbidden"), "", err.message || "");
          return;
        }
        if (err.status === 502) {
          closeModal();
          const rolledBack = err.data && err.data.rolled_back === true;
          const raw = err.data && Array.isArray(err.data.errors) && err.data.errors.length > 0
            ? `${err.message || ""}: ${err.data.errors.map((e) => (typeof e === "string" ? e : e.error || JSON.stringify(e))).join("; ")}`
            : err.message || "";
          setToast(
            "danger",
            rolledBack ? t("config.applyRolledBackTitle") : t("config.applyGenericError"),
            rolledBack ? t("config.applyRolledBackDesc") : "",
            raw,
          );
          await Promise.allSettled([reloadSettings(), loadHistory()]);
          return;
        }
        submitting = false;
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        if (modalRefs && modalRefs.closeBtn) modalRefs.closeBtn.disabled = false;
        confirmBtn.textContent = t("config.applyConfirmBtn");
        showModalErrors([], err.message || t("config.applyGenericError"));
      }
    });
  }

  function openRollbackModal(entry) {
    if (!state.writesEnabled || !entry || !entry.backup_id) return;
    const backupId = String(entry.backup_id);
    const services = sortServices(Array.isArray(entry.services) ? entry.services : []);
    let submitting = false;

    const cancelBtn = h(
      "button",
      {
        type: "button",
        className: "btn",
        onClick: () => {
          if (!submitting) closeModal();
        },
      },
      t("config.applyCancelBtn"),
    );

    const confirmBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-primary",
      },
      t("config.rollbackConfirmBtn"),
    );

    const bodyNodes = [
      h(
        "p",
        { className: "cfg-modal-intro" },
        t("config.rollbackModalBody", { backupId }),
      ),
      h(
        "div",
        { className: "alert alert-warn cfg-modal-warning" },
        icon("alert", 18),
        h(
          "div",
          null,
          services.length > 0
            ? h(
                "strong",
                null,
                t("config.rollbackModalServices", { services: services.join(", ") }),
              )
            : h("strong", null, t("config.applyRestartHeading")),
          h("p", { className: "cfg-modal-warning-text" }, t("config.applyRestartWarning")),
        ),
      ),
    ];

    const modalRefs = openModalShell(
      t("config.rollbackModalTitle"),
      bodyNodes,
      [cancelBtn, confirmBtn],
      { isBusy: () => submitting },
    );

    confirmBtn.addEventListener("click", async () => {
      if (submitting) return;
      submitting = true;
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      if (modalRefs && modalRefs.closeBtn) modalRefs.closeBtn.disabled = true;
      confirmBtn.textContent = t("config.rollbackSubmittingBtn");

      try {
        const res = await api.settingsRollback(backupId);
        if (disposed) return;
        const restarted = res && Array.isArray(res.restarted) ? res.restarted : [];
        closeModal();
        state.pendingChanges.clear();
        state.fieldErrors.clear();
        const detail =
          restarted.length > 0
            ? t("config.rollbackSuccessDetail", {
                backupId,
                services: restarted.join(", "),
              })
            : t("config.rollbackSuccessNoRestart", { backupId });
        setToast("ok", t("config.rollbackSuccessTitle"), detail, "", 10000);
        await Promise.allSettled([reloadSettings(), loadHistory()]);
      } catch (err) {
        if (disposed) return;
        if (err.status === 401) {
          closeModal();
          return;
        }
        closeModal();
        if (err.status === 403) {
          setToast("danger", t("config.rollbackForbidden"), "", err.message || "");
        } else if (err.status === 404) {
          setToast("danger", t("config.rollbackNotFound"), "", err.message || "");
        } else if (err.status === 502) {
          const rolledBack = err.data && err.data.rolled_back === true;
          setToast(
            "danger",
            rolledBack ? t("config.rollbackRolledBackTitle") : t("config.rollbackGenericError"),
            rolledBack ? t("config.rollbackRolledBackDesc") : "",
            err.message || "",
          );
        } else {
          setToast("danger", t("config.rollbackGenericError"), "", err.message || "");
        }
        await loadHistory();
      }
    });
  }

  function buildControl(item, refs) {
    const canEdit = state.writesEnabled && item.editable === true;

    const fieldErrorSlot = h("div", {
      className: "cfg-field-error",
      role: "alert",
      hidden: !state.fieldErrors.has(item.key),
    });
    refs.errorSlot = fieldErrorSlot;

    const noteText = !state.writesEnabled
      ? t("config.readonlyControlNote")
      : canEdit
        ? item.service
          ? t("config.editableControlNote", { service: toServiceUnit(item.service) })
          : t("config.editableControlNoteGeneric")
        : t("config.readonlyItemNote");

    const note = h(
      "p",
      { className: `cfg-control-note${canEdit ? " cfg-control-note-editable" : ""}` },
      icon(canEdit ? "settings" : "lock", 12),
      h("span", null, noteText),
    );

    if (isNumericItem(item)) {
      const effective = getEffectiveValue(item);
      const label = localizedField(item, "label");

      const slider = h("input", {
        type: "range",
        className: `cfg-slider${canEdit ? " cfg-slider-editable" : ""}`,
        min: item.min,
        max: item.max,
        step: item.step,
        value: effective,
        disabled: !canEdit,
        "aria-label": label,
      });
      slider.value = String(effective);
      refs.slider = slider;

      const currentText = h(
        "strong",
        { className: "mono cfg-slider-current" },
        `${t("config.currentLabel")}: ${formatNumericWithUnit(effective, item)}`,
      );
      refs.currentText = currentText;

      let editRow = null;
      if (canEdit) {
        const unit = localizedUnit(item.unit);
        const numberInput = h("input", {
          type: "number",
          className: "cfg-number-input mono",
          min: item.min,
          max: item.max,
          step: item.step,
          value: formatNumericInputValue(effective, item),
          "aria-label": t("config.inputAria", { label }),
        });
        numberInput.value = formatNumericInputValue(effective, item);
        refs.numberInput = numberInput;

        const resetBtn = h(
          "button",
          {
            type: "button",
            className: "btn btn-sm cfg-reset-btn",
            hidden: !state.pendingChanges.has(item.key),
            "aria-label": t("config.resetFieldAria", { label }),
            onClick: () => {
              state.pendingChanges.delete(item.key);
              state.fieldErrors.delete(item.key);
              slider.value = String(item.current);
              numberInput.value = formatNumericInputValue(item.current, item);
              syncCardVisuals(item.key);
              renderActionBar();
            },
          },
          icon("refresh", 13),
          t("config.resetField"),
        );
        refs.resetBtn = resetBtn;

        slider.addEventListener("input", () => {
          setFieldValue(item, slider.value, { syncSlider: false, syncNumber: true, snap: true });
        });

        numberInput.addEventListener("input", () => {
          if (numberInput.value === "") return;
          const parsed = Number.parseFloat(numberInput.value);
          if (!Number.isFinite(parsed)) return;
          const min = Number(item.min);
          const max = Number(item.max);
          if (parsed < min || parsed > max) return;
          setFieldValue(item, parsed, { syncSlider: true, syncNumber: false, snap: true });
        });

        const commitNumberInput = () => {
          const normalized = normalizeNumber(numberInput.value, item);
          if (normalized === null) {
            const fallback = getEffectiveValue(item);
            numberInput.value = formatNumericInputValue(fallback, item);
            slider.value = String(fallback);
            return;
          }
          setFieldValue(item, normalized, { syncSlider: true, syncNumber: true, snap: true });
        };

        numberInput.addEventListener("change", commitNumberInput);
        numberInput.addEventListener("blur", commitNumberInput);

        editRow = h(
          "div",
          { className: "cfg-edit-row" },
          h(
            "div",
            { className: "cfg-number-wrap" },
            numberInput,
            unit ? h("span", { className: "cfg-unit-pill" }, unit) : null,
          ),
          h(
            "span",
            { className: "cfg-saved-hint mono" },
            `${t("config.valueSavedLabel")}: ${formatNumericWithUnit(item.current, item)}`,
          ),
          resetBtn,
        );
      }

      return h(
        "div",
        { className: `cfg-control-box${canEdit ? " cfg-control-box-editable" : ""}` },
        h(
          "div",
          { className: "cfg-slider-labels" },
          h("span", { className: "mono" }, formatNumericWithUnit(item.min, item)),
          currentText,
          h("span", { className: "mono" }, formatNumericWithUnit(item.max, item)),
        ),
        slider,
        editRow,
        fieldErrorSlot,
        note,
      );
    }

    if (item.type === "select") {
      const lang = getLang();
      const select = h("select", {
        className: "cfg-select",
        disabled: true,
        "aria-label": localizedField(item, "label"),
      });
      for (const opt of Array.isArray(item.options) ? item.options : []) {
        const optionEl = h(
          "option",
          { value: opt.value },
          String(opt[`label_${lang}`] || opt.label_en || opt.value),
        );
        if (opt.value === item.current) {
          optionEl.selected = true;
        }
        select.appendChild(optionEl);
      }
      return h("div", { className: "cfg-control-box" }, select, fieldErrorSlot, note);
    }

    if (item.type === "text") {
      const input = h("input", {
        type: "text",
        className: "cfg-text-input mono",
        value: item.current ?? "",
        disabled: true,
        "aria-label": localizedField(item, "label"),
      });
      const unit = localizedUnit(item.unit);
      return h(
        "div",
        { className: "cfg-control-box" },
        h(
          "div",
          { className: "cfg-text-row" },
          input,
          unit ? h("span", { className: "cfg-unit-pill" }, unit) : null,
        ),
        fieldErrorSlot,
        note,
      );
    }

    if (item.type === "polygon") {
      const points = Array.isArray(item.value)
        ? item.value
        : Array.isArray(item.current)
          ? item.current
          : [];
      const tableBody = h("tbody");
      points.forEach((pt, idx) => {
        if (!Array.isArray(pt) || pt.length < 2) return;
        tableBody.appendChild(
          h(
            "tr",
            null,
            h("td", { className: "mono" }, t("config.polygonPoint", { index: idx + 1 })),
            h("td", { className: "mono" }, formatNumber(pt[0], 3)),
            h("td", { className: "mono" }, formatNumber(pt[1], 3)),
          ),
        );
      });
      const table = h(
        "table",
        { className: "cfg-roi-table" },
        h(
          "thead",
          null,
          h(
            "tr",
            null,
            h("th", null, t("config.polygonColPoint")),
            h("th", null, t("config.polygonColX")),
            h("th", null, t("config.polygonColY")),
          ),
        ),
        tableBody,
      );
      const polyNote = localizedField(item, "note");
      return h(
        "div",
        { className: "cfg-control-box" },
        h(
          "div",
          { className: "cfg-roi-grid-layout" },
          h("div", { className: "cfg-roi-frame" }, buildPolygonPreview(points)),
          h(
            "div",
            { className: "cfg-roi-coords" },
            table,
            polyNote ? h("p", { className: "cfg-roi-note" }, polyNote) : null,
          ),
        ),
        fieldErrorSlot,
        note,
      );
    }

    return null;
  }

  function buildSettingCard(item) {
    const label = localizedField(item, "label");
    const description = localizedField(item, "description");
    const effectLow = localizedField(item, "effect_low");
    const effectHigh = localizedField(item, "effect_high");
    const canEdit = state.writesEnabled && item.editable === true;
    const isDirty = state.pendingChanges.has(item.key);
    const effective = getEffectiveValue(item);

    const refs = {};
    cardRefs.set(item.key, refs);

    const changedChip = h(
      "span",
      { className: "cfg-chip cfg-chip-changed", hidden: !isDirty },
      t("config.chipChanged"),
    );
    refs.changedChip = changedChip;

    const metaChips = [changedChip];
    if (state.writesEnabled && canEdit && item.service) {
      metaChips.push(
        h("span", { className: "cfg-chip cfg-chip-service mono" }, String(item.service)),
      );
    }
    if (state.writesEnabled && item.source) {
      const sourceKey = `config.source.${item.source}`;
      const sourceLabel = t(sourceKey);
      metaChips.push(
        h(
          "span",
          {
            className: `cfg-chip ${item.source === "file" ? "cfg-chip-source-file" : "cfg-chip-source-default"}`,
          },
          sourceLabel === sourceKey ? String(item.source) : sourceLabel,
        ),
      );
    }
    if (state.writesEnabled && item.editable === false) {
      metaChips.push(
        h("span", { className: "cfg-chip cfg-chip-readonly" }, t("config.chipReadonly")),
      );
    }
    if (item.advanced) {
      metaChips.push(h("span", { className: "cfg-chip cfg-chip-advanced" }, t("config.chipAdvanced")));
    }
    if (item.restart_required) {
      metaChips.push(h("span", { className: "cfg-chip cfg-chip-restart" }, t("config.chipRestart")));
    }

    const valueBadge = h(
      "span",
      { className: `cfg-value mono${isDirty ? " cfg-value-dirty" : ""}` },
      formatSettingValue(effective, item),
    );
    refs.valueBadge = valueBadge;

    const summary = h(
      "summary",
      {
        className: "cfg-summary",
        "aria-label": t("config.toggleExpandAria", { label }),
      },
      h(
        "div",
        { className: "cfg-summary-main" },
        h("span", { className: "cfg-label" }, label),
        h("code", { className: "cfg-key" }, String(item.key)),
      ),
      h(
        "div",
        { className: "cfg-summary-side" },
        metaChips,
        valueBadge,
        h("span", { className: "cfg-chevron", "aria-hidden": "true" }, "▸"),
      ),
    );

    const metaRow = h("div", { className: "cfg-meta-row" });
    if (isNumericItem(item)) {
      metaRow.appendChild(
        h(
          "div",
          { className: "cfg-meta-item" },
          h("span", { className: "cfg-meta-label" }, t("config.rangeLabel")),
          h(
            "strong",
            { className: "mono" },
            `${formatNumericWithUnit(item.min, item)} – ${formatNumericWithUnit(item.max, item)}`,
          ),
        ),
      );
    }
    metaRow.appendChild(
      h(
        "div",
        { className: "cfg-meta-item" },
        h("span", { className: "cfg-meta-label" }, t("config.defaultLabel")),
        h("strong", { className: "mono" }, formatSettingValue(item.default, item)),
      ),
    );
    if (state.writesEnabled && item.source) {
      const sourceKey = `config.source.${item.source}`;
      const sourceLabel = t(sourceKey);
      metaRow.appendChild(
        h(
          "div",
          { className: "cfg-meta-item" },
          h("span", { className: "cfg-meta-label" }, t("config.sourceLabel")),
          h("strong", null, sourceLabel === sourceKey ? String(item.source) : sourceLabel),
        ),
      );
    }
    if (state.writesEnabled && item.service) {
      metaRow.appendChild(
        h(
          "div",
          { className: "cfg-meta-item" },
          h("span", { className: "cfg-meta-label" }, t("config.serviceLabel")),
          h("strong", { className: "mono" }, toServiceUnit(item.service)),
        ),
      );
    }
    if (item.restart_required) {
      metaRow.appendChild(
        h("span", { className: "cfg-chip cfg-chip-restart" }, t("config.chipRestart")),
      );
    }

    const body = h(
      "div",
      { className: "cfg-body" },
      h("p", { className: "cfg-description" }, description),
      h(
        "div",
        { className: "cfg-effects" },
        h(
          "div",
          { className: "cfg-effect-box cfg-effect-low" },
          h("div", { className: "cfg-effect-title" }, t("config.effectLow")),
          h("p", { className: "cfg-effect-text" }, effectLow),
        ),
        h(
          "div",
          { className: "cfg-effect-box cfg-effect-high" },
          h("div", { className: "cfg-effect-title" }, t("config.effectHigh")),
          h("p", { className: "cfg-effect-text" }, effectHigh),
        ),
      ),
      metaRow,
      buildControl(item, refs),
    );

    const details = h(
      "details",
      {
        className: `cfg-item${isDirty ? " cfg-item-dirty" : ""}${state.fieldErrors.has(item.key) ? " cfg-item-error" : ""}`,
        open: state.openKeys.has(item.key),
      },
      summary,
      body,
    );
    refs.details = details;

    details.addEventListener("toggle", () => {
      if (details.open) {
        state.openKeys.add(item.key);
      } else {
        state.openKeys.delete(item.key);
      }
    });

    syncCardVisuals(item.key);
    return details;
  }

  function matchesQuery(item, query) {
    if (!query) return true;
    const needle = query.toLowerCase();
    const key = String(item.key || "").toLowerCase();
    const label = localizedField(item, "label").toLowerCase();
    const desc = localizedField(item, "description").toLowerCase();
    return key.includes(needle) || label.includes(needle) || desc.includes(needle);
  }

  function updateList() {
    if (!sectionsRoot || !advancedBtn || !countLabel) return;
    cardRefs.clear();

    const hiddenAdvancedTotal = state.allSettings.filter(
      (item) => item.advanced && matchesQuery(item, state.query),
    ).length;

    advancedBtn.setAttribute("aria-pressed", state.showAdvanced ? "true" : "false");
    advancedBtn.classList.toggle("active", state.showAdvanced);
    clearEl(advancedBtn);
    advancedBtn.appendChild(
      document.createTextNode(
        state.showAdvanced ? t("config.hideAdvanced") : t("config.showAdvanced"),
      ),
    );
    if (!state.showAdvanced && hiddenAdvancedTotal > 0) {
      advancedBtn.appendChild(
        h(
          "span",
          { className: "cfg-adv-badge" },
          t("config.advancedHiddenCount", { count: hiddenAdvancedTotal }),
        ),
      );
    }

    const filtered = state.allSettings.filter((item) => {
      if (!state.showAdvanced && item.advanced) return false;
      return matchesQuery(item, state.query);
    });

    countLabel.textContent = t("config.showingCount", {
      shown: filtered.length,
      total: state.allSettings.length,
    });

    clearEl(sectionsRoot);

    if (state.allSettings.length === 0) {
      sectionsRoot.appendChild(emptyBox(t("config.empty")));
      return;
    }

    if (filtered.length === 0) {
      sectionsRoot.appendChild(emptyBox(t("config.noMatches")));
      return;
    }

    const grouped = new Map();
    for (const item of filtered) {
      const cat = String(item.category || "other");
      if (!grouped.has(cat)) grouped.set(cat, []);
      grouped.get(cat).push(item);
    }

    const orderedCats = [
      ...CATEGORY_ORDER.filter((cat) => grouped.has(cat)),
      ...Array.from(grouped.keys()).filter((cat) => !CATEGORY_ORDER.includes(cat)),
    ];

    for (const cat of orderedCats) {
      const items = grouped.get(cat);
      const titleKey = `config.category.${cat}`;
      const translatedTitle = t(titleKey);
      const title = translatedTitle === titleKey ? cat : translatedTitle;

      const list = h("div", { className: "cfg-list" });
      for (const item of items) {
        list.appendChild(buildSettingCard(item));
      }

      sectionsRoot.appendChild(
        h(
          "section",
          { className: "card cfg-category-card", "data-category": cat },
          h(
            "div",
            { className: "card-header cfg-category-header" },
            h("h3", { className: "card-title" }, icon("settings", 16), title),
            h(
              "span",
              { className: "cfg-category-count" },
              t("config.categoryCount", { count: items.length }),
            ),
          ),
          list,
        ),
      );
    }
  }

  function renderHistory() {
    if (!historySlot) return;
    clearEl(historySlot);

    const refreshBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-sm",
        onClick: (e) => {
          e.preventDefault();
          e.stopPropagation();
          loadHistory();
        },
      },
      icon("refresh", 13),
      t("config.historyRefresh"),
    );

    const summary = h(
      "summary",
      { className: "cfg-history-summary" },
      h(
        "div",
        { className: "cfg-history-title-wrap" },
        icon("clock", 16),
        h(
          "div",
          null,
          h("span", { className: "cfg-history-title" }, t("config.historyTitle")),
          h("span", { className: "cfg-history-subtitle" }, t("config.historySubtitle")),
        ),
      ),
      h(
        "div",
        { className: "cfg-summary-side" },
        state.historyItems.length > 0
          ? h(
              "span",
              { className: "cfg-category-count" },
              t("config.historyCount", { count: state.historyItems.length }),
            )
          : null,
        refreshBtn,
        h("span", { className: "cfg-chevron", "aria-hidden": "true" }, "▸"),
      ),
    );

    const body = h("div", { className: "cfg-history-body" });

    if (state.historyLoading) {
      body.appendChild(loadingBox(t("config.historyLoading")));
    } else if (state.historyUnavailable) {
      body.appendChild(emptyBox(t("config.historyUnavailable")));
    } else if (state.historyError !== null) {
      body.appendChild(
        errorBox(t("config.historyLoadFailed", { message: state.historyError }), loadHistory),
      );
    } else if (state.historyItems.length === 0) {
      body.appendChild(emptyBox(t("config.historyEmpty")));
    } else {
      const tbody = h("tbody");
      for (const entry of state.historyItems) {
        const actionRaw = entry && entry.action ? String(entry.action) : "apply";
        const actionKey = `config.historyAction.${actionRaw}`;
        const actionLabel = t(actionKey) === actionKey ? actionRaw : t(actionKey);

        const resultRaw = entry && entry.result ? String(entry.result) : "ok";
        const resultKey = `config.historyResult.${resultRaw}`;
        const resultLabel = t(resultKey) === resultKey ? resultRaw : t(resultKey);
        const resultBadgeCls =
          resultRaw === "ok"
            ? "badge-ok"
            : resultRaw === "rolled_back"
              ? "badge-warn"
              : "badge-danger";

        const services = sortServices(Array.isArray(entry.services) ? entry.services : []);
        const changes = Array.isArray(entry.changes) ? entry.changes : [];

        const changesNode =
          changes.length === 0
            ? h("span", { className: "text-muted text-sm" }, t("config.historyNoChanges"))
            : h(
                "ul",
                { className: "cfg-history-changes" },
                changes.map((chg) =>
                  h(
                    "li",
                    { className: "mono" },
                    h("strong", null, String(chg.key || "")),
                    ": ",
                    h("span", { className: "cfg-diff-old" }, formatHistoryValue(chg.old)),
                    " → ",
                    h("span", { className: "cfg-diff-new" }, formatHistoryValue(chg.new)),
                  ),
                ),
              );

        const servicesNode =
          services.length === 0
            ? h("span", { className: "text-muted" }, "—")
            : h(
                "div",
                { className: "chip-row" },
                services.map((svc) => h("span", { className: "chip mono" }, svc)),
              );

        let rollbackCell = h("span", { className: "text-muted text-sm" }, "—");
        if (entry && entry.backup_id) {
          if (state.writesEnabled) {
            rollbackCell = h(
              "button",
              {
                type: "button",
                className: "btn btn-sm cfg-rollback-btn",
                onClick: () => openRollbackModal(entry),
              },
              t("config.rollbackBtn"),
            );
          } else {
            rollbackCell = h(
              "span",
              { className: "cfg-chip cfg-chip-readonly" },
              t("config.rollbackDisabledHint"),
            );
          }
        }

        tbody.appendChild(
          h(
            "tr",
            null,
            h(
              "td",
              { className: "mono cfg-hist-ts", "data-label": t("config.historyColTime") },
              entry && entry.ts ? String(entry.ts) : "—",
            ),
            h(
              "td",
              { "data-label": t("config.historyColAction") },
              h(
                "span",
                {
                  className: `badge ${actionRaw === "rollback" ? "badge-info" : "badge-accent"}`,
                },
                actionLabel,
              ),
            ),
            h("td", { "data-label": t("config.historyColChanges") }, changesNode),
            h("td", { "data-label": t("config.historyColServices") }, servicesNode),
            h(
              "td",
              { "data-label": t("config.historyColResult") },
              h("span", { className: `badge ${resultBadgeCls}` }, resultLabel),
            ),
            h("td", { "data-label": t("config.historyColRollback") }, rollbackCell),
          ),
        );
      }

      body.appendChild(
        h(
          "div",
          { className: "cfg-history-table-wrap" },
          h(
            "table",
            { className: "cfg-history-table" },
            h(
              "thead",
              null,
              h(
                "tr",
                null,
                h("th", null, t("config.historyColTime")),
                h("th", null, t("config.historyColAction")),
                h("th", null, t("config.historyColChanges")),
                h("th", null, t("config.historyColServices")),
                h("th", null, t("config.historyColResult")),
                h("th", null, t("config.historyColRollback")),
              ),
            ),
            tbody,
          ),
        ),
      );
    }

    const details = h(
      "details",
      { className: "card cfg-history-card", open: state.historyOpen },
      summary,
      body,
    );
    details.addEventListener("toggle", () => {
      state.historyOpen = details.open;
    });

    historySlot.appendChild(details);
  }

  try {
    const data = await api.settingsCurrent();
    if (disposed) return cleanup;
    clearEl(container);

    state.data = data;
    state.writesEnabled = Boolean(data && data.writes_enabled === true);
    state.allSettings = Array.isArray(data && data.settings) ? data.settings : [];

    bannerSlot = h("div");
    toastSlot = h("div");
    sectionsRoot = h("div", { className: "cfg-sections" });
    actionBarSlot = h("div", { className: "cfg-action-bar-slot" });
    historySlot = h("div", { className: "cfg-history-slot" });

    const searchInput = h("input", {
      type: "search",
      className: "cfg-search-input",
      placeholder: t("config.searchPlaceholder"),
      "aria-label": t("config.searchLabel"),
    });

    const clearBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-sm cfg-clear-btn",
        hidden: true,
        onClick: () => {
          state.query = "";
          searchInput.value = "";
          clearBtn.hidden = true;
          updateList();
          searchInput.focus();
        },
      },
      t("config.searchClear"),
    );

    advancedBtn = h("button", {
      type: "button",
      className: "btn btn-sm cfg-advanced-toggle",
      "aria-pressed": "false",
      onClick: () => {
        state.showAdvanced = !state.showAdvanced;
        updateList();
      },
    });

    countLabel = h("span", { className: "cfg-count-label" });

    searchInput.addEventListener("input", () => {
      state.query = searchInput.value.trim();
      clearBtn.hidden = state.query.length === 0;
      updateList();
    });

    const toolbar = h(
      "div",
      { className: "cfg-toolbar" },
      h("div", { className: "cfg-search-wrap" }, searchInput, clearBtn),
      h("div", { className: "cfg-toolbar-actions" }, advancedBtn, countLabel),
    );

    renderBanner();
    renderToast();
    updateList();
    renderActionBar();
    renderHistory();

    container.appendChild(
      h(
        "div",
        { className: "stack cfg-view" },
        bannerSlot,
        toastSlot,
        toolbar,
        sectionsRoot,
        historySlot,
        actionBarSlot,
      ),
    );

    // Load history without blocking the main config view.
    loadHistory();

    return cleanup;
  } catch (err) {
    if (disposed || err.status === 401) return cleanup;
    clearEl(container);
    container.appendChild(
      errorBox(t("config.loadFailed", { message: err.message }), () => renderConfig(container)),
    );
    return cleanup;
  }
}
