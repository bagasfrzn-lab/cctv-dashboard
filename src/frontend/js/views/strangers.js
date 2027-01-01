/**
 * Unknown (Strangers) view:
 * Lists unknown face clusters from GET /api/strangers with include_named toggle.
 * Phase 2B: supports promoting a stranger cluster to a person when writes_enabled === true.
 */

import { api } from "../api.js";
import { openEventModal } from "../components/eventModal.js";
import {
  clearEl,
  emptyBox,
  errorBox,
  fmtNum,
  fmtScore,
  fmtTimeShort,
  fmtWib,
  h,
  loadingBox,
  safeThumb,
  strangerLabel,
} from "../dom.js";
import { categoryLabel, getLang, registerLocale, t } from "../i18n.js";
import { icon } from "../icons.js";
import { hashForRoute } from "../routes.js";
import peopleEn from "../locales/people.en.js";
import peopleId from "../locales/people.id.js";

registerLocale("en", peopleEn);
registerLocale("id", peopleId);

const CATEGORIES = ["keluarga", "teman", "service", "pengawasan", "diabaikan"];

function validateName(raw) {
  const trimmed = String(raw || "").trim();
  if (!trimmed) return { ok: false, error: t("p2b.errorNameRequired") };
  if (trimmed.length > 40) return { ok: false, error: t("p2b.errorNameLength") };
  for (let i = 0; i < trimmed.length; i += 1) {
    const code = trimmed.charCodeAt(i);
    if (code < 32 || code === 127) {
      return { ok: false, error: t("p2b.errorNameControl") };
    }
  }
  return { ok: true, value: trimmed };
}

function templateLabel(tmpl) {
  if (!tmpl) return "";
  const key = `p2b.template.${tmpl}`;
  const val = t(key);
  return val === key ? String(tmpl) : val;
}

function actionLabel(action) {
  if (!action) return "—";
  const key = `p2b.action.${action}`;
  const val = t(key);
  return val === key ? String(action) : val;
}

function renderToast(toastWrap, kind, message, rawDetail = null) {
  clearEl(toastWrap);
  if (!message) return;
  const cls =
    kind === "error"
      ? "p2b-toast p2b-toast-error"
      : kind === "warn"
        ? "p2b-toast p2b-toast-warn"
        : "p2b-toast p2b-toast-ok";
  const closeBtn = h(
    "button",
    {
      type: "button",
      className: "icon-btn p2b-toast-close",
      "aria-label": t("p2b.dismiss"),
      onClick: () => clearEl(toastWrap),
    },
    icon("close", 14),
  );
  toastWrap.appendChild(
    h(
      "div",
      { className: cls, role: kind === "error" ? "alert" : "status", "aria-live": "polite" },
      h(
        "div",
        { className: "p2b-toast-body" },
        h("div", { className: "p2b-toast-msg" }, message),
        rawDetail
          ? h("div", { className: "p2b-toast-raw mono" }, t("p2b.errorRawDetail", { detail: rawDetail }))
          : null,
      ),
      closeBtn,
    ),
  );
}

