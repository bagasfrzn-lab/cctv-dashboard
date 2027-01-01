/**
 * People view (Phase 1.1 read-only + Phase 2B guarded management):
 * List from GET /api/persons and detail panel from GET /api/persons/{id}.
 * Mutations require writes_enabled === true from the backend.
 */

import { api } from "../api.js";
import { openEventModal } from "../components/eventModal.js";
import {
  categoryBadge,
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
} from "../dom.js";
import { categoryLabel, registerLocale, t } from "../i18n.js";
import { icon } from "../icons.js";
import peopleEn from "../locales/people.en.js";
import peopleId from "../locales/people.id.js";

registerLocale("en", peopleEn);
registerLocale("id", peopleId);

const CATEGORIES = ["keluarga", "teman", "service", "pengawasan", "diabaikan"];

function validateNameInput(raw) {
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

function buildCategorySelect(selected = "teman", ariaLabel = null) {
  const sel = h(
    "select",
    { className: "select", "aria-label": ariaLabel || t("p2b.categoryLabel") },
    ...CATEGORIES.map((cat) =>
      h("option", { value: cat, selected: cat === selected }, categoryLabel(cat)),
    ),
  );
  return sel;
}

function renderToast(toastWrap, kind, message, rawDetail = null) {
  clearEl(toastWrap);
  if (!message) return;
  const cls = kind === "error" ? "p2b-toast p2b-toast-error" : "p2b-toast p2b-toast-ok";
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

function openDialog({ title, bodyNodes, footerNodes, maxWidth = "460px" }) {
  const root = document.getElementById("modal-root") || document.body;
  let backdrop = null;
  let keyFn = null;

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

  const closeBtn = h(
    "button",
    {
      type: "button",
      className: "icon-btn",
      "aria-label": t("p2b.close"),
      onClick: close,
    },
    icon("close", 18),
  );

  const modal = h(
    "div",
    {
      className: "modal p2b-modal",
      role: "dialog",
      "aria-modal": "true",
      "aria-label": title,
      style: { maxWidth },
    },
    h("div", { className: "modal-header" }, h("h2", { className: "modal-title" }, title), closeBtn),
    h("div", { className: "modal-body" }, ...bodyNodes),
    footerNodes ? h("div", { className: "p2b-modal-footer" }, ...footerNodes) : null,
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
  return { close, modal };
}

function renderInlineError(box, message, rawDetail = null) {
  clearEl(box);
  if (!message) return;
  box.appendChild(
    h(
      "div",
      { className: "alert alert-danger", role: "alert", style: { marginBottom: 0 } },
      h(
        "div",
        null,
        h("div", null, message),
        rawDetail
          ? h("div", { className: "text-sm mono", style: { marginTop: "4px", opacity: 0.9 } }, t("p2b.errorRawDetail", { detail: rawDetail }))
          : null,
      ),
    ),
  );
}

export async function renderPeople(container) {
  clearEl(container);

  const toastWrap = h("div", { className: "p2b-toast-wrap" });
  let lastToast = null;

  function setToast(kind, message, rawDetail = null) {
    lastToast = message ? { kind, message, rawDetail } : null;
    renderToast(toastWrap, kind, message, rawDetail);
  }

  function openAddPersonModal(onDone) {
    const nameInput = h("input", {
      type: "text",
      className: "input",
      maxLength: "40",
      placeholder: t("p2b.namePlaceholder"),
      "aria-label": t("p2b.nameLabel"),
    });
    const catSelect = buildCategorySelect("teman", t("p2b.categoryLabel"));
    const errBox = h("div");
    let busy = false;

    const cancelBtn = h("button", { type: "button", className: "btn" }, t("p2b.cancel"));
    const submitBtn = h("button", { type: "submit", className: "btn btn-primary" }, t("p2b.people.addSubmit"));

    const form = h(
      "form",
      { className: "p2b-form" },
      h("div", { className: "form-group" }, h("label", { className: "form-label" }, t("p2b.nameLabel")), nameInput),
      h("div", { className: "form-group" }, h("label", { className: "form-label" }, t("p2b.categoryLabel")), catSelect),
      errBox,
      h("div", { className: "p2b-form-actions" }, cancelBtn, submitBtn),
    );

    const dlg = openDialog({
      title: t("p2b.people.addTitle"),
      bodyNodes: [form],
    });
    cancelBtn.addEventListener("click", dlg.close);
    nameInput.focus();

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (busy) return;
      renderInlineError(errBox, "");
      const check = validateNameInput(nameInput.value);
      if (!check.ok) {
        renderInlineError(errBox, check.error);
        return;
      }
      busy = true;
      submitBtn.disabled = true;
      submitBtn.textContent = t("p2b.saving");
      try {
        const res = await api.createPerson({ name: check.value, category: catSelect.value });
        dlg.close();
        setToast("ok", t("p2b.people.addSuccess", { name: res.name, category: categoryLabel(res.category) }));
        await onDone();
      } catch (err) {
        if (err.status === 401) {
          dlg.close();
          return;
        }
        const msg =
          err.status === 409
            ? t("p2b.errorNameExists")
            : t("p2b.errorGeneric", { status: err.status || "?" });
        renderInlineError(errBox, msg, err.message);
      } finally {
        busy = false;
        submitBtn.disabled = false;
        submitBtn.textContent = t("p2b.people.addSubmit");
      }
    });
  }

  function openEditPersonModal(person, onDone) {
    const nameInput = h("input", {
      type: "text",
      className: "input",
      maxLength: "40",
      value: person.name || "",
      placeholder: t("p2b.namePlaceholder"),
      "aria-label": t("p2b.nameLabel"),
    });
    const catSelect = buildCategorySelect(person.category || "teman", t("p2b.categoryLabel"));
    const errBox = h("div");
    let busy = false;

    const cancelBtn = h("button", { type: "button", className: "btn" }, t("p2b.cancel"));
    const submitBtn = h("button", { type: "submit", className: "btn btn-primary" }, t("p2b.people.editSubmit"));

    const form = h(
      "form",
      { className: "p2b-form" },
      h("div", { className: "form-group" }, h("label", { className: "form-label" }, t("p2b.nameLabel")), nameInput),
      h("div", { className: "form-group" }, h("label", { className: "form-label" }, t("p2b.categoryLabel")), catSelect),
      errBox,
      h("div", { className: "p2b-form-actions" }, cancelBtn, submitBtn),
    );

    const dlg = openDialog({
      title: t("p2b.people.editTitle"),
      bodyNodes: [form],
    });
    cancelBtn.addEventListener("click", dlg.close);
    nameInput.focus();

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (busy) return;
      renderInlineError(errBox, "");
      const check = validateNameInput(nameInput.value);
      if (!check.ok) {
        renderInlineError(errBox, check.error);
        return;
      }
      const nextCat = catSelect.value;
      const payload = {};
      if (check.value !== person.name) payload.name = check.value;
      if (nextCat !== person.category) payload.category = nextCat;
      if (Object.keys(payload).length === 0) {
        renderInlineError(errBox, t("p2b.people.editNoChange"));
        return;
      }

      busy = true;
      submitBtn.disabled = true;
      submitBtn.textContent = t("p2b.saving");
      try {
        const res = await api.updatePerson(person.id, payload);
        const updated = res.person || { name: check.value, category: nextCat };
        dlg.close();
        setToast("ok", t("p2b.people.editSuccess", { name: updated.name, category: categoryLabel(updated.category) }));
        await onDone();
      } catch (err) {
        if (err.status === 401) {
          dlg.close();
          return;
        }
        const msg =
          err.status === 409
            ? t("p2b.errorNameExists")
            : t("p2b.errorGeneric", { status: err.status || "?" });
        renderInlineError(errBox, msg, err.message);
      } finally {
        busy = false;
        submitBtn.disabled = false;
        submitBtn.textContent = t("p2b.people.editSubmit");
      }
    });
  }

  function openDeletePersonModal(person, faceCount, onDone) {
    const expected = String(person.name || "").trim();
    const confirmInput = h("input", {
      type: "text",
      className: "input",
      placeholder: t("p2b.people.deleteConfirmPlaceholder"),
      "aria-label": t("p2b.people.deleteConfirmLabel", { name: expected }),
      autocomplete: "off",
    });
    const errBox = h("div");
    let busy = false;

    const cancelBtn = h("button", { type: "button", className: "btn" }, t("p2b.cancel"));
    const submitBtn = h(
      "button",
      { type: "submit", className: "btn btn-danger", disabled: true },
      t("p2b.people.deleteSubmit"),
    );

    const syncEnabled = () => {
      submitBtn.disabled = busy || confirmInput.value.trim().toLowerCase() !== expected.toLowerCase();
    };
    confirmInput.addEventListener("input", syncEnabled);

    const form = h(
      "form",
      { className: "p2b-form" },
      h(
        "div",
        { className: "alert alert-danger", style: { marginBottom: 0 } },
        t("p2b.people.deleteWarning", { count: fmtNum(faceCount) }),
      ),
      h(
        "div",
        { className: "form-group" },
        h("label", { className: "form-label" }, t("p2b.people.deleteConfirmLabel", { name: expected })),
        confirmInput,
      ),
      errBox,
      h("div", { className: "p2b-form-actions" }, cancelBtn, submitBtn),
    );

    const dlg = openDialog({
      title: t("p2b.people.deleteTitle", { name: expected }),
      bodyNodes: [form],
    });
    cancelBtn.addEventListener("click", dlg.close);
    confirmInput.focus();

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (busy) return;
      renderInlineError(errBox, "");
      const typed = confirmInput.value.trim();
      if (typed.toLowerCase() !== expected.toLowerCase()) {
        renderInlineError(errBox, t("p2b.people.deleteMismatch"));
        return;
      }
      busy = true;
      syncEnabled();
      submitBtn.textContent = t("p2b.deleting");
      try {
        const res = await api.deletePerson(person.id, typed);
        dlg.close();
        setToast(
          "ok",
          t("p2b.people.deleteSuccess", {
            name: expected,
            count: fmtNum(res.deleted_faces ?? 0),
          }),
        );
        await onDone();
      } catch (err) {
        if (err.status === 401) {
          dlg.close();
          return;
        }
        renderInlineError(errBox, t("p2b.errorGeneric", { status: err.status || "?" }), err.message);
      } finally {
        busy = false;
        submitBtn.textContent = t("p2b.people.deleteSubmit");
        syncEnabled();
      }
    });
  }

  function openDeleteFaceModal(face, personName, onDone) {
    const errBox = h("div");
    let busy = false;
    const cancelBtn = h("button", { type: "button", className: "btn" }, t("p2b.cancel"));
    const confirmBtn = h("button", { type: "button", className: "btn btn-danger" }, t("p2b.delete"));

    const dlg = openDialog({
      title: t("p2b.people.deleteFaceTitle", { id: face.id }),
      bodyNodes: [
        h("p", { className: "text-secondary", style: { margin: 0 } }, t("p2b.people.deleteFaceWarning", { name: personName })),
        errBox,
      ],
      footerNodes: [cancelBtn, confirmBtn],
    });
    cancelBtn.addEventListener("click", dlg.close);
    confirmBtn.addEventListener("click", async () => {
      if (busy) return;
      busy = true;
      confirmBtn.disabled = true;
      confirmBtn.textContent = t("p2b.deleting");
      renderInlineError(errBox, "");
      try {
        await api.deleteFace(face.id);
        dlg.close();
        setToast("ok", t("p2b.people.deleteFaceSuccess", { id: face.id }));
        await onDone();
      } catch (err) {
        if (err.status === 401) {
          dlg.close();
          return;
        }
        renderInlineError(errBox, t("p2b.errorGeneric", { status: err.status || "?" }), err.message);
      } finally {
        busy = false;
        confirmBtn.disabled = false;
        confirmBtn.textContent = t("p2b.delete");
      }
    });
  }

  async function showList() {
    clearEl(container);
    container.appendChild(loadingBox(t("people.loadingList")));

    try {
      const data = await api.persons();
      const items = Array.isArray(data.items) ? data.items : [];
      const writesEnabled = data.writes_enabled === true;
      clearEl(container);

      const actionControls = h(
        "div",
        { className: "flex-row" },
        writesEnabled
          ? h("span", { className: "badge badge-warn" }, t("p2b.writableBadge"))
          : h("span", { className: "badge badge-accent" }, t("p2b.readonlyBadge")),
        writesEnabled
          ? h(
              "button",
              {
                type: "button",
                className: "btn btn-sm btn-primary",
                onClick: () => openAddPersonModal(showList),
              },
              t("p2b.people.addBtn"),
            )
          : null,
        h("button", { type: "button", className: "btn btn-sm", onClick: () => { setToast(null, ""); showList(); } }, icon("refresh", 14), t("common.refresh")),
      );

      const header = h(
        "div",
        { className: "section-header" },
        h(
          "div",
          null,
          h("h2", { className: "section-title" }, t("people.listTitle", { count: fmtNum(items.length) })),
          h("p", { className: "section-subtitle" }, t("people.listSubtitle")),
        ),
        actionControls,
      );

      const children = [header];
      if (lastToast) {
        renderToast(toastWrap, lastToast.kind, lastToast.message, lastToast.rawDetail);
        children.push(toastWrap);
      }

      if (items.length === 0) {
        children.push(emptyBox(t("people.empty")));
        container.appendChild(h("div", { className: "stack" }, ...children));
        return;
      }

      const grid = h("div", { className: "person-grid" });
      for (const p of items) {
        const card = h(
          "button",
          {
            type: "button",
            className: "person-card",
            onClick: () => {
              lastToast = null;
              clearEl(toastWrap);
              showDetail(p.id);
            },
          },
          h(
            "div",
            { className: "person-card-head" },
            h("span", { className: "person-name" }, p.name),
            categoryBadge(p.category),
          ),
          h(
            "div",
            { className: "kv-grid" },
            h(
              "div",
              { className: "kv-item" },
              h("span", { className: "kv-key" }, t("people.faceCount")),
              h("span", { className: "kv-val mono" }, fmtNum(p.face_count)),
            ),
            h(
              "div",
              { className: "kv-item" },
              h("span", { className: "kv-key" }, t("people.lastSeen")),
              h("span", { className: "kv-val mono text-sm" }, fmtTimeShort(p.last_seen)),
            ),
          ),
        );
        grid.appendChild(card);
      }

      children.push(grid);
      container.appendChild(h("div", { className: "stack" }, ...children));
    } catch (err) {
      if (err.status === 401) return;
      clearEl(container);
      container.appendChild(errorBox(t("people.loadFailed", { message: err.message }), showList));
    }
  }

  async function showDetail(personId) {
    clearEl(container);
    container.appendChild(loadingBox(t("people.loadingDetail")));

    try {
      const data = await api.personDetail(personId);
      const person = data.person || {};
      const faces = Array.isArray(data.faces) ? data.faces : [];
      const writesEnabled = data.writes_enabled === true;

      clearEl(container);

      const backBtn = h(
        "button",
        {
          type: "button",
          className: "btn btn-sm",
          onClick: () => {
            lastToast = null;
            clearEl(toastWrap);
            showList();
          },
        },
        icon("arrowLeft", 14),
        t("common.back"),
      );

      const rightControls = writesEnabled
        ? h(
            "div",
            { className: "flex-row" },
            h(
              "button",
              {
                type: "button",
                className: "btn btn-sm",
                onClick: () => openEditPersonModal(person, () => showDetail(personId)),
              },
              t("p2b.people.editBtn"),
            ),
            h(
              "button",
              {
                type: "button",
                className: "btn btn-sm btn-danger",
                onClick: () => openDeletePersonModal(person, faces.length, showList),
              },
              t("p2b.people.deleteBtn"),
            ),
          )
        : h("span", { className: "badge badge-accent" }, t("app.readonlyShort"));

      const head = h(
        "div",
        { className: "section-header" },
        h(
          "div",
          { className: "flex-row" },
          backBtn,
          h("h2", { className: "section-title" }, person.name || "—"),
          categoryBadge(person.category),
        ),
        rightControls,
      );

      const infoCard = h(
        "div",
        { className: "card" },
        h(
          "div",
          { className: "kv-grid" },
          h(
            "div",
            { className: "kv-item" },
            h("span", { className: "kv-key" }, t("people.templateCount")),
            h("span", { className: "kv-val mono" }, fmtNum(faces.length)),
          ),
          h(
            "div",
            { className: "kv-item" },
            h("span", { className: "kv-key" }, t("people.createdAt")),
            h("span", { className: "kv-val mono text-sm" }, fmtWib(person.created_at)),
          ),
          h(
            "div",
            { className: "kv-item" },
            h("span", { className: "kv-key" }, t("people.updatedAt")),
            h("span", { className: "kv-val mono text-sm" }, fmtWib(person.updated_at)),
          ),
          h(
            "div",
            { className: "kv-item" },
            h("span", { className: "kv-key" }, t("people.noteLabel")),
            h("span", { className: "text-sm text-secondary" }, t("people.noteText")),
          ),
        ),
      );

      let facesSection;
      if (faces.length === 0) {
        facesSection = emptyBox(t("people.templatesEmpty"));
      } else {
        const grid = h("div", { className: "face-grid" });
        for (const f of faces) {
          const eventLink = f.event_id
            ? h(
                "button",
                {
                  type: "button",
                  className: "btn btn-sm btn-ghost",
                  style: { justifyContent: "flex-start", padding: "2px 0", minHeight: "auto" },
                  onClick: () => openEventModal(f.event_id, { onUpdated: () => showDetail(personId) }),
                },
                t("common.eventRef", { id: f.event_id }),
              )
            : h("span", { className: "text-muted text-sm" }, t("people.noEvent"));

          const deleteFaceBtn = writesEnabled
            ? h(
                "button",
                {
                  type: "button",
                  className: "btn btn-sm btn-danger-ghost p2b-face-del-btn",
                  onClick: () => openDeleteFaceModal(f, person.name || "", () => showDetail(personId)),
                },
                t("p2b.people.deleteFaceBtn"),
              )
            : null;

          grid.appendChild(
            h(
              "article",
              { className: "face-card" },
              safeThumb(
                f.thumb_url || `/api/faces/${f.id}/thumb`,
                t("people.faceThumbAlt", { id: f.id }),
                "",
                "face-card-placeholder",
              ),
              h(
                "div",
                { className: "face-card-meta" },
                h(
                  "div",
                  { className: "flex-row", style: { justifyContent: "space-between" } },
                  h("span", { className: "text-muted" }, `ID #${f.id}`),
                  h("span", { className: "badge badge-ok" }, t("people.faceScore", { score: fmtScore(f.quality_score) })),
                ),
                h("span", { className: "mono text-muted" }, fmtTimeShort(f.created_at)),
                eventLink,
                deleteFaceBtn,
              ),
            ),
          );
        }
        facesSection = grid;
      }

      const nodes = [head];
      if (lastToast) {
        renderToast(toastWrap, lastToast.kind, lastToast.message, lastToast.rawDetail);
        nodes.push(toastWrap);
      }
      nodes.push(infoCard, h("h3", { className: "section-title" }, t("people.templatesTitle")), facesSection);
      container.appendChild(h("div", { className: "stack" }, ...nodes));
    } catch (err) {
      if (err.status === 401) return;
      clearEl(container);
      container.appendChild(
        errorBox(
          err.status === 404 ? t("people.notFound") : t("people.detailLoadFailed", { message: err.message }),
          showList,
        ),
      );
    }
  }

  await showList();
}
