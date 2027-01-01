/**
 * Same-origin API client mapped to docs/reference/api-contract.md.
 * Triggers global unauthorized callback on any HTTP 401 response (except /api/login).
 */

import { t } from "./i18n.js";

let onUnauthorizedHandler = null;

export function setUnauthorizedHandler(fn) {
  onUnauthorizedHandler = fn;
}

export class ApiError extends Error {
  constructor(status, message, data = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

function buildQuery(params = {}) {
  const sp = new URLSearchParams();
  for (const [key, val] of Object.entries(params)) {
    if (val === undefined || val === null || val === "") continue;
    sp.set(key, String(val));
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : "";
}

async function request(path, options = {}, { skipAuthRedirect = false } = {}) {
  const { headers: optionHeaders, ...restOptions } = options;
  const res = await fetch(path, {
    credentials: "same-origin",
    headers: {
      Accept: "application/json",
      ...(restOptions.body ? { "Content-Type": "application/json" } : {}),
      ...(optionHeaders || {}),
    },
    ...restOptions,
  });

  if (res.status === 401 && !skipAuthRedirect) {
    if (onUnauthorizedHandler) onUnauthorizedHandler();
    throw new ApiError(401, t("app.sessionExpired"), null);
  }

  if (res.status === 204) {
    return null;
  }

  let data = null;
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    try {
      data = await res.json();
    } catch {
      data = null;
    }
  }

  if (!res.ok) {
    const detail = data && typeof data.detail === "string" ? data.detail : `HTTP ${res.status}`;
    throw new ApiError(res.status, detail, data);
  }

  return data;
}

function postWithCsrf(path, body) {
  return request(path, {
    method: "POST",
    headers: { "X-CCTV-CSRF": "1" },
    body: JSON.stringify(body),
  });
}

function patchWithCsrf(path, body) {
  return request(path, {
    method: "PATCH",
    headers: { "X-CCTV-CSRF": "1" },
    body: JSON.stringify(body),
  });
}

function deleteWithCsrf(path) {
  return request(path, {
    method: "DELETE",
    headers: { "X-CCTV-CSRF": "1" },
  });
}

export const api = {
  // Auth
  me() {
    return request("/api/me", { method: "GET" }, { skipAuthRedirect: true });
  },
  login(password) {
    return request(
      "/api/login",
      { method: "POST", body: JSON.stringify({ password }) },
      { skipAuthRedirect: true },
    );
  },
  logout() {
    return request("/api/logout", { method: "POST" }, { skipAuthRedirect: true });
  },

  // Status
  status() {
    return request("/api/status");
  },
  statusVisit() {
    return request("/api/status/visit");
  },
  tvState() {
    return request("/api/tv/state");
  },
  liveBoxes() {
    return request("/api/live/boxes");
  },

  // Events
  events(params = {}) {
    return request(`/api/events${buildQuery(params)}`);
  },
  eventDetail(id) {
    return request(`/api/events/${encodeURIComponent(String(id))}`);
  },
  confirmEvent(eventId, payload = {}) {
    return postWithCsrf(`/api/events/${encodeURIComponent(String(eventId))}/confirm`, payload);
  },
  rejectEvent(eventId, { force = false } = {}) {
    return postWithCsrf(`/api/events/${encodeURIComponent(String(eventId))}/reject`, { force: Boolean(force) });
  },
  ignoreEvent(eventId, { force = false } = {}) {
    return postWithCsrf(`/api/events/${encodeURIComponent(String(eventId))}/ignore`, { force: Boolean(force) });
  },

  // Persons & Faces
  persons() {
    return request("/api/persons");
  },
  personDetail(id) {
    return request(`/api/persons/${encodeURIComponent(String(id))}`);
  },
  createPerson({ name, category }) {
    return postWithCsrf("/api/persons", { name, category });
  },
  updatePerson(id, payload = {}) {
    return patchWithCsrf(`/api/persons/${encodeURIComponent(String(id))}`, payload);
  },
  deletePerson(id, confirmName) {
    return deleteWithCsrf(
      `/api/persons/${encodeURIComponent(String(id))}${buildQuery({ confirm_name: confirmName })}`,
    );
  },
  deleteFace(faceId) {
    return deleteWithCsrf(`/api/faces/${encodeURIComponent(String(faceId))}`);
  },
  addPersonFace(personId, { event_id, force = false }) {
    return postWithCsrf(`/api/persons/${encodeURIComponent(String(personId))}/faces`, {
      event_id,
      force: Boolean(force),
    });
  },

  // Strangers
  strangers(includeNamed = false) {
    return request(`/api/strangers${buildQuery({ include_named: includeNamed ? "true" : "false" })}`);
  },
  promoteStranger(strangerId, { name, category, force = false }) {
    const body = { name, force: Boolean(force) };
    if (category !== undefined && category !== null && category !== "") {
      body.category = category;
    }
    return postWithCsrf(`/api/strangers/${encodeURIComponent(String(strangerId))}/promote`, body);
  },

  // Audit (Phase 2B dashboard gallery/event audit JSONL)
  dashboardAudit(limit = 50) {
    return request(`/api/audit${buildQuery({ limit })}`);
  },

  // Reports
  reportSummary(params = {}) {
    return request(`/api/reports/summary${buildQuery(params)}`);
  },
  reportDaily(days = 14) {
    return request(`/api/reports/daily${buildQuery({ days })}`);
  },
  reportTv(params = {}) {
    return request(`/api/reports/tv${buildQuery(params)}`);
  },

  // Logs
  logs(source, params = {}) {
    return request(`/api/logs/${encodeURIComponent(String(source))}${buildQuery(params)}`);
  },

  // Settings (Phase 1.1 read-only + Phase 2A guarded editable store)
  settingsCurrent() {
    return request("/api/settings/current");
  },
  settingsHistory(limit = 50) {
    return request(`/api/settings/history${buildQuery({ limit })}`);
  },
  settingsApply(changes) {
    return postWithCsrf("/api/settings/apply", { changes });
  },
  settingsRollback(backupId) {
    return postWithCsrf("/api/settings/rollback", { backup_id: backupId });
  },

  // Camera (Phase 2B/2C ONVIF info, PTZ with guard, presets, auto-return, ROI, encoder/imaging, audit)
  cameraInfo() {
    return request("/api/camera/info");
  },
  cameraAudit(limit = 50) {
    return request(`/api/camera/audit${buildQuery({ limit })}`);
  },
  cameraPtzMove({ direction, speed, duration_ms } = {}) {
    const body = { direction };
    if (speed !== undefined && speed !== null) body.speed = speed;
    if (duration_ms !== undefined && duration_ms !== null) body.duration_ms = duration_ms;
    return postWithCsrf("/api/camera/ptz/move", body);
  },
  cameraPtzStop() {
    return postWithCsrf("/api/camera/ptz/stop", {});
  },
  cameraPtzHome() {
    return postWithCsrf("/api/camera/ptz/home", {});
  },
  cameraGuardSettings(autoReturn) {
    return postWithCsrf("/api/camera/guard/settings", { auto_return: Boolean(autoReturn) });
  },
  cameraPresetGoto(payload) {
    return postWithCsrf("/api/camera/ptz/preset/goto", payload);
  },
  cameraPresetSave(name) {
    return postWithCsrf("/api/camera/ptz/preset/save", { name });
  },
  cameraPresetDelete(payload) {
    return postWithCsrf("/api/camera/ptz/preset/delete", payload);
  },
  cameraRoiGet() {
    return request("/api/camera/roi");
  },
  cameraRoiSave(polygon) {
    return postWithCsrf("/api/camera/roi", { polygon });
  },
  cameraUpdateEncoder(payload) {
    return postWithCsrf("/api/camera/settings/encoder", payload);
  },
  cameraUpdateImaging(payload) {
    return postWithCsrf("/api/camera/settings/imaging", payload);
  },

  // Site profile & Add-ons (Phase 2D)
  siteInfo() {
    return request("/api/site", { method: "GET" }, { skipAuthRedirect: true });
  },
  addonsList() {
    return request("/api/addons");
  },
  addonPopupConfig() {
    return request("/api/addons/popup_tv/config");
  },
  addonPopupHealth({ fresh = false, target = null } = {}) {
    if (target) {
      const qs = buildQuery({ target, ...(fresh ? { fresh: "1" } : {}) });
      return request(`/api/addons/popup_tv/health${qs}`);
    }
    return request(fresh ? "/api/addons/popup_tv/health?fresh=1" : "/api/addons/popup_tv/health");
  },
  addonPopupTargetProbe(payload) {
    return postWithCsrf("/api/addons/popup_tv/targets/probe", payload);
  },
  addonPopupSave(config) {
    return postWithCsrf("/api/addons/popup_tv/config", config);
  },
  addonPopupPreview(payload) {
    return postWithCsrf("/api/addons/popup_tv/preview", payload);
  },
  addonPopupTest(payload) {
    return postWithCsrf("/api/addons/popup_tv/test", payload);
  },
  addonPopupAudit(limit = 50) {
    return request(`/api/addons/popup_tv/audit?limit=${encodeURIComponent(limit)}`);
  },
};