function openPromoteModal(stranger, onSuccess) {
  const label = stranger.label || strangerLabel(stranger.id);
  const root = document.getElementById("modal-root") || document.body;
  let backdrop = null;
  let keyFn = null;
  let conflictInfo = null;
  let forceOverride = false;
  let busy = false;

  function close() {
    if (keyFn) {
      window.removeEventListener("keydown", keyFn);
      keyFn = null;
    }
    if (backdrop && backdrop.parentNode) {
      backdrop.parentNode.removeChild(backdrop);
    }
    backdrop = null;
  }

  const nameInput = h("input", {
    type: "text",
    className: "input",
    maxLength: "40",
    placeholder: t("p2b.namePlaceholder"),
    "aria-label": t("p2b.nameLabel"),
  });
  const catSelect = h(
    "select",
    { className: "select", "aria-label": t("p2b.categoryLabel") },
    ...CATEGORIES.map((c) => h("option", { value: c, selected: c === "teman" }, categoryLabel(c))),
  );
  const conflictWrap = h("div");
  const errBox = h("div");

  const cancelBtn = h("button", { type: "button", className: "btn", onClick: close }, t("p2b.cancel"));
  const submitBtn = h("button", { type: "submit", className: "btn btn-primary" }, t("p2b.strangers.promoteSubmit"));

  function renderConflict() {
    clearEl(conflictWrap);
    if (!conflictInfo) return;
    const cb = h("input", {
      type: "checkbox",
      checked: forceOverride,
      "aria-label": t("p2b.conflict.forceLabel"),
    });
    cb.addEventListener("change", () => {
      forceOverride = cb.checked;
    });
    conflictWrap.appendChild(
      h(
        "div",
        { className: "p2b-conflict-banner", role: "alert" },
        h(
          "div",
          { className: "p2b-conflict-head" },
          icon("alert", 16),
          h("strong", null, t("p2b.conflict.title")),
        ),
        h(
          "div",
          { className: "text-sm" },
          t("p2b.conflict.detail", {
            action: actionLabel(conflictInfo.handled_action),
            at: fmtWib(conflictInfo.at),
          }),
        ),
        conflictInfo.person_name
          ? h(
              "div",
              { className: "text-sm" },
              t("p2b.conflict.person", {
                name: conflictInfo.person_name,
                category: conflictInfo.category ? categoryLabel(conflictInfo.category) : "—",
              }),
            )
          : null,
        h("label", { className: "toggle-label p2b-conflict-force" }, cb, t("p2b.conflict.forceLabel")),
      ),
    );
  }

  const form = h(
    "form",
    { className: "p2b-form" },
    h("p", { className: "text-sm text-secondary", style: { margin: 0 } }, t("p2b.strangers.promoteHint")),
    h("div", { className: "form-group" }, h("label", { className: "form-label" }, t("p2b.nameLabel")), nameInput),
    h("div", { className: "form-group" }, h("label", { className: "form-label" }, t("p2b.categoryLabel")), catSelect),
    conflictWrap,
    errBox,
    h("div", { className: "p2b-form-actions" }, cancelBtn, submitBtn),
  );

  const title = t("p2b.strangers.promoteTitle", { label });
  const closeBtn = h(
    "button",
    { type: "button", className: "icon-btn", "aria-label": t("p2b.close"), onClick: close },
    icon("close", 18),
  );
  const modal = h(
    "div",
    { className: "modal p2b-modal", role: "dialog", "aria-modal": "true", "aria-label": title, style: { maxWidth: "460px" } },
    h("div", { className: "modal-header" }, h("h2", { className: "modal-title" }, title), closeBtn),
    h("div", { className: "modal-body" }, form),
  );

  backdrop = h("div", { className: "modal-backdrop" }, modal);
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop) close();
  });
  keyFn = (e) => {
    if (e.key === "Escape") close();
  };
  window.addEventListener("keydown", keyFn);
  root.appendChild(backdrop);
  nameInput.focus();

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    clearEl(errBox);
    const check = validateName(nameInput.value);
    if (!check.ok) {
      errBox.appendChild(
        h("div", { className: "alert alert-danger", role: "alert", style: { marginBottom: 0 } }, check.error),
      );
      return;
    }

    busy = true;
    submitBtn.disabled = true;
    submitBtn.textContent = t("p2b.saving");
    try {
      const res = await api.promoteStranger(stranger.id, {
        name: check.value,
        category: catSelect.value,
        force: forceOverride,
      });
      close();
      await onSuccess(res, label, check.value);
    } catch (err) {
      if (err.status === 401) {
        close();
        return;
      }
      if (err.status === 409 && err.data && err.data.handled_by === "telegram") {
        conflictInfo = err.data;
        renderConflict();
        errBox.appendChild(
          h(
            "div",
            { className: "alert alert-warn", role: "alert", style: { marginBottom: 0 } },
            t("p2b.conflict.forceRequired"),
          ),
        );
      } else {
        errBox.appendChild(
          h(
            "div",
            { className: "alert alert-danger", role: "alert", style: { marginBottom: 0 } },
            h(
              "div",
              null,
              h("div", null, t("p2b.errorGeneric", { status: err.status || "?" })),
              h("div", { className: "text-sm mono", style: { marginTop: "4px" } }, t("p2b.errorRawDetail", { detail: err.message })),
            ),
          ),
        );
      }
    } finally {
      busy = false;
      submitBtn.disabled = false;
      submitBtn.textContent = t("p2b.strangers.promoteSubmit");
    }
  });
}

const FOCUS_REFRESH_THROTTLE_MS = 5000;

