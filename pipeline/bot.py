#!/usr/bin/env python3
"""CCTV Camera -> Telegram (bot @example_cctv_bot), all local on cctv-host.

In : /opt/cctv/cctv-motion/logs/events.jsonl  (type=person, one line per detection)
     -> first "person" line of a new visit starts a capture window (<=10 s, <=4 frames)
     -> go2rtc main-stream snapshot (2304x1296), SCRFD finds faces, quality score picks
        the best frame (size / frontal / sharpness), ArcFace embeds it
     -> cosine match against SQLite gallery (persons + faces)
Out: Telegram sendPhoto  (known -> "✅ Dikenal ..." / unknown -> "❓ ... reply: Nama, kategori"
     / no usable face -> "👤 ... wajah tidak terlihat jelas")
In : Telegram long-poll getUpdates (no public ingress needed) -> reply to an unknown
     message with "Nama, kategori" -> /enroll face into gallery -> confirmation reply.

Config: TELEGRAM_BOT_TOKEN env (systemd EnvironmentFile, 0600).
DB    : data/gallery.sqlite ; captures: data/captures/YYYY-MM-DD/ ; retention 7 days.
"""
from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import sys
import threading
import time
import traceback
from collections import deque
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np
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
BASE = _SITE_PATHS.get("bot_base") or "/opt/cctv/cctv-bot"
sys.path.insert(0, BASE)
from face import FaceEngine, match, match_ranked  # noqa: E402

# ---- configuration (Phase 2D: site profile, env > site.json > defaults) ----
MOTION_BASE = _SITE_PATHS.get("motion_base") or "/opt/cctv/cctv-motion"
MOTION_EVENTS = os.path.join(MOTION_BASE, "logs", "events.jsonl")
GO2RTC_BASE = (_SITE_URLS.get("go2rtc") or "http://192.0.2.13:1984").rstrip("/")
SNAPSHOT_URL = f"{GO2RTC_BASE}/api/frame.jpeg?src=camera_main"
CHAT_ID = int((SITE.get("telegram") or {}).get("chat_id") or 0)
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
API = "https://api.telegram.org/bot" + BOT_TOKEN

MODELS = os.path.join(BASE, "models")
DB_PATH = os.path.join(BASE, "data", "gallery.sqlite")
CAPTURE_DIR = os.path.join(BASE, "data", "captures")
LOG_DIR = os.path.join(BASE, "logs")
os.makedirs(CAPTURE_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

CATEGORIES = ("keluarga", "teman", "service", "pengawasan", "diabaikan")
MATCH_THRESHOLD = 0.50
MATCH_LOW_THRESHOLD = 0.42     # relax when the margin over the runner-up person is clear
MATCH_MARGIN = 0.12
KNOWN_SIM = 0.50               # "Dikenal: X" zone (sim >= 0.50 and margin >= KNOWN_MARGIN)
KNOWN_MARGIN = 0.12            # auto-template stays stricter (AUTO_LEARN_SIM 0.65 + 0.15)
CAPTURE_MAX_FRAMES = 20         # frames evaluated per capture window
CAPTURE_MAX_SECONDS = 6.0       # ring-buffer watch time after the trigger (frames are instant)
BURST_DEADLINE = 13.0           # fallback RTSP open (~4 s) + burst
FRAME_MIN_INTERVAL = 0.30       # s between analysed fallback burst frames
try:
    from urllib.parse import urlparse as _urlparse
    _g2_host = _urlparse(GO2RTC_BASE).hostname or "192.0.2.13"
except Exception:
    _g2_host = "192.0.2.13"
GO2RTC_MAIN_URL = os.environ.get("CCTV_GO2RTC_MAIN_URL") or f"rtsp://{_g2_host}:8556/camera_main"
RING_SPACING = 0.40             # s between live-ring frames (~2.5 fps)
RING_MAX = 14                   # frames kept in the ring (~5.6 s)
LIVE_RETRY_S = 3.0
RETENTION_DAYS = 7
# --- capture mode: "presence" (dynamic scan) or "window" (old timed-window flow) --------
CAPTURE_MODE = (os.environ.get("CCTV_CAPTURE_MODE", "presence") or "presence").strip().lower()
# presence-scanning (no timed windows/cooldowns): scan ring frames while a visit is present
PRESENCE_LINGER = 120.0        # s after the last motion person line the visit counts as present
PRESENCE_MAX_EVENTS = 16       # base cap of emitted captures per visit
PRESENCE_POST_CAP_MAX = 8      # extra emits per post-cap window (new faces / cooldown)
PRESENCE_CAP_WINDOW = 300.0    # s per post-cap window
PRESENCE_DISTINCT_SIM = 0.60   # cosine >= = same face (not a new person)
PRESENCE_CAP_SAME_WAIT = 180.0 # s same face wait before emitting again after cap
PRESENCE_SCAN_SIDE = 640       # detection input max_side per frame (~26 ms on the i3)
PRESENCE_DET_CONF = 0.5
PRESENCE_SLOW_AFTER = 30.0     # s without any usable face -> slow the scan rate
PRESENCE_SLOW_GAP = 0.7        # s between scanned frames while slowed down
PRESENCE_STATS_INTERVAL = 30.0 # s between diagnostic presence_scan_stats log rows
PRESENCE_MIN_FACE_PX = 40.0    # matches face.MIN_FACE_PX_MAIN for diagnostic classification
PRESENCE_EMIT_HOLD = 1.0       # s to hold a usable track and pick the clearest frame before emitting
PRESENCE_REEMIT_MIN = 3.0      # s: min gap before an already-emitted track may emit again (clearly better face)
TRACK_KEEP_SCORE = 0.60        # detection score below which a non-usable "face" (back of head) is ignored
SUGGEST_REPEAT = 300.0         # s: don't ask "Mirip X?" twice for the same X inside this window
PRESENCE_EXTEND = 30.0         # while faces are still detected, keep presence alive this long
PRESENCE_MAX_SESSION = 600.0   # hard cap of one presence session (s)
# Capture/episode rules. A motion "visit" is 10 min long, so a family passing, walking out and
# coming back stays in ONE visit. We therefore split the visit into episodes: a gap of EPISODE_GAP
# seconds without any person line starts a new episode (fresh capture + fresh notification), while
# repeat notifications inside the same visit are suppressed per identity for a few minutes.
EPISODE_GAP = 45.0             # s without a person line => new episode inside the same motion visit
EPISODE_MAX_WINDOWS = 3        # motion-triggered capture windows per episode
VISIT_MAX_WINDOWS = 16         # hard cap per motion visit (10 min)
RETRY_MIN_COOLDOWN = 8.0       # s between two capture windows (was 20; 19:35 turn-around = 10 s)
RETRY_CLOSE_PX_H = 95          # substream px_h of a hit meaning "person is close" -> capture now
RETRY_EVENT_INTERVAL = 60.0    # s; retry anyway while the episode still runs (no face / new person)
HUNT_MAX_WINDOWS = 6           # extra "face hunt" windows after a window that found no front face
HUNT_INTERVAL = 15.0           # s between hunt windows (ring window itself is cheap)
HUNT_DURATION = 90.0           # s to keep hunting after the last missed window
HUNT_MIN_PX = 60               # only hunt when the last motion hit was at least this tall (substream)
UNKNOWN_REPEAT = 120.0         # min s between unknown messages in one visit (unless score jumps)
UNKNOWN_SCORE_JUMP = 0.10      # unknown re-notify allowed early if face score improves >= this
UNKNOWN_BURST_MAX = 3          # max unknown notifications per burst window inside one visit
UNKNOWN_BURST_WINDOW = 300.0   # s: rolling window for UNKNOWN_BURST_MAX
KNOWN_REPEAT = 300.0           # don't repeat the same known person's message within this many s
# --- multi-face / new arrival / retry (QA 30 Dec) -------------------------
MAX_FACES_PER_WINDOW = 5       # faces handled per frame and per window (owner chose 5)
TRACK_MERGE_SIM = 0.45         # cosine: merge two spatial tracks of the same person
TRACK_MAX_GAP_S = 2.5          # s a track stays assignable without a new detection
TRACK_MAX_DIST = 0.10          # normalised frame units; gate scales with face height
SAME_FACE_SIM = 0.35           # cosine: same unknown face for repeat suppression
LOWQ_SHARP = 0.30              # low-quality unknown (helmet/blur) repeat guard
LOWQ_CONF = 0.58
LOWQ_PX = 50.0
LOWQ_REPEAT = 120.0            # s; unknown->unknown in the same visit with a low-q face = silent
# --- confirmation zones + auto-template (owner approved 30 Dec) -----------
AUTO_LEARN_SIM = 0.65          # >= this + margin -> confident known (announce + auto template)
AUTO_LEARN_MARGIN = 0.15
SUGGEST_LOW = 0.40             # 0.40..0.65 -> ask owner "Mirip X, apakah benar?" (reply iya/bukan)
SUGGEST_MARGIN = 0.10
AUTO_TEMPLATE_MAX = 25         # max templates (faces rows) per person
# when full: a new template replaces the LOWEST-scoring one if its score is higher
# (otherwise it is skipped / reported as max_templates in the Telegram reply)
TEMPLATE_DEDUPE_SIM = 0.92     # skip template already ~identical to an existing one


def _quality_num(raw):
    """Face template quality as float (supports legacy JSON-string rows)."""
    if raw is None:
        return 0.0
    try:
        return float(raw)
    except Exception:
        try:
            return float(json.loads(raw).get("score") or 0)
        except Exception:
            return 0.0
AUTOQ_FRONTAL = 0.60           # quality gate for auto-added templates
AUTOQ_SHARP = 0.50
# --- strangers: persistent unknown vectors (tamu-NN) ----------------------
STRANGER_SIM = 0.50            # cosine to merge into an existing tamu cluster
STRANGER_MIN_FRONTAL = 0.50
STRANGER_MIN_SHARP = 0.50
STRANGER_MIN_CONF = 0.65
STRANGER_MIN_PX = 60.0
STRANGER_RETENTION_DAYS = 30   # unnamed tamu not seen for this long are pruned
STRANGER_NOTIFY_REPEAT_H = 12  # same tamu: notify at most once per this many hours
MINI_GAP = 8.0                 # s quiet beat inside an episode => likely a NEW arrival (A then B)
MIN_WINDOW_GAP = 5.0           # min s between two capture windows (queue guard)
TG_MAX_ATTEMPTS = 30           # Telegram send retries (~3.7 h with the backoff below)
TG_BACKOFF = (15, 15, 30, 60, 120, 300, 600)
# search crop on the main frame (same region motion.py feeds to YOLO)
SEARCH_CROP = (0.45, 0.15, 1.00, 0.60)
CAMERA_LABEL = "kamera garasi"
try:
    _tz_off = float(_SITE_META.get("utc_offset_hours", 7))
except Exception:
    _tz_off = 7.0
TZ = timezone(timedelta(hours=_tz_off))

# ---- Phase 2A: settings store overrides (fallback = constants above) ----
try:
    import sys as _sys
    if "/opt/cctv/cctv-settings" not in _sys.path:
        _sys.path.insert(0, "/opt/cctv/cctv-settings")
    from settings_loader import load_settings as _load_settings
    _S = _load_settings()
    KNOWN_SIM = float(_S["KNOWN_SIM"])
    KNOWN_MARGIN = float(_S["KNOWN_MARGIN"])
    AUTO_LEARN_SIM = float(_S["AUTO_LEARN_SIM"])
    AUTO_LEARN_MARGIN = float(_S["AUTO_LEARN_MARGIN"])
    SUGGEST_LOW = float(_S["SUGGEST_LOW"])
    SUGGEST_MARGIN = float(_S["SUGGEST_MARGIN"])
    AUTO_TEMPLATE_MAX = int(_S["AUTO_TEMPLATE_MAX"])
    UNKNOWN_REPEAT = float(_S["UNKNOWN_REPEAT"])
    UNKNOWN_SCORE_JUMP = float(_S["UNKNOWN_SCORE_JUMP"])
    KNOWN_REPEAT = float(_S["KNOWN_REPEAT"])
    SUGGEST_REPEAT = float(_S["SUGGEST_REPEAT"])
    MAX_FACES_PER_WINDOW = int(_S["MAX_FACES_PER_WINDOW"])
except Exception:
    pass

STOP = False
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS",
                      "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay")


def _stop(*_):
    global STOP
    STOP = True


signal.signal(signal.SIGTERM, _stop)
signal.signal(signal.SIGINT, _stop)

S = requests.Session()
DELIVER_LOCK = threading.Lock()


GROUP_STATE_FILE = os.path.join(MOTION_BASE, "state", "visit_group.json")


def _emb_cos(a, b):
    try:
        a = np.asarray(a, dtype=np.float32).ravel()
        b = np.asarray(b, dtype=np.float32).ravel()
        na = float(np.linalg.norm(a)); nb = float(np.linalg.norm(b))
        if na == 0.0 or nb == 0.0:
            return 0.0
        return float(np.dot(a, b) / (na * nb))
    except Exception:
        return 0.0


_GROUP_KNOWN = {}
_GROUP_LOCK = threading.Lock()


def forget_visit_group(visit):
    """Drop sticky known-group state for a finished visit."""
    try:
        with _GROUP_LOCK:
            _GROUP_KNOWN.pop(int(visit), None)
    except Exception:
        pass


