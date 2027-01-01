/**
 * Logs view:
 * Source tabs (service, motion, tv, metrics, guard) calling GET /api/logs/{source}.
 * Raw log lines are displayed verbatim and never translated.
 */

import { api } from "../api.js";
import { clearEl, emptyBox, errorBox, fmtNum, h, loadingBox, toEndTs, toStartTs } from "../dom.js";
import { t } from "../i18n.js";
import { icon } from "../icons.js";

const SOURCES = [
  { id: "service", labelKey: "logs.sourceService" },
  { id: "motion", labelKey: "logs.sourceMotion" },
  { id: "tv", labelKey: "logs.sourceTv" },
  { id: "metrics", labelKey: "logs.sourceMetrics" },
  { id: "guard", labelKey: "logs.sourceGuard" },
];

export async function renderLogs(container) {
  clearEl(container);

  let activeSource = "service";

  const tabsWrap = h("div", { className: "tabs", role: "tablist", "aria-label": t("logs.tabsAria") });
  const tabButtons = new Map();

  for (const src of SOURCES) {
    const btn = h(
      "button",
      {
        type: "button",
        role: "tab",
        className: `tab-btn${src.id === activeSource ? " active" : ""}`,
        "aria-selected": src.id === activeSource ? "true" : "false",
        onClick: () => {
          activeSource = src.id;
          for (const [id, b] of tabButtons.entries()) {
            const isActive = id === activeSource;
            b.classList.toggle("active", isActive);
            b.setAttribute("aria-selected", isActive ? "true" : "false");
          }
          load();
        },
      },
      t(src.labelKey),
    );
    tabButtons.set(src.id, btn);
    tabsWrap.appendChild(btn);
  }

  const linesSelect = h(
    "select",
    { className: "select", "aria-label": t("logs.lineLimitAria") },
    h("option", { value: "100" }, t("logs.linesOption", { count: 100 })),
    h("option", { value: "200", selected: true }, t("logs.linesOption", { count: 200 })),
    h("option", { value: "500" }, t("logs.linesOption", { count: 500 })),
    h("option", { value: "1000" }, t("logs.linesOption", { count: 1000 })),
  );

  const searchInput = h("input", {
    type: "search",
    className: "input",
    placeholder: t("logs.searchPlaceholder"),
    "aria-label": t("logs.searchAria"),
  });

  const fromInput = h("input", { type: "date", className: "input", "aria-label": t("logs.fromAria") });
  const toInput = h("input", { type: "date", className: "input", "aria-label": t("logs.toAria") });
  const applyBtn = h("button", { type: "submit", className: "btn btn-primary" }, t("logs.load"));
  const refreshBtn = h(
    "button",
    { type: "button", className: "btn", onClick: () => load() },
    icon("refresh", 14),
    t("common.refresh"),
  );

  const filterBar = h(
    "form",
    { className: "filter-bar" },
    h("div", { className: "filter-field filter-field-sm" }, h("label", { className: "form-label" }, t("logs.lineLimitLabel")), linesSelect),
    h("div", { className: "filter-field" }, h("label", { className: "form-label" }, t("logs.searchLabel")), searchInput),
    h("div", { className: "filter-field filter-field-sm" }, h("label", { className: "form-label" }, t("common.from")), fromInput),
    h("div", { className: "filter-field filter-field-sm" }, h("label", { className: "form-label" }, t("common.to")), toInput),
    h("div", { className: "filter-actions" }, applyBtn, refreshBtn),
  );

  const outputWrap = h("div", { className: "stack" });

  container.appendChild(h("div", { className: "stack" }, tabsWrap, filterBar, outputWrap));

  filterBar.addEventListener("submit", (e) => {
    e.preventDefault();
    load();
  });

  linesSelect.addEventListener("change", () => load());

  async function load() {
    clearEl(outputWrap);
    outputWrap.appendChild(loadingBox(t("logs.loading", { source: activeSource })));

    try {
      const data = await api.logs(activeSource, {
        lines: Number(linesSelect.value),
        q: searchInput.value.trim() || undefined,
        from: fromInput.value ? toStartTs(fromInput.value) : undefined,
        to: toInput.value ? toEndTs(toInput.value) : undefined,
      });

      clearEl(outputWrap);
      const lines = Array.isArray(data.lines) ? data.lines : [];
      const meta = h(
        "div",
        { className: "flex-row" },
        h("span", { className: "badge badge-accent" }, t("logs.sourceBadge", { source: data.source || activeSource })),
        h("span", { className: "text-sm text-secondary" }, t("logs.linesShown", { count: fmtNum(data.count ?? lines.length) })),
        data.truncated
          ? h("span", { className: "badge badge-warn" }, t("logs.truncated"))
          : null,
      );

      if (lines.length === 0) {
        outputWrap.appendChild(meta);
        outputWrap.appendChild(emptyBox(t("logs.empty")));
        return;
      }

      const pre = h("pre", { className: "log-pre" });
      pre.textContent = lines.join("\n");
      outputWrap.appendChild(meta);
      outputWrap.appendChild(pre);
      pre.scrollTop = pre.scrollHeight;
    } catch (err) {
      if (err.status === 401) return;
      clearEl(outputWrap);
      outputWrap.appendChild(errorBox(t("logs.loadFailed", { message: err.message }), load));
    }
  }

  await load();
}
