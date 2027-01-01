/**
 * Event detail modal shared across Overview, Events, People, and Unknown views.
 * Phase 1.1 read-only + Phase 2B guarded actions (confirm/enroll, reject, ignore),
 * Telegram conflict override banner, and event_actions audit history.
 */

import { api } from "../api.js";
import {
  clearEl,
  errorBox,
  eventIdentityBadge,
  fmtSim,
  fmtWib,
  h,
  loadingBox,
  qualityChips,
  strangerLabel,
  tgStatusBadge,
} from "../dom.js";
import { categoryLabel, getLang, registerLocale, t } from "../i18n.js";
import { icon } from "../icons.js";
import { hashForRoute } from "../routes.js";
import peopleEn from "../locales/people.en.js";
import peopleId from "../locales/people.id.js";

registerLocale("en", peopleEn);
registerLocale("id", peopleId);

const CATEGORIES = ["keluarga", "teman", "service", "pengawasan", "diabaikan"];

const KNOWN_TG_REASONS = new Set([
  "unknown_repeat_wait",
  "unknown_burst_cap",
  "unknown_lowq_repeat",
  "suggest_repeat",
  "known_repeat",
  "stranger_repeat",
  "no_face",
]);

export function tgReasonInfo(reason, tgStatus = null) {
  if (reason === null || reason === undefined) return null;
  const code = String(reason).trim();
  if (!code) return null;
  if (tgStatus === "sent" && code === "sent") return null;
  if (KNOWN_TG_REASONS.has(code)) {
    return {
      code,
      label: t(`tg.reason.${code}`),
      description: t(`tg.reason.${code}.tip`),
      isUnknown: false,
    };
  }
  return {
    code,
    label: t("tg.reason.generic", { code }),
    description: t("tg.reason.genericTip", { code }),
    isUnknown: true,
  };
}

export function tgReasonBadge(reason, tgStatus = null) {
  const info = tgReasonInfo(reason, tgStatus);
  if (!info) return null;
  const cls = info.isUnknown ? "chip mono text-sm" : "chip";
  return h(
    "span",
    {
      className: cls,
      title: info.description,
      "aria-label": `${info.label} (${info.code})`,
    },
    info.label,
  );
}

let activeBackdrop = null;
let keyHandler = null;

export function closeEventModal() {
  if (keyHandler) {
    window.removeEventListener("keydown", keyHandler);
    keyHandler = null;
  }
  const root = document.getElementById("modal-root");
  if (root) clearEl(root);
  activeBackdrop = null;
}

function actionLabel(action) {
  if (!action) return "—";
  const key = `p2b.action.${action}`;
  const val = t(key);
  return val === key ? String(action) : val;
}

function actorLabel(actor) {
  if (!actor) return "—";
  const key = `p2b.actor.${actor}`;
  const val = t(key);
  return val === key ? String(actor) : val;
}

function templateLabel(tmpl) {
  if (!tmpl) return "";
  const key = `p2b.template.${tmpl}`;
  const val = t(key);
  return val === key ? String(tmpl) : val;
}

function imagePanel(url, caption, alt) {
  const box = h("div", { className: "modal-img-box" });
  if (!url) {
    box.appendChild(
      h("div", { className: "snapshot-placeholder", style: { minHeight: "140px" } }, t("modal.imageUnavailable")),
    );
  } else {
    const img = h("img", { src: url, alt });
    img.addEventListener("error", () => {
      const ph = h(
        "div",
        { className: "snapshot-placeholder", style: { minHeight: "140px" } },
        t("modal.imageNotFound"),
      );
      if (img.parentNode) img.parentNode.replaceChild(ph, img);
    });
    box.appendChild(img);
  }
  box.appendChild(h("div", { className: "modal-img-caption" }, caption));
  return box;
}

