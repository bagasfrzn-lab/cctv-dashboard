/**
 * Events view:
 * Filterable, paginated table from GET /api/events.
 * Clicking a row opens the detail modal (read-only or Phase 2B action-enabled).
 */

import { api } from "../api.js";
import { openEventModal, tgReasonBadge } from "../components/eventModal.js";
import {
  clearEl,
  emptyBox,
  errorBox,
  eventIdentityBadge,
  fmtNum,
  fmtSim,
  fmtTimeShort,
  h,
  loadingBox,
  safeThumb,
  tgStatusBadge,
  toEndTs,
  toStartTs,
} from "../dom.js";
import { registerLocale, t } from "../i18n.js";
import peopleEn from "../locales/people.en.js";
import peopleId from "../locales/people.id.js";

registerLocale("en", peopleEn);
registerLocale("id", peopleId);

const PAGE_LIMIT = 50;

export async function renderEvents(container) {
  clearEl(container);

  const state = {
    fromDate: "",
    toDate: "",
    status: "all",
    q: "",
    offset: 0,
  };

  const fromInput = h("input", { type: "date", className: "input", "aria-label": t("events.fromAria") });
  const toInput = h("input", { type: "date", className: "input", "aria-label": t("events.toAria") });
  const statusSelect = h(
    "select",
    { className: "select", "aria-label": t("events.statusAria") },
    h("option", { value: "all" }, t("events.statusAll")),
    h("option", { value: "known" }, t("events.statusKnown")),
    h("option", { value: "suggest" }, t("events.statusSuggest")),
    h("option", { value: "unknown" }, t("events.statusUnknown")),
    h("option", { value: "suppressed" }, t("events.statusSuppressed")),
    h("option", { value: "confirmed" }, t("events.statusConfirmed")),
  );
  const searchInput = h("input", {
    type: "search",
    className: "input",
    placeholder: t("events.searchPlaceholder"),
    "aria-label": t("events.searchAria"),
  });

  const applyBtn = h("button", { type: "submit", className: "btn btn-primary" }, t("common.apply"));
  const resetBtn = h("button", { type: "button", className: "btn" }, t("common.reset"));

  const filterBar = h(
    "form",
    { className: "filter-bar" },
    h("div", { className: "filter-field filter-field-sm" }, h("label", { className: "form-label" }, t("common.from")), fromInput),
    h("div", { className: "filter-field filter-field-sm" }, h("label", { className: "form-label" }, t("common.to")), toInput),
    h("div", { className: "filter-field filter-field-sm" }, h("label", { className: "form-label" }, t("common.status")), statusSelect),
    h("div", { className: "filter-field" }, h("label", { className: "form-label" }, t("common.search")), searchInput),
    h("div", { className: "filter-actions" }, applyBtn, resetBtn),
  );

  const listWrap = h("div", { className: "stack" });

  const root = h("div", { className: "stack" }, filterBar, listWrap);
  container.appendChild(root);

  filterBar.addEventListener("submit", (e) => {
    e.preventDefault();
    state.fromDate = fromInput.value;
    state.toDate = toInput.value;
    state.status = statusSelect.value;
    state.q = searchInput.value.trim();
    state.offset = 0;
    loadEvents();
  });

  resetBtn.addEventListener("click", () => {
    fromInput.value = "";
    toInput.value = "";
    statusSelect.value = "all";
    searchInput.value = "";
    state.fromDate = "";
    state.toDate = "";
    state.status = "all";
    state.q = "";
    state.offset = 0;
    loadEvents();
  });

  async function loadEvents() {
    clearEl(listWrap);
    listWrap.appendChild(loadingBox(t("events.loading")));

    try {
      const data = await api.events({
        from: state.fromDate ? toStartTs(state.fromDate) : undefined,
        to: state.toDate ? toEndTs(state.toDate) : undefined,
        status: state.status,
        q: state.q || undefined,
        limit: PAGE_LIMIT,
        offset: state.offset,
      });

      clearEl(listWrap);
      const items = Array.isArray(data.items) ? data.items : [];
      const total = Number(data.total || 0);

      if (items.length === 0) {
        listWrap.appendChild(emptyBox(t("events.empty")));
        return;
      }

      const tbody = h("tbody");
      for (const ev of items) {
        const simVal = ev.match ? ev.match.sim : ev.suggest ? ev.suggest.sim : null;
        const scoreVal = ev.quality && ev.quality.score !== undefined ? Number(ev.quality.score).toFixed(2) : "—";

        const identityCell = h(
          "div",
          { className: "flex-row" },
          eventIdentityBadge(ev),
          ev.handled === true
            ? h(
                "span",
                {
                  className: "badge p2b-handled-badge",
                  "aria-label": t("p2b.events.handledAria"),
                },
                t("p2b.events.handledBadge"),
              )
            : null,
        );

        const openModal = () =>
          openEventModal(ev.id, {
            onUpdated: () => loadEvents(),
          });

        const reasonBadge = tgReasonBadge(ev.tg_reason, ev.tg_status);
        const tgCell = reasonBadge
          ? h("div", { className: "flex-row", style: { gap: "6px", flexWrap: "wrap" } }, tgStatusBadge(ev.tg_status), reasonBadge)
          : tgStatusBadge(ev.tg_status);

        const row = h(
          "tr",
          { className: "clickable", tabIndex: 0 },
          h(
            "td",
            null,
            safeThumb(ev.has_photo ? `/api/events/${ev.id}/photo` : null, t("common.photoAlt", { id: ev.id })),
          ),
          h("td", { className: "mono text-sm" }, fmtTimeShort(ev.detected_at)),
          h("td", null, identityCell),
          h("td", { className: "mono text-sm" }, simVal !== null && simVal !== undefined ? fmtSim(simVal) : "—"),
          h("td", { className: "mono text-sm" }, scoreVal),
          h("td", null, tgCell),
          h(
            "td",
            { className: "mono text-sm text-muted" },
            ev.visit_id !== null && ev.visit_id !== undefined ? `v${ev.visit_id}` : "—",
          ),
        );
        row.addEventListener("click", openModal);
        row.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            openModal();
          }
        });
        tbody.appendChild(row);
      }

      listWrap.appendChild(
        h(
          "div",
          { className: "table-wrap" },
          h(
            "table",
            null,
            h(
              "thead",
              null,
              h(
                "tr",
                null,
                h("th", null, t("events.colPhoto")),
                h("th", null, t("events.colTime")),
                h("th", null, t("events.colIdentity")),
                h("th", null, t("events.colSim")),
                h("th", null, t("events.colQuality")),
                h("th", null, t("events.colTelegram")),
                h("th", null, t("events.colVisit")),
              ),
            ),
            tbody,
          ),
        ),
      );

      const start = state.offset + 1;
      const end = Math.min(total, state.offset + items.length);
      const prevBtn = h(
        "button",
        {
          type: "button",
          className: "btn btn-sm",
          disabled: state.offset <= 0,
          onClick: () => {
            state.offset = Math.max(0, state.offset - PAGE_LIMIT);
            loadEvents();
          },
        },
        t("common.previous"),
      );
      const nextBtn = h(
        "button",
        {
          type: "button",
          className: "btn btn-sm",
          disabled: state.offset + PAGE_LIMIT >= total,
          onClick: () => {
            state.offset += PAGE_LIMIT;
            loadEvents();
          },
        },
        t("common.next"),
      );

      listWrap.appendChild(
        h(
          "div",
          { className: "pagination" },
          h(
            "span",
            null,
            t("events.pagination", {
              start: fmtNum(start),
              end: fmtNum(end),
              total: fmtNum(total),
            }),
          ),
          h("div", { className: "pagination-controls" }, prevBtn, nextBtn),
        ),
      );
    } catch (err) {
      if (err.status === 401) return;
      clearEl(listWrap);
      listWrap.appendChild(errorBox(t("events.loadFailed", { message: err.message }), loadEvents));
    }
  }

  await loadEvents();
}
