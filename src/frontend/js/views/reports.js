/**
 * Reports view:
 * Date range summary (GET /api/reports/summary), 14-day breakdown (GET /api/reports/daily?days=14),
 * and recent TV popup events (GET /api/reports/tv).
 * Pure CSS bar charts — zero external chart libraries.
 */

import { api } from "../api.js";
import {
  clearEl,
  defaultDateRange,
  emptyBox,
  errorBox,
  fmtNum,
  fmtWib,
  h,
  loadingBox,
  toEndTs,
  toStartTs,
} from "../dom.js";
import { t } from "../i18n.js";
import { icon } from "../icons.js";

function kpi(label, value, sub = "") {
  return h(
    "div",
    { className: "kpi-card" },
    h("div", { className: "kpi-label" }, label),
    h("div", { className: "kpi-value" }, value),
    sub ? h("div", { className: "kpi-sub" }, sub) : null,
  );
}

function buildHourlyChart(byHour) {
  const arr = Array.isArray(byHour) && byHour.length === 24 ? byHour : new Array(24).fill(0);
  const max = Math.max(1, ...arr.map((v) => Number(v) || 0));

  const chart = h("div", { className: "hourly-chart", role: "img", ariaLabel: t("reports.hourlyAria") });
  arr.forEach((rawVal, hour) => {
    const val = Number(rawVal) || 0;
    const pct = Math.round((val / max) * 100);
    const hourStr = String(hour).padStart(2, "0");
    chart.appendChild(
      h(
        "div",
        { className: "bar-col", title: t("reports.hourlyBarTitle", { hour: hourStr, count: val }) },
        h("span", { className: "bar-val" }, val > 0 ? String(val) : ""),
        h(
          "div",
          { className: "bar-track" },
          h("div", { className: "bar-fill", style: { height: `${pct}%` } }),
        ),
        h("span", { className: "bar-label" }, hourStr),
      ),
    );
  });

  return h(
    "section",
    { className: "card" },
    h(
      "div",
      { className: "card-header" },
      h("h3", { className: "card-title" }, icon("chart", 16), t("reports.hourlyTitle")),
      h("span", { className: "text-muted text-sm" }, t("reports.hourlyPeak", { count: fmtNum(Math.max(0, ...arr.map((v) => Number(v) || 0))) })),
    ),
    chart,
  );
}

function buildDailySection(dailyResp) {
  const days = dailyResp && Array.isArray(dailyResp.days) ? dailyResp.days : [];
  if (days.length === 0) {
    return h("section", { className: "card" }, emptyBox(t("reports.dailyEmpty")));
  }

  const maxEvents = Math.max(1, ...days.map((d) => Number(d.events) || 0));
  const tbody = h("tbody");

  for (const d of days) {
    const evCount = Number(d.events) || 0;
    const pct = Math.round((evCount / maxEvents) * 100);
    const avgMs = d.tv_first_frame_avg_ms;
    tbody.appendChild(
      h(
        "tr",
        null,
        h("td", { className: "mono text-sm" }, d.date),
        h(
          "td",
          null,
          h(
            "div",
            { className: "daily-bar-wrap" },
            h("span", { className: "mono", style: { minWidth: "28px" } }, fmtNum(evCount)),
            h("div", { className: "daily-bar-track" }, h("div", { className: "daily-bar-fill", style: { width: `${pct}%` } })),
          ),
        ),
        h("td", { className: "mono text-sm" }, fmtNum(d.sent)),
        h("td", { className: "mono text-sm" }, fmtNum(d.suppressed)),
        h("td", { className: "mono text-sm" }, fmtNum(d.known)),
        h("td", { className: "mono text-sm" }, fmtNum(d.suggest)),
        h("td", { className: "mono text-sm" }, fmtNum(d.unknown)),
        h("td", { className: "mono text-sm" }, `${fmtNum(d.tv_notify_ok)} / ${fmtNum(d.tv_notify_failed)}`),
        h("td", { className: "mono text-sm" }, avgMs !== null && avgMs !== undefined ? `${fmtNum(avgMs)} ms` : "—"),
      ),
    );
  }

  return h(
    "section",
    { className: "card" },
    h(
      "div",
      { className: "card-header" },
      h("h3", { className: "card-title" }, icon("clock", 16), t("reports.dailyTitle")),
    ),
    h(
      "div",
      { className: "table-wrap", style: { border: "none", background: "transparent" } },
      h(
        "table",
        null,
        h(
          "thead",
          null,
          h(
            "tr",
            null,
            h("th", null, t("reports.colDate")),
            h("th", null, t("reports.colEvents")),
            h("th", null, t("reports.colSent")),
            h("th", null, t("reports.colSuppressed")),
            h("th", null, t("reports.colKnown")),
            h("th", null, t("reports.colSuggest")),
            h("th", null, t("reports.colUnknown")),
            h("th", null, t("reports.colTvPopup")),
            h("th", null, t("reports.colFirstFrame")),
          ),
        ),
        tbody,
      ),
    ),
  );
}

function tvEventTypeBadge(type) {
  const map = {
    popup_notify: ["reports.tvTypeNotify", "badge-accent"],
    popup_cancel: ["reports.tvTypeCancel", "badge-neutral"],
    tv_unreachable: ["reports.tvTypeUnreachable", "badge-danger"],
  };
  const entry = map[type];
  const label = entry ? t(entry[0]) : type || "—";
  const cls = entry ? entry[1] : "badge-neutral";
  return h("span", { className: `badge ${cls}` }, label);
}