function strangerThresholds(sc) {
  const th = sc && sc.thresholds && typeof sc.thresholds === "object" ? sc.thresholds : {};
  const pxRaw = Number(th.px_h_min);
  const frontalRaw = Number(th.frontal_min);
  const sharpRaw = Number(th.sharp_min);
  const confRaw = Number(th.conf_min);
  const px = Number.isFinite(pxRaw) && pxRaw > 0 ? String(Math.round(pxRaw * 100) / 100) : "60";
  const frontal = Number.isFinite(frontalRaw) && frontalRaw >= 0 ? frontalRaw.toFixed(2) : "0.50";
  const sharp = Number.isFinite(sharpRaw) && sharpRaw >= 0 ? sharpRaw.toFixed(2) : "0.50";
  const conf = Number.isFinite(confRaw) && confRaw >= 0 ? confRaw.toFixed(2) : "0.65";
  return { px, frontal, sharp, conf };
}

function strangerReasonText(reason, detail) {
  const cleanDetail = typeof detail === "string" ? detail.trim() : "";
  switch (reason) {
    case "too_small":
      return cleanDetail
        ? t("modal.strangerReason.too_small", { detail: cleanDetail })
        : t("modal.strangerReason.too_small.noDetail");
    case "low_quality":
      return cleanDetail
        ? t("modal.strangerReason.low_quality", { detail: cleanDetail })
        : t("modal.strangerReason.low_quality.noDetail");
    case "suggest":
      return cleanDetail
        ? t("modal.strangerReason.suggest", { detail: cleanDetail })
        : t("modal.strangerReason.suggest.noDetail");
    case "known":
      return t("modal.strangerReason.known");
    case "no_face":
      return t("modal.strangerReason.no_face");
    case "not_clustered":
      return t("modal.strangerReason.not_clustered");
    default:
      return t("modal.strangerReason.generic");
  }
}

function strangerClusterValue(ev) {
  const sc = ev && ev.stranger_cluster && typeof ev.stranger_cluster === "object" ? ev.stranger_cluster : null;
  const unknownHref = hashForRoute("strangers", getLang());

  if (!sc) {
    if (!ev.stranger_id) return "—";
    return h(
      "span",
      { className: "flex-row", style: { gap: "8px", flexWrap: "wrap" } },
      h("span", { className: "mono" }, `${strangerLabel(ev.stranger_id)} (${ev.stranger_hits ?? 0}x)`),
      h(
        "a",
        {
          className: "text-sm",
          href: unknownHref,
          onClick: () => closeEventModal(),
        },
        t("modal.strangerOpenUnknown"),
      ),
    );
  }

  if (sc.linked === true) {
    const label = sc.label || strangerLabel(sc.id ?? ev.stranger_id);
    const hits = sc.hits ?? ev.stranger_hits;
    const labelText = hits !== null && hits !== undefined ? `${label} (${hits}x)` : label;
    return h(
      "span",
      { className: "flex-row", style: { gap: "8px", flexWrap: "wrap" } },
      h("span", { className: "mono" }, labelText),
      sc.named === true
        ? h("span", { className: "text-sm text-muted" }, t("modal.strangerAlreadyNamed"))
        : h(
            "a",
            {
              className: "text-sm",
              href: unknownHref,
              onClick: () => closeEventModal(),
            },
            t("modal.strangerOpenUnknown"),
          ),
    );
  }

  const reasonText = strangerReasonText(sc.reason, sc.detail);
  return h(
    "span",
    { className: "flex-row", style: { gap: "6px", flexWrap: "wrap" } },
    h("span", null, "—"),
    h("span", { className: "chip text-sm" }, reasonText),
  );
}

function kv(label, value, isMono = false) {
  return h(
    "div",
    { className: "kv-item" },
    h("span", { className: "kv-key" }, label),
    h("span", { className: `kv-val${isMono ? " mono" : ""}` }, value ?? "—"),
  );
}

