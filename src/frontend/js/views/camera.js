/**
 * Camera view — Phase 2B/2C (Live Preview + ROI Editor, ONVIF Info, PTZ with Guard &
 * Auto-return Toggle, Presets Manager with Delete, Encoder & Imaging Forms, Audit History).
 *
 * Strictly CSP-safe and XSS-safe: uses dom.js (h / textContent) only.
 * Bilingual EN/ID via i18n.js + locales/camera.{en,id}.js.
 * Returns a cleanup function that aborts the MJPEG socket, stops timers, and closes modals.
 */

import { api } from "../api.js";
import { clearEl, emptyBox, errorBox, h, loadingBox } from "../dom.js";
import { t } from "../i18n.js";
import { icon } from "../icons.js";

const POLL_GUARD_MS = 2000;
const POLL_IDLE_MS = 10000;
const COUNTDOWN_TICK_MS = 1000;
const SNAPSHOT_RETRY_MS = 5000;
const PTZ_DURATION_MS = 400;
const PRESET_NAME_RE = /^[A-Za-z0-9 _-]+$/;
const SVG_NS = "http://www.w3.org/2000/svg";
const LIVE_MJPEG_URL = "/api/live/mjpeg";
const SNAPSHOT_URL = "/api/snapshot.jpg";
const DEFAULT_ROI_POLYGON = [
  [0.5, 0.345],
  [1.0, 0.345],
  [1.0, 0.469],
  [0.5, 0.469],
];
const ROI_MIN_POINTS = 3;
const ROI_MAX_POINTS = 8;

function round3(n) {
  return Math.round(Math.max(0, Math.min(1, n)) * 1000) / 1000;
}

function clonePolygon(poly) {
  if (!Array.isArray(poly) || poly.length < ROI_MIN_POINTS) {
    return DEFAULT_ROI_POLYGON.map(([x, y]) => [x, y]);
  }
  return poly.map((pt) => [round3(Number(pt[0]) || 0), round3(Number(pt[1]) || 0)]);
}

function polygonPointsAttr(poly) {
  return poly.map(([x, y]) => `${x},${y}`).join(" ");
}

function shoelaceArea(poly) {
  if (!Array.isArray(poly) || poly.length < 3) return 0;
  let sum = 0;
  for (let i = 0; i < poly.length; i += 1) {
    const [x1, y1] = poly[i];
    const [x2, y2] = poly[(i + 1) % poly.length];
    sum += x1 * y2 - x2 * y1;
  }
  return Math.abs(sum) / 2;
}

function trashIcon(size = 14) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.9");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  const shapes = [
    ["polyline", { points: "3 6 5 6 21 6" }],
    ["path", { d: "M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" }],
    ["path", { d: "M10 11v6" }],
    ["path", { d: "M14 11v6" }],
    ["path", { d: "M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" }],
  ];
  for (const [tag, attrs] of shapes) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      el.setAttribute(k, v);
    }
    svg.appendChild(el);
  }
  return svg;
}

function isHomePreset(preset, homeName) {
  if (!preset || !preset.name) return false;
  return preset.name.trim().toLowerCase() === String(homeName || "Home").trim().toLowerCase();
}

function hasGuardCountdown(guard) {
  return Boolean(
    guard &&
    guard.active &&
    guard.auto_return !== false &&
    guard.return_at !== null &&
    guard.return_at !== undefined,
  );
}

function getGuardSecondsLeft(guard) {
  if (!hasGuardCountdown(guard)) return 0;
  const target = Number(guard.return_at);
  if (!Number.isFinite(target)) return 0;
  return Math.max(0, Math.ceil(target - Date.now() / 1000));
}

function findProfile(info, streamName) {
  const list = Array.isArray(info && info.profiles) ? info.profiles : [];
  const exact = list.find((p) => String(p.name || "").toLowerCase() === streamName);
  if (exact) return exact;
  if (streamName === "main") return list[0] || null;
  if (streamName === "sub") return list[1] || null;
  return null;
}

function getEncoderBounds(info) {
  const opts = (info && info.encoder_options) || {};
  const pair = (arr, defMin, defMax) =>
    Array.isArray(arr) && arr.length >= 2 && Number.isFinite(Number(arr[0])) && Number.isFinite(Number(arr[1]))
      ? [Number(arr[0]), Number(arr[1])]
      : [defMin, defMax];
  return {
    bitrate_kbps: [256, 8192],
    fps: pair(opts.fps, 1, 30),
    gov_length: pair(opts.gov_length, 10, 100),
    quality: pair(opts.quality, 0, 100),
  };
}

function getImagingSnapshot(info) {
  const img = (info && info.imaging) || {};
  const exp = img.exposure || {};
  const wdr = img.wdr || {};
  return {
    brightness: img.brightness ?? 50,
    contrast: img.contrast ?? 50,
    saturation: img.saturation ?? 50,
    sharpness: img.sharpness ?? 50,
    backlight: img.backlight || "OFF",
    wdr: wdr.mode || "OFF",
    wdr_level: wdr.level ?? 50,
    ir_cut: img.ir_cut || "AUTO",
    max_exposure_time: exp.max_exposure_time ?? 40000,
    max_gain: exp.max_gain ?? 100,
    white_balance: img.white_balance || "AUTO",
  };
}

function formatAuditDetails(details) {
  if (!details || typeof details !== "object") return t("camera.na");
  try {
    const str = JSON.stringify(details);
    return str === "{}" ? t("camera.na") : str;
  } catch {
    return String(details);
  }
}

