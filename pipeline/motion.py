#!/usr/bin/env python3
"""Camera CCTV: person-in-zone -> PiPup popup on the Android TV TV.

Pipeline (one camera, all local):
  1) grayscale diff on the 640x360 substream (OpenCV RTSP capture) inside the ROI
  2) on motion: YOLO26n ONNX (person only) on a zoomed crop around the ROI
  3) person whose box overlaps the ROI -> visit tracker -> PiPup /notify

Visit policy (confirmed by owner 2026-12-30):
  - a visit stays open while detections keep coming within timeout (unknown 3 min / known 10 min)
  - keluarga / teman / service : popup ONCE per visit, 30 s
  - tidak_dikenal / pengawasan : persistent popup (duration 0) with presence
    polling every 25 s; cancelled after 2 empty polls
  - diabaikan : log only
  - quiet hours 21:00-07:00 WIB suppress keluarga/teman/service popups
  - 2 min cooldown between "once" popups (anti-flap)

Identity recognition is not built yet -> DEFAULT_GROUP is used until the
labelling / face pipeline lands.
"""
import csv
import json
import os
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np
import onnxruntime as ort
import psutil
import requests

try:
    import sys as _sys
    if "/opt/cctv/cctv-settings" not in _sys.path:
        _sys.path.insert(0, "/opt/cctv/cctv-settings")
    from site_profile import load_site_profile as _load_site_profile
    SITE = _load_site_profile()
except Exception:
    SITE = {}
_SITE_PATHS = SITE.get("paths") or {}
_SITE_URLS = SITE.get("urls") or {}
_SITE_META = SITE.get("site") or {}
BASE = _SITE_PATHS.get("motion_base") or "/opt/cctv/cctv-motion"
PIPUP = (_SITE_URLS.get("pipup") or "http://192.0.2.31:7979").rstrip("/")
GO2RTC_BASE = (_SITE_URLS.get("go2rtc") or "http://192.0.2.13:1984").rstrip("/")
WHEP_URI = f"{GO2RTC_BASE}/api/webrtc?src=camera"
POSTER_LISTEN_PORT = int(os.environ.get("CCTV_MOTION_PORT", "8099") or 8099)
MOTION_PUBLIC = (_SITE_URLS.get("motion") or f"http://192.0.2.13:{POSTER_LISTEN_PORT}").rstrip("/")
POSTER_URI = _SITE_URLS.get("snapshot") or f"{MOTION_PUBLIC}/poster.jpg"
SITE_NAME = _SITE_META.get("name") or "Example Homelab"
SITE_LANG = _SITE_META.get("language") or "en"
CONFIG_DIR = _SITE_PATHS.get("config_dir") or "/opt/cctv/.config/cctv"
TARGETS_FILE = os.environ.get("CCTV_TARGETS_FILE") or os.path.join(CONFIG_DIR, "targets.json")
_POSTER = {"jpg": b"", "ts": 0.0}


def _load_popup_targets_module():
    import importlib.util as _importlib_util
    import sys as _sys_local
    _mod_dir = os.path.dirname(os.path.abspath(__file__))
    if _mod_dir not in _sys_local.path:
        _sys_local.path.insert(0, _mod_dir)
    try:
        import popup_targets as _pt
        return _pt
    except Exception:
        _path = os.path.join(_mod_dir, "popup_targets.py")
        _spec = _importlib_util.spec_from_file_location("popup_targets", _path)
        if _spec is not None and _spec.loader is not None:
            _mod = _importlib_util.module_from_spec(_spec)
            _spec.loader.exec_module(_mod)
            return _mod
        raise


_popup_targets = _load_popup_targets_module()


_TV_HTML = (b'<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">'
            b'<style>html,body{margin:0;padding:0;height:100%;background:#000;overflow:hidden}'
            b'img{width:100%;height:100%;object-fit:cover;display:block}</style></head>'
            b'<body><img src="/mjpeg"></body></html>')