function handledBadge(ev) {
  if (!ev.handled_by) return null;
  let label;
  let cls;
  if (ev.handled_by === "telegram") {
    label = t("p2b.modal.handledTelegram");
    cls = "badge-warn";
  } else if (ev.handled_by === "dashboard") {
    label = t("p2b.modal.handledDashboard");
    cls = "badge-info";
  } else {
    label = t("p2b.modal.handledOther", { actor: actorLabel(ev.handled_by) });
    cls = "badge-neutral";
  }
  const latestAction = Array.isArray(ev.actions)
    ? ev.actions.find((a) => a && a.actor === ev.handled_by) || null
    : null;
  const personName =
    (latestAction && latestAction.person_name) ||
    (ev.match && ev.match.name) ||
    null;
  const metaParts = [];
  if (ev.handled_action || ev.handled_at) {
    metaParts.push(
      t("p2b.modal.handledMeta", {
        action: actionLabel(ev.handled_action),
        at: fmtWib(ev.handled_at),
      }),
    );
  }
  if (ev.handled_by === "dashboard" && personName) {
    metaParts.push(personName);
  }
  const meta =
    metaParts.length > 0
      ? h("span", { className: "text-sm text-secondary" }, metaParts.join(" · "))
      : null;
  return h("div", { className: "flex-row" }, h("span", { className: `badge ${cls}` }, label), meta);
}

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

function buildToast(kind, message, rawDetail = null, onDismiss = null) {
  const cls =
    kind === "error"
      ? "p2b-toast p2b-toast-error"
      : kind === "warn"
        ? "p2b-toast p2b-toast-warn"
        : "p2b-toast p2b-toast-ok";
  return h(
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
    onDismiss
      ? h(
          "button",
          {
            type: "button",
            className: "icon-btn p2b-toast-close",
            "aria-label": t("p2b.dismiss"),
            onClick: onDismiss,
          },
          icon("close", 14),
        )
      : null,
  );
}

function buildConflictBanner(conflict, forceChecked, onToggleForce) {
  const checkbox = h("input", {
    type: "checkbox",
    checked: forceChecked,
    "aria-label": t("p2b.conflict.forceLabel"),
  });
  checkbox.addEventListener("change", () => onToggleForce(checkbox.checked));

  const actionText = actionLabel(conflict.handled_action || conflict.action);
  const atText = fmtWib(conflict.at || conflict.handled_at);
  const personLine =
    conflict.person_name
      ? h(
          "div",
          { className: "text-sm" },
          t("p2b.conflict.person", {
            name: conflict.person_name,
            category: conflict.category ? categoryLabel(conflict.category) : "—",
          }),
        )
      : null;

  return h(
    "div",
    { className: "p2b-conflict-banner", role: "alert" },
    h(
      "div",
      { className: "p2b-conflict-head" },
      icon("alert", 16),
      h("strong", null, t("p2b.conflict.title")),
    ),
    h("div", { className: "text-sm" }, t("p2b.conflict.detail", { action: actionText, at: atText })),
    personLine,
    h("label", { className: "toggle-label p2b-conflict-force" }, checkbox, t("p2b.conflict.forceLabel")),
  );
}

function buildActionsHistory(actions) {
  if (!Array.isArray(actions) || actions.length === 0) return null;
  const list = h("div", { className: "p2b-history-list" });
  for (const act of actions.slice(0, 10)) {
    const actorCls =
      act.actor === "telegram"
        ? "badge-warn"
        : act.actor === "dashboard"
          ? "badge-info"
          : "badge-neutral";
    const metaParts = [];
    if (act.person_name) {
      const cat = act.category ? ` (${categoryLabel(act.category)})` : "";
      metaParts.push(`${act.person_name}${cat}`);
    }
    if (act.face_id !== null && act.face_id !== undefined) {
      metaParts.push(t("p2b.modal.actionFaceRef", { id: act.face_id }));
    }
    if (act.detail) {
      metaParts.push(templateLabel(act.detail));
    }

    list.appendChild(
      h(
        "div",
        { className: "p2b-history-item" },
        h(
          "div",
          { className: "flex-row" },
          h("span", { className: `badge ${actorCls}` }, actorLabel(act.actor)),
          h("strong", { className: "text-sm" }, actionLabel(act.action)),
          h("span", { className: "spacer" }),
          h("span", { className: "mono text-sm text-muted" }, fmtWib(act.created_at)),
        ),
        metaParts.length > 0
          ? h("div", { className: "text-sm text-secondary" }, metaParts.join(" · "))
          : null,
      ),
    );
  }
  return h(
    "div",
    { className: "card", style: { background: "var(--surface-muted)" } },
    h("div", { className: "kv-key", style: { marginBottom: "8px" } }, t("p2b.modal.actionsHeading")),
    list,
  );
}