export async function renderCamera(container) {
  clearEl(container);
  container.appendChild(loadingBox(t("camera.loading")));

  let disposed = false;
  let pollTimer = null;
  let countdownTimer = null;
  let snapshotTimer = null;
  let toastTimer = null;
  let activeModalCleanup = null;

  const state = {
    info: null,
    auditItems: [],
    auditError: null,
    auditExpanded: true,
    ptzSpeed: 0.5,
    ptzBusy: false,
    guardBusy: false,
    presetNameInput: "Home",
    presetError: null,
    selectedStream: "main",
    encoderDraft: null,
    encoderDirty: false,
    imagingDraft: null,
    imagingDirty: false,
    toast: null, // { type: "ok"|"warn"|"error", message: string, raw?: string }
    // Phase 2C Live & ROI state
    liveMode: "mjpeg", // "mjpeg" | "snapshot"
    roiPolygon: clonePolygon(DEFAULT_ROI_POLYGON),
    roiSource: "default",
    roiUpdatedAt: null,
    roiShow: true,
    roiEditing: false,
    roiDraft: null,
    roiSelectedIndex: -1,
    roiError: null,
  };

  function closeModal() {
    if (activeModalCleanup) {
      const fn = activeModalCleanup;
      activeModalCleanup = null;
      fn();
    }
  }

  function clearTimers() {
    if (pollTimer !== null) {
      window.clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (countdownTimer !== null) {
      window.clearInterval(countdownTimer);
      countdownTimer = null;
    }
    if (snapshotTimer !== null) {
      window.clearTimeout(snapshotTimer);
      snapshotTimer = null;
    }
    if (toastTimer !== null) {
      window.clearTimeout(toastTimer);
      toastTimer = null;
    }
  }

  function stopLiveSocket() {
    if (snapshotTimer !== null) {
      window.clearTimeout(snapshotTimer);
      snapshotTimer = null;
    }
    if (liveImgEl) {
      liveImgEl.onload = null;
      liveImgEl.onerror = null;
      liveImgEl.src = "";
    }
  }

  function showToast(type, message, raw = "") {
    if (disposed) return;
    if (toastTimer !== null) {
      window.clearTimeout(toastTimer);
      toastTimer = null;
    }
    state.toast = { type, message, raw };
    renderToastSlot();
    toastTimer = window.setTimeout(() => {
      if (disposed) return;
      state.toast = null;
      renderToastSlot();
    }, type === "error" ? 7000 : 4500);
  }

  function syncDraftsFromInfo(force = false) {
    const info = state.info;
    if (!info || !info.reachable) return;
    const prof = findProfile(info, state.selectedStream);
    const enc = (prof && prof.encoder) || {};
    if (force || !state.encoderDirty || !state.encoderDraft) {
      state.encoderDraft = {
        bitrate_kbps: enc.bitrate_kbps ?? 4096,
        fps: enc.fps ?? 15,
        gov_length: enc.gov_length ?? 80,
        quality: enc.quality ?? 4,
      };
      state.encoderDirty = false;
    }
    if (force || !state.imagingDirty || !state.imagingDraft) {
      const snap = getImagingSnapshot(info);
      state.imagingDraft = {
        brightness: snap.brightness,
        contrast: snap.contrast,
        saturation: snap.saturation,
        sharpness: snap.sharpness,
        backlight: snap.backlight,
        wdr: snap.wdr,
        wdr_level: snap.wdr_level,
        ir_cut: snap.ir_cut,
        max_exposure_time: snap.max_exposure_time,
        max_gain: snap.max_gain,
      };
      state.imagingDirty = false;
    }
  }

  function schedulePoll() {
    if (pollTimer !== null) {
      window.clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (disposed || document.hidden) return;
    const guardActive = Boolean(state.info && state.info.guard && state.info.guard.active);
    const delay = guardActive ? POLL_GUARD_MS : POLL_IDLE_MS;
    pollTimer = window.setTimeout(async () => {
      pollTimer = null;
      if (disposed || document.hidden) return;
      await fetchInfo({ silent: true });
      schedulePoll();
    }, delay);
  }

  function ensureCountdownTimer() {
    if (countdownTimer !== null) {
      window.clearInterval(countdownTimer);
      countdownTimer = null;
    }
    const guard = state.info && state.info.guard;
    if (!hasGuardCountdown(guard) || disposed) return;
    countdownTimer = window.setInterval(() => {
      if (disposed) return;
      updateGuardBannerText();
    }, COUNTDOWN_TICK_MS);
  }

  function scheduleSnapshotRefresh() {
    if (snapshotTimer !== null) {
      window.clearTimeout(snapshotTimer);
      snapshotTimer = null;
    }
    if (disposed || document.hidden || state.liveMode !== "snapshot") return;
    snapshotTimer = window.setTimeout(() => {
      snapshotTimer = null;
      if (disposed || document.hidden || state.liveMode !== "snapshot") return;
      if (liveImgEl) {
        liveImgEl.src = `${SNAPSHOT_URL}?t=${Date.now()}`;
      }
      scheduleSnapshotRefresh();
    }, SNAPSHOT_RETRY_MS);
  }

  function startLiveMjpeg() {
    state.liveMode = "mjpeg";
    if (snapshotTimer !== null) {
      window.clearTimeout(snapshotTimer);
      snapshotTimer = null;
    }
    if (liveImgEl) {
      liveImgEl.onerror = () => {
        if (disposed || state.liveMode !== "mjpeg") return;
        state.liveMode = "snapshot";
        liveImgEl.src = `${SNAPSHOT_URL}?t=${Date.now()}`;
        renderLiveHeaderAndFooter();
        scheduleSnapshotRefresh();
      };
      liveImgEl.src = LIVE_MJPEG_URL;
    }
    renderLiveHeaderAndFooter();
  }

  async function fetchRoi({ render = true } = {}) {
    try {
      const data = await api.cameraRoiGet();
      if (disposed) return;
      if (data && Array.isArray(data.polygon) && data.polygon.length >= ROI_MIN_POINTS) {
        state.roiPolygon = clonePolygon(data.polygon);
      }
      state.roiSource = (data && data.source) || "default";
      state.roiUpdatedAt = (data && data.updated_at) || null;
      if (render) {
        renderRoiOverlay();
        renderLiveHeaderAndFooter();
      }
    } catch {
      // Non-fatal: keep default/last known polygon.
    }
  }

  function onVisibilityChange() {
    if (disposed) return;
    if (document.hidden) {
      if (pollTimer !== null) {
        window.clearTimeout(pollTimer);
        pollTimer = null;
      }
    } else {
      fetchInfo({ silent: true }).then(() => schedulePoll());
    }
  }

  async function fetchInfo({ silent = false, forceSyncDrafts = false } = {}) {
    try {
      const data = await api.cameraInfo();
      if (disposed) return;
      state.info = data;
      syncDraftsFromInfo(forceSyncDrafts);
      ensureCountdownTimer();
      renderView();
    } catch (err) {
      if (disposed) return;
      if (!silent) {
        clearEl(container);
        container.appendChild(
          errorBox(err && err.message ? err.message : t("camera.toastError"), () => {
            fetchInfo({ silent: false, forceSyncDrafts: true });
          }),
        );
      }
    }
  }

  async function fetchAudit({ render = true } = {}) {
    try {
      const res = await api.cameraAudit(50);
      if (disposed) return;
      state.auditItems = Array.isArray(res && res.items) ? res.items : [];
      state.auditError = null;
    } catch (err) {
      if (disposed) return;
      state.auditError = err && err.message ? err.message : t("camera.auditLoadError");
    }
    if (render && !disposed) {
      renderAuditCard();
    }
  }

  function handleCameraError(err) {
    if (err && err.status === 429) {
      showToast("warn", t("camera.toastRateLimit"), err.message || "");
      return;
    }
    if (err && err.status === 403) {
      showToast("error", t("camera.toastForbidden"), err.message || "");
      return;
    }
    if (err && err.status === 502) {
      const raw = err.data && Array.isArray(err.data.errors) && err.data.errors.length
        ? err.data.errors.join("; ")
        : (err.message || "");
      showToast("error", t("camera.toastUnreachable"), raw);
      return;
    }
    showToast("error", t("camera.toastError"), err && err.message ? err.message : "");
  }

  // Root DOM slots so toasts/countdown/audit/live-stream update smoothly without tearing down sockets or inputs.
  let viewRoot = null;
  let toastSlot = null;
  let guardBannerTextEl = null;
  let guardStatValEl = null;
  let auditCardEl = null;
  let liveCardEl = null;
  let liveImgEl = null;
  let liveStageEl = null;
  let liveSvgPolyEl = null;
  let liveHandlesEl = null;
  let liveChipSlotEl = null;
  let liveFallbackSlotEl = null;
  let roiControlsSlotEl = null;
  let roiMetaSlotEl = null;
  let roiGuardWarnSlotEl = null;
  let roiCoordsSlotEl = null;
  let roiEditHintSlotEl = null;
  let roiErrorSlotEl = null;

  function renderToastSlot() {
    if (!toastSlot) return;
    clearEl(toastSlot);
    if (!state.toast) return;
    const { type, message, raw } = state.toast;
    const cls =
      type === "ok"
        ? "cam-toast cam-toast-ok"
        : type === "warn"
          ? "cam-toast cam-toast-warn"
          : "cam-toast cam-toast-error";
    toastSlot.appendChild(
      h(
        "div",
        { className: cls, role: type === "error" ? "alert" : "status" },
        icon(type === "ok" ? "shield" : "alert", 16),
        h(
          "div",
          { className: "cam-toast-body" },
          h("div", null, message),
          raw ? h("div", { className: "cam-toast-raw mono" }, raw) : null,
        ),
        h(
          "button",
          {
            type: "button",
            className: "icon-btn",
            "aria-label": t("camera.close"),
            onClick: () => {
              state.toast = null;
              renderToastSlot();
            },
          },
          icon("close", 14),
        ),
      ),
    );
  }

  function updateGuardBannerText() {
    const guard = state.info && state.info.guard;
    const secs = getGuardSecondsLeft(guard);
    const hasCountdown = hasGuardCountdown(guard);
    if (guardBannerTextEl) {
      if (!hasCountdown) {
        guardBannerTextEl.textContent = t("camera.guardBannerPaused");
      } else {
        guardBannerTextEl.textContent =
          secs > 0
            ? t("camera.guardBannerText", { seconds: secs })
            : t("camera.guardBannerReturning");
      }
    }
    if (guardStatValEl) {
      if (guard && guard.active) {
        guardStatValEl.textContent = hasCountdown
          ? t("camera.guardActive", { seconds: secs })
          : t("camera.guardBannerPaused");
      } else {
        guardStatValEl.textContent = t("camera.guardIdle");
      }
    }
  }

  async function doPtzMove(direction) {
    if (state.ptzBusy) return;
    state.ptzBusy = true;
    renderView();
    try {
      const res = await api.cameraPtzMove({
        direction,
        speed: Number(state.ptzSpeed.toFixed(1)),
        duration_ms: PTZ_DURATION_MS,
      });
      if (disposed) return;
      if (res && res.guard && state.info) {
        state.info.guard = {
          ...state.info.guard,
          ...res.guard,
        };
      }
      showToast(
        "ok",
        t("camera.toastPtzMoved", {
          direction: t(`camera.dir.${direction}`),
          speed: state.ptzSpeed.toFixed(1),
        }),
      );
      ensureCountdownTimer();
      schedulePoll();
      await fetchAudit({ render: true });
    } catch (err) {
      if (!disposed) handleCameraError(err);
    } finally {
      state.ptzBusy = false;
      if (!disposed) renderView();
    }
  }

  async function doPtzStop() {
    if (state.ptzBusy) return;
    state.ptzBusy = true;
    renderView();
    try {
      await api.cameraPtzStop();
      if (disposed) return;
      showToast("ok", t("camera.toastPtzStopped"));
      await fetchAudit({ render: true });
    } catch (err) {
      if (!disposed) handleCameraError(err);
    } finally {
      state.ptzBusy = false;
      if (!disposed) renderView();
    }
  }

  async function doPresetGoto(preset) {
    if (state.ptzBusy) return;
    state.ptzBusy = true;
    renderView();
    try {
      const res = await api.cameraPresetGoto({ token: preset.token });
      if (disposed) return;
      if (res && res.guard && state.info) {
        state.info.guard = {
          ...state.info.guard,
          ...res.guard,
        };
      }
      showToast("ok", t("camera.toastPresetGoto", { name: preset.name }));
      ensureCountdownTimer();
      schedulePoll();
      await fetchAudit({ render: true });
    } catch (err) {
      if (!disposed) handleCameraError(err);
    } finally {
      state.ptzBusy = false;
      if (!disposed) renderView();
    }
  }

  async function doPresetSave(nameOverride = null) {
    const raw = nameOverride !== null ? nameOverride : state.presetNameInput;
    const name = String(raw || "").trim();
    if (!name || name.length > 30 || !PRESET_NAME_RE.test(name)) {
      state.presetError = t("camera.presetNameInvalid");
      renderView();
      return;
    }
    state.presetError = null;
    state.ptzBusy = true;
    renderView();
    try {
      const res = await api.cameraPresetSave(name);
      if (disposed) return;
      if (res && res.guard && state.info) {
        state.info.guard = {
          ...state.info.guard,
          ...res.guard,
        };
      }
      showToast("ok", t("camera.toastPresetSaved"));
      ensureCountdownTimer();
      await fetchInfo({ silent: true });
      await fetchAudit({ render: true });
      schedulePoll();
    } catch (err) {
      if (!disposed) {
        if (err && err.status === 400) {
          state.presetError = err.message || t("camera.presetNameInvalid");
        } else {
          handleCameraError(err);
        }
      }
    } finally {
      state.ptzBusy = false;
      if (!disposed) renderView();
    }
  }

  async function doReturnHome() {
    if (state.ptzBusy) return;
    state.ptzBusy = true;
    renderView();
    try {
      await api.cameraPtzHome();
      if (disposed) return;
      showToast("ok", t("camera.toastReturnedHome"));
      await fetchInfo({ silent: true });
      await fetchAudit({ render: true });
      ensureCountdownTimer();
      schedulePoll();
    } catch (err) {
      if (!disposed) {
        if (err && err.status === 400) {
          showToast("warn", t("camera.toastHomeMissing"), err.message || "");
        } else {
          handleCameraError(err);
        }
      }
    } finally {
      state.ptzBusy = false;
      if (!disposed) renderView();
    }
  }

  async function doToggleAutoReturn(nextVal) {
    if (state.guardBusy) return;
    state.guardBusy = true;
    renderView();
    try {
      const res = await api.cameraGuardSettings(Boolean(nextVal));
      if (disposed) return;
      if (res && res.guard && state.info) {
        state.info.guard = {
          ...state.info.guard,
          ...res.guard,
        };
      }
      showToast("ok", t(nextVal ? "camera.toastAutoReturnOn" : "camera.toastAutoReturnOff"));
      ensureCountdownTimer();
      schedulePoll();
      await fetchAudit({ render: true });
    } catch (err) {
      if (!disposed) handleCameraError(err);
    } finally {
      state.guardBusy = false;
      if (!disposed) renderView();
    }
  }

  function openActionConfirmModal({ title, bodyText, warnText = "", confirmLabel, danger = false, onConfirm }) {
    closeModal();
    const modalRoot = document.getElementById("modal-root") || document.body;
    let submitting = false;

    const errorBoxEl = h("div", { style: { display: "none" } });
    const cancelBtn = h(
      "button",
      {
        type: "button",
        className: "btn",
        onClick: () => {
          if (!submitting) closeModal();
        },
      },
      t("camera.cancel"),
    );
    const confirmBtn = h(
      "button",
      {
        type: "button",
        className: danger ? "btn btn-danger" : "btn btn-primary",
      },
      confirmLabel || t("camera.confirm"),
    );
    const closeBtn = h(
      "button",
      {
        type: "button",
        className: "icon-btn",
        "aria-label": t("camera.close"),
        onClick: () => {
          if (!submitting) closeModal();
        },
      },
      icon("close", 16),
    );

    confirmBtn.addEventListener("click", async () => {
      if (submitting) return;
      submitting = true;
      errorBoxEl.style.display = "none";
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      closeBtn.disabled = true;
      confirmBtn.textContent = t("camera.applying");
      try {
        const res = await onConfirm();
        if (!res || res.ok !== false) {
          closeModal();
        }
      } catch (err) {
        if (err && err.status === 400) {
          clearEl(errorBoxEl);
          errorBoxEl.className = "cam-inline-error";
          errorBoxEl.style.display = "block";
          errorBoxEl.textContent = err.message || t("camera.modalValidationError");
        } else {
          closeModal();
          handleCameraError(err);
        }
      } finally {
        submitting = false;
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        closeBtn.disabled = false;
        confirmBtn.textContent = confirmLabel || t("camera.confirm");
      }
    });

    const backdrop = h(
      "div",
      {
        className: "cam-modal-backdrop",
        onClick: (e) => {
          if (e.target === backdrop && !submitting) closeModal();
        },
      },
      h(
        "div",
        { className: "cam-modal", role: "dialog", "aria-modal": "true", "aria-label": title },
        h("div", { className: "cam-modal-head" }, h("h3", { className: "cam-modal-title" }, title), closeBtn),
        h(
          "div",
          { className: "cam-modal-body" },
          warnText
            ? h("div", { className: "cam-modal-warn", role: "alert" }, icon("alert", 16), h("span", null, warnText))
            : null,
          bodyText ? h("p", { style: { margin: 0, fontSize: "13px" } }, bodyText) : null,
          errorBoxEl,
        ),
        h("div", { className: "cam-modal-foot" }, cancelBtn, confirmBtn),
      ),
    );

    function onKeyDown(e) {
      if (e.key === "Escape" && !submitting) {
        closeModal();
      }
    }

    document.addEventListener("keydown", onKeyDown);
    modalRoot.appendChild(backdrop);

    activeModalCleanup = () => {
      document.removeEventListener("keydown", onKeyDown);
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
    };
  }

  function confirmDeletePreset(preset) {
    openActionConfirmModal({
      title: t("camera.deletePresetModalTitle", { name: preset.name }),
      bodyText: t("camera.deletePresetModalBody", { name: preset.name, token: preset.token }),
      confirmLabel: t("camera.deletePresetConfirmBtn"),
      danger: true,
      onConfirm: async () => {
        await api.cameraPresetDelete({ token: preset.token });
        if (disposed) return { ok: true };
        showToast("ok", t("camera.toastPresetDeleted", { name: preset.name }));
        await fetchInfo({ silent: true });
        await fetchAudit({ render: true });
        return { ok: true };
      },
    });
  }

  function openRoiSaveModal() {
    const poly = state.roiDraft || state.roiPolygon;
    if (shoelaceArea(poly) < 0.0001) {
      state.roiError = t("camera.roiInvalidArea");
      renderLiveHeaderAndFooter();
      return;
    }
    const coordsText = poly.map(([x, y], i) => `P${i + 1}(${x.toFixed(3)}, ${y.toFixed(3)})`).join(" · ");
    openActionConfirmModal({
      title: t("camera.roiSaveModalTitle"),
      warnText: t("camera.roiSaveModalWarning"),
      bodyText: `${t("camera.roiPointsLabel", { count: poly.length })} ${coordsText}`,
      confirmLabel: t("camera.roiSaveConfirmBtn"),
      danger: false,
      onConfirm: async () => {
        const res = await api.cameraRoiSave(poly);
        if (disposed) return { ok: true };
        state.roiEditing = false;
        state.roiDraft = null;
        state.roiSelectedIndex = -1;
        state.roiError = null;
        if (res && Array.isArray(res.polygon)) {
          state.roiPolygon = clonePolygon(res.polygon);
          state.roiSource = "file";
          state.roiUpdatedAt = res.updated_at || null;
        }
        showToast("ok", t("camera.toastRoiSaved"));
        await fetchRoi({ render: true });
        await fetchAudit({ render: true });
        renderRoiOverlay();
        renderLiveHeaderAndFooter();
        return { ok: true };
      },
    });
  }

  function initLiveCard() {
    if (liveCardEl) return liveCardEl;

    liveChipSlotEl = h("div", { className: "cam-head-actions" });
    liveImgEl = h("img", {
      className: "cam-live-media",
      alt: t("camera.liveAlt"),
    });

    const svgEl = document.createElementNS(SVG_NS, "svg");
    svgEl.setAttribute("viewBox", "0 0 1 1");
    svgEl.setAttribute("preserveAspectRatio", "none");
    svgEl.setAttribute("class", "cam-roi-svg");

    liveSvgPolyEl = document.createElementNS(SVG_NS, "polygon");
    liveSvgPolyEl.setAttribute("class", "cam-roi-poly");
    svgEl.appendChild(liveSvgPolyEl);

    liveHandlesEl = h("div", { className: "cam-roi-handles" });
    liveStageEl = h("div", { className: "cam-live-stage" }, liveImgEl, svgEl, liveHandlesEl);

    liveFallbackSlotEl = h("div");
    roiGuardWarnSlotEl = h("div");
    roiControlsSlotEl = h("div");
    roiEditHintSlotEl = h("div");
    roiCoordsSlotEl = h("div");
    roiErrorSlotEl = h("div");
    roiMetaSlotEl = h("div");

    liveCardEl = h(
      "section",
      { className: "card" },
      h(
        "div",
        { className: "cam-section-head" },
        h(
          "div",
          null,
          h("h2", { className: "cam-section-title" }, icon("camera", 16), t("camera.liveTitle")),
          h("p", { className: "cam-section-sub" }, t("camera.liveSubtitle")),
        ),
        liveChipSlotEl,
      ),
      liveStageEl,
      liveFallbackSlotEl,
      roiGuardWarnSlotEl,
      roiControlsSlotEl,
      roiEditHintSlotEl,
      roiCoordsSlotEl,
      roiErrorSlotEl,
      roiMetaSlotEl,
    );

    startLiveMjpeg();
    return liveCardEl;
  }

  function renderRoiCoordsOnly() {
    if (!roiCoordsSlotEl) return;
    clearEl(roiCoordsSlotEl);
    const activePoly = state.roiEditing && state.roiDraft ? state.roiDraft : state.roiPolygon;
    if (!state.roiShow && !state.roiEditing) return;

    const list = h("div", { className: "cam-roi-coords" });
    activePoly.forEach(([x, y], idx) => {
      const selected = state.roiEditing && state.roiSelectedIndex === idx;
      list.appendChild(
        h(
          "button",
          {
            type: "button",
            className: `cam-roi-coord-chip${selected ? " selected" : ""}`,
            disabled: !state.roiEditing,
            onClick: () => {
              if (!state.roiEditing) return;
              state.roiSelectedIndex = state.roiSelectedIndex === idx ? -1 : idx;
              renderRoiOverlay();
              renderLiveHeaderAndFooter();
            },
          },
          `P${idx + 1}: (${x.toFixed(3)}, ${y.toFixed(3)})`,
        ),
      );
    });
    roiCoordsSlotEl.appendChild(list);
  }

  function renderRoiOverlay() {
    if (!liveSvgPolyEl || !liveHandlesEl) return;
    const activePoly = state.roiEditing && state.roiDraft ? state.roiDraft : state.roiPolygon;
    const visible = state.roiShow || state.roiEditing;

    liveSvgPolyEl.style.display = visible ? "" : "none";
    liveSvgPolyEl.setAttribute("class", `cam-roi-poly${state.roiEditing ? " editing" : ""}`);
    liveSvgPolyEl.setAttribute("points", polygonPointsAttr(activePoly));

    clearEl(liveHandlesEl);
    if (!state.roiEditing || !state.roiDraft) {
      renderRoiCoordsOnly();
      return;
    }

    const pts = state.roiDraft;

    // Edge midpoint handles for inserting new vertices (up to max 8)
    if (pts.length < ROI_MAX_POINTS) {
      for (let i = 0; i < pts.length; i += 1) {
        const nextIdx = (i + 1) % pts.length;
        const mx = round3((pts[i][0] + pts[nextIdx][0]) / 2);
        const my = round3((pts[i][1] + pts[nextIdx][1]) / 2);
        const midBtn = h(
          "button",
          {
            type: "button",
            className: "cam-roi-midpoint",
            "aria-label": `+ P${i + 2}`,
            title: "+",
            style: { left: `${mx * 100}%`, top: `${my * 100}%` },
            onClick: (e) => {
              e.stopPropagation();
              if (state.roiDraft.length >= ROI_MAX_POINTS) {
                state.roiError = t("camera.roiMaxPoints");
                renderLiveHeaderAndFooter();
                return;
              }
              state.roiDraft.splice(i + 1, 0, [mx, my]);
              state.roiSelectedIndex = i + 1;
              state.roiError = null;
              renderRoiOverlay();
              renderLiveHeaderAndFooter();
            },
          },
          "+",
        );
        liveHandlesEl.appendChild(midBtn);
      }
    }

    // Draggable vertex handles (Pointer Events: mouse + mobile touch)
    for (let i = 0; i < pts.length; i += 1) {
      const [x, y] = pts[i];
      const handleBtn = h(
        "button",
        {
          type: "button",
          className: `cam-roi-handle${state.roiSelectedIndex === i ? " selected" : ""}`,
          "aria-label": `P${i + 1}`,
          style: { left: `${x * 100}%`, top: `${y * 100}%` },
        },
        String(i + 1),
      );

      let dragging = false;

      handleBtn.addEventListener("pointerdown", (e) => {
        e.preventDefault();
        e.stopPropagation();
        dragging = true;
        state.roiSelectedIndex = i;
        state.roiError = null;
        if (handleBtn.setPointerCapture) {
          try {
            handleBtn.setPointerCapture(e.pointerId);
          } catch {
            // Ignore capture errors on synthetic events.
          }
        }
        for (const el of liveHandlesEl.querySelectorAll(".cam-roi-handle")) {
          el.classList.remove("selected");
        }
        handleBtn.classList.add("selected");
        renderRoiCoordsOnly();
        renderLiveHeaderAndFooter();
      });

      handleBtn.addEventListener("pointermove", (e) => {
        if (!dragging || !liveStageEl) return;
        e.preventDefault();
        const rect = liveStageEl.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const nx = round3((e.clientX - rect.left) / rect.width);
        const ny = round3((e.clientY - rect.top) / rect.height);
        state.roiDraft[i] = [nx, ny];
        handleBtn.style.left = `${nx * 100}%`;
        handleBtn.style.top = `${ny * 100}%`;
        liveSvgPolyEl.setAttribute("points", polygonPointsAttr(state.roiDraft));
        renderRoiCoordsOnly();
      });

      const stopDrag = (e) => {
        if (!dragging) return;
        dragging = false;
        if (handleBtn.releasePointerCapture) {
          try {
            handleBtn.releasePointerCapture(e.pointerId);
          } catch {
            // Ignore release errors.
          }
        }
        renderRoiOverlay();
      };

      handleBtn.addEventListener("pointerup", stopDrag);
      handleBtn.addEventListener("pointercancel", stopDrag);

      handleBtn.addEventListener("dblclick", (e) => {
        e.preventDefault();
        if (state.roiDraft.length <= ROI_MIN_POINTS) {
          state.roiError = t("camera.roiMinPoints");
          renderLiveHeaderAndFooter();
          return;
        }
        state.roiDraft.splice(i, 1);
        state.roiSelectedIndex = -1;
        state.roiError = null;
        renderRoiOverlay();
        renderLiveHeaderAndFooter();
      });

      liveHandlesEl.appendChild(handleBtn);
    }

    renderRoiCoordsOnly();
  }

  function renderLiveHeaderAndFooter() {
    if (!liveCardEl) return;
    const writesEnabled = Boolean(state.info && state.info.writes_enabled);
    const guardActive = Boolean(state.info && state.info.guard && state.info.guard.active);

    // Status chip
    clearEl(liveChipSlotEl);
    const isLive = state.liveMode === "mjpeg";
    liveChipSlotEl.appendChild(
      h(
        "span",
        { className: `badge ${isLive ? "badge-ok" : "badge-warn"}` },
        h("span", { className: `dot ${isLive ? "dot-ok" : "dot-warn"}` }),
        isLive ? t("camera.liveChip") : t("camera.liveFallbackChip"),
      ),
    );

    // Fallback banner
    clearEl(liveFallbackSlotEl);
    if (!isLive) {
      liveFallbackSlotEl.appendChild(
        h(
          "div",
          { className: "cam-live-fallback-bar", role: "status" },
          h("span", null, t("camera.liveFallbackText")),
          h(
            "button",
            {
              type: "button",
              className: "btn btn-sm",
              onClick: () => startLiveMjpeg(),
            },
            icon("refresh", 14),
            t("camera.liveRetryBtn"),
          ),
        ),
      );
    }

    // Guard warning while away from Home
    clearEl(roiGuardWarnSlotEl);
    if (guardActive) {
      roiGuardWarnSlotEl.appendChild(
        h(
          "div",
          { className: "cam-roi-guard-warn", role: "alert" },
          icon("alert", 15),
          h("span", null, t("camera.roiGuardWarn")),
        ),
      );
    }

    // Controls toolbar
    clearEl(roiControlsSlotEl);
    const showRoiCheckbox = h("input", {
      type: "checkbox",
      checked: state.roiShow || state.roiEditing,
      disabled: state.roiEditing,
      onChange: (e) => {
        state.roiShow = e.target.checked;
        renderRoiOverlay();
        renderLiveHeaderAndFooter();
      },
    });

    const actionsRight = h("div", { className: "cam-roi-actions" });
    if (writesEnabled) {
      if (!state.roiEditing) {
        actionsRight.appendChild(
          h(
            "button",
            {
              type: "button",
              className: "btn btn-sm btn-primary",
              onClick: () => {
                state.roiEditing = true;
                state.roiShow = true;
                state.roiDraft = clonePolygon(state.roiPolygon);
                state.roiSelectedIndex = -1;
                state.roiError = null;
                renderRoiOverlay();
                renderLiveHeaderAndFooter();
              },
            },
            t("camera.roiEditBtn"),
          ),
        );
      } else {
        const canRemove =
          state.roiDraft &&
          state.roiDraft.length > ROI_MIN_POINTS &&
          state.roiSelectedIndex >= 0 &&
          state.roiSelectedIndex < state.roiDraft.length;
        actionsRight.appendChild(
          h(
            "button",
            {
              type: "button",
              className: "btn btn-sm",
              disabled: !canRemove,
              onClick: () => {
                if (!canRemove) return;
                state.roiDraft.splice(state.roiSelectedIndex, 1);
                state.roiSelectedIndex = -1;
                state.roiError = null;
                renderRoiOverlay();
                renderLiveHeaderAndFooter();
              },
            },
            t("camera.roiRemovePointBtn"),
          ),
        );
        actionsRight.appendChild(
          h(
            "button",
            {
              type: "button",
              className: "btn btn-sm",
              onClick: () => {
                state.roiDraft = clonePolygon(DEFAULT_ROI_POLYGON);
                state.roiSelectedIndex = -1;
                state.roiError = null;
                renderRoiOverlay();
                renderLiveHeaderAndFooter();
              },
            },
            t("camera.roiResetBtn"),
          ),
        );
        actionsRight.appendChild(
          h(
            "button",
            {
              type: "button",
              className: "btn btn-sm",
              onClick: () => {
                state.roiEditing = false;
                state.roiDraft = null;
                state.roiSelectedIndex = -1;
                state.roiError = null;
                renderRoiOverlay();
                renderLiveHeaderAndFooter();
              },
            },
            t("camera.roiCancelBtn"),
          ),
        );
        actionsRight.appendChild(
          h(
            "button",
            {
              type: "button",
              className: "btn btn-sm btn-primary",
              onClick: () => openRoiSaveModal(),
            },
            t("camera.roiSaveBtn"),
          ),
        );
      }
    }

    roiControlsSlotEl.appendChild(
      h(
        "div",
        { className: "cam-roi-toolbar" },
        h("label", { className: "cam-roi-toggle" }, showRoiCheckbox, h("span", null, t("camera.roiShowToggle"))),
        actionsRight,
      ),
    );

    // Hint text in edit mode
    clearEl(roiEditHintSlotEl);
    if (state.roiEditing) {
      roiEditHintSlotEl.appendChild(h("div", { className: "cam-roi-edit-hint" }, t("camera.roiEditHint")));
    }

    // Inline ROI error
    clearEl(roiErrorSlotEl);
    if (state.roiError) {
      roiErrorSlotEl.appendChild(h("div", { className: "cam-inline-error", role: "alert", style: { marginTop: "8px" } }, state.roiError));
    }

    // Source / updated metadata
    clearEl(roiMetaSlotEl);
    const activePoly = state.roiEditing && state.roiDraft ? state.roiDraft : state.roiPolygon;
    const srcLabel = state.roiSource === "file" ? t("camera.roiSourceFile") : t("camera.roiSourceDefault");
    roiMetaSlotEl.appendChild(
      h(
        "div",
        { className: "cam-roi-meta" },
        h("span", { className: "badge badge-neutral" }, srcLabel),
        h("span", null, t("camera.roiPointsLabel", { count: activePoly.length })),
        state.roiUpdatedAt ? h("span", { className: "mono" }, t("camera.roiUpdatedAt", { time: state.roiUpdatedAt })) : null,
      ),
    );
  }

  function openConfirmModal({ title, rows, onConfirm }) {
    closeModal();
    const modalRoot = document.getElementById("modal-root") || document.body;
    let submitting = false;
    let inlineErrors = [];

    const errorBoxEl = h("div", { style: { display: "none" } });
    const cancelBtn = h(
      "button",
      {
        type: "button",
        className: "btn",
        onClick: () => {
          if (!submitting) closeModal();
        },
      },
      t("camera.cancel"),
    );
    const confirmBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-primary",
      },
      t("camera.confirm"),
    );
    const closeBtn = h(
      "button",
      {
        type: "button",
        className: "icon-btn",
        "aria-label": t("camera.close"),
        onClick: () => {
          if (!submitting) closeModal();
        },
      },
      icon("close", 16),
    );

    function renderErrors() {
      clearEl(errorBoxEl);
      if (!inlineErrors.length) {
        errorBoxEl.style.display = "none";
        return;
      }
      errorBoxEl.style.display = "block";
      errorBoxEl.className = "cam-inline-error";
      errorBoxEl.appendChild(h("div", { style: { fontWeight: "600" } }, t("camera.modalValidationError")));
      const ul = h("ul");
      for (const msg of inlineErrors) {
        ul.appendChild(h("li", null, msg));
      }
      errorBoxEl.appendChild(ul);
    }

    confirmBtn.addEventListener("click", async () => {
      if (submitting) return;
      submitting = true;
      inlineErrors = [];
      renderErrors();
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      closeBtn.disabled = true;
      confirmBtn.textContent = t("camera.applying");

      try {
        const res = await onConfirm();
        if (res && res.ok) {
          closeModal();
        }
      } catch (err) {
        if (err && err.status === 400) {
          const list = err.data && Array.isArray(err.data.errors) && err.data.errors.length
            ? err.data.errors
            : [err.message || t("camera.modalValidationError")];
          inlineErrors = list;
          renderErrors();
        } else {
          closeModal();
          handleCameraError(err);
        }
      } finally {
        submitting = false;
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        closeBtn.disabled = false;
        confirmBtn.textContent = t("camera.confirm");
      }
    });

    const tableBody = h("tbody");
    for (const row of rows) {
      tableBody.appendChild(
        h(
          "tr",
          null,
          h("td", null, row.label),
          h("td", { className: "cam-diff-old" }, String(row.oldVal)),
          h("td", { className: "cam-diff-new" }, String(row.newVal)),
        ),
      );
    }

    const backdrop = h(
      "div",
      {
        className: "cam-modal-backdrop",
        onClick: (e) => {
          if (e.target === backdrop && !submitting) closeModal();
        },
      },
      h(
        "div",
        { className: "cam-modal", role: "dialog", "aria-modal": "true", "aria-label": title },
        h("div", { className: "cam-modal-head" }, h("h3", { className: "cam-modal-title" }, title), closeBtn),
        h(
          "div",
          { className: "cam-modal-body" },
          h(
            "div",
            { className: "cam-modal-warn", role: "alert" },
            icon("alert", 16),
            h("span", null, t("camera.modalWarning")),
          ),
          h(
            "div",
            { className: "cam-diff-table-wrap" },
            h(
              "table",
              { className: "cam-diff-table" },
              h(
                "thead",
                null,
                h(
                  "tr",
                  null,
                  h("th", null, t("camera.modalColField")),
                  h("th", null, t("camera.modalColOld")),
                  h("th", null, t("camera.modalColNew")),
                ),
              ),
              tableBody,
            ),
          ),
          errorBoxEl,
        ),
        h("div", { className: "cam-modal-foot" }, cancelBtn, confirmBtn),
      ),
    );

    function onKeyDown(e) {
      if (e.key === "Escape" && !submitting) {
        closeModal();
      }
    }

    document.addEventListener("keydown", onKeyDown);
    modalRoot.appendChild(backdrop);

    activeModalCleanup = () => {
      document.removeEventListener("keydown", onKeyDown);
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
    };
  }

  function handleEncoderApply() {
    const info = state.info;
    if (!info || !info.reachable || !state.encoderDraft) return;
    const prof = findProfile(info, state.selectedStream);
    const current = (prof && prof.encoder) || {};
    const fields = [
      ["bitrate_kbps", t("camera.bitrateLabel")],
      ["fps", t("camera.fpsLabel")],
      ["gov_length", t("camera.govLengthLabel")],
      ["quality", t("camera.qualityLabel")],
    ];
    const payload = { stream: state.selectedStream };
    const rows = [];
    for (const [key, label] of fields) {
      const nextVal = Number(state.encoderDraft[key]);
      const oldVal = current[key];
      if (!Number.isFinite(nextVal)) continue;
      if (oldVal === null || oldVal === undefined || Number(oldVal) !== nextVal) {
        payload[key] = Math.trunc(nextVal);
        rows.push({ label, oldVal: oldVal ?? t("camera.na"), newVal: Math.trunc(nextVal) });
      }
    }
    if (!rows.length) {
      showToast("warn", t("camera.encoderNoChanges"));
      return;
    }

    openConfirmModal({
      title: t("camera.modalEncoderTitle"),
      rows,
      onConfirm: async () => {
        const res = await api.cameraUpdateEncoder(payload);
        if (disposed) return { ok: true };
        showToast(
          "ok",
          t("camera.toastEncoderApplied", { stream: state.selectedStream }),
          res && res.note ? res.note : "",
        );
        state.encoderDirty = false;
        await fetchInfo({ silent: true, forceSyncDrafts: true });
        await fetchAudit({ render: true });
        return { ok: true };
      },
    });
  }

  function handleImagingApply() {
    const info = state.info;
    if (!info || !info.reachable || !state.imagingDraft) return;
    const current = getImagingSnapshot(info);
    const intFields = [
      ["brightness", t("camera.brightnessLabel")],
      ["contrast", t("camera.contrastLabel")],
      ["saturation", t("camera.saturationLabel")],
      ["sharpness", t("camera.sharpnessLabel")],
      ["wdr_level", t("camera.wdrLevelLabel")],
      ["max_exposure_time", t("camera.maxExposureLabel")],
      ["max_gain", t("camera.maxGainLabel")],
    ];
    const enumFields = [
      ["backlight", t("camera.backlightLabel")],
      ["wdr", t("camera.wdrLabel")],
      ["ir_cut", t("camera.irCutLabel")],
    ];
    const payload = {};
    const rows = [];
    for (const [key, label] of intFields) {
      const nextVal = Number(state.imagingDraft[key]);
      const oldVal = current[key];
      if (!Number.isFinite(nextVal)) continue;
      if (oldVal === null || oldVal === undefined || Number(oldVal) !== nextVal) {
        payload[key] = Math.trunc(nextVal);
        rows.push({ label, oldVal: oldVal ?? t("camera.na"), newVal: Math.trunc(nextVal) });
      }
    }
    for (const [key, label] of enumFields) {
      const nextVal = String(state.imagingDraft[key]);
      const oldVal = current[key];
      if (String(oldVal) !== nextVal) {
        payload[key] = nextVal;
        rows.push({ label, oldVal: oldVal ?? t("camera.na"), newVal: nextVal });
      }
    }
    if (!rows.length) {
      showToast("warn", t("camera.imagingNoChanges"));
      return;
    }

    openConfirmModal({
      title: t("camera.modalImagingTitle"),
      rows,
      onConfirm: async () => {
        const res = await api.cameraUpdateImaging(payload);
        if (disposed) return { ok: true };
        showToast(
          "ok",
          t("camera.toastImagingApplied"),
          res && res.note ? res.note : "",
        );
        state.imagingDirty = false;
        await fetchInfo({ silent: true, forceSyncDrafts: true });
        await fetchAudit({ render: true });
        return { ok: true };
      },
    });
  }

  function renderAuditCard() {
    if (!auditCardEl) return;
    clearEl(auditCardEl);

    const toggleBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-sm",
        onClick: () => {
          state.auditExpanded = !state.auditExpanded;
          renderAuditCard();
        },
      },
      state.auditExpanded ? t("camera.auditToggleHide") : t("camera.auditToggleShow"),
    );

    const refreshBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-sm",
        onClick: () => fetchAudit({ render: true }),
      },
      icon("refresh", 14),
      t("camera.refresh"),
    );

    auditCardEl.appendChild(
      h(
        "div",
        { className: "cam-section-head" },
        h(
          "div",
          null,
          h("h2", { className: "cam-section-title" }, icon("terminal", 16), t("camera.auditTitle")),
          h("p", { className: "cam-section-sub" }, t("camera.auditSubtitle")),
        ),
        h("div", { className: "cam-head-actions" }, toggleBtn, refreshBtn),
      ),
    );

    if (!state.auditExpanded) return;

    if (state.auditError) {
      auditCardEl.appendChild(
        errorBox(state.auditError, () => fetchAudit({ render: true })),
      );
      return;
    }

    if (!state.auditItems.length) {
      auditCardEl.appendChild(emptyBox(t("camera.auditEmpty")));
      return;
    }

    const tbody = h("tbody");
    for (const item of state.auditItems) {
      const ok = item.result === "ok";
      tbody.appendChild(
        h(
          "tr",
          null,
          h("td", { className: "mono text-sm" }, item.ts || t("camera.na")),
          h("td", { className: "mono text-sm" }, item.action || t("camera.na")),
          h("td", { className: "cam-audit-details" }, formatAuditDetails(item.details)),
          h(
            "td",
            null,
            h(
              "span",
              { className: `badge ${ok ? "badge-ok" : "badge-danger"}` },
              ok ? t("camera.auditResultOk") : t("camera.auditResultFailed"),
            ),
          ),
          h("td", { className: "cam-audit-note" }, item.note || t("camera.na")),
        ),
      );
    }

    auditCardEl.appendChild(
      h(
        "div",
        { className: "cam-audit-scroll" },
        h(
          "table",
          null,
          h(
            "thead",
            null,
            h(
              "tr",
              null,
              h("th", null, t("camera.auditColTime")),
              h("th", null, t("camera.auditColAction")),
              h("th", null, t("camera.auditColDetails")),
              h("th", null, t("camera.auditColResult")),
              h("th", null, t("camera.auditColNote")),
            ),
          ),
          tbody,
        ),
      ),
    );
  }

  function renderProfileCard(prof, labelKey) {
    const enc = (prof && prof.encoder) || {};
    return h(
      "div",
      { className: "cam-profile-card" },
      h(
        "div",
        { className: "cam-profile-head" },
        h("div", { className: "cam-profile-title" }, t(labelKey)),
        h(
          "span",
          { className: "badge badge-neutral" },
          `${enc.resolution || t("camera.na")} · ${t("camera.readOnlyBadge")}`,
        ),
      ),
      h(
        "div",
        { className: "cam-profile-kv" },
        h("div", { className: "kv-item" }, h("span", { className: "kv-key" }, t("camera.fpsLabel")), h("span", { className: "kv-val mono" }, enc.fps ?? t("camera.na"))),
        h("div", { className: "kv-item" }, h("span", { className: "kv-key" }, t("camera.bitrateLabel")), h("span", { className: "kv-val mono" }, enc.bitrate_kbps !== null && enc.bitrate_kbps !== undefined ? `${enc.bitrate_kbps} ${t("camera.bitrateUnit")}` : t("camera.na"))),
        h("div", { className: "kv-item" }, h("span", { className: "kv-key" }, t("camera.qualityLabel")), h("span", { className: "kv-val mono" }, enc.quality ?? t("camera.na"))),
        h("div", { className: "kv-item" }, h("span", { className: "kv-key" }, t("camera.govLengthLabel")), h("span", { className: "kv-val mono" }, enc.gov_length ?? t("camera.na"))),
        h("div", { className: "kv-item" }, h("span", { className: "kv-key" }, t("camera.encodingIntervalLabel")), h("span", { className: "kv-val mono" }, enc.encoding_interval ?? t("camera.na"))),
      ),
    );
  }

  function renderView() {
    if (disposed || !state.info) return;
    const info = state.info;
    const writesEnabled = Boolean(info.writes_enabled);
    const reachable = Boolean(info.reachable);
    const controlsDisabled = !writesEnabled || !reachable || state.ptzBusy;
    const settingsDisabled = !writesEnabled || !reachable;
    const guard = info.guard || {};
    const homeName = guard.home_preset || "Home";
    const presets = (info.ptz && Array.isArray(info.ptz.presets)) ? info.ptz.presets : [];
    const hasHomePreset = presets.some((p) => isHomePreset(p, homeName));

    if (!viewRoot) {
      clearEl(container);
      viewRoot = h("div", { className: "cam-view" });
      toastSlot = h("div");
      auditCardEl = h("section", { className: "card" });
      container.appendChild(viewRoot);
    }

    // Preserve active elements and rebuild cleanly around the persistent slots.
    clearEl(viewRoot);
    guardBannerTextEl = null;
    guardStatValEl = null;

    viewRoot.appendChild(toastSlot);
    renderToastSlot();

    // Live Preview & ROI Overlay (top of camera page, persistent element so polling won't reset MJPEG socket)
    viewRoot.appendChild(initLiveCard());
    renderRoiOverlay();
    renderLiveHeaderAndFooter();

    // Read-only banner when CCTV_DASH_ALLOW_CAMERA_CONTROL=0
    if (!writesEnabled) {
      viewRoot.appendChild(
        h(
          "div",
          { className: "cam-banner cam-banner-readonly", role: "status" },
          h(
            "div",
            { className: "cam-banner-body" },
            h("span", { className: "cam-banner-icon" }, icon("lock", 17)),
            h(
              "div",
              null,
              h("div", { className: "cam-banner-title" }, t("camera.readonlyTitle")),
              h("div", { className: "cam-banner-desc" }, t("camera.readonlyDesc")),
            ),
          ),
        ),
      );
    }

    // Active guard banner (countdown when auto_return is ON and return_at is set, paused warning otherwise, always Return to Home button)
    if (guard.active) {
      const secs = getGuardSecondsLeft(guard);
      const hasCountdown = hasGuardCountdown(guard);
      guardBannerTextEl = h(
        "div",
        { className: "cam-banner-title" },
        hasCountdown
          ? (secs > 0
              ? t("camera.guardBannerText", { seconds: secs })
              : t("camera.guardBannerReturning"))
          : t("camera.guardBannerPaused"),
      );
      viewRoot.appendChild(
        h(
          "div",
          { className: "cam-banner cam-banner-guard", role: "alert" },
          h(
            "div",
            { className: "cam-banner-body" },
            h("span", { className: "cam-banner-icon" }, icon("alert", 17)),
            guardBannerTextEl,
          ),
          writesEnabled
            ? h(
                "button",
                {
                  type: "button",
                  className: "btn btn-sm btn-primary",
                  disabled: controlsDisabled || !hasHomePreset,
                  title: hasHomePreset ? "" : t("camera.toastHomeMissing"),
                  onClick: () => doReturnHome(),
                },
                t("camera.returnHomeBtn"),
              )
            : null,
        ),
      );
    }

    // Offline banner
    if (!reachable) {
      viewRoot.appendChild(
        h(
          "div",
          { className: "cam-banner cam-banner-offline", role: "alert" },
          h(
            "div",
            { className: "cam-banner-body" },
            h("span", { className: "cam-banner-icon" }, icon("alert", 17)),
            h(
              "div",
              null,
              h("div", { className: "cam-banner-title" }, t("camera.offlineTitle")),
              h("div", { className: "cam-banner-desc" }, t("camera.offlineDesc")),
              info.error ? h("div", { className: "cam-toast-raw mono" }, String(info.error)) : null,
            ),
          ),
        ),
      );
    }

    // Missing Home preset warning banner
    if (writesEnabled && reachable && !hasHomePreset) {
      viewRoot.appendChild(
        h(
          "div",
          { className: "cam-banner cam-banner-warn", role: "status" },
          h(
            "div",
            { className: "cam-banner-body" },
            h("span", { className: "cam-banner-icon" }, icon("alert", 17)),
            h(
              "div",
              null,
              h("div", { className: "cam-banner-title" }, t("camera.homeMissingTitle")),
              h("div", { className: "cam-banner-desc" }, t("camera.homeMissingDesc", { name: homeName })),
            ),
          ),
          h(
            "button",
            {
              type: "button",
              className: "btn btn-sm btn-primary",
              disabled: controlsDisabled,
              onClick: () => doPresetSave(homeName),
            },
            t("camera.createHomeBtn"),
          ),
        ),
      );
    }

    // --- Section 1: Status & Info ---
    const secs = getGuardSecondsLeft(guard);
    const autoReturnEnabled = guard.auto_return !== false;
    const hasCountdown = hasGuardCountdown(guard);
    guardStatValEl = h(
      "div",
      { className: "cam-stat-val" },
      guard.active
        ? (hasCountdown ? t("camera.guardActive", { seconds: secs }) : t("camera.guardBannerPaused"))
        : t("camera.guardIdle"),
    );
    const imgSnap = getImagingSnapshot(info);
    const infoCard = h(
      "section",
      { className: "card" },
      h(
        "div",
        { className: "cam-section-head" },
        h(
          "div",
          null,
          h("h2", { className: "cam-section-title" }, icon("camera", 16), t("camera.infoTitle")),
          h("p", { className: "cam-section-sub" }, t("camera.infoSubtitle")),
        ),
        h(
          "div",
          { className: "cam-head-actions" },
          h(
            "span",
            { className: `badge ${reachable ? "badge-ok" : "badge-danger"}` },
            h("span", { className: `dot ${reachable ? "dot-ok" : "dot-danger"}` }),
            reachable ? t("camera.statusOnline") : t("camera.statusOffline"),
          ),
          h(
            "button",
            {
              type: "button",
              className: "btn btn-sm",
              onClick: () => fetchInfo({ silent: false, forceSyncDrafts: false }),
            },
            icon("refresh", 14),
            t("camera.refresh"),
          ),
        ),
      ),
      h(
        "div",
        { className: "cam-info-grid" },
        h(
          "div",
          { className: "cam-stat-box" },
          h("div", { className: "cam-stat-label" }, t("camera.deviceProfile")),
          h("div", { className: "cam-stat-val mono" }, (info.device && info.device.profile) || t("camera.na")),
        ),
        h(
          "div",
          { className: "cam-stat-box" },
          h("div", { className: "cam-stat-label" }, t("camera.ptzNode")),
          h(
            "div",
            { className: "cam-stat-val mono" },
            info.ptz ? `${info.ptz.node || "—"} / ${info.ptz.configuration || "—"}` : t("camera.na"),
          ),
        ),
        h(
          "div",
          { className: "cam-stat-box" },
          h("div", { className: "cam-stat-label" }, t("camera.guardStatus")),
          guardStatValEl,
          h(
            "div",
            { className: "cam-stat-sub" },
            t("camera.guardReturnRule", {
              seconds: guard.return_seconds ?? 25,
              preset: homeName,
            }),
          ),
        ),
        h(
          "div",
          { className: "cam-stat-box" },
          h("div", { className: "cam-stat-label" }, t("camera.bitrateWatchdog")),
          h(
            "div",
            { className: "cam-stat-val mono" },
            info.bitrate_state && info.bitrate_state.desired !== undefined
              ? `${info.bitrate_state.desired} ${t("camera.bitrateUnit")}`
              : t("camera.na"),
          ),
        ),
      ),
      reachable
        ? h(
            "div",
            { className: "cam-profiles-grid" },
            renderProfileCard(findProfile(info, "main"), "camera.streamMain"),
            renderProfileCard(findProfile(info, "sub"), "camera.streamSub"),
          )
        : null,
      reachable
        ? h(
            "div",
            { className: "cam-imaging-summary" },
            h("div", { className: "cam-imaging-summary-title" }, t("camera.imagingSummaryTitle")),
            h(
              "div",
              { className: "chip-row" },
              h("span", { className: "chip" }, `${t("camera.brightnessLabel")}: `, h("strong", null, String(imgSnap.brightness))),
              h("span", { className: "chip" }, `${t("camera.contrastLabel")}: `, h("strong", null, String(imgSnap.contrast))),
              h("span", { className: "chip" }, `${t("camera.saturationLabel")}: `, h("strong", null, String(imgSnap.saturation))),
              h("span", { className: "chip" }, `${t("camera.sharpnessLabel")}: `, h("strong", null, String(imgSnap.sharpness))),
              h("span", { className: "chip" }, `${t("camera.backlightLabel")}: `, h("strong", null, String(imgSnap.backlight))),
              h("span", { className: "chip" }, `${t("camera.wdrLabel")}: `, h("strong", null, `${imgSnap.wdr} (${imgSnap.wdr_level})`)),
              h("span", { className: "chip" }, `${t("camera.irCutLabel")}: `, h("strong", null, String(imgSnap.ir_cut))),
              h("span", { className: "chip" }, `${t("camera.maxExposureLabel")}: `, h("strong", null, String(imgSnap.max_exposure_time))),
              h("span", { className: "chip" }, `${t("camera.maxGainLabel")}: `, h("strong", null, String(imgSnap.max_gain))),
              h("span", { className: "chip" }, `${t("camera.whiteBalanceLabel")}: `, h("strong", null, String(imgSnap.white_balance))),
            ),
          )
        : null,
      h(
        "div",
        { className: "cam-note-chips" },
        h("span", { className: "cam-note-chip" }, t("camera.noteGovLength")),
        h("span", { className: "cam-note-chip" }, t("camera.noteWdrBacklight")),
        h("span", { className: "cam-note-chip" }, t("camera.noteResolutionRo")),
      ),
    );
    viewRoot.appendChild(infoCard);

    // --- Section 2: PTZ & Presets ---
    const speedValEl = h("span", { className: "cam-field-val" }, state.ptzSpeed.toFixed(1));
    const speedSlider = h("input", {
      type: "range",
      className: "cam-slider",
      min: "0.1",
      max: "1.0",
      step: "0.1",
      value: state.ptzSpeed.toFixed(1),
      disabled: controlsDisabled,
      "aria-label": t("camera.speedLabel"),
      onInput: (e) => {
        state.ptzSpeed = Number(e.target.value);
        speedValEl.textContent = state.ptzSpeed.toFixed(1);
      },
    });

    const presetsListEl = h("div", { className: "cam-presets-list" });
    if (!presets.length) {
      presetsListEl.appendChild(emptyBox(t("camera.presetsEmpty")));
    } else {
      for (const preset of presets) {
        const isHome = isHomePreset(preset, homeName);
        presetsListEl.appendChild(
          h(
            "div",
            { className: `cam-preset-item${isHome ? " cam-preset-item-home" : ""}` },
            h(
              "div",
              { className: "cam-preset-meta" },
              h("span", { className: "cam-preset-name" }, preset.name),
              isHome ? h("span", { className: "badge badge-ok" }, t("camera.homeBadge")) : null,
              h("span", { className: "cam-preset-token" }, preset.token),
            ),
            h(
              "div",
              { className: "cam-preset-actions" },
              h(
                "button",
                {
                  type: "button",
                  className: "btn btn-sm",
                  disabled: controlsDisabled,
                  onClick: () => doPresetGoto(preset),
                },
                t("camera.gotoPreset"),
              ),
              writesEnabled
                ? h(
                    "button",
                    {
                      type: "button",
                      className: "cam-btn-icon-danger",
                      disabled: controlsDisabled || isHome,
                      title: isHome ? t("camera.deleteHomeDisabledTip") : t("camera.deletePresetBtn"),
                      "aria-label": isHome ? t("camera.deleteHomeDisabledTip") : t("camera.deletePresetAria", { name: preset.name }),
                      onClick: () => {
                        if (!isHome) confirmDeletePreset(preset);
                      },
                    },
                    trashIcon(14),
                  )
                : null,
            ),
          ),
        );
      }
    }

    const autoReturnInput = h("input", {
      type: "checkbox",
      id: "cam-autoreturn-toggle",
      checked: autoReturnEnabled,
      disabled: !writesEnabled || state.guardBusy,
      onChange: (e) => doToggleAutoReturn(e.target.checked),
    });

    const autoReturnBox = h(
      "div",
      { className: "cam-autoreturn-box" },
      h(
        "div",
        { className: "cam-autoreturn-row" },
        h("label", { className: "cam-autoreturn-label", htmlFor: "cam-autoreturn-toggle", for: "cam-autoreturn-toggle" }, t("camera.autoReturnLabel")),
        h(
          "label",
          { className: "cam-switch" },
          autoReturnInput,
          h("span", { className: "cam-switch-track" }),
        ),
      ),
      h(
        "div",
        { className: "cam-field-hint" },
        autoReturnEnabled
          ? t("camera.autoReturnDescOn", { seconds: guard.return_seconds ?? 25 })
          : t("camera.autoReturnDescOff"),
      ),
    );

    const presetNameEl = h("input", {
      type: "text",
      className: "cam-input",
      maxlength: "30",
      value: state.presetNameInput,
      placeholder: t("camera.savePresetPlaceholder"),
      disabled: controlsDisabled,
      "aria-label": t("camera.savePresetLabel"),
      onInput: (e) => {
        state.presetNameInput = e.target.value;
      },
    });

    const ptzCard = h(
      "section",
      { className: "card" },
      h(
        "div",
        { className: "cam-section-head" },
        h(
          "div",
          null,
          h("h2", { className: "cam-section-title" }, icon("grid", 16), t("camera.ptzTitle")),
          h("p", { className: "cam-section-sub" }, t("camera.ptzSubtitle")),
        ),
      ),
      h(
        "div",
        { className: "cam-ptz-layout" },
        h(
          "div",
          { className: "cam-ptz-panel" },
          h(
            "div",
            { className: "cam-dpad-wrap" },
            h(
              "div",
              { className: "cam-dpad", role: "group", "aria-label": t("camera.dpadLabel") },
              h("div"),
              h(
                "button",
                {
                  type: "button",
                  className: "cam-dpad-btn",
                  disabled: controlsDisabled,
                  "aria-label": t("camera.moveUp"),
                  onClick: () => doPtzMove("up"),
                },
                "↑",
              ),
              h("div"),
              h(
                "button",
                {
                  type: "button",
                  className: "cam-dpad-btn",
                  disabled: controlsDisabled,
                  "aria-label": t("camera.moveLeft"),
                  onClick: () => doPtzMove("left"),
                },
                "←",
              ),
              h(
                "button",
                {
                  type: "button",
                  className: "cam-dpad-btn cam-dpad-stop",
                  disabled: controlsDisabled,
                  "aria-label": t("camera.stopBtn"),
                  onClick: () => doPtzStop(),
                },
                t("camera.stopBtn"),
              ),
              h(
                "button",
                {
                  type: "button",
                  className: "cam-dpad-btn",
                  disabled: controlsDisabled,
                  "aria-label": t("camera.moveRight"),
                  onClick: () => doPtzMove("right"),
                },
                "→",
              ),
              h("div"),
              h(
                "button",
                {
                  type: "button",
                  className: "cam-dpad-btn",
                  disabled: controlsDisabled,
                  "aria-label": t("camera.moveDown"),
                  onClick: () => doPtzMove("down"),
                },
                "↓",
              ),
              h("div"),
            ),
            h(
              "div",
              { className: "cam-zoom-row" },
              h(
                "button",
                {
                  type: "button",
                  className: "btn cam-zoom-btn",
                  disabled: controlsDisabled,
                  onClick: () => doPtzMove("zoom_out"),
                },
                t("camera.zoomOut"),
              ),
              h(
                "button",
                {
                  type: "button",
                  className: "btn cam-zoom-btn",
                  disabled: controlsDisabled,
                  onClick: () => doPtzMove("zoom_in"),
                },
                t("camera.zoomIn"),
              ),
            ),
          ),
          h(
            "div",
            { className: "cam-speed-row" },
            h("div", { className: "cam-speed-head" }, h("span", null, t("camera.speedLabel")), speedValEl),
            speedSlider,
            h("div", { className: "cam-field-hint" }, t("camera.durationHint")),
          ),
          autoReturnBox,
        ),
        h(
          "div",
          { className: "cam-ptz-panel" },
          h("h3", { className: "cam-form-title" }, t("camera.presetsTitle")),
          presetsListEl,
          h(
            "form",
            {
              className: "cam-save-preset-form",
              onSubmit: (e) => {
                e.preventDefault();
                doPresetSave();
              },
            },
            h("label", { className: "cam-label" }, t("camera.savePresetTitle")),
            h(
              "div",
              { className: "cam-save-preset-row" },
              presetNameEl,
              h(
                "button",
                { type: "submit", className: "btn btn-primary", disabled: controlsDisabled },
                t("camera.savePresetBtn"),
              ),
            ),
            h("div", { className: "cam-field-hint" }, t("camera.savePresetHint")),
            state.presetError ? h("div", { className: "cam-inline-error", role: "alert" }, state.presetError) : null,
          ),
        ),
      ),
    );
    viewRoot.appendChild(ptzCard);

    // --- Section 3: Camera Settings (Encoder & Imaging) ---
    const bounds = getEncoderBounds(info);
    const encDraft = state.encoderDraft || { bitrate_kbps: 4096, fps: 15, gov_length: 80, quality: 4 };
    const imgDraft = state.imagingDraft || getImagingSnapshot(info);
    const selectedProf = findProfile(info, state.selectedStream);
    const selectedRes = (selectedProf && selectedProf.encoder && selectedProf.encoder.resolution) || t("camera.na");

    const streamSelect = h(
      "select",
      {
        className: "cam-select",
        disabled: settingsDisabled,
        "aria-label": t("camera.encoderStreamLabel"),
        onChange: (e) => {
          state.selectedStream = e.target.value;
          state.encoderDirty = false;
          syncDraftsFromInfo(false);
          renderView();
        },
      },
      h("option", { value: "main", selected: state.selectedStream === "main" }, t("camera.streamMain")),
      h("option", { value: "sub", selected: state.selectedStream === "sub" }, t("camera.streamSub")),
    );

    function encNumField(key, labelKey, [min, max], step, hintText) {
      return h(
        "div",
        { className: "cam-field" },
        h("label", { className: "cam-label" }, t(labelKey)),
        h("input", {
          type: "number",
          className: "cam-input mono",
          min: String(min),
          max: String(max),
          step: String(step),
          value: String(encDraft[key] ?? ""),
          disabled: settingsDisabled,
          onInput: (e) => {
            state.encoderDraft = { ...encDraft, [key]: e.target.value };
            state.encoderDirty = true;
          },
        }),
        h("div", { className: "cam-field-hint" }, hintText),
      );
    }

    const encoderForm = h(
      "form",
      {
        className: "cam-form-card",
        onSubmit: (e) => {
          e.preventDefault();
          handleEncoderApply();
        },
      },
      h(
        "h3",
        { className: "cam-form-title" },
        t("camera.encoderTitle"),
        h("span", { className: "cam-note-chip" }, t("camera.noteGovLength")),
      ),
      h(
        "div",
        { className: "cam-fields-2col" },
        h("div", { className: "cam-field" }, h("label", { className: "cam-label" }, t("camera.encoderStreamLabel")), streamSelect),
        h(
          "div",
          { className: "cam-field" },
          h("label", { className: "cam-label" }, t("camera.resolutionLabel")),
          h(
            "div",
            { className: "cam-ro-field" },
            h("span", { className: "mono" }, selectedRes),
            h("span", { className: "badge badge-neutral" }, t("camera.readOnlyBadge")),
          ),
        ),
      ),
      encNumField("bitrate_kbps", "camera.bitrateLabel", bounds.bitrate_kbps, 64, t("camera.encoderBitrateHint")),
      h(
        "div",
        { className: "cam-fields-2col" },
        encNumField("fps", "camera.fpsLabel", bounds.fps, 1, t("camera.encoderFpsHint", { min: bounds.fps[0], max: bounds.fps[1] })),
        encNumField("gov_length", "camera.govLengthLabel", bounds.gov_length, 1, t("camera.encoderGovHint", { min: bounds.gov_length[0], max: bounds.gov_length[1] })),
      ),
      encNumField("quality", "camera.qualityLabel", bounds.quality, 1, t("camera.encoderQualityHint", { min: bounds.quality[0], max: bounds.quality[1] })),
      h(
        "div",
        { className: "cam-form-actions" },
        h(
          "button",
          {
            type: "button",
            className: "btn btn-sm",
            disabled: settingsDisabled,
            onClick: () => {
              state.encoderDirty = false;
              syncDraftsFromInfo(false);
              renderView();
            },
          },
          t("camera.resetForm"),
        ),
        h(
          "button",
          { type: "submit", className: "btn btn-primary", disabled: settingsDisabled },
          t("camera.encoderApplyBtn"),
        ),
      ),
    );

    function imgSliderField(key, labelKey, min = 0, max = 100) {
      const rangeEl = h("input", {
        type: "range",
        className: "cam-slider",
        min: String(min),
        max: String(max),
        step: "1",
        value: String(imgDraft[key] ?? min),
        disabled: settingsDisabled,
        "aria-label": t(labelKey),
      });
      const numEl = h("input", {
        type: "number",
        className: "cam-input mono",
        min: String(min),
        max: String(max),
        step: "1",
        value: String(imgDraft[key] ?? min),
        disabled: settingsDisabled,
        "aria-label": t(labelKey),
      });
      rangeEl.addEventListener("input", () => {
        numEl.value = rangeEl.value;
        state.imagingDraft = { ...state.imagingDraft, [key]: Number(rangeEl.value) };
        state.imagingDirty = true;
      });
      numEl.addEventListener("input", () => {
        rangeEl.value = numEl.value;
        state.imagingDraft = { ...state.imagingDraft, [key]: numEl.value };
        state.imagingDirty = true;
      });
      return h(
        "div",
        { className: "cam-field" },
        h("label", { className: "cam-label" }, t(labelKey)),
        h("div", { className: "cam-slider-pair" }, rangeEl, numEl),
      );
    }

    function imgSelectField(key, labelKey, options) {
      const sel = h(
        "select",
        {
          className: "cam-select",
          disabled: settingsDisabled,
          "aria-label": t(labelKey),
          onChange: (e) => {
            state.imagingDraft = { ...state.imagingDraft, [key]: e.target.value };
            state.imagingDirty = true;
          },
        },
        ...options.map(([val, textKey]) =>
          h("option", { value: val, selected: String(imgDraft[key]) === val }, t(textKey)),
        ),
      );
      return h("div", { className: "cam-field" }, h("label", { className: "cam-label" }, t(labelKey)), sel);
    }

    const imagingForm = h(
      "form",
      {
        className: "cam-form-card",
        onSubmit: (e) => {
          e.preventDefault();
          handleImagingApply();
        },
      },
      h(
        "h3",
        { className: "cam-form-title" },
        t("camera.imagingTitle"),
        h("span", { className: "cam-note-chip" }, t("camera.noteWdrBacklight")),
      ),
      imgSliderField("brightness", "camera.brightnessLabel", 0, 100),
      imgSliderField("contrast", "camera.contrastLabel", 0, 100),
      imgSliderField("saturation", "camera.saturationLabel", 0, 100),
      imgSliderField("sharpness", "camera.sharpnessLabel", 0, 100),
      h(
        "div",
        { className: "cam-fields-2col" },
        imgSelectField("backlight", "camera.backlightLabel", [
          ["OFF", "camera.optOff"],
          ["ON", "camera.optOn"],
        ]),
        imgSelectField("wdr", "camera.wdrLabel", [
          ["OFF", "camera.optOff"],
          ["ON", "camera.optOn"],
        ]),
      ),
      imgSliderField("wdr_level", "camera.wdrLevelLabel", 0, 100),
      h(
        "div",
        { className: "cam-fields-2col" },
        imgSelectField("ir_cut", "camera.irCutLabel", [
          ["AUTO", "camera.optAuto"],
          ["ON", "camera.optOn"],
          ["OFF", "camera.optOff"],
        ]),
        h(
          "div",
          { className: "cam-field" },
          h("label", { className: "cam-label" }, t("camera.whiteBalanceLabel")),
          h(
            "div",
            { className: "cam-ro-field" },
            h("span", { className: "mono" }, imgSnap.white_balance),
            h("span", { className: "badge badge-neutral" }, t("camera.readOnlyBadge")),
          ),
        ),
      ),
      h(
        "div",
        { className: "cam-fields-2col" },
        h(
          "div",
          { className: "cam-field" },
          h("label", { className: "cam-label" }, t("camera.maxExposureLabel")),
          h("input", {
            type: "number",
            className: "cam-input mono",
            min: "10",
            max: "320000",
            step: "1",
            value: String(imgDraft.max_exposure_time ?? 40000),
            disabled: settingsDisabled,
            onInput: (e) => {
              state.imagingDraft = { ...state.imagingDraft, max_exposure_time: e.target.value };
              state.imagingDirty = true;
            },
          }),
        ),
        h(
          "div",
          { className: "cam-field" },
          h("label", { className: "cam-label" }, t("camera.maxGainLabel")),
          h("input", {
            type: "number",
            className: "cam-input mono",
            min: "0",
            max: "100",
            step: "1",
            value: String(imgDraft.max_gain ?? 100),
            disabled: settingsDisabled,
            onInput: (e) => {
              state.imagingDraft = { ...state.imagingDraft, max_gain: e.target.value };
              state.imagingDirty = true;
            },
          }),
        ),
      ),
      h(
        "div",
        { className: "cam-form-actions" },
        h(
          "button",
          {
            type: "button",
            className: "btn btn-sm",
            disabled: settingsDisabled,
            onClick: () => {
              state.imagingDirty = false;
              syncDraftsFromInfo(false);
              renderView();
            },
          },
          t("camera.resetForm"),
        ),
        h(
          "button",
          { type: "submit", className: "btn btn-primary", disabled: settingsDisabled },
          t("camera.imagingApplyBtn"),
        ),
      ),
    );

    const settingsCard = h(
      "section",
      { className: "card" },
      h(
        "div",
        { className: "cam-section-head" },
        h(
          "div",
          null,
          h("h2", { className: "cam-section-title" }, icon("settings", 16), t("camera.settingsTitle")),
          h("p", { className: "cam-section-sub" }, t("camera.settingsSubtitle")),
        ),
      ),
      h("div", { className: "cam-settings-grid" }, encoderForm, imagingForm),
    );
    viewRoot.appendChild(settingsCard);

    // --- Section 4: Audit History ---
    viewRoot.appendChild(auditCardEl);
    renderAuditCard();
  }

  document.addEventListener("visibilitychange", onVisibilityChange);

  await Promise.all([
    fetchInfo({ silent: false, forceSyncDrafts: true }),
    fetchRoi({ render: false }),
    fetchAudit({ render: false }),
  ]);
  if (!disposed && state.info) {
    renderRoiOverlay();
    renderLiveHeaderAndFooter();
    renderAuditCard();
    schedulePoll();
  }

  return () => {
    disposed = true;
    stopLiveSocket();
    clearTimers();
    closeModal();
    document.removeEventListener("visibilitychange", onVisibilityChange);
  };
}