class _PosterHandler(BaseHTTPRequestHandler):
    def _send(self, code, ctype, body, cache="no-store, max-age=0"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/tv.html", "/tv"):
            self._send(200, "text/html; charset=utf-8", _TV_HTML)
            return
        if path in ("/mjpeg", "/stream.mjpg"):
            self._mjpeg()
            return
        if path in ("/live", "/live/"):
            global LIVE_UNTIL
            try:
                qs = parse_qs(urlparse(self.path).query)
                ttl = float((qs.get("ttl") or ["15"])[0])
            except Exception:
                ttl = LIVE_PING_TTL
            ttl = max(1.0, min(120.0, ttl))
            LIVE_UNTIL = max(LIVE_UNTIL, time.time() + ttl)
            body = json.dumps({"ok": True, "until": round(LIVE_UNTIL, 1)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass
            return
        jpg = _POSTER["jpg"]
        if path in ("/poster.jpg", "/poster") and jpg:
            self._send(200, "image/jpeg", jpg)
        else:
            self.send_response(404)
            self.end_headers()

    def _mjpeg(self):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.end_headers()
        last = -1.0
        try:
            while not STOP:
                jpg = _POSTER["jpg"]
                ts = _POSTER["ts"]
                if jpg and ts != last:
                    last = ts
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                     + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                    self.wfile.flush()
                time.sleep(0.04)
        except Exception:
            return

    def log_message(self, *a):
        pass


def start_poster_server():
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", POSTER_LISTEN_PORT), _PosterHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print(f"[{now_iso()}] poster server on :{POSTER_LISTEN_PORT}", flush=True)
    except Exception as e:
        log_event({"type": "poster_server_err", "err": repr(e)[:160]})
POPUP_ID = "cctv"

MODEL = os.path.join(BASE, "models", "yolo26n.onnx")
SETTINGS = os.path.join(BASE, "settings.json")
LOG_DIR = os.path.join(BASE, "logs")
EVENTS_DIR = os.path.join(BASE, "events")
STATE_DIR = os.path.join(BASE, "state")
for _d in (LOG_DIR, EVENTS_DIR, STATE_DIR):
    os.makedirs(_d, exist_ok=True)
LIVE_BOXES_FILE = os.path.join(STATE_DIR, "live_boxes.json")
LIVE_PING_TTL = 15.0        # s: how long /live keeps continuous 1 fps YOLO alive
LIVE_YOLO_GAP = 0.8         # s between live-mode YOLO runs
LIVE_UNTIL = 0.0            # epoch until which live mode stays on
GUARD_FILE = os.environ.get("CCTV_CAMERA_GUARD_FILE", os.path.join(STATE_DIR, "camera_guard.json"))

GROUP_FILE = os.path.join(STATE_DIR, "visit_group.json")   # ditulis bot (keputusan wajah per visit)
GROUP_FROM_BOT = True
POPUP_W, POPUP_H = 320, 180
POPUP_TITLE_SIZE = 11
POPUP_CORNER_RADIUS = 12

try:
    _tz_off = float(_SITE_META.get("utc_offset_hours", 7))
except Exception:
    _tz_off = 7.0
TZ = timezone(timedelta(hours=_tz_off))

# ROI polygon (normalised 0..1). Optionally overridden by dashboard ROI file (Phase 2C).
ROI_FILE = os.environ.get("CCTV_ROI_FILE") or os.path.join(CONFIG_DIR, "roi.json")
POPUP_CONFIG_FILE = os.environ.get("CCTV_POPUP_CONFIG_FILE") or os.path.join(CONFIG_DIR, "popup.json")
ROI_DEFAULT = [(0.500, 0.345), (1.000, 0.345), (1.000, 0.469), (0.500, 0.469)]  # 2026-12-31: shifted +0.112 after camera tilted up (phase-correlate dy=40.3px/360)


def load_roi(default):
    """Read ROI polygon from ROI_FILE ({"polygon":[[x,y],...]}); fallback to default."""
    try:
        with open(ROI_FILE) as f:
            d = json.load(f)
        poly = d.get("polygon") if isinstance(d, dict) else None
        if not isinstance(poly, list) or not (3 <= len(poly) <= 8):
            return list(default)
        pts = []
        for p in poly:
            if not isinstance(p, (list, tuple)) or len(p) != 2:
                return list(default)
            x, y = float(p[0]), float(p[1])
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                return list(default)
            pts.append((x, y))
        # reject degenerate polygons (area)
        area = 0.0
        for i in range(len(pts)):
            x1, y1 = pts[i]; x2, y2 = pts[(i + 1) % len(pts)]
            area += x1 * y2 - x2 * y1
        if abs(area) / 2.0 < 1e-4:
            return list(default)
        return pts
    except Exception:
        return list(default)


ROI = load_roi(ROI_DEFAULT)
ROI_OVERLAP_MIN = 0.15
CROP = (0.45, 0.15, 1.00, 0.60)          # zoom crop fed to YOLO

POLL = 1.0
DIFF_THRESH = 22
MIN_RATIO = 0.006
MAX_MEAN_SHIFT = 12.0
DEBOUNCE_FRAMES = 2
YOLO_CONF = 0.35
PERSON_CLASS = 0
YOLO_SIZE = 640
SNAPSHOT_MIN_INTERVAL = 8.0
METRICS_EVERY = 30.0

# ---- visit / popup policy ------------------------------------------------
STILL_TIMEOUT_KNOWN = 10 * 60    # known visit closes after 10 min without detection
STILL_TIMEOUT_UNKNOWN = 3 * 60   # unknown/no-match visit closes after 3 min without detection
MAX_VISIT_SECONDS = int(os.environ.get("CCTV_MAX_VISIT_SECONDS", "1800") or 1800)  # hard cap: split very long continuous visits
KNOWN_GROUPS = {"keluarga", "teman", "service", "pengawasan"}
COOLDOWN = 120                    # min seconds between "once" popups
PERSIST_POLL = 8                  # presence poll interval (persistent popups) - was 25 s (popup lingered ~50 s)
PERSIST_EMPTY_STOP = 2            # empty polls before cancel
QUIET_HOURS = (21, 7)             # 21:00-07:00 WIB, for non-security groups
QUIET_GROUPS = {"keluarga", "teman", "service"}
DEFAULT_GROUP = "teman"           # interim until recognition exists
PRIORITY = ["diabaikan", "service", "teman", "keluarga", "tidak_dikenal", "pengawasan"]

GROUPS = {
    "keluarga":      {"popup": True,  "mode": "once",    "duration": 30, "title": "Family detected"},
    "teman":         {"popup": True,  "mode": "once",    "duration": 30, "title": "Visitor detected"},
    "service":       {"popup": True,  "mode": "once",    "duration": 30, "title": "Service detected"},
    "tidak_dikenal": {"popup": True,  "mode": "persist", "duration": 0,  "title": "Unknown person"},
    "pengawasan":    {"popup": True,  "mode": "persist", "duration": 0,  "title": "Security alert"},
    "diabaikan":     {"popup": False, "mode": "none",    "duration": 0,  "title": None},
}
# --------------------------------------------------------------------------

# ---- Phase 2A: settings store overrides (fallback = constants above) ----
try:
    import sys as _sys
    if "/opt/cctv/cctv-settings" not in _sys.path:
        _sys.path.insert(0, "/opt/cctv/cctv-settings")
    from settings_loader import load_settings as _load_settings
    _S = _load_settings()
    STILL_TIMEOUT_UNKNOWN = int(_S["STILL_TIMEOUT_UNKNOWN"])
    STILL_TIMEOUT_KNOWN = int(_S["STILL_TIMEOUT_KNOWN"])
    PERSIST_POLL = int(_S["PERSIST_POLL"])
    PERSIST_EMPTY_STOP = int(_S["PERSIST_EMPTY_STOP"])
    COOLDOWN = int(_S["COOLDOWN"])
    POPUP_W = int(_S["POPUP_W"])
    POPUP_H = int(_S["POPUP_H"])
    POPUP_TITLE_SIZE = int(_S["POPUP_TITLE_SIZE"])
    POPUP_CORNER_RADIUS = int(_S["POPUP_CORNER_RADIUS"])
    MIN_RATIO = float(_S["MIN_RATIO"])
    YOLO_CONF = float(_S["YOLO_CONF"])
    DEBOUNCE_FRAMES = int(_S["DEBOUNCE_FRAMES"])
except Exception:
    pass

STOP = False


def _stop(*_):
    global STOP
    STOP = True


signal.signal(signal.SIGTERM, _stop)
signal.signal(signal.SIGINT, _stop)

S = requests.Session()

_sess_opts = ort.SessionOptions()
_sess_opts.intra_op_num_threads = 2
_sess_opts.inter_op_num_threads = 1
ort_sess = ort.InferenceSession(MODEL, _sess_opts, providers=["CPUExecutionProvider"])
IN_NAME = ort_sess.get_inputs()[0].name

LAST = {"yolo_calls": 0, "frames": 0, "motion_hits": 0, "persons": 0, "popups": 0,
        "skipped_off": 0, "poll_hits": 0, "visits": 0, "tv": "unknown"}


def now_iso():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def log_event(obj):
    obj["ts"] = obj.get("ts") or now_iso()
    with open(os.path.join(LOG_DIR, "events.jsonl"), "a") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def roi_crop_gray(frame, size=(160, 48)):
    h, w = frame.shape[:2]
    xs = [p[0] for p in ROI]; ys = [p[1] for p in ROI]
    x0, x1 = int(min(xs) * w), int(max(xs) * w)
    y0, y1 = int(min(ys) * h), int(max(ys) * h)
    x0 = max(0, min(x0, w - 1)); x1 = max(x0 + 1, min(x1, w))
    y0 = max(0, min(y0, h - 1)); y1 = max(y0 + 1, min(y1, h))
    g = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    return cv2.resize(g, size, interpolation=cv2.INTER_AREA).astype(np.float32)


def zoom_crop(frame):
    h, w = frame.shape[:2]
    x0, y0, x1, y1 = CROP
    return frame[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]


def point_in_poly(x, y, poly):
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def overlap_ratio(box, poly):
    x1, y1, x2, y2 = box
    if x2 <= x1 or y2 <= y1:
        return 0.0
    xs = np.linspace(x1, x2, 12)
    ys = np.linspace(y1, y2, 12)
    inside = total = 0
    for yy in ys:
        for xx in xs:
            total += 1
            if point_in_poly(xx, yy, poly):
                inside += 1
    return inside / total


def yolo_persons(frame):
    """Run YOLO26n on the zoomed ROI crop; return persons in full-frame normalised coords."""
    crop = zoom_crop(frame)
    ch, cw = crop.shape[:2]
    r = min(YOLO_SIZE / cw, YOLO_SIZE / ch)
    nw, nh = int(round(cw * r)), int(round(ch * r))
    canvas = np.full((YOLO_SIZE, YOLO_SIZE, 3), 114, dtype=np.uint8)
    px, py = (YOLO_SIZE - nw) // 2, (YOLO_SIZE - nh) // 2
    canvas[py:py + nh, px:px + nw] = cv2.resize(crop, (nw, nh))
    blob = np.ascontiguousarray(canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0)
    t0 = time.time()
    out = ort_sess.run(None, {IN_NAME: blob})[0].reshape(-1, 6)
    LAST["yolo_calls"] += 1
    dt = time.time() - t0
    persons = []
    cx0, cy0 = CROP[0], CROP[1]
    cwidth, cheight = CROP[2] - CROP[0], CROP[3] - CROP[1]
    for row in out:
        x1, y1, x2, y2, score, cls = [float(v) for v in row[:6]]
        if score < YOLO_CONF or int(cls) != PERSON_CLASS:
            continue
        xa = ((x1 - px) / r) / cw
        ya = ((y1 - py) / r) / ch
        xb = ((x2 - px) / r) / cw
        yb = ((y2 - py) / r) / ch
        fa = cx0 + xa * cwidth
        fb = cx0 + xb * cwidth
        ga = cy0 + ya * cheight
        gb = cy0 + yb * cheight
        box = [max(0.0, min(1.0, fa)), max(0.0, min(1.0, ga)),
               max(0.0, min(1.0, fb)), max(0.0, min(1.0, gb))]
        persons.append({"score": round(score, 3), "box": [round(v, 4) for v in box],
                        "in_roi": round(overlap_ratio(box, ROI), 2),
                        "px_h": int((gb - ga) * frame.shape[0])})
    return persons, dt


def write_live_boxes(persons, dt=None):
    """Write current YOLO person boxes for dashboard live overlay (atomic JSON)."""
    try:
        boxes = []
        for p in persons or []:
            b = p.get("box") or []
            if len(b) != 4:
                continue
            boxes.append({"x1": b[0], "y1": b[1], "x2": b[2], "y2": b[3],
                          "score": p.get("score"), "in_roi": p.get("in_roi"),
                          "px_h": p.get("px_h")})
        data = {"ts": time.time(), "ts_wib": now_iso(), "boxes": boxes,
                "yolo_ms": round((dt or 0) * 1000, 1)}
        tmp = LIVE_BOXES_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, LIVE_BOXES_FILE)
    except Exception:
        pass


def camera_guard_active():
    """True while dashboard camera-control guard is active (PTZ away from Home)."""
    try:
        with open(GUARD_FILE) as f:
            g = json.load(f)
        return bool(g.get("active")) and time.time() < float(g.get("until") or 0)
    except Exception:
        return False


def tv_can_show(st):
    """True if popup can be shown: TV screen on, or TV in screensaver (PiPup can dismiss it).
    TV fully off (screenOn False and not dreaming) -> skip."""
    if not st:
        return False
    return bool(st.get("screenOn")) or bool(st.get("dreaming"))


def get_popup_targets():
    cfg = load_popup_config() or {}
    return _popup_targets.load_targets_from_config(
        cfg, pipup_base(), MOTION_PUBLIC, targets_file=TARGETS_FILE
    )


def popup_can_show(st=None):
    """True if any enabled popup target resolves and can currently show a popup."""
    for target in get_popup_targets():
        if not target.get("enabled", True):
            continue
        if isinstance(st, dict) and _popup_targets.is_tv_target(target):
            if _popup_targets.target_can_show(target, st):
                return True
            continue
        resolved = _popup_targets.resolve_target(target, S)
        if resolved and _popup_targets.target_can_show(target, resolved["state"]):
            return True
    return False


def tv_state():
    try:
        d = S.get(f"{pipup_base()}/state", timeout=2).json()
        LAST["tv"] = "on" if (d.get("screenOn") and not d.get("dreaming")) else (
            "dream" if d.get("dreaming") else "off")
        return d
    except Exception:
        LAST["tv"] = "unreachable"
        return None


_GSTATE = {"mtime": 0.0, "data": None}


def read_group_state():
    """State file dari bot: {"visit": id, "group": ..., "name": ..., "src": ..., "fallback": bool}."""
    try:
        st = os.stat(GROUP_FILE)
        if st.st_mtime != _GSTATE["mtime"]:
            with open(GROUP_FILE) as f:
                _GSTATE["data"] = json.load(f)
            _GSTATE["mtime"] = st.st_mtime
        return _GSTATE["data"]
    except Exception:
        return None


POPUP_DEFAULTS = {
    "position": 0, "opacity": 0.6, "padding": 0, "animation": "slide_left",
    "cornerRadius": 12, "width": 320, "height": 180, "duration_s": 30,
    "titleSize": 11, "messageSize": 11, "titleColor": "", "messageColor": "",
    "backgroundColor": "", "dismiss_screensaver": True,
}
_POPUP_CACHE = {"mtime": 0.0, "cfg": None}


def load_popup_config():
    """Read popup.json (Phase 2D add-on config); cached by mtime; None if missing/invalid."""
    try:
        st = os.stat(POPUP_CONFIG_FILE)
    except Exception:
        return None
    if st.st_mtime != _POPUP_CACHE["mtime"]:
        try:
            with open(POPUP_CONFIG_FILE) as f:
                cfg = json.load(f)
        except Exception:
            cfg = None
        _POPUP_CACHE["mtime"] = st.st_mtime
        _POPUP_CACHE["cfg"] = cfg if isinstance(cfg, dict) else None
    return _POPUP_CACHE["cfg"]


def pipup_base():
    cfg = load_popup_config() or {}
    base = ((cfg.get("provider") or {}).get("base_url") or "").strip()
    if base.startswith("http://") or base.startswith("https://"):
        return base.rstrip("/")
    return PIPUP


def _render_tpl(tpl, ctx):
    s = str(tpl or "")
    for k, v in ctx.items():
        s = s.replace("{" + k + "}", str(v))
    return s


def build_popup_payload(group, duration, media_base=None, cfg=None):
    """Build PiPup payload from popup.json (fallback = legacy fixed payload). None if disabled."""
    if cfg is None:
        cfg = load_popup_config() or {}
    if cfg.get("enabled") is False:
        return None
    layout = dict(POPUP_DEFAULTS)
    lay = cfg.get("layout")
    if isinstance(lay, dict):
        layout.update({k: v for k, v in lay.items() if v is not None})
    gcfg = {}
    groups = cfg.get("groups")
    if isinstance(groups, dict):
        gcfg = groups.get(group) or {}
    if gcfg.get("enabled") is False:
        return None
    gdef = GROUPS.get(group) or {}
    lang = "id" if SITE_LANG == "id" else "en"
    gs = read_group_state() or {}
    now = datetime.now(TZ)
    ctx = {"name": gs.get("name") or "", "category": group,
           "time": now.strftime("%H:%M"), "date": now.strftime("%Y-%m-%d"),
           "site": SITE_NAME}
    title_tpl = gcfg.get("title_" + lang) or gdef.get("title") or ""
    message_tpl = gcfg.get("message_" + lang) or ""
    title = _render_tpl(title_tpl, ctx).strip()
    message = _render_tpl(message_tpl, ctx).strip()
    mode = gdef.get("mode") or "once"
    dur = duration
    try:
        gdur = int(gcfg.get("duration_s")) if gcfg.get("duration_s") is not None else None
    except Exception:
        gdur = None
    if mode in ("persist", "none"):
        dur = 0
    elif gdur is not None and gdur > 0:
        dur = gdur
    try:
        width = int(layout.get("width") or POPUP_W)
    except Exception:
        width = POPUP_W
    try:
        height = int(layout.get("height") or POPUP_H)
    except Exception:
        height = POPUP_H
    try:
        position = int(layout.get("position", 0))
    except Exception:
        position = 0
    try:
        opacity = max(0.1, min(1.0, float(layout.get("opacity", 0.6))))
    except Exception:
        opacity = 0.6
    try:
        padding = int(layout.get("padding", 0))
    except Exception:
        padding = 0
    try:
        title_size = int(layout.get("titleSize") or POPUP_TITLE_SIZE)
    except Exception:
        title_size = POPUP_TITLE_SIZE
    try:
        radius = int(layout.get("cornerRadius") if layout.get("cornerRadius") is not None else POPUP_CORNER_RADIUS)
    except Exception:
        radius = POPUP_CORNER_RADIUS
    payload = {
        "id": POPUP_ID,
        "duration": dur,
        "position": position,
        "animation": str(layout.get("animation") or "slide_left"),
        "opacity": opacity,
        "padding": padding,
        "titleSize": title_size,
        "cornerRadius": radius,
        "dismissScreensaver": bool(layout.get("dismiss_screensaver", True)),
    }
    if title:
        payload["title"] = title
    if message:
        payload["message"] = message
        try:
            ms = int(layout.get("messageSize", 0) or 0)
            if ms > 0:
                payload["messageSize"] = ms
        except Exception:
            pass
    for key in ("titleColor", "messageColor", "backgroundColor"):
        val = layout.get(key)
        if isinstance(val, str) and val.startswith("#") and len(val) == 7:
            payload[key] = val
    mb = (media_base if media_base is not None else MOTION_PUBLIC).rstrip("/")
    payload["media"] = {"web": {"uri": f"{mb}/tv.html",
                               "width": width, "height": height, "muted": True}}
    return payload


def popup_target_log(obj):
    try:
        rec = dict(obj)
        rec["ts"] = now_iso()
        with open(os.path.join(LOG_DIR, "popup_targets.jsonl"), "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def notify_popup(group, duration):
    base_cfg = load_popup_config() or {}
    if base_cfg.get("enabled") is False:
        tv_log({"type": "popup_skip", "group": group, "reason": "disabled"})
        return "disabled"
    targets = get_popup_targets()
    base_payload = build_popup_payload(group, duration, cfg=base_cfg)
    if base_payload is None:
        any_override_enabled = False
        for t in targets:
            if not isinstance(t, dict) or not t.get("enabled", True):
                continue
            eff_cfg = _popup_targets.effective_popup_config(base_cfg, t)
            if build_popup_payload(group, duration, cfg=eff_cfg) is not None:
                any_override_enabled = True
                break
        if not any_override_enabled:
            tv_log({"type": "popup_skip", "group": group, "reason": "disabled"})
            return "disabled"

    sent_durations = {}

    def _payload_builder(target, cand):
        eff_cfg = _popup_targets.effective_popup_config(base_cfg, target)
        p = build_popup_payload(group, duration, media_base=cand.get("media_base"), cfg=eff_cfg)
        if p is not None:
            sent_durations[str(target.get("id") or "")] = p.get("duration")
        return p

    results = _popup_targets.dispatch_notify(
        base_payload or {},
        targets,
        S,
        timeout=5.0,
        payload_builder=_payload_builder,
    )
    ok_results = [r for r in results if r.get("status") == "ok"]
    error_results = [r for r in results if r.get("status") == "error"]
    if ok_results:
        LAST["popups"] += len(ok_results)
    for r in results:
        popup_target_log({
            "type": "popup_target",
            "action": "notify",
            "target": r.get("target_id"),
            "status": r.get("status"),
            "reason": r.get("reason"),
            "url": r.get("url"),
            "code": r.get("code"),
            "error": r.get("error"),
            "group": group,
        })
        if r.get("kind") == "tv" or r.get("target_id") == "tv":
            if r.get("status") in ("ok", "error"):
                ev_code = (
                    r.get("code")
                    if r.get("code") is not None
                    else f"err:{r.get('error') or r.get('reason')}"
                )
                dur = sent_durations.get(str(r.get("target_id") or ""))
                if dur is None and isinstance(base_payload, dict):
                    dur = base_payload.get("duration")
                tv_log({"type": "popup_notify", "group": group, "duration": dur,
                        "code": ev_code})
    if ok_results:
        return 200
    if error_results:
        first = error_results[0]
        if first.get("code") is not None:
            return first["code"]
        return f"err:{first.get('error') or first.get('reason')}"
    if results and all(r.get("status") == "skipped" and r.get("reason") == "disabled" for r in results):
        return "disabled"
    return "off"


def cancel_popup():
    targets = get_popup_targets()
    results = _popup_targets.dispatch_cancel(targets, S, POPUP_ID, timeout=5.0)
    ok_results = [r for r in results if r.get("status") == "ok"]
    error_results = [r for r in results if r.get("status") == "error"]
    for r in results:
        popup_target_log({
            "type": "popup_target",
            "action": "cancel",
            "target": r.get("target_id"),
            "status": r.get("status"),
            "reason": r.get("reason"),
            "url": r.get("url"),
            "code": r.get("code"),
            "error": r.get("error"),
        })
        if r.get("kind") == "tv" or r.get("target_id") == "tv":
            if r.get("status") in ("ok", "error"):
                ev_code = (
                    r.get("code")
                    if r.get("code") is not None
                    else f"err:{r.get('error') or r.get('reason')}"
                )
                tv_log({"type": "popup_cancel", "code": ev_code})
    if ok_results:
        return 200
    if error_results:
        first = error_results[0]
        if first.get("code") is not None:
            return first["code"]
        return f"err:{first.get('error') or first.get('reason')}"
    return "off"


TV_LOG = os.path.join(LOG_DIR, "tv_events.jsonl")


def tv_log(obj):
    try:
        obj = dict(obj)
        obj["ts"] = now_iso()
        with open(TV_LOG, "a") as f:
            f.write(json.dumps(obj) + "\n")
    except Exception:
        pass


def tv_watch():
    """Poll PiPup /state and log TV-side changes (screen/dream/visible/popup/firstFrameMs/mediaError)."""
    prev = None
    unreachable = False
    url = f"{pipup_base()}/state"
    while not STOP:
        try:
            d = S.get(url, timeout=2.5).json()
            unreachable = False
            lp = d.get("lastPopup") or {}
            sig = (d.get("screenOn"), d.get("dreaming"), d.get("visible"),
                   lp.get("id"), lp.get("firstFrameMs"), lp.get("mediaError"),
                   len(d.get("popups") or []))
            if sig != prev:
                tv_log({"type": "tv_state", "screenOn": d.get("screenOn"),
                        "dreaming": d.get("dreaming"), "visible": d.get("visible"),
                        "popup_id": lp.get("id"), "firstFrameMs": lp.get("firstFrameMs"),
                        "mediaError": lp.get("mediaError"),
                        "popup_age_s": lp.get("secondsAgo")})
                prev = sig
        except Exception as e:
            if not unreachable:
                tv_log({"type": "tv_unreachable", "err": repr(e)[:120]})
                prev = None
                unreachable = True
        time.sleep(4.0)


def save_snapshot(frame, persons, tag=""):
    try:
        day = datetime.now(TZ).strftime("%Y-%m-%d")
        d = os.path.join(EVENTS_DIR, day)
        os.makedirs(d, exist_ok=True)
        ann = frame.copy()
        h, w = ann.shape[:2]
        pts = np.array([[int(x * w), int(y * h)] for x, y in ROI], np.int32)
        cv2.polylines(ann, [pts], True, (0, 0, 255), 2)
        for p in persons:
            x1, y1, x2, y2 = [int(v * (w if i % 2 == 0 else h)) for i, v in enumerate(p["box"])]
            cv2.rectangle(ann, (x1, y1), (x2, y2), (0, 255, 0), 2)
        fn = os.path.join(d, datetime.now(TZ).strftime("%H%M%S") + tag + ".jpg")
        cv2.imwrite(fn, ann, [cv2.IMWRITE_JPEG_QUALITY, 80])
        return fn
    except Exception as e:
        return f"err:{e}"


def rss_of(needle):
    for p in psutil.process_iter(["name", "cmdline", "memory_info"]):
        try:
            cmd = " ".join(p.info["cmdline"] or [])
            if needle in cmd and "motion.py" not in cmd:
                return p.info["memory_info"].rss / 1e6
        except Exception:
            pass
    return 0.0


def metrics_row():
    vm = psutil.virtual_memory()
    return {
        "ts": now_iso(),
        "cpu_pct": psutil.cpu_percent(interval=None),
        "load1": round(os.getloadavg()[0], 2),
        "mem_used_pct": vm.percent,
        "mem_avail_mb": int(vm.available / 1e6),
        "motion_rss_mb": round(psutil.Process().memory_info().rss / 1e6, 1),
        "go2rtc_rss_mb": round(rss_of("go2rtc"), 1),
        "tv": LAST["tv"],
        "frames": LAST["frames"],
        "motion_hits": LAST["motion_hits"],
        "yolo_calls": LAST["yolo_calls"],
        "persons": LAST["persons"],
        "popups": LAST["popups"],
        "skipped_off": LAST["skipped_off"],
        "visits": LAST["visits"],
    }


def visit_timeout(v):
    """Known visit: 10 min quiet; unknown/no-match visit: 3 min quiet."""
    if v and v.get("known"):
        return STILL_TIMEOUT_KNOWN
    return STILL_TIMEOUT_UNKNOWN


class VisitTracker:
    """Visit state machine: once-per-visit for known groups, persistent for unknown."""

    def __init__(self):
        self.visit = None
        self.last_popup_ts = 0.0
        self.popup_active = False

    @staticmethod
    def is_quiet(now_epoch):
        h = datetime.fromtimestamp(now_epoch, TZ).hour
        qs, qe = QUIET_HOURS
        return (h >= qs or h < qe) if qs > qe else (qs <= h < qe)

    def new_visit(self, now, group):
        self.visit = {"id": int(now), "start": now, "last_seen": now, "group": group,
                      "popped": False, "last_poll": 0.0, "empty_polls": 0,
                      "bot_group": None, "bot_name": None, "bot_src": None, "bot_fallback": False,
                      "last_logged_group": None,
                      "known": False, "alert": False}
        LAST["visits"] += 1
        return self.visit["id"]

    def log_group_update(self, group, name, src, fallback, actions, log_src=None):
        """Emit group_update only when the applied (group, name, src, fallback) tuple changes."""
        v = self.visit
        if not v or not actions:
            return False
        key = (group, name, src or "match", bool(fallback))
        if v.get("last_logged_group") == key:
            return False
        v["last_logged_group"] = key
        log_event({"type": "group_update", "visit": v["id"],
                   "group": group, "name": name,
                   "src": src if log_src is None else log_src,
                   "actions": actions})
        return True

    def close_visit(self, now, reason):
        v = self.visit
        if v:
            log_event({"type": "visit_end", "visit": v["id"], "group": v["group"],
                       "duration_s": int(now - v["start"]), "reason": reason})
        self.visit = None
        return v

    def on_detection(self, now, group, can_show):
        """Person detected. Returns (actions, visit_id)."""
        actions = []
        if self.visit is not None and (now - self.visit["start"]) >= MAX_VISIT_SECONDS:
            if self.popup_active:
                cancel_popup()
                self.popup_active = False
            self.close_visit(now, "max_age")
            self.visit = None
        if self.visit is None or now - self.visit["last_seen"] > visit_timeout(self.visit):
            if self.visit is not None:
                self.close_visit(now, "still_timeout")
                if self.popup_active:
                    cancel_popup()
                    self.popup_active = False
            vid = self.new_visit(now, group)
            actions.append("visit_start")
            log_event({"type": "visit_start", "visit": vid, "group": group})
        else:
            # never overwrite a bot-matched known visit's group from coarse motion detections;
            # non-known visits keep upgrading to a more important group
            if not self.visit.get("known") and PRIORITY.index(group) > PRIORITY.index(self.visit["group"]):
                self.visit["group"] = group

        v = self.visit
        v["last_seen"] = now
        cfg = GROUPS[v["group"]]
        if not cfg["popup"]:
            actions.append("group_silent")
            return actions, v["id"]

        quiet_block = (v["group"] in QUIET_GROUPS and self.is_quiet(now))
        if cfg["mode"] == "once":
            if quiet_block:
                actions.append("quiet_hours")
            elif not v["popped"] and (now - self.last_popup_ts) >= COOLDOWN:
                if not can_show:
                    actions.append("tv_off")
                    return actions, v["id"]
                code = notify_popup(v["group"], cfg["duration"])
                v["popped"] = True
                self.last_popup_ts = now
                self.popup_active = False
                actions.append(f"popup_once:{code}")
            else:
                actions.append("visit_already_popped")
        elif cfg["mode"] == "persist":
            if not self.popup_active:
                if not can_show:
                    actions.append("tv_off")
                    return actions, v["id"]
                code = notify_popup(v["group"], 0)
                if code == 200:
                    self.popup_active = True
                    v["popped"] = True
                    v["last_poll"] = now
                    v["empty_polls"] = 0
                    self.last_popup_ts = now
                actions.append(f"popup_persist:{code}")
            else:
                actions.append("persist_active")
        return actions, v["id"]

    def _apply_group_change(self, now):
        """Group berubah (dari bot): update popup in-place (PiPup id sama -> tanpa kedip)."""
        v = self.visit
        actions = []
        cfg = GROUPS[v["group"]]
        st = tv_state()
        can_show = popup_can_show(st)
        quiet_block = (v["group"] in QUIET_GROUPS and self.is_quiet(now))
        if not cfg["popup"]:
            if self.popup_active or v.get("popped"):
                cancel_popup()
                self.popup_active = False
                actions.append("popup_cancel")
            actions.append("group_silent")
            return actions
        if cfg["mode"] == "once":
            if quiet_block:
                if self.popup_active:
                    cancel_popup()
                    self.popup_active = False
                actions.append("quiet_hours")
                return actions
            if not can_show:
                actions.append("tv_off")
                return actions
            code = notify_popup(v["group"], cfg["duration"])
            v["popped"] = True
            self.popup_active = False
            self.last_popup_ts = now
            actions.append(f"popup_update:{code}")
            return actions
        # persist (tidak_dikenal / pengawasan)
        if not can_show:
            actions.append("tv_off")
            return actions
        code = notify_popup(v["group"], 0)
        if code == 200:
            self.popup_active = True
            v["popped"] = True
            v["last_poll"] = now
            v["empty_polls"] = 0
            self.last_popup_ts = now
        actions.append(f"popup_persist_update:{code}")
        return actions

    def _show_unknown_alert(self, now):
        """Unknown/suggest face during a KNOWN visit: show 'Unknown person' persist popup
        without changing visit identity (group stays known)."""
        v = self.visit
        if self.popup_active:
            return ["alert_active"]
        st = tv_state()
        if not popup_can_show(st):
            return ["alert_tv_off"]
        code = notify_popup("tidak_dikenal", 0)
        actions = [f"popup_alert:{code}"]
        if code == 200:
            self.popup_active = True
            v["alert"] = True
            v["last_poll"] = now
            v["empty_polls"] = 0
            self.last_popup_ts = now
        return actions

    def set_bot_group(self, now, group, name=None, src="match", fallback=False):
        """Group dari hasil pengenalan bot utk visit ini. fallback=no-face (dikalahkan hasil wajah)."""
        v = self.visit
        if not v or group not in GROUPS:
            return []
        # --- unknown/suggest during a known visit: alert popup only, keep known identity ---
        if v.get("known") and src in ("suggest", "unknown") and group == "tidak_dikenal":
            if v.get("alert") and self.popup_active:
                return []
            return self._show_unknown_alert(now)
        # --- known match clears an active unknown alert ---
        if src == "match" and group in KNOWN_GROUPS and v.get("alert"):
            v["alert"] = False
            cur_known = v.get("bot_group") or v["group"]
            if cur_known in KNOWN_GROUPS and PRIORITY.index(group) < PRIORITY.index(cur_known):
                return ["alert_clear"] + self._apply_group_change(now)
            v["bot_group"] = group
            v["bot_name"] = name
            v["bot_src"] = src
            v["bot_fallback"] = False
            v["known"] = True
            if v["group"] == group:
                return ["alert_clear"] + self._apply_group_change(now)
            v["group"] = group
            return ["alert_clear", f"group:{group}"] + self._apply_group_change(now)
        cur_bg = v.get("bot_group")
        cur_fb = bool(v.get("bot_fallback"))
        if cur_bg is None:
            win = True
        elif fallback:
            # no-face start never overrides a real bot decision
            win = False
        elif cur_fb:
            # first real decision after no-face start always wins
            win = True
        elif src in ("suggest", "unknown"):
            # unknown/suggest must NEVER downgrade a known match already in this visit
            win = cur_bg == "tidak_dikenal"
        else:  # src == "match"
            # a known match always overrides unknown/suggest; otherwise keep PRIORITY among known
            win = cur_bg in ("tidak_dikenal",) or PRIORITY.index(group) >= PRIORITY.index(cur_bg)
        if not win:
            return []
        if cur_bg == group and cur_fb == bool(fallback) and v.get("bot_name") == name:
            return []
        v["bot_group"] = group
        v["bot_name"] = name
        v["bot_src"] = src
        v["bot_fallback"] = bool(fallback)
        if v["group"] == group:
            return []
        v["group"] = group
        if src == "match" and group in KNOWN_GROUPS:
            v["known"] = True
        actions = [f"group:{group}"]
        actions += self._apply_group_change(now)
        return actions

    def due_poll(self, now):
        v = self.visit
        if not v or not self.popup_active:
            return False
        return (now - v["last_poll"]) >= PERSIST_POLL

    def on_poll(self, now, person_present):
        v = self.visit
        if not v or not self.popup_active:
            return []
        v["last_poll"] = now
        if person_present:
            v["empty_polls"] = 0
            v["last_seen"] = now
            LAST["poll_hits"] += 1
            log_event({"type": "poll", "visit": v["id"], "present": True})
            return ["poll_present"]
        v["empty_polls"] += 1
        log_event({"type": "poll", "visit": v["id"], "present": False,
                   "empty": v["empty_polls"]})
        if v["empty_polls"] >= PERSIST_EMPTY_STOP:
            cancel_popup()
            self.popup_active = False
            acts = ["popup_cancel"]
            if v.get("alert"):
                v["alert"] = False
                acts.append("alert_end")
            # do NOT close the visit here: unknown visits close after 3 min quiet,
            # known visits after 10 min quiet (tracker.tick)
            return acts
        return ["poll_empty"]

    def tick(self, now):
        v = self.visit
        if v and (now - v["start"]) >= MAX_VISIT_SECONDS:
            if self.popup_active:
                cancel_popup()
                self.popup_active = False
            self.close_visit(now, "max_age")
            return ["visit_max_age"]
        if v and (now - v["last_seen"]) > visit_timeout(v):
            if self.popup_active:
                cancel_popup()
                self.popup_active = False
            self.close_visit(now, "still_timeout")
            return ["visit_timeout"]
        return []


class MotionNoPersonLogger:
    """Emit motion_no_person only on transition from person to no-person."""

    def __init__(self):
        self._no_person_logged = False

    def on_person(self):
        self._no_person_logged = False

    def on_visit_end(self):
        self._no_person_logged = False

    def on_no_person(self, ratio, yolo_s, n_persons):
        if self._no_person_logged:
            return False
        self._no_person_logged = True
        log_event({"type": "motion_no_person", "ratio": round(ratio, 4),
                   "yolo_s": round(yolo_s, 3), "n_persons": n_persons})
        return True


def open_capture(url):
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
    try:
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    except Exception:
        pass
    return cap


def main():
    with open(SETTINGS) as f:
        url = json.load(f)["rtsp_sub"]
    print(f"[{now_iso()}] motion.py start roi={ROI} crop={CROP} default_group={DEFAULT_GROUP}", flush=True)
    start_poster_server()
    threading.Thread(target=tv_watch, daemon=True).start()
    bg = None
    cand_streak = 0
    last_snap = 0.0
    live_last = 0.0
    guard_prev = False
    _roi_stat = [0.0]
    last_metric = 0.0
    last_proc = 0.0
    mw = None
    metric_fh = open(os.path.join(LOG_DIR, "metrics.csv"), "a", newline="")
    psutil.cpu_percent(interval=None)
    tracker = VisitTracker()
    no_person_log = MotionNoPersonLogger()
    cap = None

    while not STOP:
        if cap is None or not cap.isOpened():
            try:
                cap = open_capture(url)
                ok, _ = cap.read()
                log_event({"type": "capture_open", "ok": bool(ok)})
            except Exception as e:
                log_event({"type": "capture_error", "err": repr(e)[:200]})
                time.sleep(3)
                continue
        ok, frame = cap.read()
        if not ok or frame is None:
            log_event({"type": "capture_lost"})
            try:
                cap.release()
            except Exception:
                pass
            cap = None
            time.sleep(2)
            continue
        now = time.time()

        if now - _POSTER["ts"] >= 0.2:
            try:
                okp, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
                if okp:
                    _POSTER["jpg"] = buf.tobytes()
                    _POSTER["ts"] = now
            except Exception:
                pass

        # --- Phase 2B camera guard: pause automation while camera is moved via dashboard ---
        guard_now = camera_guard_active()
        if guard_now != guard_prev:
            log_event({"type": "camera_guard", "active": guard_now})
            if guard_now and tracker.popup_active:
                try:
                    cancel_popup()
                except Exception:
                    pass
                tracker.popup_active = False
            guard_prev = guard_now
        if guard_now:
            if now - last_proc < POLL:
                continue
            last_proc = now
            continue

        # --- live overlay mode: dashboard keeps /live pinged while Overview open ---
        if now < LIVE_UNTIL and (now - live_last) >= LIVE_YOLO_GAP:
            live_last = now
            try:
                lpersons, ldt = yolo_persons(frame)
                write_live_boxes(lpersons, ldt)
            except Exception:
                pass

        if now - last_proc < POLL:
            continue
        last_proc = now
        LAST["frames"] += 1
        # --- Phase 2C: live ROI reload (dashboard ROI editor) ---
        try:
            rs = os.stat(ROI_FILE).st_mtime
            if rs != _roi_stat[0]:
                _roi_stat[0] = rs
                new_roi = load_roi(ROI_DEFAULT)
                if new_roi != ROI:
                    ROI[:] = new_roi
                    log_event({"type": "roi_update", "roi": ROI})
        except Exception:
            pass
        try:
            # --- tick: close visits that went quiet ------------------
            if tracker.tick(now):
                no_person_log.on_visit_end()

            # --- group from bot (face recognition result for this visit) --------
            if GROUP_FROM_BOT:
                gs = read_group_state()
                if gs and tracker.visit and int(gs.get("visit") or 0) == tracker.visit["id"]:
                    g_group = gs.get("group")
                    g_name = gs.get("name")
                    g_raw_src = gs.get("src")
                    g_src = g_raw_src or "match"
                    g_fallback = bool(gs.get("fallback"))
                    acts = tracker.set_bot_group(now, g_group, g_name, g_src, g_fallback)
                    if acts:
                        tracker.log_group_update(g_group, g_name, g_src, g_fallback, acts, log_src=g_raw_src)

            # --- persistent popup presence polling ------------------
            if tracker.due_poll(now):
                persons, dt = yolo_persons(frame)
                present = any(p["in_roi"] >= ROI_OVERLAP_MIN for p in persons)
                tracker.on_poll(now, present)

            # --- stage 1: cheap motion gate -------------------------
            cur = roi_crop_gray(frame)
            if bg is None:
                bg = cur
            else:
                mshift = float(cur.mean() - bg.mean())
                if abs(mshift) > MAX_MEAN_SHIFT:
                    bg = cur
                    cand_streak = 0
                    log_event({"type": "light_change", "shift": round(mshift, 1)})
                else:
                    diff = np.abs(cur - bg) > DIFF_THRESH
                    ratio = float(diff.mean())
                    bg = bg * 0.95 + cur * 0.05
                    cand = ratio >= MIN_RATIO
                    cand_streak = cand_streak + 1 if cand else 0
                    if cand_streak >= DEBOUNCE_FRAMES:
                        LAST["motion_hits"] += 1
                        persons, dt = yolo_persons(frame)
                        write_live_boxes(persons, dt)
                        hits = [p for p in persons if p["in_roi"] >= ROI_OVERLAP_MIN]
                        if hits:
                            no_person_log.on_person()
                            LAST["persons"] += 1
                            st = tv_state()
                            can_show = popup_can_show(st)
                            actions, vid = tracker.on_detection(now, DEFAULT_GROUP, can_show)
                            snap = None
                            if time.time() - last_snap >= SNAPSHOT_MIN_INTERVAL:
                                snap = save_snapshot(frame, hits)
                                last_snap = time.time()
                            log_event({"type": "person", "visit": vid,
                                       "group": tracker.visit["group"] if tracker.visit else None,
                                       "ratio": round(ratio, 4), "yolo_s": round(dt, 3),
                                       "hits": hits, "tv": LAST["tv"], "actions": actions, "snap": snap})
                        else:
                            no_person_log.on_no_person(ratio, dt, len(persons))
        except Exception as e:
            log_event({"type": "error", "err": repr(e)[:300]})

        if time.time() - last_metric >= METRICS_EVERY:
            last_metric = time.time()
            try:
                row = metrics_row()
                if mw is None:
                    mw = csv.DictWriter(metric_fh, fieldnames=list(row.keys()))
                    if metric_fh.tell() == 0:
                        mw.writeheader()
                mw.writerow(row)
                metric_fh.flush()
            except Exception:
                mw = None


if __name__ == "__main__":
    main()