def publish_visit_group(visit, group, name=None, src="match", fallback=False):
    """Tell motion.py the group for this visit (TV popup): atomic JSON write.

    Sticky per visit: a known identity (match / enrolled, or a match already
    written to the state file by the dashboard) must not be downgraded to
    tidak_dikenal by later suggest/unknown/noface_start writes, and it is kept
    on disk so motion (which polls every ~8s) cannot miss it.

    Admin downgrade reset: if the on-disk record for this visit is the
    dashboard delete marker (src="match" and group="tidak_dikenal"), sticky
    known state is cleared via forget_visit_group() and subsequent
    suggest/unknown/noface_start writes stay downgraded until a new match.
    """
    try:
        v = int(visit)
        cur = None
        try:
            with open(GROUP_STATE_FILE) as f:
                cur = json.load(f)
        except Exception:
            cur = None
        same_disk = cur is not None and int(cur.get("visit") or 0) == v
        disk_downgrade = (same_disk and cur.get("src") == "match"
                          and cur.get("group") == "tidak_dikenal")
        if disk_downgrade or (src == "match" and group == "tidak_dikenal"):
            forget_visit_group(v)
        with _GROUP_LOCK:
            known = None if disk_downgrade else _GROUP_KNOWN.get(v)
            if (not disk_downgrade and known is None and same_disk
                    and cur.get("src") == "match"
                    and cur.get("group") and cur.get("group") != "tidak_dikenal"):
                known = {"group": cur.get("group"), "name": cur.get("name")}
                _GROUP_KNOWN[v] = known
            if src == "match" and group and group != "tidak_dikenal":
                known = {"group": group, "name": name}
                _GROUP_KNOWN[v] = known
            elif src == "match" and group == "tidak_dikenal":
                _GROUP_KNOWN.pop(v, None)
                known = None
                name = None
                fallback = False
            elif disk_downgrade and src in ("suggest", "unknown", "noface_start"):
                group = "tidak_dikenal"
                name = None
                src = "match"
                fallback = False
            elif known is not None and src in ("suggest", "unknown", "noface_start"):
                group = known["group"]
                name = known["name"]
                src = "match"
                fallback = False
            if len(_GROUP_KNOWN) > 200:
                for k in list(_GROUP_KNOWN)[:50]:
                    if k != v:
                        _GROUP_KNOWN.pop(k, None)
        os.makedirs(os.path.dirname(GROUP_STATE_FILE), exist_ok=True)
        data = {"visit": v, "group": group, "name": name, "src": src,
                "fallback": bool(fallback), "ts": now_wib()}
        tmp = GROUP_STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, GROUP_STATE_FILE)
    except Exception as e:
        log({"type": "group_publish_err", "err": repr(e)[:160]})


def now_wib() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def wib_to_epoch(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp()
    except Exception:
        return 0.0


def log(event: dict):
    event = {"ts": now_wib(), **event}
    line = json.dumps(event, ensure_ascii=False)
    try:
        with open(os.path.join(LOG_DIR, "service.jsonl"), "a") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


# ---- database ------------------------------------------------------------
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _events_has_column(conn: sqlite3.Connection, col: str) -> bool:
    """Return True if the `events` table currently has column `col`."""
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()]
        return col in cols
    except Exception:
        return False


def _update_tg_suppressed(conn: sqlite3.Connection, ev_id: int, reason: str | None) -> int:
    """Mark an event suppressed and record `tg_reason` when the column exists."""
    if _events_has_column(conn, "tg_reason"):
        cur = conn.execute(
            "UPDATE events SET tg_status='suppressed', tg_reason=? "
            "WHERE id=? AND tg_status='deciding'",
            (reason, ev_id),
        )
    else:
        cur = conn.execute(
            "UPDATE events SET tg_status='suppressed' "
            "WHERE id=? AND tg_status='deciding'",
            (ev_id,),
        )
    return cur.rowcount


def _update_tg_sent(conn: sqlite3.Connection, ev_id: int, message_id: int,
                    chat_id: int, sent_at: str) -> int:
    """Mark an event sent and clear `tg_reason` (NULL) when the column exists."""
    if _events_has_column(conn, "tg_reason"):
        cur = conn.execute(
            "UPDATE events SET tg_status='sent', tg_reason=NULL, tg_message_id=?, "
            "tg_chat_id=?, tg_sent_at=?, tg_attempts=tg_attempts+1 "
            "WHERE id=? AND tg_status='sending'",
            (message_id, chat_id, sent_at, ev_id),
        )
    else:
        cur = conn.execute(
            "UPDATE events SET tg_status='sent', tg_message_id=?, tg_chat_id=?, "
            "tg_sent_at=?, tg_attempts=tg_attempts+1 "
            "WHERE id=? AND tg_status='sending'",
            (message_id, chat_id, sent_at, ev_id),
        )
    return cur.rowcount


def _update_tg_failed(conn: sqlite3.Connection, ev_id: int) -> int:
    """Mark an event failed while keeping `tg_reason` NULL when the column exists."""
    if _events_has_column(conn, "tg_reason"):
        cur = conn.execute(
            "UPDATE events SET tg_status='failed', tg_reason=NULL WHERE id=?",
            (ev_id,),
        )
    else:
        cur = conn.execute("UPDATE events SET tg_status='failed' WHERE id=?", (ev_id,))
    return cur.rowcount


def dashboard_handled_event(ev_id):
    """Latest handling action recorded by the dashboard for this event (or None)."""
    try:
        with db() as conn:
            row = conn.execute(
                "SELECT actor, action, person_name, category, face_id, created_at, detail "
                "FROM event_actions WHERE event_id=? AND actor='dashboard' "
                "AND action IN ('confirm','reject','ignore','promote_stranger') "
                "ORDER BY id DESC LIMIT 1", (ev_id,)).fetchone()
        return dict(row) if row else None
    except Exception:
        return None


def log_event_action(conn, event_id, action, person_id=None, person_name=None,
                     category=None, face_id=None, detail=None, actor="telegram"):
    try:
        conn.execute(
            "INSERT INTO event_actions(event_id, actor, action, person_id, person_name, "
            "category, face_id, detail, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (event_id, actor, action, person_id, person_name, category, face_id,
             detail, now_wib()))
    except Exception:
        pass