export async function renderStrangers(container) {
  clearEl(container);

  let includeNamed = false;
  let disposed = false;
  let loadSeq = 0;
  let lastLoadAt = 0;
  const toastWrap = h("div", { className: "p2b-toast-wrap" });

  const toggle = h("input", { type: "checkbox", "aria-label": t("strangers.includeNamedAria") });
  const modeBadgeWrap = h("span");
  const listWrap = h("div", { className: "stack" });

  const header = h(
    "div",
    { className: "section-header" },
    h(
      "div",
      null,
      h("h2", { className: "section-title" }, t("strangers.title")),
      h("p", { className: "section-subtitle" }, t("strangers.subtitle")),
    ),
    h(
      "div",
      { className: "flex-row" },
      modeBadgeWrap,
      h(
        "label",
        { className: "toggle-label" },
        toggle,
        t("strangers.includeNamed"),
      ),
      h("button", { type: "button", className: "btn btn-sm", onClick: () => load() }, icon("refresh", 14), t("common.refresh")),
    ),
  );

  container.appendChild(h("div", { className: "stack" }, header, toastWrap, listWrap));

  toggle.addEventListener("change", () => {
    includeNamed = toggle.checked;
    load();
  });

  async function load() {
    if (disposed) return;
    const seq = ++loadSeq;
    lastLoadAt = Date.now();
    clearEl(listWrap);
    listWrap.appendChild(loadingBox(t("strangers.loading")));

    try {
      const data = await api.strangers(includeNamed);
      if (disposed || seq !== loadSeq) return;
      const items = Array.isArray(data.items) ? data.items : [];
      const writesEnabled = data.writes_enabled === true;

      clearEl(modeBadgeWrap);
      modeBadgeWrap.appendChild(
        writesEnabled
          ? h("span", { className: "badge badge-warn" }, t("p2b.writableBadge"))
          : h("span", { className: "badge badge-accent" }, t("p2b.readonlyBadge")),
      );

      clearEl(listWrap);

      if (items.length === 0) {
        listWrap.appendChild(emptyBox(t("strangers.empty")));
        return;
      }

      const grid = h("div", { className: "person-grid" });
      for (const s of items) {
        const label = s.label || strangerLabel(s.id);
        const eventBtn = s.event_id
          ? h(
              "button",
              {
                type: "button",
                className: "btn btn-sm btn-ghost",
                style: { padding: "2px 6px", minHeight: "auto" },
                onClick: () => openEventModal(s.event_id, { onUpdated: load }),
              },
              t("common.eventRef", { id: s.event_id }),
            )
          : null;

        const namedRow = s.person_id
          ? h(
              "div",
              { className: "flex-row" },
              h("span", { className: "badge badge-ok" }, t("strangers.namedBadge")),
              h(
                "a",
                { className: "text-sm", href: hashForRoute("people", getLang()) },
                t("p2b.strangers.namedLink"),
              ),
            )
          : null;

        const promoteBtn =
          writesEnabled && !s.person_id
            ? h(
                "button",
                {
                  type: "button",
                  className: "btn btn-sm btn-primary p2b-promote-btn",
                  disabled: !s.event_id,
                  title: s.event_id ? "" : t("p2b.strangers.promoteNoFace"),
                  onClick: () =>
                    openPromoteModal(s, async (res, strangerLbl, submittedName) => {
                      const payload = res && typeof res === "object" ? res : {};
                      if (payload.already === true) {
                        const alreadyName = payload.person_name || submittedName || "—";
                        const alreadyAt = fmtWib(payload.at || payload.handled_at || "");
                        renderToast(
                          toastWrap,
                          "warn",
                          t("p2b.strangers.promoteAlready", {
                            label: strangerLbl || "—",
                            name: alreadyName,
                            action: actionLabel(payload.handled_action),
                            at: alreadyAt,
                          }),
                        );
                      } else {
                        const tmplText = payload.template ? templateLabel(payload.template) : "";
                        renderToast(
                          toastWrap,
                          "ok",
                          t("p2b.strangers.promoteSuccess", {
                            label: strangerLbl || "—",
                            name: payload.person_name || submittedName || "—",
                            category: payload.category ? categoryLabel(payload.category) : "—",
                            template: tmplText,
                          }).trim(),
                        );
                      }
                      await load();
                    }),
                },
                t("p2b.strangers.promoteBtn"),
              )
            : null;

        grid.appendChild(
          h(
            "article",
            { className: "stranger-card" },
            safeThumb(
              s.thumb_url || null,
              t("strangers.photoAlt", { label }),
              "stranger-photo",
              "stranger-photo-placeholder",
            ),
            h(
              "div",
              { className: "stranger-body" },
              h(
                "div",
                { className: "flex-row", style: { justifyContent: "space-between" } },
                h("strong", { className: "mono" }, label),
                h("span", { className: "badge badge-warn" }, `${fmtNum(s.hits)}x`),
              ),
              namedRow,
              h("span", { className: "text-sm text-secondary" }, t("strangers.quality", { score: fmtScore(s.quality_score) })),
              h("span", { className: "text-sm text-muted mono" }, t("strangers.firstSeen", { time: fmtTimeShort(s.first_seen) })),
              h("span", { className: "text-sm text-muted mono" }, t("strangers.lastSeen", { time: fmtTimeShort(s.last_seen) })),
              eventBtn,
              promoteBtn,
            ),
          ),
        );
      }

      listWrap.appendChild(grid);
    } catch (err) {
      if (disposed || seq !== loadSeq) return;
      if (err.status === 401) return;
      clearEl(listWrap);
      listWrap.appendChild(errorBox(t("strangers.loadFailed", { message: err.message }), load));
    }
  }

  function maybeFocusRefresh() {
    if (disposed || document.hidden) return;
    if (Date.now() - lastLoadAt < FOCUS_REFRESH_THROTTLE_MS) return;
    load();
  }

  function onVisibilityChange() {
    if (!document.hidden) maybeFocusRefresh();
  }

  document.addEventListener("visibilitychange", onVisibilityChange);
  window.addEventListener("focus", maybeFocusRefresh);

  await load();

  return () => {
    disposed = true;
    document.removeEventListener("visibilitychange", onVisibilityChange);
    window.removeEventListener("focus", maybeFocusRefresh);
  };
}
