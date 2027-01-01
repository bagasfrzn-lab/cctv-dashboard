/**
 * Overview view:
 * Calls GET /api/status, GET /api/events?limit=10, and while visible in live mode
 * streams GET /api/live/mjpeg + polls GET /api/live/boxes every 500 ms.
 * Falls back gracefully to GET /api/snapshot.jpg on stream error or manual toggle.
 */

import { api } from "../api.js";
import { openEventModal } from "../components/eventModal.js";
import {
  clearEl,
  emptyBox,
  errorBox,
  eventIdentityBadge,
  fmtNum,
  fmtSim,
  fmtTimeShort,
  fmtWib,
  h,
  loadingBox,
  safeThumb,
  tgStatusBadge,
} from "../dom.js";
import { categoryLabel, getLang, t } from "../i18n.js";
import { icon } from "../icons.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const LIVE_POLL_INTERVAL_MS = 500;
const VISIT_POLL_INTERVAL_MS = 15000;
const ROI_THRESHOLD = 0.15;

function kv(label, value, mono = false) {
  return h(
    "div",
    { className: "kv-item" },
    h("span", { className: "kv-key" }, label),
    h("span", { className: `kv-val${mono ? " mono" : ""}` }, value ?? "—"),
  );
}

function formatAiCount(count) {
  return count === 1 ? t("live.aiOne", { count }) : t("live.aiMany", { count });
}