def init_db():
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS persons (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE,
            category TEXT NOT NULL, created_at TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS faces (
            id INTEGER PRIMARY KEY, person_id INTEGER NOT NULL, embedding BLOB NOT NULL,
            quality REAL, event_id INTEGER, created_at TEXT);
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY, visit_id INTEGER, detected_at TEXT, captured_at TEXT,
            face_found INTEGER DEFAULT 0, quality TEXT, match_person_id INTEGER,
            match_name TEXT, match_category TEXT, match_sim REAL, other_sim REAL,
            embedding BLOB, capture_path TEXT, photo_path TEXT,
            tg_status TEXT DEFAULT 'pending', tg_attempts INTEGER DEFAULT 0,
            tg_message_id INTEGER, tg_chat_id INTEGER, tg_sent_at TEXT,
            enroll_status TEXT, enrolled_person_id INTEGER);
        CREATE TABLE IF NOT EXISTS event_actions (
            id INTEGER PRIMARY KEY, event_id INTEGER, actor TEXT NOT NULL, action TEXT NOT NULL,
            person_id INTEGER, person_name TEXT, category TEXT, face_id INTEGER,
            detail TEXT, created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_event_actions_event ON event_actions(event_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_event_actions_person ON event_actions(person_id, created_at);
        """)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()]
        if "attempt" not in cols:
            conn.execute("ALTER TABLE events ADD COLUMN attempt INTEGER DEFAULT 1")
        if "tg_last_try" not in cols:
            conn.execute("ALTER TABLE events ADD COLUMN tg_last_try TEXT")
        for newcol in ("suggest_person_id INTEGER", "suggest_name TEXT", "suggest_sim REAL",
                       "stranger_id INTEGER", "stranger_hits INTEGER", "confirm_status TEXT"):
            if newcol.split()[0] not in cols:
                conn.execute("ALTER TABLE events ADD COLUMN " + newcol)
        conn.execute("""CREATE TABLE IF NOT EXISTS strangers (
            id INTEGER PRIMARY KEY, embedding BLOB NOT NULL, quality TEXT,
            first_seen TEXT, last_seen TEXT, hits INTEGER DEFAULT 1,
            event_id INTEGER, person_id INTEGER, last_notified TEXT)""")
        # a crash mid-send can leave a row in 'sending'; reset so the retry loop picks it up
        conn.execute("UPDATE events SET tg_status='pending' WHERE tg_status='sending'")
        # never-decided rows (crash between insert and notify decision) must not be sent later
        conn.execute("UPDATE events SET tg_status='suppressed' WHERE tg_status='deciding'")


def meta_get(conn, key, default=None):
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def meta_set(conn, key, value):
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def load_gallery():
    with db() as conn:
        rows = conn.execute(
            "SELECT f.id, p.id, p.name, p.category, f.embedding "
            "FROM faces f JOIN persons p ON p.id=f.person_id").fetchall()
    return [(r[0], r[1], r[2], r[3], np.frombuffer(r[4], dtype=np.float32)) for r in rows]


# ---- capture helpers -----------------------------------------------------
def fetch_snapshot():
    try:
        r = S.get(SNAPSHOT_URL, timeout=(5, 15))
        if r.status_code == 200 and len(r.content) > 5000:
            frame = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
            if frame is not None and frame.size:
                return frame
        log({"type": "snapshot_bad", "status": r.status_code, "bytes": len(r.content)})
    except Exception as e:
        log({"type": "snapshot_err", "err": repr(e)[:200]})
    return None


def save_jpg(path, img, quality=85):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cv2.imwrite(path, img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return path


def face_photo(frame, box):
    """Square-ish crop around the face (head + shoulders), max side 640."""
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = box
    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    side = max(max(x2 - x1, y2 - y1) * 3.2, 220.0)
    xa, ya = int(max(0, cx - side / 2)), int(max(0, cy - side / 2))
    xb, yb = int(min(w, cx + side / 2)), int(min(h, cy + side / 2))
    crop = frame[ya:yb, xa:xb]
    if crop.size == 0:
        return cv2.resize(frame, (640, int(640 * h / w)))
    ch, cw = crop.shape[:2]
    s = 640.0 / max(ch, cw)
    return cv2.resize(crop, (max(1, int(cw * s)), max(1, int(ch * s))), interpolation=cv2.INTER_AREA)


def person_photo(frame, box_norm):
    """Crop around a YOLO box (normalised to the frame), with margin."""
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = box_norm[0] * w, box_norm[1] * h, box_norm[2] * w, box_norm[3] * h
    bw, bh = max(x2 - x1, 40), max(y2 - y1, 40)
    pad = max(bw, bh) * 0.8
    xa, ya = int(max(0, x1 - pad)), int(max(0, y1 - pad))
    xb, yb = int(min(w, x2 + pad)), int(min(h, y2 + pad))
    crop = frame[ya:yb, xa:xb]
    ch, cw = crop.shape[:2]
    s = min(1.0, 640.0 / max(ch, cw))
    return cv2.resize(crop, (max(1, int(cw * s)), max(1, int(ch * s))), interpolation=cv2.INTER_AREA)


# ---- Telegram ------------------------------------------------------------
def tg_send_photo(photo_bgr, caption):
    """Send a JPEG photo. Returns message_id or raises RuntimeError."""
    ok, buf = cv2.imencode(".jpg", photo_bgr, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok:
        raise RuntimeError("jpeg encode failed")
    r = S.post(API + "/sendPhoto",
               data={"chat_id": CHAT_ID, "caption": caption[:1024]},
               files={"photo": ("capture.jpg", buf.tobytes(), "image/jpeg")},
               timeout=(10, 60))
    j = r.json()
    if not j.get("ok"):
        raise RuntimeError(f"telegram sendPhoto: {j.get('description')} ({j.get('error_code')})")
    return int(j["result"]["message_id"])


def tg_send_message(text, reply_to=None):
    payload = {"chat_id": CHAT_ID, "text": text[:4096]}
    if reply_to:
        payload["reply_to_message_id"] = reply_to
        payload["allow_sending_without_reply"] = True
    try:
        r = S.post(API + "/sendMessage", data=payload, timeout=(10, 40))
        return r.json().get("ok", False)
    except Exception as e:
        log({"type": "tg_message_err", "err": repr(e)[:200]})
        return False


def caption_for(ev: dict) -> str:
    t = datetime.fromisoformat(ev["detected_at"]).strftime("%H:%M") if ev.get("detected_at") else "--:--"
    if ev.get("face_found") and ev.get("match_name"):
        return (f"✅ Dikenal: {ev['match_name']} — {ev['match_category']}\n"
                f"{t} WIB · {CAMERA_LABEL} · match {ev.get('match_sim') or 0:.2f}")
    if ev.get("face_found") and ev.get("suggest_name"):
        return (f"❓ Mirip {ev['suggest_name']} (skor {ev.get('suggest_sim') or 0:.2f}) — "
                f"apakah benar {ev['suggest_name']}?\n"
                f"{t} WIB · {CAMERA_LABEL}\n"
                f"Reply: iya · atau: bukan, Nama, kategori")
    if ev.get("face_found"):
        extra = ""
        if ev.get("stranger_id"):
            extra = f" · tamu-{int(ev['stranger_id']):02d}"
            if int(ev.get("stranger_hits") or 1) > 1:
                extra += f" (ke-{int(ev['stranger_hits'])})"
        return (f"❓ Orang tidak dikenal{extra}\n{t} WIB · {CAMERA_LABEL}\n"
                f"Reply pesan ini: Nama, kategori\n"
                f"Kategori: {' | '.join(CATEGORIES)}")
    return (f"👤 Orang terdeteksi — wajah tidak terlihat jelas\n{t} WIB · {CAMERA_LABEL}\n"
            f"(tidak bisa didaftarkan dari capture ini)")


def deliver_event(ev_id):
    """Send the notification for an event (or retry it). Safe to call repeatedly.

    The status transition pending -> sending is claimed atomically so the worker and the
    maintenance retry loop can never deliver the same event twice.
    """
    with DELIVER_LOCK:
        with db() as conn:
            cur = conn.execute("UPDATE events SET tg_status='sending' "
                               "WHERE id=? AND tg_status='pending'", (ev_id,))
            if cur.rowcount != 1:
                return False
            ev = conn.execute("SELECT * FROM events WHERE id=?", (ev_id,)).fetchone()
        photo_path = ev["photo_path"]
        if not photo_path or not os.path.exists(photo_path):
            log({"type": "deliver_missing_photo", "event": ev_id})
            with db() as conn:
                _update_tg_failed(conn, ev_id)
            return False
        photo = cv2.imread(photo_path)
        caption = caption_for(dict(ev))
        try:
            mid = tg_send_photo(photo, caption)
            with db() as conn:
                _update_tg_sent(conn, ev_id, mid, CHAT_ID, now_wib())
            log({"type": "tg_sent", "event": ev_id, "message_id": mid,
                 "known": bool(ev["match_name"]), "face": bool(ev["face_found"])})
            return True
        except Exception as e:
            with db() as conn:
                conn.execute("UPDATE events SET tg_attempts=tg_attempts+1, tg_last_try=?, "
                             "tg_status=CASE WHEN tg_attempts+1>=? THEN 'failed' ELSE 'pending' END "
                             "WHERE id=? AND tg_status='sending'", (now_wib(), TG_MAX_ATTEMPTS, ev_id))
            log({"type": "tg_send_err", "event": ev_id, "err": str(e)[:200]})
            return False


# ---- capture + recognition worker ---------------------------------------
class LiveReader(threading.Thread):
    """Keeps the main stream warm: a persistent RTSP 101 decode with a small JPEG ring buffer
    (~2.5 fps, ~5.6 s). Measured on the i3: ~32% of one core. This removes the 4-5 s RTSP-open
    latency that made every capture window arrive after the person had already left."""

    def __init__(self, url):
        super().__init__(daemon=True)
        self.url = url
        self.ring = deque(maxlen=RING_MAX)
        self.lock = threading.Lock()
        self.last_ts = 0.0
        self.frames = 0

    def run(self):
        while not STOP:
            cap = None
            try:
                cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
                try:
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                except Exception:
                    pass
                last = 0.0
                log({"type": "live_open", "url": self.url.split("@")[-1]})
                while not STOP:
                    if not cap.grab():
                        log({"type": "live_read_fail"})
                        break
                    now = time.time()
                    if now - last < RING_SPACING:
                        continue
                    ok, f = cap.retrieve()
                    if not ok or f is None:
                        continue
                    last = now
                    ok2, buf = cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    if not ok2:
                        continue
                    with self.lock:
                        self.ring.append((now, buf.tobytes()))
                        self.last_ts = now
                        self.frames += 1
            except Exception as e:
                log({"type": "live_err", "err": repr(e)[:200]})
            finally:
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
            time.sleep(LIVE_RETRY_S)

    def snapshot(self):
        with self.lock:
            return list(self.ring)

    def fresh(self, since_ts):
        with self.lock:
            return [(t, b) for (t, b) in self.ring if t > since_ts]


def classify_scan_reason(px_h: float | None, usable: bool,
                         min_face_px: float = PRESENCE_MIN_FACE_PX) -> str | None:
    """Classify a scanned presence frame into a diagnostic rejection reason.

    Returns None when the frame yielded a usable face, ``"too_small"`` when the
    largest detected face height is below ``min_face_px``, or ``"quality_low"``
    for faces meeting the size floor that still failed usability checks
    (frontal angle, sharpness, or detector confidence).
    """
    if usable:
        return None
    height = float(px_h or 0.0)
    if height < float(min_face_px):
        return "too_small"
    return "quality_low"


class PresenceScanMetrics:
    """Throttled per-visit diagnostic accumulator for ``presence_scanner``.

    Emits at most one compact ``presence_scan_stats`` log row every
    ``PRESENCE_STATS_INTERVAL`` seconds (default 30 s) while a visit is active,
    plus a final flush on session end if any frames or slow-gap skips occurred
    since the previous flush.

    Flush policy when ``usable > 0``: this accumulator *does* emit the window
    row when usable faces were seen, with the ``usable`` count populated
    alongside any rejection reasons observed in the same 30 s window. This
    keeps diagnostics consistent without adding per-frame log noise.

    This helper is strictly diagnostic and never affects capture thresholds,
    face detection, matching, or notifications.
    """

    REASON_KEYS = ("no_face", "too_small", "quality_low", "slow_gap")

    def __init__(self, visit, started_at: float,
                 interval: float = PRESENCE_STATS_INTERVAL,
                 log_fn=None):
        self.visit = visit
        self.interval = float(interval)
        self._log_fn = log_fn if log_fn is not None else log
        self.window_start = float(started_at)
        self._reset(self.window_start)

    def _reset(self, now: float) -> None:
        self.window_start = float(now)
        self.frames = 0
        self.usable = 0
        self.reasons = {k: 0 for k in self.REASON_KEYS}
        self.max_px_h = 0.0
        self.max_score = 0.0

    def has_activity(self) -> bool:
        return self.frames > 0 or self.reasons["slow_gap"] > 0

    def record_slow_gap(self) -> None:
        """Record a ring frame skipped due to ``PRESENCE_SLOW_GAP`` throttling.

        Skipped frames increment ``reasons["slow_gap"]`` without incrementing
        ``frames``, because ``frames`` counts frames actually scanned.
        """
        self.reasons["slow_gap"] += 1

    def record_frame(self, usable: bool = False, reason: str | None = None,
                     px_h: float | None = None, score: float | None = None) -> None:
        """Record the outcome of one scanned frame."""
        self.frames += 1
        if px_h is not None:
            h = float(px_h)
            if h > self.max_px_h:
                self.max_px_h = h
        if score is not None:
            s = float(score)
            if s > self.max_score:
                self.max_score = s
        if usable:
            self.usable += 1
        elif reason in self.reasons:
            self.reasons[reason] += 1
        elif reason is not None:
            self.reasons[reason] = self.reasons.get(reason, 0) + 1

    def snapshot(self, now: float) -> dict:
        """Build the compact ``presence_scan_stats`` payload for the window."""
        return {
            "type": "presence_scan_stats",
            "visit": self.visit,
            "window_s": round(max(0.0, float(now) - self.window_start), 1),
            "frames": self.frames,
            "usable": self.usable,
            "reasons": dict(self.reasons),
            "max_px_h": round(float(self.max_px_h), 1),
            "max_score": round(float(self.max_score), 4),
        }

    def maybe_flush(self, now: float, force: bool = False) -> dict | None:
        """Emit and reset the window if the interval elapsed (or ``force=True``).

        Returns the emitted payload dict, or ``None`` if throttled or empty.
        """
        now_f = float(now)
        elapsed = now_f - self.window_start
        if not force and elapsed < self.interval:
            return None
        if not self.has_activity():
            if not force:
                self.window_start = now_f
            return None
        payload = self.snapshot(now_f)
        self._log_fn(payload)
        self._reset(now_f)
        return payload


class Bot:
    def __init__(self):
        self.engine = FaceEngine(os.path.join(MODELS, "det_500m.onnx"),
                                 os.path.join(MODELS, "w600k_mbf.onnx"), threads=2)
        self.queue = deque()
        self.qlock = threading.Lock()
        self.visit_state = {}  # visit_id -> {attempts, has_face, last_queued}
        self.presence = {}     # visit_id -> {"until": ts, "last_line": ts, "first_line": ts}
        self.last_event_at = None
        self.last_poll_ok = 0.0
        self.dry_run = bool(int(os.environ.get("CCTV_DRY_RUN", "0") or "0"))
        self.reader = None
        self.main_url = None
        try:
            with open(os.path.join(MOTION_BASE, "settings.json")) as f:
                sub = json.load(f)["rtsp_sub"]
            if "/102" in sub:
                self.main_url = sub.replace("/102", "/101")
        except Exception as e:
            log({"type": "main_url_err", "err": repr(e)[:120]})

    @staticmethod
    def notify_decision(st, match_name, emb_bytes, now_ep, q=None, stranger=None,
                        suggest_person_id=None, suggest_name=None):
        """Per-identity and per-face repeat suppression inside one motion visit.
        - missing/empty embedding -> silent ("no_face")
        - known: same name within KNOWN_REPEAT -> silent ("known_repeat")
        - suggest: same suggested person within SUGGEST_REPEAT -> silent
          ("suggest_repeat") unless face score jumps >= UNKNOWN_SCORE_JUMP
        - unknown: compare embedding via _emb_cos against recent unknown/suggest
          entries within UNKNOWN_REPEAT:
          * low-quality unknown (sharp/conf/px below LOWQ_*) with any recent
            unknown/suggest within LOWQ_REPEAT -> silent ("unknown_lowq_repeat")
            unless face score jumps >= UNKNOWN_SCORE_JUMP
          * same face (cosine >= SAME_FACE_SIM) within UNKNOWN_REPEAT -> silent
            ("unknown_repeat_wait", or "unknown_lowq_repeat" if low-q) unless
            face score jumps >= UNKNOWN_SCORE_JUMP
          * different face (all cosines < SAME_FACE_SIM) -> allowed, subject to
            burst cap of UNKNOWN_BURST_MAX unknown notifications per rolling
            UNKNOWN_BURST_WINDOW ("unknown_burst_cap")
        - stranger: repeat cluster within STRANGER_NOTIFY_REPEAT_H -> silent
          ("stranger_repeat")
        """
        if not emb_bytes:
            return False, "no_face"
        emb = np.frombuffer(emb_bytes, dtype=np.float32)
        recent = st.get("recent") or []
        if match_name:
            for r in recent:
                if r.get("label") == match_name and now_ep - float(r.get("ts") or 0) < KNOWN_REPEAT:
                    return False, "known_repeat"
            return True, "known"
        cur_score = float(q.get("score")) if q and q.get("score") is not None else None
        # suggestion question ("Mirip X?") is a learning opportunity: send it even when the
        # unknown-repeat guard would silence this face, unless the same question was just asked
        # without a meaningful score improvement
        if suggest_person_id:
            same_sug = [
                r for r in recent
                if r.get("label") == f"suggest:{suggest_name}"
                and now_ep - float(r.get("ts") or 0) < SUGGEST_REPEAT
            ]
            if same_sug:
                last_sug = max(same_sug, key=lambda r: float(r.get("ts") or 0))
                last_score = last_sug.get("score")
                jump = (cur_score is not None and last_score is not None
                        and (cur_score - float(last_score)) >= UNKNOWN_SCORE_JUMP)
                if not jump:
                    return False, "suggest_repeat"
            return True, "suggest"
        unk = [r for r in recent
               if r.get("label") == "unknown" or str(r.get("label") or "").startswith("suggest:")]
        is_lowq = False
        if q:
            sharp = q.get("sharp")
            conf = q.get("conf")
            px_h = q.get("px_h")
            if ((sharp is not None and float(sharp) < LOWQ_SHARP)
                    or (conf is not None and float(conf) < LOWQ_CONF)
                    or (px_h is not None and float(px_h) < LOWQ_PX)):
                is_lowq = True
        if is_lowq:
            unk_lowq = [r for r in unk if now_ep - float(r.get("ts") or 0) < LOWQ_REPEAT]
            if unk_lowq:
                last_lq = max(unk_lowq, key=lambda r: float(r.get("ts") or 0))
                last_score = last_lq.get("score")
                jump = (cur_score is not None and last_score is not None
                        and (cur_score - float(last_score)) >= UNKNOWN_SCORE_JUMP)
                if not jump:
                    return False, "unknown_lowq_repeat"
        unk_recent = [r for r in unk if now_ep - float(r.get("ts") or 0) < UNKNOWN_REPEAT]
        same_face = []
        for r in unk_recent:
            remb_raw = r.get("emb")
            if not remb_raw:
                continue
            remb = np.frombuffer(remb_raw, dtype=np.float32)
            if _emb_cos(emb, remb) >= SAME_FACE_SIM:
                same_face.append(r)
        if same_face:
            last_same = max(same_face, key=lambda r: float(r.get("ts") or 0))
            last_score = last_same.get("score")
            jump = (cur_score is not None and last_score is not None
                    and (cur_score - float(last_score)) >= UNKNOWN_SCORE_JUMP)
            if not jump:
                return False, ("unknown_lowq_repeat" if is_lowq else "unknown_repeat_wait")
        unk_burst = [
            r for r in recent
            if r.get("label") == "unknown"
            and now_ep - float(r.get("ts") or 0) < UNKNOWN_BURST_WINDOW
        ]
        if len(unk_burst) >= UNKNOWN_BURST_MAX:
            return False, "unknown_burst_cap"
        if stranger and int(stranger.get("hits") or 1) > 1:
            ln = float(stranger.get("last_notified_epoch") or 0.0)
            if ln and (now_ep - ln) < STRANGER_NOTIFY_REPEAT_H * 3600:
                return False, "stranger_repeat"
        return True, "unknown"

    @staticmethod
    def record_notified(st, row, now_ep):
        recent = st.setdefault("recent", [])
        label = row["match_name"] or (f"suggest:{row['suggest_name']}"
                                      if row.get("suggest_name") else "unknown")
        q = row.get("quality")
        try:
            q = json.loads(q) if isinstance(q, str) else (q or {})
        except Exception:
            q = {}
        recent.append({"label": label, "ts": now_ep, "emb": row["embedding"] or b"",
                       "score": q.get("score")})
        keep = max(KNOWN_REPEAT, UNKNOWN_REPEAT, UNKNOWN_BURST_WINDOW, SUGGEST_REPEAT) * 2
        recent[:] = [r for r in recent if now_ep - float(r.get("ts") or 0) < keep][-20:]

    # -- presence mode (dynamic scanning) ---------------------------------
    def _state_from_db(self, visit):
        """Fresh visit_state with suppression `recent` rebuilt from persisted events."""
        with db() as conn:
            sent = conn.execute(
                "SELECT match_name, suggest_name, tg_sent_at, embedding, quality FROM events "
                "WHERE visit_id=? AND tg_status='sent' AND face_found=1 "
                "ORDER BY id DESC LIMIT 4", (visit,)).fetchall()
        recent = []
        for rr in reversed(sent):
            lab = rr["match_name"] or (f"suggest:{rr['suggest_name']}" if rr["suggest_name"] else "unknown")
            try:
                qq = json.loads(rr["quality"]) if rr["quality"] else {}
            except Exception:
                qq = {}
            recent.append({"label": lab, "ts": wib_to_epoch(rr["tg_sent_at"]),
                           "emb": bytes(rr["embedding"]) if rr["embedding"] else b"",
                           "score": qq.get("score")})
        return {"last_detect": 0.0, "last_window": 0.0, "attempts_episode": 0,
                "has_face_episode": False, "total_windows": 0, "last_max_px": 0.0,
                "hunt_until": 0.0, "hunt_next": 0.0, "hunt_count": 0, "recent": recent}

    def tail_presence(self):
        """Presence mode: tail motion `person` lines only to mark 'someone is around'
        (PRESENCE_LINGER). No windows/cooldowns are queued here - presence_scanner does the work."""
        path = MOTION_EVENTS
        pos = os.path.getsize(path) if os.path.exists(path) else 0
        inode = os.stat(path).st_ino if os.path.exists(path) else None
        log({"type": "tail_presence_start", "path": path, "offset": pos})
        while not STOP:
            try:
                if not os.path.exists(path):
                    time.sleep(1)
                    continue
                stt = os.stat(path)
                if inode is None or stt.st_ino != inode or stt.st_size < pos:
                    inode, pos = stt.st_ino, 0
                if stt.st_size == pos:
                    time.sleep(0.3)
                    continue
                with open(path, "rb") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
                for raw in chunk.splitlines():
                    if not raw.strip():
                        continue
                    try:
                        ev = json.loads(raw.decode("utf-8", "replace"))
                    except Exception:
                        continue
                    typ = ev.get("type")
                    visit = ev.get("visit")
                    if typ == "visit_end":
                        with self.qlock:
                            self.presence.pop(visit, None)
                            self.visit_state.pop(visit, None)
                        forget_visit_group(visit)
                        continue
                    if typ != "person" or visit is None:
                        continue
                    hits = ev.get("hits") or []
                    max_px = max([float(h.get("px_h") or 0) for h in hits] or [0.0])
                    now_ep = time.time()
                    with self.qlock:
                        p = self.presence.get(visit)
                        if p is None:
                            p = {"until": 0.0, "last_line": 0.0, "first_line": now_ep}
                            self.presence[visit] = p
                            log({"type": "presence_on", "visit": visit, "max_px_h": max_px})
                            publish_visit_group(visit, "tidak_dikenal", None,
                                                src="noface_start", fallback=True)
                        p["until"] = now_ep + PRESENCE_LINGER
                        p["last_line"] = now_ep
                        vs = self.visit_state.get(visit)
                        if vs is None:
                            vs = self._state_from_db(visit)
                            self.visit_state[visit] = vs
                        vs["last_detect"] = now_ep
                        vs["last_max_px"] = max_px
                        if len(self.presence) > 50:
                            old = sorted(self.presence,
                                         key=lambda k: self.presence[k]["last_line"])[:-20]
                            for k in old:
                                self.presence.pop(k, None)
            except Exception as e:
                log({"type": "tail_presence_err", "err": repr(e)[:200]})
                time.sleep(1)

    def presence_scanner(self):
        """Dynamic capture: while a visit is 'present', every new ring frame is scanned for faces.
        A track with a usable (front-facing) face is emitted immediately (1 event per track) -
        no timed windows/cooldowns, so a person turning toward the camera is caught on the next
        frame (~0.4 s). Scan rate drops to 1 frame / PRESENCE_SLOW_GAP after PRESENCE_SLOW_AFTER s
        without a usable face."""
        log({"type": "presence_scanner_start"})
        session = None
        seen_ts = time.time()
        while not STOP:
            try:
                now = time.time()
                with self.qlock:
                    act = [(v, p) for v, p in self.presence.items() if p.get("until", 0.0) > now]
                if not act:
                    if session is not None:
                        if session.get("stats") is not None:
                            session["stats"].maybe_flush(now, force=True)
                        log({"type": "presence_end", "visit": session["visit"],
                             "emitted": session["emitted"], "scanned": session["scanned"],
                             "seconds": round(now - session["started"], 1)})
                        session = None
                    time.sleep(0.15)
                    continue
                visit = max(act, key=lambda x: x[1]["until"])[0]
                if session is None or session["visit"] != visit:
                    if session is not None and session.get("stats") is not None:
                        session["stats"].maybe_flush(now, force=True)
                    session = {"visit": visit, "tracks": [], "next": 0, "emitted": 0,
                               "started": now, "last_usable": now, "last_proc_ts": 0.0,
                               "scanned": 0, "emitted_embs": [], "cap_logged": False,
                               "postcap_window_start": 0.0, "postcap_count": 0,
                               "last_emit_ts": 0.0,
                               "stats": PresenceScanMetrics(visit, started_at=now, log_fn=log)}
                    if self.reader is not None:
                        snaps = self.reader.snapshot()
                        seen_ts = snaps[-1][0] if snaps else now
                    else:
                        seen_ts = now
                    log({"type": "presence_start", "visit": visit})
                if self.reader is None:
                    time.sleep(0.3)
                    continue
                got = self.reader.fresh(seen_ts)
                if not got:
                    time.sleep(0.05)
                    continue
                for ts, buf in got:
                    seen_ts = ts
                    slow = (now - session["last_usable"]) > PRESENCE_SLOW_AFTER
                    if slow and (ts - session["last_proc_ts"]) < PRESENCE_SLOW_GAP:
                        if session.get("stats") is not None:
                            session["stats"].record_slow_gap()
                            session["stats"].maybe_flush(now)
                        continue
                    session["last_proc_ts"] = ts
                    img = cv2.imdecode(np.frombuffer(buf, np.uint8), cv2.IMREAD_COLOR)
                    if img is None:
                        continue
                    session["scanned"] += 1
                    self._presence_scan_frame(session, img, ts)
                    now = time.time()
                    if session.get("stats") is not None:
                        session["stats"].maybe_flush(now)
                    # dynamic presence: as long as faces/tracks are still detected, keep the
                    # session alive (a motion visit with a person standing still sends no lines)
                    if any(ts - t["seen"] <= 3.0 for t in session["tracks"]):
                        with self.qlock:
                            p = self.presence.get(visit)
                            if p is not None and p.get("until", 0.0) > now:
                                new_until = min(now + PRESENCE_EXTEND,
                                                session["started"] + PRESENCE_MAX_SESSION)
                                if new_until > p["until"]:
                                    p["until"] = new_until
            except Exception as e:
                log({"type": "presence_err", "err": repr(e)[:200],
                     "tb": traceback.format_exc()[-400:]})
                time.sleep(0.5)

    def _presence_scan_frame(self, session, frame, ts):
        h, w = frame.shape[:2]
        region = (int(SEARCH_CROP[0] * w), int(SEARCH_CROP[1] * h),
                  int(SEARCH_CROP[2] * w), int(SEARCH_CROP[3] * h))
        stats = session.get("stats")
        try:
            dets = self.engine.detect(frame, region=region, max_side=PRESENCE_SCAN_SIDE,
                                      conf=PRESENCE_DET_CONF)
        except Exception as e:
            log({"type": "det_err", "err": repr(e)[:200]})
            return
        if not dets:
            if stats is not None:
                stats.record_frame(usable=False, reason="no_face")
            return
        tracks = session["tracks"]
        frame_usable = False
        frame_saw_quality = False
        frame_max_px = 0.0
        frame_max_score = 0.0
        for d in dets[:MAX_FACES_PER_WINDOW]:
            emb, aligned = self.engine.embed_face(frame, d)
            if emb is None:
                px_h = float(d.get("px_h") or 0.0)
                if px_h > frame_max_px:
                    frame_max_px = px_h
                continue
            q = self.engine.quality(frame, d, aligned)
            frame_saw_quality = True
            q_px = float(q.get("px_h") or d.get("px_h") or 0.0)
            q_score = float(q.get("score") or 0.0)
            if q_px > frame_max_px:
                frame_max_px = q_px
            if q_score > frame_max_score:
                frame_max_score = q_score
            if q.get("usable"):
                frame_usable = True
            # a weak non-usable detection (back of head, blur, reflection) must not keep an
            # emitted track alive - otherwise it swallows the person turning back to the camera
            if (not q["usable"]) and float(d.get("score") or 0.0) < TRACK_KEEP_SCORE:
                continue
            box = d["box"]
            cx = (box[0] + box[2]) / 2.0 / w
            cy = (box[1] + box[3]) / 2.0 / h
            fh = (box[3] - box[1]) / float(h)
            track, best_dist = None, 1e9
            for t in tracks:
                if ts - t["seen"] > TRACK_MAX_GAP_S:
                    continue
                limit = max(TRACK_MAX_DIST, 1.6 * max(fh, t["fh"]))
                dx = abs(cx - t["cx"])
                dy = abs(cy - t["cy"])
                dist = (dx * dx + dy * dy) ** 0.5
                if dx <= limit and dy <= limit * 1.6 and dist < best_dist:
                    track, best_dist = t, dist
            if track is None:
                if len(tracks) >= MAX_FACES_PER_WINDOW:
                    continue
                track = {"id": session["next"], "cx": cx, "cy": cy, "fh": fh,
                         "best": None, "seen": ts, "emitted": False, "usable_since": None}
                session["next"] += 1
                tracks.append(track)
            track["cx"], track["cy"], track["fh"], track["seen"] = cx, cy, fh, ts
            if track["emitted"]:
                # allow ONE clear upgrade on the same track: e.g. first captured side view,
                # later turns to the camera (frontal jumps / score jumps a lot)
                last = track.get("emit_q") or {}
                better = (q["usable"]
                          and (ts - float(track.get("emitted_ts") or 0.0)) >= PRESENCE_REEMIT_MIN
                          and (float(q.get("frontal", 0.0)) >= max(0.50, float(last.get("frontal", 0.0)) + 0.12)
                               or float(q.get("score", 0.0)) >= float(last.get("score", 0.0)) + 0.10))
                if not better:
                    # diagnostic (throttled): a usable face on an already-emitted track that did
                    # not improve enough - tells us whether a rearm threshold needs tuning
                    if q["usable"] and ts - float(track.get("last_skip_log") or 0.0) >= 5.0:
                        track["last_skip_log"] = ts
                        log({"type": "presence_emit_skip", "visit": session["visit"],
                             "track": track["id"],
                             "frontal": round(float(q.get("frontal", 0.0)), 2),
                             "score": round(float(q.get("score", 0.0)), 2),
                             "old_frontal": round(float(last.get("frontal", 0.0)), 2),
                             "old_score": round(float(last.get("score", 0.0)), 2)})
                    continue
                log({"type": "presence_rearm", "visit": session["visit"], "track": track["id"],
                     "old_frontal": round(float(last.get("frontal", 0.0)), 2),
                     "new_frontal": round(float(q.get("frontal", 0.0)), 2),
                     "old_score": round(float(last.get("score", 0.0)), 2),
                     "new_score": round(float(q.get("score", 0.0)), 2)})
                track["emitted"] = False
                track["best"] = None
                track["usable_since"] = None
            cand = {"frame": frame, "det": d, "emb": emb, "q": q}
            cur = track["best"]
            if (cur is None or (q["usable"] and not cur["q"]["usable"]) or
                    (q["usable"] == cur["q"]["usable"] and q["score"] > cur["q"]["score"])):
                track["best"] = cand
                if cur is not None and not cur["q"]["usable"] and q["usable"]:
                    cand = cand  # first usable frame of this track
            if q["usable"] and track.get("usable_since") is None:
                track["usable_since"] = ts
        if stats is not None:
            if frame_usable:
                stats.record_frame(usable=True, px_h=frame_max_px, score=frame_max_score)
            elif not frame_saw_quality and frame_max_px <= 0.0:
                stats.record_frame(usable=False, reason="no_face")
            else:
                reason = classify_scan_reason(frame_max_px, usable=False,
                                              min_face_px=PRESENCE_MIN_FACE_PX)
                stats.record_frame(usable=False, reason=reason,
                                   px_h=frame_max_px, score=frame_max_score)
        for t in tracks:
            if t["emitted"] or not t["best"] or not t["best"]["q"]["usable"]:
                continue
            if session["emitted"] >= PRESENCE_MAX_EVENTS:
                if not session.get("cap_logged"):
                    session["cap_logged"] = True
                    log({"type": "presence_cap", "visit": session["visit"],
                         "cap": PRESENCE_MAX_EVENTS})
                if (ts - float(session.get("postcap_window_start") or 0.0)) >= PRESENCE_CAP_WINDOW:
                    session["postcap_window_start"] = ts
                    session["postcap_count"] = 0
                if int(session.get("postcap_count") or 0) >= PRESENCE_POST_CAP_MAX:
                    continue
                emb_new = t["best"]["emb"]
                distinct = all(
                    _emb_cos(emb_new, e) < PRESENCE_DISTINCT_SIM
                    for e in session.get("emitted_embs", []))
                if not distinct and (ts - float(session.get("last_emit_ts") or 0.0)) < PRESENCE_CAP_SAME_WAIT:
                    continue
                session["postcap_count"] = int(session.get("postcap_count") or 0) + 1
            # best-frame hold: wait PRESENCE_EMIT_HOLD so later (clearer) frames of the same
            # track can replace the first candidate; emit early only if the track disappears
            held = (t.get("usable_since") is not None
                    and (ts - t["usable_since"]) >= PRESENCE_EMIT_HOLD)
            gone = (ts - t["seen"]) > TRACK_MAX_GAP_S
            if not (held or gone):
                continue
            t["emitted"] = True
            t["emitted_ts"] = ts
            t["emit_q"] = dict(t["best"]["q"])
            session["emitted"] += 1
            session["last_usable"] = ts
            session["last_emit_ts"] = ts
            try:
                session.setdefault("emitted_embs", []).append(
                    np.asarray(t["best"]["emb"], dtype=np.float32).copy())
                if len(session["emitted_embs"]) > 64:
                    session["emitted_embs"] = session["emitted_embs"][-64:]
            except Exception:
                pass
            job = {"visit": session["visit"], "attempt": session["emitted"],
                   "detected_at": now_wib(), "hits": [], "snap": None,
                   "cand": t["best"], "capture": True}
            with self.qlock:
                self.queue.append(job)
            log({"type": "presence_capture", "visit": session["visit"],
                 "seq": session["emitted"], "px_h": t["best"]["q"]["px_h"],
                 "frontal": t["best"]["q"]["frontal"], "score": t["best"]["q"]["score"],
                 "track": t["id"], "lag_ms": int((time.time() - ts) * 1000)})
        session["tracks"] = [t for t in tracks if ts - t["seen"] <= TRACK_MAX_GAP_S]

    def process_capture(self, job):
        """Presence mode: persist + notify ONE usable face emitted by presence_scanner."""
        cand = job["cand"]
        visit = job["visit"]
        seq = int(job.get("attempt") or 1)
        day = datetime.now(TZ).strftime("%Y-%m-%d")
        stamp = datetime.now(TZ).strftime("%H%M%S")
        base = os.path.join(CAPTURE_DIR, day, f"{stamp}_v{visit}_p{seq}")
        now_ep = time.time()
        with self.qlock:
            st = self.visit_state.get(visit)
            if st is None:
                st = self._state_from_db(visit)
                self.visit_state[visit] = st
        row = self._face_row(job, seq, cand, base)
        ev_id = self._insert_event(row)
        q = cand["q"]
        if row["match_person_id"]:
            self._auto_add_template(ev_id, row, q)
        elif not row["suggest_person_id"]:
            st_info = self._stranger_touch(ev_id, row, q)
            if st_info:
                row["stranger_id"], row["stranger_hits"] = st_info["id"], st_info["hits"]
                row["_stranger"] = st_info
                with db() as conn:
                    conn.execute("UPDATE events SET stranger_id=?, stranger_hits=? WHERE id=?",
                                 (st_info["id"], st_info["hits"], ev_id))
        self.last_event_at = now_wib()
        log({"type": "event_saved", "event": ev_id, "visit": visit, "attempt": seq,
             "src": "presence", "face": True, "quality": q, "match": row["match_name"],
             "sim": row["match_sim"], "other_sim": row["other_sim"],
             "suggest": row.get("suggest_name"), "stranger": row.get("stranger_id")})
        if row.get("match_name"):
            publish_visit_group(visit, row.get("match_category") or "teman",
                                row.get("match_name"), src="match", fallback=False)
        elif row.get("suggest_name"):
            publish_visit_group(visit, "tidak_dikenal", None, src="suggest", fallback=False)
        else:
            publish_visit_group(visit, "tidak_dikenal", None, src="unknown", fallback=False)
        with self.qlock:
            send_ok, why = self.notify_decision(st, row["match_name"], row["embedding"],
                                                now_ep, q=q, stranger=row.get("_stranger"),
                                                suggest_person_id=row.get("suggest_person_id"),
                                                suggest_name=row.get("suggest_name"))
            if send_ok:
                self.record_notified(st, row, now_ep)
                if row.get("stranger_id"):
                    with db() as conn:
                        conn.execute("UPDATE strangers SET last_notified=? WHERE id=?",
                                     (now_wib(), row["stranger_id"]))
        if self.dry_run:
            log({"type": "dry_run_skip_tg", "event": ev_id})
            with db() as conn:
                conn.execute("UPDATE events SET tg_status='dryrun' WHERE id=?", (ev_id,))
            return
        if not send_ok:
            with db() as conn:
                _update_tg_suppressed(conn, ev_id, why)
            log({"type": "send_suppressed", "event": ev_id, "visit": visit,
                 "attempt": seq, "why": why})
            return
        with db() as conn:
            conn.execute("UPDATE events SET tg_status='pending' "
                         "WHERE id=? AND tg_status='deciding'", (ev_id,))
        deliver_event(ev_id)

    # -- tail events.jsonl ------------------------------------------------
    def tail_events(self):
        path = MOTION_EVENTS
        pos = os.path.getsize(path) if os.path.exists(path) else 0
        inode = os.stat(path).st_ino if os.path.exists(path) else None
        log({"type": "tail_start", "path": path, "offset": pos})
        while not STOP:
            try:
                if not os.path.exists(path):
                    time.sleep(1)
                    continue
                st = os.stat(path)
                if inode is None or st.st_ino != inode or st.st_size < pos:
                    inode, pos = st.st_ino, 0
                if st.st_size == pos:
                    time.sleep(0.5)
                    continue
                with open(path, "rb") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
                for raw in chunk.splitlines():
                    if not raw.strip():
                        continue
                    try:
                        ev = json.loads(raw.decode("utf-8", "replace"))
                    except Exception:
                        continue
                    if ev.get("type") == "visit_end":
                        with self.qlock:
                            self.visit_state.pop(ev.get("visit"), None)
                        continue
                    if ev.get("type") != "person":
                        continue
                    visit = ev.get("visit")
                    if visit is None:
                        continue
                    hits = ev.get("hits") or []
                    max_px = max([float(h.get("px_h") or 0) for h in hits] or [0.0])
                    now_ep = time.time()
                    job = None
                    with self.qlock:
                        st = self.visit_state.get(visit)
                        if st is None:
                            # first sight of this visit in this process: rebuild from the DB
                            with db() as conn:
                                row = conn.execute(
                                    "SELECT face_found, match_name, tg_status, tg_sent_at, captured_at "
                                    "FROM events WHERE visit_id=? ORDER BY id DESC LIMIT 1",
                                    (visit,)).fetchone()
                                cnt = conn.execute("SELECT COUNT(*) FROM events WHERE visit_id=?",
                                                   (visit,)).fetchone()[0]
                                sent = conn.execute(
                                    "SELECT match_name, tg_sent_at, embedding FROM events "
                                    "WHERE visit_id=? AND tg_status='sent' AND face_found=1 "
                                    "ORDER BY id DESC LIMIT 4", (visit,)).fetchall()
                            recent = []
                            for rr in reversed(sent):
                                recent.append({"label": rr["match_name"] or "unknown",
                                               "ts": wib_to_epoch(rr["tg_sent_at"]),
                                               "emb": bytes(rr["embedding"]) if rr["embedding"] else b""})
                            st = {"last_detect": 0.0, "last_window": 0.0, "attempts_episode": 0,
                                  "has_face_episode": False, "total_windows": int(cnt or 0),
                                  "last_max_px": 0.0, "hunt_until": 0.0, "hunt_next": 0.0,
                                  "hunt_count": 0, "recent": recent}
                            if row is not None:
                                st["last_detect"] = wib_to_epoch(row["captured_at"])
                                st["last_window"] = st["last_detect"]
                                st["has_face_episode"] = bool(row["face_found"])
                            self.visit_state[visit] = st
                        gap = now_ep - st["last_detect"]
                        if gap > EPISODE_GAP:
                            st["attempts_episode"] = 0
                            st["has_face_episode"] = False
                            st["hunt_until"] = 0.0
                            st["hunt_next"] = 0.0
                            st["hunt_count"] = 0
                        elif gap >= MINI_GAP and st["attempts_episode"] > 0:
                            # quiet beat inside the episode -> likely a NEW arrival (A then B ~10 s later)
                            st["attempts_episode"] = 0
                            st["has_face_episode"] = False
                            st["hunt_until"] = 0.0
                            st["hunt_next"] = 0.0
                            st["hunt_count"] = 0
                            log({"type": "mini_gap_new_arrival", "visit": visit, "gap_s": round(gap, 1)})
                        st["last_detect"] = now_ep
                        st["last_max_px"] = max_px
                        # safety net: a close person line after a no-face window re-arms the hunt
                        # even if the window ended on a small hit (19:35 case: last_max_px 43 at
                        # window end, then px 96-142 arrived 10 s later and nothing retried)
                        if (not st["has_face_episode"] and st["total_windows"] > 0
                                and max_px >= HUNT_MIN_PX
                                and float(st.get("hunt_until") or 0.0) <= now_ep):
                            st["hunt_until"] = now_ep + HUNT_DURATION
                            st["hunt_next"] = now_ep + HUNT_INTERVAL
                            st["hunt_count"] = 0
                            log({"type": "hunt_armed", "visit": visit, "max_px": max_px})
                        want = False
                        if st["attempts_episode"] == 0:
                            want = (now_ep - float(st.get("last_window") or 0.0)) >= MIN_WINDOW_GAP
                        elif st["attempts_episode"] < EPISODE_MAX_WINDOWS:
                            since = now_ep - st["last_window"]
                            min_cool = RETRY_EVENT_INTERVAL if st["has_face_episode"] else RETRY_MIN_COOLDOWN
                            if since >= min_cool and (max_px >= RETRY_CLOSE_PX_H or
                                                      (not st["has_face_episode"] and since >= RETRY_EVENT_INTERVAL)):
                                want = True
                        if want and st["total_windows"] >= VISIT_MAX_WINDOWS:
                            want = False
                        if want:
                            st["attempts_episode"] += 1
                            st["total_windows"] += 1
                            st["last_window"] = now_ep
                            job = {"visit": visit, "attempt": st["total_windows"],
                                   "episode_attempt": st["attempts_episode"],
                                   "detected_at": ev.get("ts") or now_wib(),
                                   "hits": hits, "group": ev.get("group"), "snap": ev.get("snap")}
                        if len(self.visit_state) > 400:
                            old = sorted(self.visit_state, key=lambda k: self.visit_state[k]["last_detect"])
                            for k in old[:100]:
                                if k != visit:
                                    self.visit_state.pop(k, None)
                    if job is not None:
                        with self.qlock:
                            self.queue.append(job)
                        log({"type": "job_queued", "visit": visit, "attempt": job["attempt"],
                             "episode_attempt": job["episode_attempt"],
                             "hits": len(hits), "max_px_h": max_px})
            except Exception as e:
                log({"type": "tail_err", "err": repr(e)[:200]})
                time.sleep(1)

    # -- capture window ---------------------------------------------------
    def _evaluate_frames(self, state, frames, t0):
        """Evaluate frames (list of BGR). Up to MAX_FACES_PER_WINDOW faces per frame are embedded
        and quality-scored; candidates are grouped into person TRACKS by box position across
        frames (embedding cosine >= TRACK_MERGE_SIM merges tracks afterwards - see _merge_tracks).
        Spatial tracking replaced the pure-embedding clustering because live frames of the same
        person dropped to cosine 0.30-0.51 (profile/mask/helmet/motion) and over-split."""
        for frame in frames:
            if STOP:
                return
            state["frames"] += 1
            state["last"] = frame
            h, w = frame.shape[:2]
            region = (int(SEARCH_CROP[0] * w), int(SEARCH_CROP[1] * h),
                      int(SEARCH_CROP[2] * w), int(SEARCH_CROP[3] * h))
            try:
                dets = self.engine.detect(frame, region=region, max_side=1024, conf=0.5)
            except Exception as e:
                log({"type": "det_err", "err": repr(e)[:200]})
                dets = []
            if not dets:
                continue
            now_f = time.time()
            for d in dets[:MAX_FACES_PER_WINDOW]:
                emb, aligned = self.engine.embed_face(frame, d)
                if emb is None:
                    continue
                q = self.engine.quality(frame, d, aligned)
                q["frame_ms"] = int((now_f - t0) * 1000)
                state["cands"].append({"px_h": q["px_h"], "frontal": q["frontal"],
                                       "score": q["score"], "usable": q["usable"],
                                       "ms": q["frame_ms"]})
                box = d["box"]
                cx = (box[0] + box[2]) / 2.0 / w
                cy = (box[1] + box[3]) / 2.0 / h
                fh = (box[3] - box[1]) / float(h)
                track, best_dist = None, 1e9
                for t in state["tracks"]:
                    if now_f - t["seen"] > TRACK_MAX_GAP_S:
                        continue
                    limit = max(TRACK_MAX_DIST, 1.6 * max(fh, t["fh"]))
                    dx = abs(cx - t["cx"])
                    dy = abs(cy - t["cy"])
                    dist = (dx * dx + dy * dy) ** 0.5
                    if dx <= limit and dy <= limit * 1.6 and dist < best_dist:
                        track, best_dist = t, dist
                if track is None:
                    if len(state["tracks"]) >= MAX_FACES_PER_WINDOW:
                        continue
                    track = {"id": state["next_track"], "cx": cx, "cy": cy, "fh": fh,
                             "best": None, "seen": now_f}
                    state["next_track"] += 1
                    state["tracks"].append(track)
                track["cx"], track["cy"], track["fh"], track["seen"] = cx, cy, fh, now_f
                cand = {"frame": frame, "det": d, "emb": emb, "q": q}
                cur = track["best"]
                if (cur is None or (q["usable"] and not cur["q"]["usable"]) or
                        (q["usable"] == cur["q"]["usable"] and q["score"] > cur["q"]["score"])):
                    track["best"] = cand

    @staticmethod
    def _merge_tracks(tracks):
        """Merge spatial tracks whose best embeddings are clearly the same person."""
        merged = []
        for t in sorted(tracks, key=lambda t: -(t["best"]["q"]["score"] if t["best"] else -1.0)):
            if t["best"] is None:
                merged.append(t)
                continue
            target = None
            for m in merged:
                if m["best"] is None:
                    continue
                if float(np.dot(m["best"]["emb"], t["best"]["emb"])) >= TRACK_MERGE_SIM:
                    target = m
                    break
            if target is None:
                merged.append(t)
            elif (t["best"]["q"]["usable"] and not target["best"]["q"]["usable"]) or \
                    (t["best"]["q"]["usable"] == target["best"]["q"]["usable"] and
                     t["best"]["q"]["score"] > target["best"]["q"]["score"]):
                target["best"] = t["best"]
        return merged

    def _window_done(self, state):
        """Stop once every track has a usable (front-facing) capture and no new track has been
        updated for >= 1.5 s (so a second person arriving a moment later is caught)."""
        tr = state["tracks"]
        if not tr:
            return False
        if any((t["best"] is None or not t["best"]["q"]["usable"]) for t in tr):
            return False
        return (time.time() - max(t["seen"] for t in tr)) >= 1.5 and state["frames"] >= 4

    def _window_result(self, state, t0, src):
        tracks = self._merge_tracks(state["tracks"])
        faces = [t["best"] for t in tracks
                 if t["best"] is not None and t["best"]["q"]["usable"]]
        return {"frames": state["frames"], "seconds": round(time.time() - t0, 1),
                "faces": faces, "clusters": tracks, "last": state["last"],
                "cands": state["cands"], "src": src}

    def capture_window(self, job):
        """Primary: warm LiveReader ring (zero open latency). Evaluates the last buffered frames
        around the detection, keeps watching fresh frames until every seen face has a usable
        (front-facing) capture (+1.5 s quiet) or CAPTURE_MAX_SECONDS passes.
        Fallback: RTSP burst -> go2rtc snapshots."""
        t0 = time.time()
        state = {"frames": 0, "tracks": [], "next_track": 0, "last": None, "cands": []}
        if self.reader is not None:
            seen_ts = 0.0
            buffered = self.reader.snapshot()[-6:]
            decoded = []
            for ts, buf in buffered:
                img = cv2.imdecode(np.frombuffer(buf, np.uint8), cv2.IMREAD_COLOR)
                if img is not None:
                    decoded.append(img)
                    seen_ts = ts
            self._evaluate_frames(state, decoded, t0)
            while (not self._window_done(state) and state["frames"] < CAPTURE_MAX_FRAMES
                   and time.time() < t0 + CAPTURE_MAX_SECONDS and not STOP):
                got = self.reader.fresh(seen_ts)
                frames = []
                for ts, buf in got:
                    img = cv2.imdecode(np.frombuffer(buf, np.uint8), cv2.IMREAD_COLOR)
                    if img is not None:
                        frames.append(img)
                        seen_ts = ts
                if frames:
                    self._evaluate_frames(state, frames, t0)
                else:
                    time.sleep(0.15)
            if state["frames"] > 0:
                return self._window_result(state, t0, "ring")

        # --- fallback: RTSP burst (then go2rtc snapshots) ------------------
        deadline = t0 + BURST_DEADLINE
        last_grab = [0.0]
        cap = None
        url = self.main_url or GO2RTC_MAIN_URL
        try:
            cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            while (time.time() < deadline and state["frames"] < 16 and not STOP
                   and not self._window_done(state)):
                ok, frame = cap.read()
                if not ok or frame is None:
                    time.sleep(0.05)
                    continue
                if time.time() - last_grab[0] < FRAME_MIN_INTERVAL:
                    continue
                last_grab[0] = time.time()
                self._evaluate_frames(state, [frame], t0)
        except Exception as e:
            log({"type": "burst_err", "err": repr(e)[:200]})
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
        if state["frames"] == 0:
            while time.time() < deadline and state["frames"] < 4 and not STOP:
                fr = fetch_snapshot()
                if fr is None:
                    time.sleep(0.5)
                    continue
                self._evaluate_frames(state, [fr], t0)
        return self._window_result(state, t0, "fallback")

    # -- build event + notify --------------------------------------------
    def _insert_event(self, row):
        # inserted as 'deciding': rows are NOT pending until process_job has taken the notify
        # decision, otherwise the maintenance retry loop can claim and send a to-be-suppressed row
        with db() as conn:
            cur = conn.execute(
                "INSERT INTO events (visit_id, attempt, detected_at, captured_at, face_found, quality, "
                "match_person_id, match_name, match_category, match_sim, other_sim, embedding, "
                "capture_path, photo_path, tg_status, suggest_person_id, suggest_name, suggest_sim) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'deciding',?,?,?)",
                (row["visit_id"], row["attempt"], row["detected_at"], row["captured_at"],
                 row["face_found"], row["quality"], row["match_person_id"], row["match_name"],
                 row["match_category"], row["match_sim"], row["other_sim"], row["embedding"],
                 row["capture_path"], row["photo_path"],
                 row.get("suggest_person_id"), row.get("suggest_name"), row.get("suggest_sim")))
            return cur.lastrowid

    def _face_row(self, job, attempt, cand, base):
        """Build an events row (dict) from a usable candidate, applying the zones:
        known (>=KNOWN_SIM 0.55 + margin 0.12); suggest (>=0.40 + margin 0.10) -> ask the
        owner; else unknown (later clustered into tamu-NN by _stranger_touch).
        Auto-template learning stays stricter: >=AUTO_LEARN_SIM 0.65 + margin 0.15."""
        frame, d, emb, q = cand["frame"], cand["det"], cand["emb"], cand["q"]
        row = {"visit_id": job["visit"], "attempt": attempt, "detected_at": job["detected_at"],
               "captured_at": now_wib(), "face_found": 1, "quality": json.dumps(q),
               "match_person_id": None, "match_name": None, "match_category": None,
               "match_sim": None, "other_sim": None, "match_margin": None,
               "suggest_person_id": None, "suggest_name": None, "suggest_sim": None,
               "embedding": emb.astype(np.float32).tobytes(),
               "capture_path": None, "photo_path": None}
        ranked = match_ranked(emb, load_gallery())
        if ranked:
            best_row, best_sim = ranked[0]
            second = ranked[1][1] if len(ranked) > 1 else -1.0
            margin = best_sim - second
            row["other_sim"] = round(float(best_sim), 4)
            row["match_margin"] = round(float(margin), 4)
            if best_sim >= KNOWN_SIM and margin >= KNOWN_MARGIN:
                row["match_person_id"], row["match_name"], row["match_category"] = \
                    best_row[1], best_row[2], best_row[3]
                row["match_sim"] = round(float(best_sim), 4)
            elif best_sim >= SUGGEST_LOW and margin >= SUGGEST_MARGIN:
                row["suggest_person_id"], row["suggest_name"] = best_row[1], best_row[2]
                row["suggest_sim"] = round(float(best_sim), 4)
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (1280, int(1280 * h / w)), interpolation=cv2.INTER_AREA)
        row["capture_path"] = save_jpg(base + "_full.jpg", small, 82)
        row["photo_path"] = save_jpg(base + "_face.jpg", face_photo(frame, d["box"]), 88)
        return row

    def _auto_add_template(self, ev_id, row, q):
        """Confident known face -> add a template (capped + deduplicated): the gallery learns."""
        try:
            if not row.get("match_person_id") or not row.get("embedding"):
                return False
            if float(row.get("match_sim") or 0) < AUTO_LEARN_SIM:
                return False
            if float(row.get("match_margin") or 0) < AUTO_LEARN_MARGIN:
                return False
            if not q or q.get("frontal", 0) < AUTOQ_FRONTAL or q.get("sharp", 0) < AUTOQ_SHARP:
                return False
            pid = int(row["match_person_id"])
            with db() as conn:
                fid, why = self._insert_or_replace_face(
                    conn, pid, row["embedding"], float(q.get("score") or 0), ev_id)
                n_now = conn.execute("SELECT COUNT(*) c FROM faces WHERE person_id=?",
                                     (pid,)).fetchone()["c"]
            if not fid:
                return False
            log({"type": "auto_template", "event": ev_id, "person_id": pid,
                 "name": row.get("match_name"), "face_id": fid, "n_templates": n_now,
                 "sim": row.get("match_sim"), "replaced": why == "replaced"})
            return True
        except Exception as e:
            log({"type": "auto_template_err", "event": ev_id, "err": repr(e)[:200]})
            return False

    def _stranger_touch(self, ev_id, row, q):
        """Persistent unknown gallery (tamu-NN): merge an unknown face into an existing tamu
        cluster or create a new one. Quality-gated (masked/helmet faces are not clustered).
        Returns {"id","hits","last_notified_epoch"} or None."""
        try:
            if not q or not row.get("embedding"):
                return None
            if (float(q.get("frontal", 0)) < STRANGER_MIN_FRONTAL or
                    float(q.get("sharp", 0)) < STRANGER_MIN_SHARP or
                    float(q.get("conf", 0)) < STRANGER_MIN_CONF or
                    float(q.get("px_h", 0)) < STRANGER_MIN_PX):
                return None
            emb = np.frombuffer(row["embedding"], dtype=np.float32)
            ts = now_wib()
            with db() as conn:
                cands = conn.execute("SELECT id, embedding, quality, hits, last_notified FROM strangers "
                                     "WHERE person_id IS NULL").fetchall()
                best, best_sim = None, -1.0
                for r in cands:
                    s = float(np.dot(emb, np.frombuffer(r["embedding"], dtype=np.float32)))
                    if s > best_sim:
                        best, best_sim = r, s
                if best is not None and best_sim >= STRANGER_SIM:
                    hits = int(best["hits"] or 1) + 1
                    conn.execute("UPDATE strangers SET last_seen=?, hits=? WHERE id=?",
                                 (ts, hits, best["id"]))
                    try:
                        old_q = json.loads(best["quality"]) if best["quality"] else {}
                    except Exception:
                        old_q = {}
                    if float(q.get("score") or 0) > float(old_q.get("score") or 0):
                        conn.execute("UPDATE strangers SET embedding=?, quality=?, event_id=? WHERE id=?",
                                     (row["embedding"], json.dumps(q), ev_id, best["id"]))
                    ln = best["last_notified"]
                    return {"id": best["id"], "hits": hits,
                            "last_notified_epoch": (wib_to_epoch(ln) if ln else 0.0)}
                cur = conn.execute(
                    "INSERT INTO strangers (embedding, quality, first_seen, last_seen, hits, event_id) "
                    "VALUES (?,?,?,?,1,?)", (row["embedding"], json.dumps(q), ts, ts, ev_id))
                return {"id": cur.lastrowid, "hits": 1, "last_notified_epoch": 0.0}
        except Exception as e:
            log({"type": "stranger_err", "err": repr(e)[:200]})
            return None

    def process_job(self, job):
        attempt = int(job.get("attempt") or 1)
        res = self.capture_window(job)
        day = datetime.now(TZ).strftime("%Y-%m-%d")
        stamp = datetime.now(TZ).strftime("%H%M%S")
        base = os.path.join(CAPTURE_DIR, day, f"{stamp}_v{job['visit']}")
        now_ep = time.time()
        faces = res.get("faces") or []

        with self.qlock:
            st = self.visit_state.get(job["visit"])
            if st is None:
                st = {"last_detect": now_ep, "last_window": now_ep,
                      "attempts_episode": int(job.get("episode_attempt") or 1),
                      "has_face_episode": False, "total_windows": attempt,
                      "last_max_px": 0.0, "hunt_until": 0.0, "hunt_next": 0.0,
                      "hunt_count": 0, "recent": []}
                self.visit_state[job["visit"]] = st

        saved = []
        if faces:
            multi = len(faces) > 1
            for i, cand in enumerate(faces):
                suffix = f"_f{i}" if multi else ""
                row = self._face_row(job, attempt, cand, base + suffix)
                ev_id = self._insert_event(row)
                if row["match_person_id"]:
                    self._auto_add_template(ev_id, row, cand["q"])
                elif not row["suggest_person_id"]:
                    st_info = self._stranger_touch(ev_id, row, cand["q"])
                    if st_info:
                        row["stranger_id"], row["stranger_hits"] = st_info["id"], st_info["hits"]
                        row["_stranger"] = st_info
                        with db() as conn:
                            conn.execute("UPDATE events SET stranger_id=?, stranger_hits=? WHERE id=?",
                                         (st_info["id"], st_info["hits"], ev_id))
                saved.append((ev_id, row))
                log({"type": "event_saved", "event": ev_id, "visit": job["visit"], "attempt": attempt,
                     "face_idx": i, "n_faces": len(faces), "frames": res["frames"],
                     "cands": len(res.get("cands") or []), "src": res.get("src"),
                     "seconds": res["seconds"], "face": True,
                     "quality": json.loads(row["quality"]),
                     "match": row["match_name"], "sim": row["match_sim"],
                     "other_sim": row["other_sim"]})
            with self.qlock:
                st["has_face_episode"] = True
                st["hunt_until"] = 0.0
                st["hunt_next"] = 0.0
        else:
            row = {"visit_id": job["visit"], "attempt": attempt, "detected_at": job["detected_at"],
                   "captured_at": now_wib(), "face_found": 0, "quality": None,
                   "match_person_id": None, "match_name": None, "match_category": None,
                   "match_sim": None, "other_sim": None, "embedding": None,
                   "capture_path": None, "photo_path": None}
            rej = [c for c in (res.get("clusters") or []) if c.get("best") is not None]
            if rej:
                try:
                    cand = rej[0]["best"]
                    row["quality"] = json.dumps(cand["q"])
                    save_jpg(base + "_cand.jpg", face_photo(cand["frame"], cand["det"]["box"]), 88)
                    log({"type": "face_candidate_rejected", "visit": job["visit"],
                         "clusters": len(rej), "px_h": cand["det"]["px_h"], "quality": cand["q"]})
                except Exception:
                    pass
            box = (job["hits"][0]["box"] if job["hits"] else [0.5, 0.2, 1.0, 0.7])
            frame = None
            snap = job.get("snap")
            if snap and os.path.exists(snap):
                frame = cv2.imread(snap)
            if frame is None:
                frame = res["last"] if res["last"] is not None else fetch_snapshot()
            if frame is not None:
                h, w = frame.shape[:2]
                small = frame if w <= 1280 else cv2.resize(frame, (1280, int(1280 * h / w)),
                                                            interpolation=cv2.INTER_AREA)
                row["capture_path"] = save_jpg(base + "_full.jpg", small, 82)
                row["photo_path"] = save_jpg(base + "_person.jpg", person_photo(frame, box), 85)
            ev_id = self._insert_event(row)
            saved.append((ev_id, row))
            log({"type": "event_saved", "event": ev_id, "visit": job["visit"], "attempt": attempt,
                 "frames": res["frames"], "cands": len(res.get("cands") or []),
                 "cand_summary": (res.get("cands") or [])[-4:], "src": res.get("src"),
                 "seconds": res["seconds"], "face": False, "quality": None,
                 "match": None, "sim": None, "other_sim": None})
            with self.qlock:
                recent = (now_ep - float(st.get("last_detect") or 0.0)) < EPISODE_GAP
                if recent and not job.get("hunt") and float(st.get("last_max_px") or 0.0) >= HUNT_MIN_PX:
                    st["hunt_until"] = now_ep + HUNT_DURATION
                    st["hunt_next"] = now_ep + HUNT_INTERVAL
                    st["hunt_count"] = int(st.get("hunt_count") or 0)

        self.last_event_at = now_wib()
        for ev_id, row in saved:
            q = None
            if row.get("quality"):
                try:
                    q = json.loads(row["quality"]) if isinstance(row["quality"], str) else row["quality"]
                except Exception:
                    q = None
            with self.qlock:
                send_ok, why = self.notify_decision(st, row["match_name"], row["embedding"],
                                                    now_ep, q=q, stranger=row.get("_stranger"),
                                                    suggest_person_id=row.get("suggest_person_id"),
                                                    suggest_name=row.get("suggest_name"))
                if send_ok:
                    self.record_notified(st, row, now_ep)
                    if row.get("stranger_id"):
                        with db() as conn:
                            conn.execute("UPDATE strangers SET last_notified=? WHERE id=?",
                                         (now_wib(), row["stranger_id"]))
            if self.dry_run:
                log({"type": "dry_run_skip_tg", "event": ev_id})
                with db() as conn:
                    conn.execute("UPDATE events SET tg_status='dryrun' WHERE id=?", (ev_id,))
                continue
            if not send_ok:
                with db() as conn:
                    _update_tg_suppressed(conn, ev_id, why)
                log({"type": "send_suppressed", "event": ev_id, "visit": job["visit"],
                     "attempt": attempt, "why": why})
                continue
            with db() as conn:
                conn.execute("UPDATE events SET tg_status='pending' "
                             "WHERE id=? AND tg_status='deciding'", (ev_id,))
            deliver_event(ev_id)

    def maybe_hunt(self):
        """Queue an extra capture window for visits whose last window found no front face."""
        now_ep = time.time()
        job = None
        with self.qlock:
            for visit, st in self.visit_state.items():
                if not (float(st.get("hunt_until") or 0.0) > now_ep >= float(st.get("hunt_next") or 0.0)):
                    continue
                if int(st.get("hunt_count") or 0) >= HUNT_MAX_WINDOWS:
                    st["hunt_until"] = 0.0
                    continue
                if int(st.get("total_windows") or 0) >= VISIT_MAX_WINDOWS:
                    st["hunt_until"] = 0.0
                    continue
                st["hunt_count"] = int(st.get("hunt_count") or 0) + 1
                st["total_windows"] = int(st.get("total_windows") or 0) + 1
                st["hunt_next"] = now_ep + HUNT_INTERVAL
                st["last_window"] = now_ep
                job = {"visit": visit, "attempt": st["total_windows"],
                       "episode_attempt": st.get("attempts_episode") or 1,
                       "detected_at": now_wib(), "hits": [], "group": None,
                       "snap": None, "hunt": True}
                break
        if job:
            with self.qlock:
                self.queue.append(job)
            log({"type": "hunt_queued", "visit": job["visit"], "attempt": job["attempt"],
                 "hunt_count": self.visit_state.get(job["visit"], {}).get("hunt_count")})
            return True
        return False

    def worker(self):
        while not STOP:
            try:
                job = None
                with self.qlock:
                    if self.queue:
                        job = self.queue.popleft()
                if job is None:
                    if CAPTURE_MODE != "presence" and self.maybe_hunt():
                        continue
                    time.sleep(0.3)
                    continue
                if job.get("capture"):
                    self.process_capture(job)
                else:
                    self.process_job(job)
            except Exception as e:
                log({"type": "worker_err", "err": repr(e)[:300], "tb": traceback.format_exc()[-500:]})
                time.sleep(2)

    # -- telegram long poll: enroll replies -------------------------------
    def _insert_or_replace_face(self, conn, pid, emb_bytes, score, event_id):
        """Insert template (dedupe + cap). If at cap: replace lowest-score template when
        the new score is higher, else skip. Returns (face_id|None, why):
        None / "duplicate_template" / "max_templates" / "replaced"."""
        emb = np.frombuffer(emb_bytes, dtype=np.float32)
        faces = conn.execute("SELECT id, embedding, quality FROM faces WHERE person_id=?",
                             (pid,)).fetchall()
        for f in faces:
            if float(np.dot(emb, np.frombuffer(f["embedding"], dtype=np.float32))) >= TEMPLATE_DEDUPE_SIM:
                return None, "duplicate_template"
        ts = now_wib()
        if len(faces) < AUTO_TEMPLATE_MAX:
            cur = conn.execute("INSERT INTO faces (person_id, embedding, quality, event_id, created_at) "
                               "VALUES (?,?,?,?,?)", (pid, emb_bytes, score, event_id, ts))
            return cur.lastrowid, None
        worst = min(faces, key=lambda f: _quality_num(f["quality"]))
        if score is None or float(score) <= _quality_num(worst["quality"]):
            return None, "max_templates"
        conn.execute("UPDATE faces SET embedding=?, quality=?, event_id=?, created_at=? WHERE id=?",
                     (emb_bytes, float(score), event_id, ts, worst["id"]))
        return worst["id"], "replaced"

    def add_face_template(self, pid, emb_bytes, quality_score, event_id):
        """Insert/replace a template for person pid (cap + dedupe + best-score replace)."""
        with db() as conn:
            return self._insert_or_replace_face(conn, pid, emb_bytes, quality_score, event_id)

    def sync_group_on_enroll(self, visit, category, name):
        """If the visit is still active, tell motion the known identity now (TV popup updates)."""
        try:
            v = int(visit or 0)
            if not v:
                return
            with self.qlock:
                p = self.presence.get(v)
            if p and float(p.get("until") or 0.0) > time.time():
                publish_visit_group(v, category, name, src="match", fallback=False)
                log({"type": "group_sync_enroll", "visit": v,
                     "group": category, "name": name})
        except Exception as e:
            log({"type": "group_sync_err", "err": repr(e)[:120]})

    def handle_enrollment(self, text, reply_to_mid, user_mid=None):
        with db() as conn:
            ev = conn.execute("SELECT * FROM events WHERE tg_message_id=? AND tg_chat_id=?",
                              (reply_to_mid, CHAT_ID)).fetchone()
        if not ev:
            tg_send_message("Pesan itu bukan notifikasi CCTV yang saya kenali "
                            "(mungkin sudah lebih dari 7 hari).", reply_to=user_mid)
            return
        dh = dashboard_handled_event(ev["id"])
        if dh:
            if dh.get("action") in ("confirm", "promote_stranger"):
                fid = dh.get("face_id")
                tg_send_message(
                    f"ℹ️ Sudah didaftarkan dari dashboard: {dh.get('person_name') or '-'} — "
                    f"{dh.get('category') or '-'} (wajah #{fid if fid else '-'}) pada "
                    f"{dh.get('created_at') or '-'}; tidak ada perubahan.", reply_to=user_mid)
            elif dh.get("action") == "reject":
                tg_send_message(f"ℹ️ Event ini sudah ditolak dari dashboard pada "
                                f"{dh.get('created_at') or '-'}.", reply_to=user_mid)
            else:
                tg_send_message(f"ℹ️ Event ini sudah diabaikan dari dashboard pada "
                                f"{dh.get('created_at') or '-'}.", reply_to=user_mid)
            log({"type": "dashboard_conflict", "event": ev["id"], "action": dh.get("action"),
                 "person": dh.get("person_name")})
            return
        txt = (text or "").strip()
        low = txt.lower()
        # --- confirmation of a suggestion ("Mirip X — apakah benar X?" -> iya) ----
        if low in ("iya", "ya", "yes", "betul", "benar"):
            if not ev["suggest_person_id"]:
                tg_send_message("Tidak ada usulan nama untuk pesan ini.\nReply: Nama, kategori",
                                reply_to=user_mid)
                return
            if not ev["face_found"] or not ev["embedding"]:
                tg_send_message("Capture itu tidak punya wajah yang bisa didaftarkan.",
                                reply_to=user_mid)
                return
            pid = int(ev["suggest_person_id"])
            with db() as conn:
                p = conn.execute("SELECT id, name, category FROM persons WHERE id=?", (pid,)).fetchone()
            if not p:
                tg_send_message("Nama yang diusulkan sudah tidak ada di galeri.", reply_to=user_mid)
                return
            qscore = None
            try:
                qscore = float(json.loads(ev["quality"])["score"]) if ev["quality"] else None
            except Exception:
                pass
            face_id, why = self.add_face_template(pid, ev["embedding"], qscore, ev["id"])
            with db() as conn:
                conn.execute("UPDATE events SET match_person_id=?, match_name=?, match_category=?, "
                             "match_sim=?, confirm_status='confirmed' WHERE id=?",
                             (p["id"], p["name"], p["category"], ev["suggest_sim"], ev["id"]))
                conn.execute("UPDATE events SET enroll_status='enrolled', enrolled_person_id=? WHERE id=?",
                             (pid, ev["id"]))
                log_event_action(conn, ev["id"], "confirm", person_id=pid,
                                 person_name=p["name"], category=p["category"],
                                 face_id=face_id, detail=why)
            if face_id:
                note = " — mengganti template terendah" if why == "replaced" else ""
                tg_send_message(f"✅ Dikonfirmasi: {p['name']} — {p['category']} (wajah #{face_id}{note})",
                                reply_to=user_mid)
            else:
                tg_send_message(f"✅ Dikonfirmasi: {p['name']} (template tidak ditambah: {why})",
                                reply_to=user_mid)
            self.sync_group_on_enroll(ev["visit_id"], p["category"], p["name"])
            log({"type": "confirm_yes", "event": ev["id"], "person_id": pid, "name": p["name"],
                 "face_id": face_id, "why": why})
            return
        # --- "bukan, Nama, kategori" = reject suggestion and enrol the named person ------
        if low.startswith("bukan"):
            txt = txt[5:].lstrip(" ,:;-—")
        if not ev["face_found"] or not ev["embedding"]:
            tg_send_message("Capture itu tidak punya wajah yang bisa didaftarkan "
                            "(wajah tidak terlihat jelas).", reply_to=user_mid)
            return
        name, cat, why = parse_enroll_text(txt)
        if (not name or not cat) and not any(sep in txt for sep in (",", ";", "\n", "\t", " - ", " — ")):
            # name-only reply: allowed when it matches an existing person (case-insensitive)
            with db() as conn:
                p = conn.execute("SELECT name, category FROM persons WHERE name=?",
                                 (txt.strip(),)).fetchone()
            if p:
                name, cat = p["name"], p["category"]
        if not name or not cat:
            tg_send_message("Format: Nama, kategori\nKategori: " + " | ".join(CATEGORIES) +
                            "\n(untuk nama yang sudah terdaftar, cukup tulis namanya)", reply_to=user_mid)
            return
        emb = np.frombuffer(ev["embedding"], dtype=np.float32)
        try:
            qscore = float(json.loads(ev["quality"])["score"]) if ev["quality"] else None
        except Exception:
            qscore = None
        fwhy = None
        with db() as conn:
            p = conn.execute("SELECT id, name, category FROM persons WHERE name=?", (name,)).fetchone()
            ts = now_wib()
            pname = p["name"] if p else name
            if p:
                pid, existed = p["id"], True
                if p["category"] != cat:
                    conn.execute("UPDATE persons SET category=?, updated_at=? WHERE id=?", (cat, ts, pid))
                face_id, fwhy = self._insert_or_replace_face(
                    conn, pid, emb.astype(np.float32).tobytes(), qscore, ev["id"])
            else:
                cur = conn.execute("INSERT INTO persons (name, category, created_at, updated_at) "
                                   "VALUES (?,?,?,?)", (name, cat, ts, ts))
                pid, existed = cur.lastrowid, False
                cur = conn.execute("INSERT INTO faces (person_id, embedding, quality, event_id, created_at) "
                                   "VALUES (?,?,?,?,?)",
                                   (pid, emb.astype(np.float32).tobytes(), qscore, ev["id"], ts))
                face_id = cur.lastrowid
            conn.execute(
                "UPDATE events SET enroll_status='enrolled', enrolled_person_id=?, "
                "match_person_id=?, match_name=?, match_category=?, confirm_status='confirmed' "
                "WHERE id=?", (pid, pid, pname, cat, ev["id"]))
            if ev["stranger_id"]:
                # promote the tamu cluster: its future matches resolve to the person via faces
                conn.execute("UPDATE strangers SET person_id=? WHERE id=?", (pid, ev["stranger_id"]))
            log_event_action(conn, ev["id"], "confirm", person_id=pid,
                             person_name=pname, category=cat, face_id=face_id, detail=fwhy)
        if face_id:
            verb = "ditambahkan ke" if existed else "Tersimpan:"
            note = " — mengganti template terendah" if fwhy == "replaced" else ""
            tg_send_message(f"✅ {verb} {pname} — {cat} (wajah #{face_id}{note})", reply_to=user_mid)
        else:
            tg_send_message(f"✅ {pname} — {cat} (template tidak ditambah: {fwhy})", reply_to=user_mid)
        self.sync_group_on_enroll(ev["visit_id"], cat, pname)
        log({"type": "enrolled", "event": ev["id"], "person_id": pid, "name": name,
             "category": cat, "face_id": face_id, "existing_person": existed, "why": fwhy})

    def handle_admin(self, text, user_mid):
        t = (text or "").strip()
        low = t.lower()
        if low in ("daftar", "list"):
            with db() as conn:
                rows = conn.execute(
                    "SELECT p.name, p.category, (SELECT COUNT(*) FROM faces f WHERE f.person_id=p.id) c "
                    "FROM persons p ORDER BY p.name").fetchall()
            if not rows:
                tg_send_message("Belum ada nama terdaftar.", reply_to=user_mid)
                return
            lines = [f"• {r['name']} — {r['category']} ({r['c']} wajah)" for r in rows]
            tg_send_message("Terdaftar:\n" + "\n".join(lines), reply_to=user_mid)
            return
        if low in ("daftar tamu", "list tamu", "tamu"):
            with db() as conn:
                rows = conn.execute("SELECT id, hits, first_seen, last_seen FROM strangers "
                                    "WHERE person_id IS NULL ORDER BY last_seen DESC LIMIT 30").fetchall()
            if not rows:
                tg_send_message("Belum ada tamu tercatat.", reply_to=user_mid)
                return
            lines = []
            for r in rows:
                ls = str(r["last_seen"] or "")
                lines.append(f"• tamu-{int(r['id']):02d} — {r['hits']}× · terakhir {ls[:10]} {ls[11:16]}")
            tg_send_message("Tamu:\n" + "\n".join(lines), reply_to=user_mid)
            return
        if low.startswith("hapus tamu"):
            m = re.match(r"hapus\s+tamu[-\s]?(\d+)", low)
            if not m:
                tg_send_message("Format: hapus tamu-01", reply_to=user_mid)
                return
            tid = int(m.group(1))
            with db() as conn:
                r = conn.execute("SELECT id, hits FROM strangers WHERE id=?", (tid,)).fetchone()
                if not r:
                    tg_send_message(f"Tidak ada tamu-{tid:02d}.", reply_to=user_mid)
                    return
                conn.execute("DELETE FROM strangers WHERE id=?", (tid,))
            tg_send_message(f"🗑️ tamu-{tid:02d} dihapus ({r['hits']}×).", reply_to=user_mid)
            log({"type": "admin_hapus_tamu", "tamu": tid})
            return
        if low.startswith("hapus"):
            name = t[5:].strip()
            if not name:
                tg_send_message("Format: hapus <nama>", reply_to=user_mid)
                return
            with db() as conn:
                p = conn.execute("SELECT id, name FROM persons WHERE name=?", (name,)).fetchone()
                if not p:
                    tg_send_message(f"Tidak ada nama '{name}'.", reply_to=user_mid)
                    return
                n = conn.execute("SELECT COUNT(*) FROM faces WHERE person_id=?",
                                 (p["id"],)).fetchone()[0]
                conn.execute("DELETE FROM faces WHERE person_id=?", (p["id"],))
                conn.execute("DELETE FROM persons WHERE id=?", (p["id"],))
            tg_send_message(f"🗑️ {p['name']} dihapus ({n} wajah).", reply_to=user_mid)
            log({"type": "admin_hapus", "name": p["name"], "faces": n})
            return
        if low.startswith("edit"):
            rest = t[4:].strip()
            name, cat, _why = parse_enroll_text(rest)
            if not name or not cat:
                tg_send_message("Format: edit Nama, kategori", reply_to=user_mid)
                return
            with db() as conn:
                p = conn.execute("SELECT id, name, category FROM persons WHERE name=?",
                                 (name,)).fetchone()
                if not p:
                    tg_send_message(f"Tidak ada nama '{name}'.", reply_to=user_mid)
                    return
                conn.execute("UPDATE persons SET category=?, updated_at=? WHERE id=?",
                             (cat, now_wib(), p["id"]))
            tg_send_message(f"✏️ {p['name']}: {p['category']} → {cat}", reply_to=user_mid)
            log({"type": "admin_edit", "name": p["name"], "from": p["category"], "to": cat})

    def poller(self):
        with db() as conn:
            off = int(meta_get(conn, "tg_offset", "0") or 0)
        if off == 0:
            # first start: skip the old backlog, start after the last update
            try:
                r = S.get(API + "/getUpdates", params={"timeout": 0, "offset": -1}, timeout=20).json()
                res = r.get("result") or []
                if res:
                    off = int(res[-1]["update_id"]) + 1
                with db() as conn:
                    meta_set(conn, "tg_offset", off)
            except Exception as e:
                log({"type": "poll_init_err", "err": repr(e)[:200]})
        log({"type": "poll_start", "offset": off})
        while not STOP:
            try:
                r = S.get(API + "/getUpdates",
                          params={"offset": off, "timeout": 25, "allowed_updates": json.dumps(["message"])},
                          timeout=(10, 40))
                j = r.json()
                if not j.get("ok"):
                    log({"type": "poll_err", "desc": j.get("description")})
                    time.sleep(5)
                    continue
                self.last_poll_ok = time.time()
                for upd in j.get("result") or []:
                    off = int(upd["update_id"]) + 1
                    with db() as conn:
                        meta_set(conn, "tg_offset", off)
                    msg = upd.get("message") or {}
                    if int(msg.get("chat", {}).get("id", 0)) != CHAT_ID:
                        continue
                    rt = msg.get("reply_to_message")
                    text = msg.get("text") or ""
                    low = text.strip().lower()
                    try:
                        if rt:
                            self.handle_enrollment(text, int(rt["message_id"]),
                                                   int(msg["message_id"]))
                        elif low in ("daftar", "list", "tamu") or low.startswith(("hapus", "edit", "daftar")):
                            self.handle_admin(text, int(msg["message_id"]))
                    except Exception as e:
                        log({"type": "enroll_err", "err": repr(e)[:300]})
            except Exception as e:
                log({"type": "poll_exc", "err": repr(e)[:200]})
                time.sleep(3)

    # -- maintenance: retry sends, retention, status ----------------------
    def maintenance(self):
        last_prune = 0.0
        while not STOP:
            try:
                time.sleep(15)
                with db() as conn:
                    pend = conn.execute(
                        "SELECT id, tg_attempts, tg_last_try FROM events WHERE tg_status='pending' "
                        "AND tg_attempts < ? AND photo_path IS NOT NULL ORDER BY id LIMIT 20",
                        (TG_MAX_ATTEMPTS,)).fetchall()
                now_ep = time.time()
                for r in pend:
                    a = int(r["tg_attempts"] or 0)
                    wait = TG_BACKOFF[min(a, len(TG_BACKOFF) - 1)]
                    last_try = wib_to_epoch(r["tg_last_try"]) if r["tg_last_try"] else 0.0
                    if last_try and (now_ep - last_try) < wait:
                        continue
                    if not self.dry_run:
                        deliver_event(r["id"])
                    time.sleep(1)
                if time.time() - last_prune > 3600:
                    last_prune = time.time()
                    self.prune()
                self.write_status()
            except Exception as e:
                log({"type": "maint_err", "err": repr(e)[:200]})

    def prune(self):
        cutoff = time.time() - RETENTION_DAYS * 86400
        cand_cutoff = time.time() - 86400      # rejected candidate crops: keep only 1 day
        removed = 0
        for root, _dirs, files in os.walk(CAPTURE_DIR):
            for fn in files:
                p = os.path.join(root, fn)
                try:
                    lim = cand_cutoff if fn.endswith("_cand.jpg") else cutoff
                    if os.path.getmtime(p) < lim:
                        os.remove(p)
                        removed += 1
                except Exception:
                    pass
        with db() as conn:
            iso = (datetime.now(TZ) - timedelta(days=RETENTION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
            n = conn.execute("DELETE FROM events WHERE captured_at < ?", (iso,)).rowcount
            siso = (datetime.now(TZ) - timedelta(days=STRANGER_RETENTION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
            ns = conn.execute("DELETE FROM strangers WHERE person_id IS NULL AND last_seen < ?",
                              (siso,)).rowcount
            conn.execute("DELETE FROM meta WHERE key='dummy'")
        log({"type": "prune", "files": removed, "events": n, "strangers": ns,
             "retention_days": RETENTION_DAYS})

    def write_status(self):
        try:
            with db() as conn:
                st = {
                    "ts": now_wib(), "pid": os.getpid(),
                    "rss_mb": round(psutil.Process().memory_info().rss / 1e6, 1),
                    "queue": len(self.queue), "last_event_at": self.last_event_at,
                    "live_frames": (self.reader.frames if self.reader else 0),
                    "live_age_s": (int(time.time() - self.reader.last_ts)
                                   if self.reader and self.reader.last_ts else None),
                    "poll_age_s": int(time.time() - self.last_poll_ok) if self.last_poll_ok else None,
                    "events": conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                    "pending": conn.execute("SELECT COUNT(*) FROM events WHERE tg_status='pending'").fetchone()[0],
                    "persons": conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0],
                    "faces": conn.execute("SELECT COUNT(*) FROM faces").fetchone()[0],
                    "dry_run": self.dry_run,
                    "mode": CAPTURE_MODE,
                    "presence": len(self.presence),
                }
            with open(os.path.join(LOG_DIR, "status.json"), "w") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
        except Exception as e:
            log({"type": "status_err", "err": repr(e)[:200]})

    def run(self):
        init_db()
        if not BOT_TOKEN:
            log({"type": "fatal", "err": "TELEGRAM_BOT_TOKEN is empty"})
            raise SystemExit(2)
        log({"type": "start", "chat_id": CHAT_ID, "threshold": MATCH_THRESHOLD,
             "retention_days": RETENTION_DAYS, "dry_run": self.dry_run,
             "capture_mode": CAPTURE_MODE})
        self.reader = LiveReader(self.main_url or GO2RTC_MAIN_URL)
        self.reader.start()
        if CAPTURE_MODE == "presence":
            threads = [threading.Thread(target=self.tail_presence, daemon=True),
                       threading.Thread(target=self.presence_scanner, daemon=True),
                       threading.Thread(target=self.worker, daemon=True),
                       threading.Thread(target=self.poller, daemon=True)]
        else:
            threads = [threading.Thread(target=self.tail_events, daemon=True),
                       threading.Thread(target=self.worker, daemon=True),
                       threading.Thread(target=self.poller, daemon=True)]
        if not self.dry_run:
            threads.append(threading.Thread(target=self.maintenance, daemon=True))
        for t in threads:
            t.start()
        self.write_status()
        while not STOP:
            time.sleep(1)


def parse_enroll_text(text):
    t = (text or "").strip()
    if not t:
        return None, None, "empty"
    for sep in (",", ";", "\n", "\t", " - ", " — "):
        if sep in t:
            a, b = t.split(sep, 1)
            name = a.strip()
            cat = b.strip().lower().replace(" ", "_")
            if cat in CATEGORIES and 0 < len(name) <= 40:
                return name, cat, None
    toks = t.split()
    if len(toks) >= 2 and toks[-1].lower() in CATEGORIES:
        name = " ".join(toks[:-1]).strip()
        if 0 < len(name) <= 40:
            return name, toks[-1].lower(), None
    return None, None, "format"


if __name__ == "__main__":
    Bot().run()