function buildTvEventsSection(tvResp) {
  const recent = tvResp && Array.isArray(tvResp.recent) ? tvResp.recent : [];
  const header = h(
    "div",
    { className: "card-header" },
    h("h3", { className: "card-title" }, icon("tv", 16), t("reports.tvTitle")),
    h(
      "div",
      { className: "flex-row" },
      h("span", { className: "badge badge-ok" }, t("reports.tvOkBadge", { count: fmtNum(tvResp ? tvResp.notify_ok : 0) })),
      h("span", { className: "badge badge-danger" }, t("reports.tvFailBadge", { count: fmtNum(tvResp ? tvResp.notify_failed : 0) })),
    ),
  );

  if (recent.length === 0) {
    return h("section", { className: "card" }, header, emptyBox(t("reports.tvEmpty")));
  }

  const tbody = h("tbody");
  for (const row of recent) {
    const detailParts = [];
    if (row.group) detailParts.push(t("reports.tvDetailGroup", { val: row.group }));
    if (row.duration !== undefined && row.duration !== null) detailParts.push(t("reports.tvDetailDuration", { val: row.duration }));
    if (row.code !== undefined && row.code !== null) detailParts.push(t("reports.tvDetailCode", { val: row.code }));
    if (row.err) detailParts.push(t("reports.tvDetailErr", { val: row.err }));
    if (row.firstFrameMs !== undefined && row.firstFrameMs !== null) detailParts.push(t("reports.tvDetailFirstFrame", { val: row.firstFrameMs }));

    tbody.appendChild(
      h(
        "tr",
        null,
        h("td", { className: "mono text-sm" }, fmtWib(row.ts)),
        h("td", null, tvEventTypeBadge(row.type)),
        h("td", { className: "mono text-sm text-secondary" }, detailParts.join(" · ") || "—"),
      ),
    );
  }

  return h(
    "section",
    { className: "card" },
    header,
    h(
      "div",
      { className: "table-wrap", style: { border: "none", background: "transparent" } },
      h(
        "table",
        null,
        h(
          "thead",
          null,
          h("tr", null, h("th", null, t("reports.colTime")), h("th", null, t("reports.colType")), h("th", null, t("reports.colDetail"))),
        ),
        tbody,
      ),
    ),
  );
}

export async function renderReports(container) {
  clearEl(container);

  const range = defaultDateRange(7);
  const fromInput = h("input", { type: "date", className: "input", value: range.fromDate, "aria-label": t("reports.fromAria") });
  const toInput = h("input", { type: "date", className: "input", value: range.toDate, "aria-label": t("reports.toAria") });
  const applyBtn = h("button", { type: "submit", className: "btn btn-primary" }, t("reports.show"));

  const filterBar = h(
    "form",
    { className: "filter-bar" },
    h("div", { className: "filter-field filter-field-sm" }, h("label", { className: "form-label" }, t("reports.fromLabel")), fromInput),
    h("div", { className: "filter-field filter-field-sm" }, h("label", { className: "form-label" }, t("reports.toLabel")), toInput),
    h("div", { className: "filter-actions" }, applyBtn),
  );

  const contentWrap = h("div", { className: "stack" });
  container.appendChild(h("div", { className: "stack" }, filterBar, contentWrap));

  filterBar.addEventListener("submit", (e) => {
    e.preventDefault();
    load();
  });

  async function load() {
    clearEl(contentWrap);
    contentWrap.appendChild(loadingBox(t("reports.loading")));

    const params = {
      from: fromInput.value ? toStartTs(fromInput.value) : undefined,
      to: toInput.value ? toEndTs(toInput.value) : undefined,
    };

    try {
      const [summary, daily, tv] = await Promise.all([
        api.reportSummary(params),
        api.reportDaily(14),
        api.reportTv({ ...params, limit: 50 }),
      ]);

      clearEl(contentWrap);
      const tvStats = summary.tv || {};
      const avgFrame =
        tvStats.first_frame_avg_ms !== null && tvStats.first_frame_avg_ms !== undefined
          ? `${fmtNum(tvStats.first_frame_avg_ms)} ms`
          : "—";

      const kpiGrid = h(
        "div",
        { className: "kpi-grid" },
        kpi(t("reports.kpiEvents"), fmtNum(summary.events)),
        kpi(t("reports.kpiSent"), fmtNum(summary.sent)),
        kpi(t("reports.kpiSuppressed"), fmtNum(summary.suppressed)),
        kpi(t("reports.kpiKnown"), fmtNum(summary.known)),
        kpi(t("reports.kpiSuggest"), fmtNum(summary.suggest)),
        kpi(t("reports.kpiUnknown"), fmtNum(summary.unknown)),
        kpi(t("reports.kpiConfirmed"), fmtNum(summary.confirmed)),
        kpi(t("reports.kpiEnrolled"), fmtNum(summary.enrolled)),
        kpi(t("reports.kpiTvOk"), fmtNum(tvStats.notify_ok)),
        kpi(t("reports.kpiTvFailed"), fmtNum(tvStats.notify_failed)),
        kpi(
          t("reports.kpiFirstFrame"),
          avgFrame,
          tvStats.first_frame_samples ? t("reports.samples", { count: fmtNum(tvStats.first_frame_samples) }) : "",
        ),
      );

      contentWrap.appendChild(
        h(
          "div",
          { className: "stack" },
          kpiGrid,
          buildHourlyChart(summary.by_hour),
          buildDailySection(daily),
          buildTvEventsSection(tv),
        ),
      );
    } catch (err) {
      if (err.status === 401) return;
      clearEl(contentWrap);
      contentWrap.appendChild(errorBox(t("reports.loadFailed", { message: err.message }), load));
    }
  }

  await load();
}