function buildVisitBanner() {
  let mounted = true;
  let pollTimer = null;
  let pollInFlight = false;

  const slot = h("div", {
    className: "visit-banner-slot",
    "aria-live": "polite",
    "aria-label": t("visit.bannerAria"),
    style: { display: "none" },
  });

  function renderData(data) {
    clearEl(slot);
    if (!data || (!data.active && !data.stuck_warning)) {
      slot.style.display = "none";
      return;
    }

    const active = Boolean(data.active);
    const stuck = Boolean(data.stuck_warning);
    const rawGroup = data.group ? String(data.group) : "";
    const groupText = rawGroup ? categoryLabel(rawGroup) : t("visit.unknownGroup");
    const nameText = data.name ? String(data.name) : "";
    const identityText = nameText ? `${groupText} · ${nameText}` : groupText;

    const personAgeNum = Number(data.last_person_age_s);
    const ageLabel =
      data.last_person_age_s !== null &&
      data.last_person_age_s !== undefined &&
      Number.isFinite(personAgeNum)
        ? t("visit.lastPersonAgo", { seconds: Math.max(0, Math.round(personAgeNum)) })
        : t("visit.lastPersonUnknown");

    const chips = [];
    if (active) {
      chips.push(
        h(
          "div",
          { className: "visit-banner-active", role: "status" },
          h("span", { className: "dot dot-ok", "aria-hidden": "true" }),
          h("span", { className: "visit-banner-title" }, t("visit.activeTitle")),
          h("span", { className: "badge badge-accent" }, identityText),
          data.active_visit !== null && data.active_visit !== undefined
            ? h("span", { className: "badge badge-neutral mono" }, t("visit.visitId", { id: data.active_visit }))
            : null,
          h("span", { className: "visit-banner-age mono" }, ageLabel),
        ),
      );
    }

    if (stuck) {
      const eventAgeNum = Number(data.last_event_age_s);
      const minutes =
        data.last_event_age_s !== null &&
        data.last_event_age_s !== undefined &&
        Number.isFinite(eventAgeNum)
          ? Math.max(0, Math.floor(eventAgeNum / 60))
          : 0;
      chips.push(
        h(
          "div",
          { className: "visit-banner-stuck", role: "alert" },
          icon("alert", 16),
          h("span", null, t("visit.stuckWarning", { minutes })),
          !active
            ? h("span", { className: "badge badge-warn" }, identityText)
            : null,
        ),
      );
    }

    for (const el of chips) {
      slot.appendChild(el);
    }
    slot.style.display = "flex";
  }

  function stopPolling() {
    if (pollTimer !== null) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function pollOnce() {
    if (!mounted || document.hidden || pollInFlight) return;
    pollInFlight = true;
    try {
      const data = await api.statusVisit();
      if (!mounted) return;
      renderData(data);
    } catch (err) {
      if (err && err.status === 401) return;
      if (!mounted) return;
      renderData(null);
    } finally {
      pollInFlight = false;
    }
  }

  function startPolling() {
    stopPolling();
    if (!mounted || document.hidden) return;
    pollOnce();
    pollTimer = window.setInterval(pollOnce, VISIT_POLL_INTERVAL_MS);
  }

  function onVisibilityChange() {
    if (!mounted) return;
    if (document.hidden) {
      stopPolling();
    } else {
      startPolling();
    }
  }

  document.addEventListener("visibilitychange", onVisibilityChange);
  startPolling();

  function cleanup() {
    mounted = false;
    stopPolling();
    document.removeEventListener("visibilitychange", onVisibilityChange);
  }

  return { element: slot, cleanup };
}

function buildLivePanel() {
  let mode = "live"; // "live" | "snapshot"
  let streamState = "connecting"; // "connecting" | "live" | "snapshot" | "offline"
  let fallbackReason = false;
  let aiLive = false;
  let aiAgeMs = null;
  let boxes = [];
  let mounted = true;
  let pollTimer = null;
  let pollInFlight = false;
  let activeImg = null;

  const streamChipDot = h("span", { className: "dot dot-warn" });
  const streamChipText = h("span", null, t("live.chipConnecting"));
  const streamChip = h("span", { className: "badge badge-warn" }, streamChipDot, streamChipText);

  const aiChipDot = h("span", { className: "dot" });
  const aiChipText = h("span", null, t("live.aiOffline"));
  const aiChip = h("span", { className: "badge badge-neutral" }, aiChipDot, aiChipText);

  const modeLiveBtn = h(
    "button",
    { type: "button", className: "live-mode-btn active", "aria-pressed": "true" },
    t("live.modeLive"),
  );
  const modeSnapBtn = h(
    "button",
    { type: "button", className: "live-mode-btn", "aria-pressed": "false" },
    t("live.modeSnapshot"),
  );
  const modeToggle = h(
    "div",
    { className: "live-mode-toggle", role: "group", "aria-label": t("live.modeAria") },
    modeLiveBtn,
    modeSnapBtn,
  );

  const refreshBtn = h(
    "button",
    { type: "button", className: "btn btn-sm", style: { display: "none" } },
    icon("refresh", 14),
    t("live.refreshSnapshot"),
  );

  const retryLiveBtn = h(
    "button",
    { type: "button", className: "btn btn-sm" },
    icon("refresh", 14),
    t("live.retryLive"),
  );

  const fallbackBanner = h(
    "div",
    { className: "live-fallback-banner", role: "status", style: { display: "none" } },
    h("span", null, t("live.fallbackNotice")),
    retryLiveBtn,
  );

  const stage = h("div", { className: "live-stage" });
  const svgOverlay = document.createElementNS(SVG_NS, "svg");
  svgOverlay.setAttribute("class", "live-overlay-svg");
  svgOverlay.setAttribute("viewBox", "0 0 1 1");
  svgOverlay.setAttribute("preserveAspectRatio", "none");
  svgOverlay.setAttribute("aria-hidden", "true");

  const labelLayer = h("div", { className: "live-overlay-labels", "aria-hidden": "true" });

  const metaLeft = h("span", { className: "mono" }, "");
  const metaRight = h("span", { className: "mono" }, "");
  const metaRow = h("div", { className: "live-meta-row" }, metaLeft, metaRight);

  function setBadge(chip, dot, textEl, variant, dotVariant, label) {
    chip.className = `badge ${variant}`;
    dot.className = `dot${dotVariant ? ` ${dotVariant}` : ""}`;
    textEl.textContent = label;
  }

  function updateChips() {
    if (mode === "live") {
      if (streamState === "live") {
        setBadge(streamChip, streamChipDot, streamChipText, "badge-ok", "dot-ok", t("live.chipLive"));
      } else {
        setBadge(streamChip, streamChipDot, streamChipText, "badge-warn", "dot-warn", t("live.chipConnecting"));
      }
    } else if (streamState === "offline") {
      setBadge(streamChip, streamChipDot, streamChipText, "badge-danger", "dot-danger", t("live.chipOffline"));
    } else {
      setBadge(streamChip, streamChipDot, streamChipText, "badge-neutral", "", t("live.chipSnapshot"));
    }

    if (mode === "live" && aiLive) {
      if (boxes.length > 0) {
        setBadge(aiChip, aiChipDot, aiChipText, "badge-ok", "dot-ok", formatAiCount(boxes.length));
      } else {
        setBadge(aiChip, aiChipDot, aiChipText, "badge-info", "dot-info", t("live.aiIdle"));
      }
      metaRight.textContent =
        aiAgeMs !== null && aiAgeMs !== undefined ? t("live.ageMeta", { ms: Math.round(aiAgeMs) }) : "";
    } else {
      setBadge(aiChip, aiChipDot, aiChipText, "badge-neutral", "", t("live.aiOffline"));
      metaRight.textContent = "";
    }

    const isLiveMode = mode === "live";
    modeLiveBtn.classList.toggle("active", isLiveMode);
    modeLiveBtn.setAttribute("aria-pressed", isLiveMode ? "true" : "false");
    modeSnapBtn.classList.toggle("active", !isLiveMode);
    modeSnapBtn.setAttribute("aria-pressed", !isLiveMode ? "true" : "false");

    refreshBtn.style.display = isLiveMode ? "none" : "";
    fallbackBanner.style.display = !isLiveMode && fallbackReason ? "" : "none";
  }

  function clearOverlay() {
    while (svgOverlay.firstChild) {
      svgOverlay.removeChild(svgOverlay.firstChild);
    }
    clearEl(labelLayer);
  }

  function drawBoxes(list) {
    clearOverlay();
    if (!Array.isArray(list) || list.length === 0 || mode !== "live") return;

    for (const b of list) {
      if (!b || typeof b !== "object") continue;
      const x1 = Number(b.x1);
      const y1 = Number(b.y1);
      const x2 = Number(b.x2);
      const y2 = Number(b.y2);
      if (
        !Number.isFinite(x1) ||
        !Number.isFinite(y1) ||
        !Number.isFinite(x2) ||
        !Number.isFinite(y2) ||
        x2 <= x1 ||
        y2 <= y1
      ) {
        continue;
      }

      const inRoi = Number(b.in_roi) >= ROI_THRESHOLD;
      const rect = document.createElementNS(SVG_NS, "rect");
      rect.setAttribute("x", String(x1));
      rect.setAttribute("y", String(y1));
      rect.setAttribute("width", String(x2 - x1));
      rect.setAttribute("height", String(y2 - y1));
      rect.setAttribute("class", `live-box ${inRoi ? "in-roi" : "out-roi"}`);
      svgOverlay.appendChild(rect);

      const scoreNum = Number.isFinite(Number(b.score)) ? Number(b.score) : 0;
      const label = h(
        "div",
        {
          className: `live-box-label ${inRoi ? "in-roi" : "out-roi"}${y1 < 0.08 ? " below" : ""}`,
          style: {
            left: `${Math.min(92, Math.max(0, x1 * 100)).toFixed(2)}%`,
            top: `${Math.min(98, Math.max(0, y1 * 100)).toFixed(2)}%`,
          },
        },
        h("span", null, t("live.personLabel", { score: scoreNum.toFixed(2) })),
        inRoi ? h("span", { className: "live-roi-tag" }, t("live.roiTag")) : null,
      );
      labelLayer.appendChild(label);
    }
  }

  function releaseActiveMedia() {
    if (activeImg) {
      activeImg.src = "";
      activeImg.removeAttribute("src");
      activeImg = null;
    }
  }

  function stopPolling() {
    if (pollTimer !== null) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function pollBoxesOnce() {
    if (!mounted || mode !== "live" || document.hidden || pollInFlight) return;
    pollInFlight = true;
    try {
      const data = await api.liveBoxes();
      if (!mounted || mode !== "live" || document.hidden) return;
      aiLive = Boolean(data && data.live);
      aiAgeMs = data && typeof data.age_ms === "number" ? data.age_ms : null;
      boxes = aiLive && Array.isArray(data.boxes) ? data.boxes : [];
      drawBoxes(boxes);
      updateChips();
    } catch (err) {
      if (err && err.status === 401) return;
      if (!mounted || mode !== "live") return;
      aiLive = false;
      aiAgeMs = null;
      boxes = [];
      clearOverlay();
      updateChips();
    } finally {
      pollInFlight = false;
    }
  }

  function startPolling() {
    stopPolling();
    if (!mounted || mode !== "live" || document.hidden) return;
    pollBoxesOnce();
    pollTimer = window.setInterval(pollBoxesOnce, LIVE_POLL_INTERVAL_MS);
  }

  function mountLiveStream() {
    releaseActiveMedia();
    clearEl(stage);
    clearOverlay();
    mode = "live";
    fallbackReason = false;
    streamState = "connecting";
    metaLeft.textContent = "";
    updateChips();

    const img = document.createElement("img");
    img.className = "live-media";
    img.alt = t("live.streamAlt");
    img.src = `/api/live/mjpeg?t=${Date.now()}`;
    activeImg = img;

    img.addEventListener("load", () => {
      if (!mounted || activeImg !== img || mode !== "live") return;
      streamState = "live";
      updateChips();
    });

    img.addEventListener("error", () => {
      if (!mounted || activeImg !== img || mode !== "live") return;
      mountSnapshot({ fromFallback: true });
    });

    stage.appendChild(img);
    stage.appendChild(svgOverlay);
    stage.appendChild(labelLayer);
    startPolling();
  }

  function mountSnapshot({ fromFallback = false } = {}) {
    stopPolling();
    releaseActiveMedia();
    clearEl(stage);
    clearOverlay();
    mode = "snapshot";
    fallbackReason = Boolean(fromFallback);
    aiLive = false;
    aiAgeMs = null;
    boxes = [];
    streamState = "snapshot";
    updateChips();

    const img = document.createElement("img");
    img.className = "live-media";
    img.alt = t("overview.snapshotAlt");
    img.src = `/api/snapshot.jpg?t=${Date.now()}`;
    activeImg = img;

    img.addEventListener("load", () => {
      if (!mounted || activeImg !== img || mode !== "snapshot") return;
      streamState = "snapshot";
      const now = new Date();
      const timeStr = now.toLocaleTimeString(getLang() === "id" ? "id-ID" : "en-US");
      metaLeft.textContent = t("live.snapshotUpdated", { time: timeStr });
      updateChips();
    });

    img.addEventListener("error", () => {
      if (!mounted || activeImg !== img || mode !== "snapshot") return;
      streamState = "offline";
      metaLeft.textContent = t("live.snapshotFailed");
      clearEl(stage);
      stage.appendChild(
        h(
          "div",
          { className: "live-placeholder" },
          icon("camera", 26),
          h("strong", { style: { color: "var(--text-secondary)" } }, t("live.snapshotUnavailable")),
          h("span", null, t("live.snapshotUnavailableDesc")),
        ),
      );
      updateChips();
    });

    stage.appendChild(img);
  }

  function onVisibilityChange() {
    if (!mounted) return;
    if (document.hidden) {
      stopPolling();
      aiLive = false;
      aiAgeMs = null;
      boxes = [];
      clearOverlay();
      updateChips();
    } else if (mode === "live") {
      startPolling();
    }
  }

  modeLiveBtn.addEventListener("click", () => {
    if (mode !== "live") mountLiveStream();
  });

  modeSnapBtn.addEventListener("click", () => {
    if (mode !== "snapshot" || fallbackReason) mountSnapshot({ fromFallback: false });
  });

  refreshBtn.addEventListener("click", () => {
    mountSnapshot({ fromFallback: fallbackReason });
  });

  retryLiveBtn.addEventListener("click", () => {
    mountLiveStream();
  });

  document.addEventListener("visibilitychange", onVisibilityChange);
  mountLiveStream();

  const card = h(
    "section",
    { className: "card live-card" },
    h(
      "div",
      { className: "live-header" },
      h(
        "div",
        { className: "live-title-group" },
        h("h2", { className: "card-title" }, icon("camera", 16), t("live.title")),
        h("div", { className: "live-chips" }, streamChip, aiChip),
      ),
      h("div", { className: "live-controls" }, modeToggle, refreshBtn),
    ),
    fallbackBanner,
    stage,
    metaRow,
  );

  function cleanup() {
    mounted = false;
    stopPolling();
    document.removeEventListener("visibilitychange", onVisibilityChange);
    releaseActiveMedia();
    clearOverlay();
  }

  return { element: card, cleanup };
}

function buildServicesCard(services) {
  const list = Array.isArray(services) ? services : [];
  if (list.length === 0) {
    return h(
      "section",
      { className: "card" },
      h("div", { className: "card-header" }, h("h2", { className: "card-title" }, icon("server", 16), t("overview.servicesEmptyTitle"))),
      h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("overview.servicesUnavailable")),
    );
  }

  const grid = h("div", { className: "service-list" });
  for (const svc of list) {
    const active = Boolean(svc.active);
    grid.appendChild(
      h(
        "div",
        { className: "service-item" },
        h("span", { className: "service-name", title: svc.name }, svc.name),
        h(
          "span",
          { className: `badge ${active ? "badge-ok" : "badge-danger"}` },
          h("span", { className: `dot ${active ? "dot-ok" : "dot-danger"}` }),
          svc.sub || (active ? "active" : "inactive"),
        ),
      ),
    );
  }

  return h(
    "section",
    { className: "card" },
    h("div", { className: "card-header" }, h("h2", { className: "card-title" }, icon("server", 16), t("overview.servicesTitle"))),
    grid,
  );
}

function buildHostCard(host) {
  const hData = host || {};
  const memPct = Number(hData.mem_used_pct);
  const meterCls = !Number.isNaN(memPct) && memPct >= 85 ? "danger" : !Number.isNaN(memPct) && memPct >= 70 ? "warn" : "";

  return h(
    "section",
    { className: "card" },
    h("div", { className: "card-header" }, h("h2", { className: "card-title" }, icon("cpu", 16), t("overview.hostTitle"))),
    h(
      "div",
      { className: "kv-grid" },
      kv(t("overview.hostLoad1"), hData.load1 !== null && hData.load1 !== undefined ? fmtNum(hData.load1, 2) : "—", true),
      kv(t("overview.hostDiskFree"), hData.disk_free_gb !== null && hData.disk_free_gb !== undefined ? `${fmtNum(hData.disk_free_gb, 1)} GB` : "—", true),
      kv(t("overview.hostMemAvail"), hData.mem_avail_mb !== null && hData.mem_avail_mb !== undefined ? `${fmtNum(hData.mem_avail_mb, 0)} MB` : "—", true),
      h(
        "div",
        { className: "kv-item" },
        h("span", { className: "kv-key" }, t("overview.hostMemUsed")),
        h(
          "span",
          { className: "kv-val mono" },
          !Number.isNaN(memPct) ? `${fmtNum(memPct, 1)}%` : "—",
        ),
        !Number.isNaN(memPct)
          ? h(
              "div",
              { className: "meter", "aria-hidden": "true" },
              h("div", { className: `meter-fill ${meterCls}`, style: { width: `${Math.min(100, Math.max(0, memPct))}%` } }),
            )
          : null,
      ),
    ),
  );
}

function buildBotCard(bot, totals) {
  if (!bot) {
    return h(
      "section",
      { className: "card" },
      h("div", { className: "card-header" }, h("h2", { className: "card-title" }, icon("shield", 16), t("overview.botTitleMissing"))),
      h("p", { className: "text-muted text-sm", style: { margin: 0 } }, t("overview.botUnavailable")),
    );
  }

  return h(
    "section",
    { className: "card" },
    h(
      "div",
      { className: "card-header" },
      h("h2", { className: "card-title" }, icon("shield", 16), t("overview.botTitle")),
      bot.mode ? h("span", { className: "badge badge-accent" }, t("overview.botMode", { mode: bot.mode })) : null,
    ),
    h(
      "div",
      { className: "kv-grid" },
      kv(t("overview.botEvents"), fmtNum(bot.events ?? totals.events_total), true),
      kv(t("overview.botPeople"), fmtNum(bot.persons ?? totals.persons_total), true),
      kv(t("overview.botFaces"), fmtNum(bot.faces ?? totals.faces_total), true),
      kv(t("overview.botLiveFrames"), fmtNum(bot.live_frames), true),
      kv(t("overview.botQueue"), fmtNum(bot.queue), true),
      kv(t("overview.botPresence"), bot.presence ? t("common.yes") : t("common.no")),
      kv(t("overview.botRss"), bot.rss_mb !== null && bot.rss_mb !== undefined ? `${fmtNum(bot.rss_mb, 1)} MB` : "—", true),
      kv(t("overview.botUpdated"), fmtTimeShort(bot.ts), true),
    ),
  );
}

function buildTvCard(tv) {
  const reachable = tv && tv.reachable === true;
  return h(
    "section",
    { className: "card" },
    h(
      "div",
      { className: "card-header" },
      h("h2", { className: "card-title" }, icon("tv", 16), t("overview.tvTitle")),
      h(
        "span",
        { className: `badge ${reachable ? "badge-ok" : "badge-danger"}` },
        h("span", { className: `dot ${reachable ? "dot-ok" : "dot-danger"}` }),
        reachable ? t("overview.tvReachable") : t("overview.tvUnreachable"),
      ),
    ),
    reachable
      ? h(
          "div",
          { className: "kv-grid" },
          kv(t("overview.tvScreenOn"), tv.screenOn ? t("common.yes") : t("common.no")),
          kv(t("overview.tvDreaming"), tv.dreaming ? t("common.yes") : t("common.no")),
          kv(t("overview.tvVisible"), tv.visible ? t("common.yes") : t("common.no")),
          kv(t("overview.tvPopupsShown"), fmtNum(tv.popupsShown), true),
        )
      : h(
          "p",
          { className: "text-muted text-sm", style: { margin: 0 } },
          t("overview.tvOfflineDesc"),
        ),
  );
}

function buildRecentEventsCard(eventsResp, onNavigateEvents) {
  const items = eventsResp && Array.isArray(eventsResp.items) ? eventsResp.items : [];

  const header = h(
    "div",
    { className: "card-header" },
    h("h2", { className: "card-title" }, icon("clock", 16), t("overview.recentTitle")),
    h(
      "button",
      {
        type: "button",
        className: "btn btn-sm btn-ghost",
        onClick: onNavigateEvents,
      },
      t("common.viewAll"),
    ),
  );

  if (items.length === 0) {
    return h("section", { className: "card" }, header, emptyBox(t("overview.recentEmpty")));
  }

  const tbody = h("tbody");
  for (const ev of items) {
    const simVal = ev.match ? ev.match.sim : ev.suggest ? ev.suggest.sim : null;
    const row = h(
      "tr",
      { className: "clickable", tabIndex: 0 },
      h(
        "td",
        null,
        safeThumb(
          ev.has_photo ? `/api/events/${ev.id}/photo` : null,
          t("common.photoAlt", { id: ev.id }),
        ),
      ),
      h("td", { className: "mono text-sm" }, fmtTimeShort(ev.detected_at)),
      h("td", null, eventIdentityBadge(ev)),
      h("td", { className: "mono text-sm" }, simVal !== null && simVal !== undefined ? fmtSim(simVal) : "—"),
      h("td", null, tgStatusBadge(ev.tg_status)),
    );
    row.addEventListener("click", () => openEventModal(ev.id));
    row.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openEventModal(ev.id);
      }
    });
    tbody.appendChild(row);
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
          h(
            "tr",
            null,
            h("th", null, t("overview.colPhoto")),
            h("th", null, t("overview.colTime")),
            h("th", null, t("overview.colIdentity")),
            h("th", null, t("overview.colSim")),
            h("th", null, t("overview.colTelegram")),
          ),
        ),
        tbody,
      ),
    ),
  );
}