export async function openEventModal(eventId, options = {}) {
  closeEventModal();
  const root = document.getElementById("modal-root");
  if (!root) return;

  const onUpdated = typeof options.onUpdated === "function" ? options.onUpdated : null;

  const body = h("div", { className: "modal-body" }, loadingBox(t("modal.loading")));
  const closeBtn = h(
    "button",
    {
      type: "button",
      className: "icon-btn",
      "aria-label": t("modal.closeAria"),
      onClick: closeEventModal,
    },
    icon("close", 18),
  );

  const modalTitle = t("modal.title", { id: eventId });
  const modal = h(
    "div",
    { className: "modal", role: "dialog", "aria-modal": "true", "aria-label": modalTitle },
    h(
      "div",
      { className: "modal-header" },
      h("h2", { className: "modal-title" }, modalTitle),
      closeBtn,
    ),
    body,
  );

  activeBackdrop = h("div", { className: "modal-backdrop" }, modal);
  activeBackdrop.addEventListener("click", (e) => {
    if (e.target === activeBackdrop) closeEventModal();
  });

  keyHandler = (e) => {
    if (e.key === "Escape") closeEventModal();
  };
  window.addEventListener("keydown", keyHandler);

  root.appendChild(activeBackdrop);
  closeBtn.focus();

  let toastState = null;
  let forceOverride = false;
  let conflictInfo = null;
  let confirmOpen = false;
  let pendingSimpleAction = null; // "reject" | "ignore" | null
  let cachedPersons = null;
  let personsLoading = false;

  async function loadAndRender() {
    try {
      const ev = await api.eventDetail(eventId);
      if (!activeBackdrop) return;
      if (ev.handled_by === "telegram" && !conflictInfo) {
        conflictInfo = {
          handled_by: "telegram",
          handled_action: ev.handled_action,
          at: ev.handled_at,
        };
      }
      renderDetail(ev);
    } catch (err) {
      if (!activeBackdrop) return;
      clearEl(body);
      body.appendChild(
        errorBox(
          err.status === 404
            ? t("modal.notFound")
            : t("modal.loadFailed", { message: err.message }),
        ),
      );
    }
  }

  function renderDetail(ev) {
    if (!activeBackdrop) return;
    clearEl(body);

    const writesEnabled = ev.writes_enabled === true;
    const reasonInfo = tgReasonInfo(ev.tg_reason, ev.tg_status);
    const reasonChip = tgReasonBadge(ev.tg_reason, ev.tg_status);

    body.appendChild(
      h(
        "div",
        { className: "flex-row" },
        eventIdentityBadge(ev),
        tgStatusBadge(ev.tg_status),
        reasonChip,
        ev.confirm_status === "confirmed"
          ? h("span", { className: "badge badge-ok" }, t("modal.confirmed"))
          : null,
        ev.confirm_status === "rejected"
          ? h("span", { className: "badge badge-danger" }, t("modal.rejected"))
          : null,
        ev.enroll_status === "enrolled"
          ? h("span", { className: "badge badge-accent" }, t("modal.enrolled"))
          : null,
        h("span", { className: "spacer" }),
        writesEnabled
          ? h("span", { className: "badge badge-warn" }, t("p2b.writableBadge"))
          : h("span", { className: "text-muted text-sm" }, t("app.readonlyShort")),
      ),
    );

    const hb = handledBadge(ev);
    if (hb) {
      body.appendChild(hb);
    }

    if (toastState) {
      body.appendChild(
        buildToast(toastState.kind, toastState.message, toastState.rawDetail, () => {
          toastState = null;
          renderDetail(ev);
        }),
      );
    }

    if (writesEnabled) {
      body.appendChild(buildActionToolbar(ev));
    }

    body.appendChild(
      h(
        "div",
        { className: "modal-images" },
        imagePanel(ev.photo_url, t("modal.faceCropCaption"), t("modal.faceCropAlt", { id: ev.id })),
        imagePanel(ev.capture_url, t("modal.fullCaptureCaption"), t("modal.fullCaptureAlt", { id: ev.id })),
      ),
    );

    body.appendChild(
      h(
        "div",
        { className: "card", style: { background: "var(--surface-muted)" } },
        h("div", { className: "kv-key", style: { marginBottom: "8px" } }, t("modal.qualityHeading")),
        qualityChips(ev.quality),
      ),
    );

    const matchText = ev.match
      ? `${ev.match.name} (${ev.match.category ? categoryLabel(ev.match.category) : "—"}) — ${fmtSim(ev.match.sim)}`
      : "—";
    const suggestText = ev.suggest
      ? `${ev.suggest.name} — ${fmtSim(ev.suggest.sim)}`
      : "—";

    body.appendChild(
      h(
        "div",
        { className: "card", style: { background: "var(--surface-muted)" } },
        h(
          "div",
          { className: "kv-grid" },
          kv(t("modal.detectedAt"), fmtWib(ev.detected_at), true),
          kv(t("modal.capturedAt"), fmtWib(ev.captured_at), true),
          kv(t("modal.visitAttempt"), `v${ev.visit_id ?? "—"} / #${ev.attempt ?? 1}`, true),
          kv(t("modal.faceFound"), ev.face_found ? t("common.yes") : t("common.no")),
          kv(t("modal.matchKnown"), matchText),
          kv(t("modal.suggestLabel"), suggestText),
          kv(t("modal.otherSim"), ev.other_sim !== null && ev.other_sim !== undefined ? fmtSim(ev.other_sim) : "—"),
          kv(t("modal.strangerCluster"), strangerClusterValue(ev)),
          h(
            "div",
            { className: "text-sm text-muted", style: { gridColumn: "1 / -1", marginTop: "-4px" } },
            t("modal.strangerHelp", strangerThresholds(ev.stranger_cluster)),
          ),
          kv(t("modal.tgStatus"), ev.tg_status || "—"),
          ...(reasonInfo
            ? [
                kv(
                  t("modal.tgReason"),
                  h(
                    "span",
                    { className: "flex-row", style: { gap: "6px", flexWrap: "wrap" } },
                    tgReasonBadge(ev.tg_reason, ev.tg_status),
                    h("span", { className: "text-sm text-secondary" }, reasonInfo.description),
                  ),
                ),
              ]
            : []),
          kv(t("modal.tgSentAt"), fmtWib(ev.tg_sent_at), true),
          kv(t("modal.tgMessageId"), ev.tg_message_id ?? "—", true),
          kv(t("modal.confirmStatus"), ev.confirm_status || "—"),
        ),
      ),
    );

    const historyCard = buildActionsHistory(ev.actions);
    if (historyCard) {
      body.appendChild(historyCard);
    }
  }

  function handleActionError(ev, err, errBox = null) {
    if (err.status === 401) {
      closeEventModal();
      return;
    }
    if (err.status === 409 && err.data && err.data.handled_by === "telegram") {
      conflictInfo = err.data;
      toastState = {
        kind: "warn",
        message: t("p2b.conflict.forceRequired"),
        rawDetail: err.message,
      };
      renderDetail(ev);
      return;
    }
    const msg = t("p2b.errorGeneric", { status: err.status || "?" });
    if (errBox) {
      clearEl(errBox);
      errBox.appendChild(
        h(
          "div",
          { className: "alert alert-danger", role: "alert", style: { marginBottom: 0 } },
          h(
            "div",
            null,
            h("div", null, msg),
            h("div", { className: "text-sm mono", style: { marginTop: "4px" } }, t("p2b.errorRawDetail", { detail: err.message })),
          ),
        ),
      );
    } else {
      toastState = { kind: "error", message: msg, rawDetail: err.message };
      renderDetail(ev);
    }
  }

  function buildActionToolbar(ev) {
    const wrap = h("div", { className: "p2b-action-bar" });
    wrap.appendChild(h("div", { className: "kv-key", style: { marginBottom: "8px" } }, t("p2b.modal.toolbarHeading")));

    const showConflict = conflictInfo && conflictInfo.handled_by === "telegram";
    if (showConflict) {
      wrap.appendChild(
        buildConflictBanner(conflictInfo, forceOverride, (checked) => {
          forceOverride = checked;
        }),
      );
    }

    const canConfirm = Boolean(ev.face_found);
    const confirmToggleBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-sm btn-primary",
        disabled: !canConfirm,
        title: canConfirm ? "" : t("p2b.modal.confirmNoFace"),
        onClick: () => {
          pendingSimpleAction = null;
          confirmOpen = !confirmOpen;
          renderDetail(ev);
        },
      },
      t("p2b.modal.confirmBtn"),
    );

    const rejectBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-sm btn-danger",
        onClick: () => {
          confirmOpen = false;
          pendingSimpleAction = pendingSimpleAction === "reject" ? null : "reject";
          renderDetail(ev);
        },
      },
      t("p2b.modal.rejectBtn"),
    );

    const ignoreBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-sm",
        onClick: () => {
          confirmOpen = false;
          pendingSimpleAction = pendingSimpleAction === "ignore" ? null : "ignore";
          renderDetail(ev);
        },
      },
      t("p2b.modal.ignoreBtn"),
    );

    wrap.appendChild(
      h(
        "div",
        { className: "flex-row" },
        confirmToggleBtn,
        rejectBtn,
        ignoreBtn,
        !canConfirm ? h("span", { className: "text-sm text-muted" }, t("p2b.modal.confirmNoFace")) : null,
      ),
    );

    if (pendingSimpleAction === "reject" || pendingSimpleAction === "ignore") {
      const isReject = pendingSimpleAction === "reject";
      const submitBtn = h(
        "button",
        { type: "button", className: isReject ? "btn btn-sm btn-danger" : "btn btn-sm btn-primary" },
        t("p2b.confirm"),
      );
      const cancelBtn = h(
        "button",
        {
          type: "button",
          className: "btn btn-sm",
          onClick: () => {
            pendingSimpleAction = null;
            renderDetail(ev);
          },
        },
        t("p2b.cancel"),
      );
      submitBtn.addEventListener("click", async () => {
        submitBtn.disabled = true;
        submitBtn.textContent = t("p2b.processing");
        try {
          const res = isReject
            ? await api.rejectEvent(ev.id, { force: forceOverride })
            : await api.ignoreEvent(ev.id, { force: forceOverride });
          pendingSimpleAction = null;
          if (res.already) {
            toastState = {
              kind: "warn",
              message: t(isReject ? "p2b.modal.rejectAlready" : "p2b.modal.ignoreAlready", {
                action: actionLabel(res.handled_action),
                at: fmtWib(res.at || res.handled_at || ""),
              }),
            };
          } else {
            toastState = {
              kind: "ok",
              message: t(isReject ? "p2b.modal.rejectSuccess" : "p2b.modal.ignoreSuccess"),
            };
          }
          if (onUpdated) onUpdated();
          await loadAndRender();
        } catch (err) {
          handleActionError(ev, err);
        }
      });

      wrap.appendChild(
        h(
          "div",
          { className: "p2b-inline-panel" },
          h(
            "strong",
            { className: "text-sm" },
            t(isReject ? "p2b.modal.rejectConfirmTitle" : "p2b.modal.ignoreConfirmTitle", { id: ev.id }),
          ),
          h(
            "p",
            { className: "text-sm text-secondary", style: { margin: 0 } },
            t(isReject ? "p2b.modal.rejectConfirmBody" : "p2b.modal.ignoreConfirmBody"),
          ),
          h("div", { className: "p2b-form-actions" }, cancelBtn, submitBtn),
        ),
      );
    }

    if (confirmOpen && canConfirm) {
      wrap.appendChild(buildConfirmPanel(ev));
    }

    return wrap;
  }

  function buildConfirmPanel(ev) {
    const hasQuickTarget = Boolean((ev.suggest && ev.suggest.name) || (ev.match && ev.match.name));
    const quickName = ev.suggest && ev.suggest.name ? ev.suggest.name : ev.match && ev.match.name ? ev.match.name : "";
    let mode = hasQuickTarget ? "quick" : "existing";

    const panel = h("div", { className: "p2b-inline-panel" });
    panel.appendChild(h("strong", { className: "text-sm" }, t("p2b.modal.confirmPanelTitle")));

    const errBox = h("div");
    const modeGroup = h("div", { className: "p2b-mode-group" });
    const fieldsWrap = h("div", { className: "p2b-form" });

    const existingSelect = h("select", { className: "select", "aria-label": t("p2b.modal.existingSelectLabel") });
    const newNameInput = h("input", {
      type: "text",
      className: "input",
      maxLength: "40",
      placeholder: t("p2b.namePlaceholder"),
      "aria-label": t("p2b.nameLabel"),
    });
    const newCatSelect = h(
      "select",
      { className: "select", "aria-label": t("p2b.categoryLabel") },
      ...CATEGORIES.map((c) => h("option", { value: c, selected: c === "teman" }, categoryLabel(c))),
    );

    function populateExistingSelect() {
      clearEl(existingSelect);
      if (personsLoading) {
        existingSelect.appendChild(h("option", { value: "" }, t("p2b.modal.existingLoading")));
        existingSelect.disabled = true;
        return;
      }
      if (!Array.isArray(cachedPersons) || cachedPersons.length === 0) {
        existingSelect.appendChild(h("option", { value: "" }, t("p2b.modal.existingEmpty")));
        existingSelect.disabled = true;
        return;
      }
      existingSelect.disabled = false;
      existingSelect.appendChild(h("option", { value: "" }, t("p2b.modal.existingSelectPlaceholder")));
      for (const p of cachedPersons) {
        existingSelect.appendChild(
          h("option", { value: String(p.id) }, `${p.name} (${categoryLabel(p.category)})`),
        );
      }
    }

    async function ensurePersonsLoaded() {
      if (cachedPersons !== null || personsLoading) return;
      personsLoading = true;
      populateExistingSelect();
      try {
        const res = await api.persons();
        cachedPersons = Array.isArray(res.items) ? res.items : [];
      } catch (err) {
        if (err.status === 401) {
          closeEventModal();
          return;
        }
        cachedPersons = [];
      } finally {
        personsLoading = false;
        populateExistingSelect();
      }
    }

    function renderModeFields() {
      clearEl(errBox);
      clearEl(fieldsWrap);
      if (mode === "quick") {
        fieldsWrap.appendChild(
          h("div", { className: "text-sm text-secondary" }, t("p2b.modal.quickTargetLabel", { name: quickName })),
        );
      } else if (mode === "existing") {
        ensurePersonsLoaded();
        populateExistingSelect();
        fieldsWrap.appendChild(
          h(
            "div",
            { className: "form-group", style: { marginBottom: 0 } },
            h("label", { className: "form-label" }, t("p2b.modal.existingSelectLabel")),
            existingSelect,
          ),
        );
      } else {
        fieldsWrap.appendChild(
          h(
            "div",
            { className: "p2b-form-row" },
            h(
              "div",
              { className: "form-group", style: { marginBottom: 0, flex: "1 1 180px" } },
              h("label", { className: "form-label" }, t("p2b.nameLabel")),
              newNameInput,
            ),
            h(
              "div",
              { className: "form-group", style: { marginBottom: 0, flex: "1 1 140px" } },
              h("label", { className: "form-label" }, t("p2b.categoryLabel")),
              newCatSelect,
            ),
          ),
        );
      }
    }

    function addModeBtn(val, labelText) {
      const btn = h(
        "button",
        {
          type: "button",
          className: `btn btn-sm${mode === val ? " btn-primary" : ""}`,
          onClick: () => {
            mode = val;
            for (const el of modeGroup.querySelectorAll("button")) {
              el.classList.toggle("btn-primary", el.dataset.mode === mode);
            }
            renderModeFields();
          },
        },
        labelText,
      );
      btn.dataset.mode = val;
      modeGroup.appendChild(btn);
    }

    if (hasQuickTarget) addModeBtn("quick", t("p2b.modal.modeSuggest"));
    addModeBtn("existing", t("p2b.modal.modeExisting"));
    addModeBtn("new", t("p2b.modal.modeNew"));
    renderModeFields();

    const cancelBtn = h(
      "button",
      {
        type: "button",
        className: "btn btn-sm",
        onClick: () => {
          confirmOpen = false;
          renderDetail(ev);
        },
      },
      t("p2b.cancel"),
    );
    const submitBtn = h(
      "button",
      { type: "button", className: "btn btn-sm btn-primary" },
      t("p2b.modal.confirmSubmit"),
    );

    submitBtn.addEventListener("click", async () => {
      clearEl(errBox);
      let payload = { force: forceOverride };

      if (mode === "existing") {
        const pid = Number(existingSelect.value);
        if (!existingSelect.value || !Number.isInteger(pid) || pid <= 0) {
          errBox.appendChild(
            h("div", { className: "alert alert-danger", role: "alert", style: { marginBottom: 0 } }, t("p2b.modal.existingRequired")),
          );
          return;
        }
        payload.person_id = pid;
      } else if (mode === "new") {
        const check = validateName(newNameInput.value);
        if (!check.ok) {
          errBox.appendChild(
            h("div", { className: "alert alert-danger", role: "alert", style: { marginBottom: 0 } }, check.error),
          );
          return;
        }
        payload.name = check.value;
        payload.category = newCatSelect.value;
      }

      submitBtn.disabled = true;
      submitBtn.textContent = t("p2b.saving");
      try {
        const res = await api.confirmEvent(ev.id, payload);
        confirmOpen = false;
        if (res.already) {
          toastState = {
            kind: "warn",
            message: t("p2b.modal.confirmAlready", {
              action: actionLabel(res.handled_action),
              at: fmtWib(res.at || res.handled_at || ""),
            }),
          };
        } else {
          toastState = {
            kind: "ok",
            message: t("p2b.modal.confirmSuccess", {
              name: res.person_name || "—",
              category: res.category ? categoryLabel(res.category) : "—",
              template: res.template ? templateLabel(res.template) : "",
            }).trim(),
          };
        }
        if (onUpdated) onUpdated();
        await loadAndRender();
      } catch (err) {
        submitBtn.disabled = false;
        submitBtn.textContent = t("p2b.modal.confirmSubmit");
        handleActionError(ev, err, errBox);
      }
    });

    panel.appendChild(modeGroup);
    panel.appendChild(fieldsWrap);
    panel.appendChild(errBox);
    panel.appendChild(h("div", { className: "p2b-form-actions" }, cancelBtn, submitBtn));
    return panel;
  }

  await loadAndRender();
}