export async function renderOverview(container, { navigate }) {
  let disposed = false;
  let liveCleanup = null;
  let visitCleanup = null;

  function cleanupLive() {
    if (typeof liveCleanup === "function") {
      const fn = liveCleanup;
      liveCleanup = null;
      fn();
    }
    if (typeof visitCleanup === "function") {
      const fn = visitCleanup;
      visitCleanup = null;
      fn();
    }
  }

  async function load() {
    cleanupLive();
    clearEl(container);
    container.appendChild(loadingBox(t("overview.loading")));

    try {
      const [statusData, eventsData] = await Promise.all([
        api.status(),
        api.events({ limit: 10 }),
      ]);

      if (disposed) return;

      clearEl(container);
      const visitBanner = buildVisitBanner();
      visitCleanup = visitBanner.cleanup;
      const livePanel = buildLivePanel();
      liveCleanup = livePanel.cleanup;

      const refreshAllBtn = h(
        "button",
        { type: "button", className: "btn btn-sm", onClick: () => load() },
        icon("refresh", 14),
        t("common.refresh"),
      );

      const root = h(
        "div",
        { className: "stack" },
        h(
          "div",
          { className: "section-header" },
          h(
            "div",
            null,
            h("h2", { className: "section-title" }, t("overview.heading")),
            h("p", { className: "section-subtitle" }, t("overview.updatedAt", { time: fmtWib(statusData.generated_at) })),
          ),
          refreshAllBtn,
        ),
        visitBanner.element,
        h(
          "div",
          { className: "kpi-grid" },
          h(
            "div",
            { className: "kpi-card" },
            h("div", { className: "kpi-label" }, t("overview.kpiEvents")),
            h("div", { className: "kpi-value" }, fmtNum(statusData.events_total)),
          ),
          h(
            "div",
            { className: "kpi-card" },
            h("div", { className: "kpi-label" }, t("overview.kpiPeople")),
            h("div", { className: "kpi-value" }, fmtNum(statusData.persons_total)),
          ),
          h(
            "div",
            { className: "kpi-card" },
            h("div", { className: "kpi-label" }, t("overview.kpiFaces")),
            h("div", { className: "kpi-value" }, fmtNum(statusData.faces_total)),
          ),
          h(
            "div",
            { className: "kpi-card" },
            h("div", { className: "kpi-label" }, t("overview.kpiStrangers")),
            h("div", { className: "kpi-value" }, fmtNum(statusData.strangers_total)),
          ),
        ),
        buildServicesCard(statusData.services),
        h(
          "div",
          { className: "grid grid-overview-top" },
          livePanel.element,
          h(
            "div",
            { className: "stack" },
            buildHostCard(statusData.host),
            buildTvCard(statusData.tv),
          ),
        ),
        buildBotCard(statusData.bot, statusData),
        buildRecentEventsCard(eventsData, () => navigate("kejadian")),
      );

      container.appendChild(root);
    } catch (err) {
      if (disposed || (err && err.status === 401)) return;
      clearEl(container);
      container.appendChild(
        errorBox(t("overview.loadFailed", { message: err.message }), () => load()),
      );
    }
  }

  await load();

  return () => {
    disposed = true;
    cleanupLive();
  };
}
