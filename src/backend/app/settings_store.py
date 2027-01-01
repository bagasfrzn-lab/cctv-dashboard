"""Guarded Phase 2A settings store with validation, backups, audit, and auto-rollback."""

from __future__ import annotations

import json
import math
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from app.config import Settings

WIB = timezone(timedelta(hours=7))

STORE_VERSION = 1
MAX_BACKUPS = 10
MAX_AUDIT_LIMIT = 200
DEFAULT_AUDIT_LIMIT = 50
RESTART_TIMEOUT_SECONDS = 20
HEALTH_TIMEOUT_SECONDS = 20.0
HEALTH_POLL_INTERVAL_SECONDS = 1.0
HEALTH_CONSECUTIVE_REQUIRED = 2

SERVICE_ORDER: tuple[str, ...] = ("cctv-bot.service", "cctv-motion.service")
ALLOWED_SERVICES: frozenset[str] = frozenset(SERVICE_ORDER)
SERVICE_TO_UNIT: dict[str, str] = {
    "cctv-bot": "cctv-bot.service",
    "cctv-motion": "cctv-motion.service",
}

BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

READONLY_KEYS: frozenset[str] = frozenset(
    {
        "ROI",
        "CAPTURE_MODE",
        "QUIET_HOURS",
        "RETENTION_DAYS",
        "STRANGER_RETENTION_DAYS",
        "PRESENCE_LINGER",
        "LIVE_YOLO_GAP",
        "AUTOQ_FRONTAL",
        "AUTOQ_SHARP",
        "TEMPLATE_DEDUPE_SIM",
    }
)


@dataclass(frozen=True)
class EditableSpec:
    """Frozen specification for a single editable Phase 2A setting key."""

    key: str
    service: str
    value_type: str  # "number" | "time" | "count"
    default: int | float
    min_val: int | float
    max_val: int | float
    step: int | float

    @property
    def unit(self) -> str:
        return SERVICE_TO_UNIT[self.service]

    @property
    def is_int(self) -> bool:
        return self.value_type in {"count", "time"}


EDITABLE_SPECS: dict[str, EditableSpec] = {
    # Bot keys (service = "cctv-bot", unit = "cctv-bot.service") — 12 keys
    "KNOWN_SIM": EditableSpec("KNOWN_SIM", "cctv-bot", "number", 0.50, 0.35, 0.85, 0.01),
    "KNOWN_MARGIN": EditableSpec("KNOWN_MARGIN", "cctv-bot", "number", 0.12, 0.05, 0.30, 0.01),
    "AUTO_LEARN_SIM": EditableSpec("AUTO_LEARN_SIM", "cctv-bot", "number", 0.65, 0.50, 0.90, 0.01),
    "AUTO_LEARN_MARGIN": EditableSpec(
        "AUTO_LEARN_MARGIN", "cctv-bot", "number", 0.15, 0.05, 0.30, 0.01
    ),
    "SUGGEST_LOW": EditableSpec("SUGGEST_LOW", "cctv-bot", "number", 0.40, 0.30, 0.60, 0.01),
    "SUGGEST_MARGIN": EditableSpec("SUGGEST_MARGIN", "cctv-bot", "number", 0.10, 0.05, 0.25, 0.01),
    "AUTO_TEMPLATE_MAX": EditableSpec("AUTO_TEMPLATE_MAX", "cctv-bot", "count", 25, 5, 50, 1),
    "UNKNOWN_REPEAT": EditableSpec("UNKNOWN_REPEAT", "cctv-bot", "time", 120, 30, 600, 10),
    "UNKNOWN_SCORE_JUMP": EditableSpec(
        "UNKNOWN_SCORE_JUMP", "cctv-bot", "number", 0.10, 0.05, 0.30, 0.01
    ),
    "KNOWN_REPEAT": EditableSpec("KNOWN_REPEAT", "cctv-bot", "time", 300, 60, 900, 30),
    "SUGGEST_REPEAT": EditableSpec("SUGGEST_REPEAT", "cctv-bot", "time", 300, 60, 900, 30),
    "MAX_FACES_PER_WINDOW": EditableSpec(
        "MAX_FACES_PER_WINDOW", "cctv-bot", "count", 5, 1, 10, 1
    ),
    # Motion keys (service = "cctv-motion", unit = "cctv-motion.service") — 12 keys
    "STILL_TIMEOUT_UNKNOWN": EditableSpec(
        "STILL_TIMEOUT_UNKNOWN", "cctv-motion", "time", 180, 60, 600, 30
    ),
    "STILL_TIMEOUT_KNOWN": EditableSpec(
        "STILL_TIMEOUT_KNOWN", "cctv-motion", "time", 600, 120, 1800, 60
    ),
    "PERSIST_POLL": EditableSpec("PERSIST_POLL", "cctv-motion", "time", 8, 3, 25, 1),
    "PERSIST_EMPTY_STOP": EditableSpec("PERSIST_EMPTY_STOP", "cctv-motion", "count", 2, 1, 5, 1),
    "COOLDOWN": EditableSpec("COOLDOWN", "cctv-motion", "time", 120, 30, 600, 30),
    "POPUP_W": EditableSpec("POPUP_W", "cctv-motion", "count", 320, 240, 640, 20),
    "POPUP_H": EditableSpec("POPUP_H", "cctv-motion", "count", 180, 135, 360, 15),
    "POPUP_TITLE_SIZE": EditableSpec("POPUP_TITLE_SIZE", "cctv-motion", "count", 11, 9, 20, 1),
    "POPUP_CORNER_RADIUS": EditableSpec(
        "POPUP_CORNER_RADIUS", "cctv-motion", "count", 12, 0, 24, 1
    ),
    "MIN_RATIO": EditableSpec("MIN_RATIO", "cctv-motion", "number", 0.006, 0.002, 0.050, 0.001),
    "YOLO_CONF": EditableSpec("YOLO_CONF", "cctv-motion", "number", 0.35, 0.20, 0.60, 0.05),
    "DEBOUNCE_FRAMES": EditableSpec("DEBOUNCE_FRAMES", "cctv-motion", "count", 2, 1, 5, 1),
}

RestartRunner = Callable[[str], tuple[bool, str | None]]
HealthChecker = Callable[[str, float | None], tuple[bool, str | None]]


class SettingsValidationError(Exception):
    """Raised when submitted settings changes fail schema or cross-field validation."""

    def __init__(self, errors: list[dict[str, str]]) -> None:
        super().__init__("validation failed")
        self.errors = errors


class BackupNotFoundError(Exception):
    """Raised when a requested backup ID is invalid, unsafe, or does not exist."""


class ApplyRollbackError(Exception):
    """Raised when apply or rollback fails restart/healthcheck and reverts."""

    def __init__(
        self,
        errors: list[str],
        rolled_back: bool,
        backup_id: str | None,
        audit_id: str,
    ) -> None:
        super().__init__("apply failed; rolled back")
        self.errors = errors
        self.rolled_back = rolled_back
        self.backup_id = backup_id
        self.audit_id = audit_id


def now_wib_str() -> str:
    """Return current WIB timestamp formatted as YYYY-MM-DD HH:MM:SS."""
    return datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")


def _now_backup_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")


def _ensure_dir_0700(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    _ensure_dir_0700(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _safe_mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _coerce_single_value(
    spec: EditableSpec, raw_value: Any
) -> tuple[int | float | None, str | None]:
    """Validate and coerce one editable setting value."""
    if isinstance(raw_value, bool):
        return None, "boolean value is not allowed"
    if raw_value is None or not isinstance(raw_value, (int, float)):
        return None, "value must be a number"

    fval = float(raw_value)
    if not math.isfinite(fval):
        return None, "value must be finite"

    if spec.is_int:
        if isinstance(raw_value, float) and not raw_value.is_integer():
            return None, "value must be an integer"
        val: int | float = int(raw_value)
    else:
        val = round(fval, 6)

    if val < spec.min_val or val > spec.max_val:
        return None, f"value must be between {spec.min_val} and {spec.max_val}"

    return val, None


def _check_cross_field(
    merged: dict[str, int | float],
    touched_keys: set[str],
) -> list[dict[str, str]]:
    """Evaluate cross-field constraints on merged effective values."""
    errors: list[dict[str, str]] = []

    suggest_low = merged.get("SUGGEST_LOW")
    known_sim = merged.get("KNOWN_SIM")
    auto_learn_sim = merged.get("AUTO_LEARN_SIM")
    still_unknown = merged.get("STILL_TIMEOUT_UNKNOWN")
    still_known = merged.get("STILL_TIMEOUT_KNOWN")

    if suggest_low is not None and known_sim is not None and suggest_low > known_sim:
        key = "SUGGEST_LOW" if "SUGGEST_LOW" in touched_keys else "KNOWN_SIM"
        errors.append(
            {
                "key": key,
                "error": "SUGGEST_LOW must be less than or equal to KNOWN_SIM",
            }
        )

    if known_sim is not None and auto_learn_sim is not None and known_sim >= auto_learn_sim:
        key = "KNOWN_SIM" if "KNOWN_SIM" in touched_keys else "AUTO_LEARN_SIM"
        errors.append(
            {
                "key": key,
                "error": "KNOWN_SIM must be strictly less than AUTO_LEARN_SIM",
            }
        )

    if (
        still_known is not None
        and still_unknown is not None
        and still_known < still_unknown
    ):
        key = (
            "STILL_TIMEOUT_KNOWN"
            if "STILL_TIMEOUT_KNOWN" in touched_keys
            else "STILL_TIMEOUT_UNKNOWN"
        )
        errors.append(
            {
                "key": key,
                "error": "STILL_TIMEOUT_KNOWN must be greater than or equal to STILL_TIMEOUT_UNKNOWN",
            }
        )

    return errors


def validate_changes(
    changes: Any,
    current_effective: dict[str, int | float],
) -> tuple[dict[str, int | float], list[dict[str, str]]]:
    """Validate a dict of proposed setting overrides against current effective values."""
    if not isinstance(changes, dict) or len(changes) == 0:
        return {}, [{"key": "_all", "error": "changes must be a non-empty object"}]

    coerced: dict[str, int | float] = {}
    errors: list[dict[str, str]] = []

    for key, raw_val in changes.items():
        if not isinstance(key, str) or key not in EDITABLE_SPECS:
            if isinstance(key, str) and key in READONLY_KEYS:
                errors.append({"key": key, "error": "key is read-only"})
            else:
                errors.append({"key": str(key), "error": "unknown setting key"})
            continue

        val, err = _coerce_single_value(EDITABLE_SPECS[key], raw_val)
        if err is not None or val is None:
            errors.append({"key": key, "error": err or "invalid value"})
            continue
        coerced[key] = val

    merged = {**current_effective, **coerced}
    cross_errors = _check_cross_field(merged, set(coerced.keys()))
    if cross_errors:
        # Avoid duplicate errors for keys that already failed per-key validation.
        existing_error_keys = {e["key"] for e in errors}
        for err_item in cross_errors:
            if err_item["key"] not in existing_error_keys:
                errors.append(err_item)

    if errors:
        return {}, errors
    return coerced, []


def _parse_override_values(
    raw_values: dict[str, Any],
) -> tuple[dict[str, int | float], dict[str, str]]:
    """Safely load valid editable overrides, falling back to defaults on invalid entries."""
    effective: dict[str, int | float] = {k: s.default for k, s in EDITABLE_SPECS.items()}
    sources: dict[str, str] = {k: "default" for k in EDITABLE_SPECS}

    accepted: dict[str, int | float] = {}
    for key, raw_val in raw_values.items():
        spec = EDITABLE_SPECS.get(key)
        if spec is None:
            continue
        val, err = _coerce_single_value(spec, raw_val)
        if err is None and val is not None:
            accepted[key] = val

    merged = {**effective, **accepted}
    cross_errors = _check_cross_field(merged, set(accepted.keys()))
    if cross_errors:
        invalid_cross_keys: set[str] = set()
        for err_item in cross_errors:
            invalid_cross_keys.add(err_item["key"])
        # If the first offending key didn't originate from the file, revert related pair keys.
        for bad_pair_key in ("SUGGEST_LOW", "KNOWN_SIM", "AUTO_LEARN_SIM"):
            if merged["SUGGEST_LOW"] > merged["KNOWN_SIM"] or merged["KNOWN_SIM"] >= merged["AUTO_LEARN_SIM"]:
                if bad_pair_key in accepted and bad_pair_key in invalid_cross_keys:
                    accepted.pop(bad_pair_key, None)
                    merged[bad_pair_key] = effective[bad_pair_key]
        if merged["SUGGEST_LOW"] > merged["KNOWN_SIM"] or merged["KNOWN_SIM"] >= merged["AUTO_LEARN_SIM"]:
            for k in ("SUGGEST_LOW", "KNOWN_SIM", "AUTO_LEARN_SIM"):
                accepted.pop(k, None)
        if merged["STILL_TIMEOUT_KNOWN"] < merged["STILL_TIMEOUT_UNKNOWN"]:
            for k in ("STILL_TIMEOUT_KNOWN", "STILL_TIMEOUT_UNKNOWN"):
                accepted.pop(k, None)

    for key, val in accepted.items():
        effective[key] = val
        sources[key] = "file"

    return effective, sources


def load_effective_values(
    settings_file: Path,
) -> tuple[int | None, dict[str, int | float], dict[str, str]]:
    """Read settings_file safely and return (store_version, effective_values, sources)."""
    defaults = {k: s.default for k, s in EDITABLE_SPECS.items()}
    default_sources = {k: "default" for k in EDITABLE_SPECS}

    if not settings_file.is_file():
        return None, defaults, default_sources

    try:
        data = json.loads(settings_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, defaults, default_sources

    if not isinstance(data, dict):
        return None, defaults, default_sources

    version_raw = data.get("version")
    store_version = (
        version_raw
        if isinstance(version_raw, int) and not isinstance(version_raw, bool)
        else None
    )

    values_raw = data.get("values")
    if not isinstance(values_raw, dict):
        return store_version, defaults, default_sources

    effective, sources = _parse_override_values(values_raw)
    return store_version, effective, sources


def read_audit_history(audit_file: Path, limit: int = DEFAULT_AUDIT_LIMIT) -> list[dict[str, Any]]:
    """Return newest-first audit entries clamped to 1..200."""
    clamped = max(1, min(MAX_AUDIT_LIMIT, int(limit)))
    if not audit_file.is_file():
        return []

    entries: list[dict[str, Any]] = []
    try:
        raw_lines = audit_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []

    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(item, dict):
            entries.append(item)

    entries.reverse()
    return entries[:clamped]


def _default_restart_runner(unit: str) -> tuple[bool, str | None]:
    if unit not in ALLOWED_SERVICES:
        return False, f"unit not allowed: {unit}"
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "restart", unit],
            shell=False,
            capture_output=True,
            text=True,
            timeout=RESTART_TIMEOUT_SECONDS,
            check=False,
        )
    except Exception as exc:
        return False, f"restart failed for {unit}: {exc}"

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        return False, f"restart failed for {unit}: {detail}"
    return True, None


def _is_unit_active(unit: str) -> bool:
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            shell=False,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception:
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "active"


def _make_default_health_checker(
    bot_logs_dir: Path,
    motion_events_path: Path,
    timeout_seconds: float = HEALTH_TIMEOUT_SECONDS,
    poll_interval: float = HEALTH_POLL_INTERVAL_SECONDS,
) -> HealthChecker:
    def _check(unit: str, pre_restart_mtime: float | None) -> tuple[bool, str | None]:
        if unit not in ALLOWED_SERVICES:
            return False, f"unit not allowed: {unit}"

        target_path = (
            bot_logs_dir / "status.json"
            if unit == "cctv-bot.service"
            else motion_events_path
        )
        deadline = time.monotonic() + timeout_seconds
        consecutive_active = 0

        while time.monotonic() <= deadline:
            if _is_unit_active(unit):
                consecutive_active += 1
            else:
                consecutive_active = 0

            cur_mtime = _safe_mtime(target_path)
            refreshed = cur_mtime is not None and (
                pre_restart_mtime is None or cur_mtime > pre_restart_mtime
            )

            if consecutive_active >= HEALTH_CONSECUTIVE_REQUIRED and refreshed:
                return True, None

            time.sleep(poll_interval)

        return False, f"healthcheck timed out for {unit}"

    return _check


def _affected_services(keys: list[str]) -> list[str]:
    units = {EDITABLE_SPECS[k].unit for k in keys if k in EDITABLE_SPECS}
    return [u for u in SERVICE_ORDER if u in units]


class SettingsStore:
    """Thread-safe guarded settings store supporting apply, audit, backups, and rollback."""

    def __init__(
        self,
        settings: Settings,
        restart_runner: RestartRunner | None = None,
        health_checker: HealthChecker | None = None,
    ) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._restart_runner = restart_runner or _default_restart_runner
        self._health_checker = health_checker or _make_default_health_checker(
            settings.bot_logs_dir,
            settings.motion_events_path,
        )

    @property
    def settings_file(self) -> Path:
        return self._settings.settings_file

    @property
    def backup_dir(self) -> Path:
        return self._settings.settings_backup_dir

    @property
    def audit_file(self) -> Path:
        return self._settings.settings_audit_file

    def load_effective(self) -> tuple[int | None, dict[str, int | float], dict[str, str]]:
        return load_effective_values(self.settings_file)

    def read_history(self, limit: int = DEFAULT_AUDIT_LIMIT) -> list[dict[str, Any]]:
        return read_audit_history(self.audit_file, limit=limit)

    def _create_backup(self) -> str:
        _ensure_dir_0700(self.backup_dir)
        backup_id = f"{_now_backup_stamp()}_{secrets.token_hex(3)}"
        backup_path = self.backup_dir / f"{backup_id}.json"

        if self.settings_file.is_file():
            content = self.settings_file.read_bytes()
        else:
            content = (
                json.dumps(
                    {"initial": True, "created_at": now_wib_str()},
                    indent=2,
                )
                + "\n"
            ).encode("utf-8")

        _atomic_write_bytes(backup_path, content, mode=0o600)
        self._prune_backups()
        return backup_id

    def _prune_backups(self) -> None:
        if not self.backup_dir.is_dir():
            return
        candidates: list[tuple[int, str, Path]] = []
        for entry in self.backup_dir.iterdir():
            if not entry.is_file() or entry.is_symlink() or entry.suffix != ".json":
                continue
            try:
                mtime_ns = entry.stat().st_mtime_ns
            except OSError:
                continue
            candidates.append((mtime_ns, entry.name, entry))

        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _mtime, _name, old_path in candidates[MAX_BACKUPS:]:
            try:
                old_path.unlink()
            except OSError:
                pass

    def _resolve_backup_path(self, backup_id: str) -> Path:
        if not isinstance(backup_id, str) or not BACKUP_ID_RE.match(backup_id):
            raise BackupNotFoundError("invalid backup id")
        if not self.backup_dir.is_dir():
            raise BackupNotFoundError("backup directory missing")

        root_real = os.path.realpath(str(self.backup_dir))
        candidate = self.backup_dir / f"{backup_id}.json"
        candidate_real = os.path.realpath(str(candidate))

        if os.path.commonpath([root_real, candidate_real]) != root_real:
            raise BackupNotFoundError("backup path escapes directory")
        if not os.path.isfile(candidate_real):
            raise BackupNotFoundError("backup not found")
        return Path(candidate_real)

    def _append_audit(
        self,
        *,
        audit_id: str,
        action: str,
        changes: list[dict[str, Any]],
        services: list[str],
        result: str,
        backup_id: str | None,
        note: str = "",
    ) -> None:
        _ensure_dir_0700(self.audit_file.parent)
        entry = {
            "id": audit_id,
            "ts": now_wib_str(),
            "actor": "dashboard",
            "action": action,
            "changes": changes,
            "services": services,
            "result": result,
            "backup_id": backup_id,
            "note": note,
        }
        line = (json.dumps(entry, separators=(",", ":")) + "\n").encode("utf-8")

        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
        fd = os.open(str(self.audit_file), flags, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        try:
            os.chmod(self.audit_file, 0o600)
        except OSError:
            pass

    def _read_existing_raw_values(self) -> dict[str, Any]:
        if not self.settings_file.is_file():
            return {}
        try:
            data = json.loads(self.settings_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if isinstance(data, dict) and isinstance(data.get("values"), dict):
            return dict(data["values"])
        return {}

    def _serialize_store(self, values: dict[str, Any]) -> bytes:
        payload = {
            "version": STORE_VERSION,
            "updated_at": now_wib_str(),
            "updated_by": "dashboard",
            "values": values,
        }
        return (json.dumps(payload, indent=2) + "\n").encode("utf-8")

    def _restore_previous_file(self, prev_existed: bool, prev_bytes: bytes | None) -> None:
        if prev_existed and prev_bytes is not None:
            _atomic_write_bytes(self.settings_file, prev_bytes, mode=0o600)
        else:
            try:
                self.settings_file.unlink()
            except FileNotFoundError:
                pass

    def _capture_pre_mtimes(self) -> dict[str, float | None]:
        return {
            "cctv-bot.service": _safe_mtime(self._settings.bot_logs_dir / "status.json"),
            "cctv-motion.service": _safe_mtime(self._settings.motion_events_path),
        }

    def _restart_and_verify(
        self, services: list[str], pre_mtimes: dict[str, float | None]
    ) -> list[str]:
        errors: list[str] = []
        for unit in services:
            if unit not in ALLOWED_SERVICES:
                errors.append(f"unit not allowed: {unit}")
                return errors
            ok, err = self._restart_runner(unit)
            if not ok:
                errors.append(err or f"restart failed for {unit}")
                return errors

        for unit in services:
            ok, err = self._health_checker(unit, pre_mtimes.get(unit))
            if not ok:
                errors.append(err or f"healthcheck failed for {unit}")
                return errors

        return errors

    def _best_effort_restart(self, services: list[str]) -> list[str]:
        errors: list[str] = []
        for unit in services:
            if unit not in ALLOWED_SERVICES:
                continue
            try:
                ok, err = self._restart_runner(unit)
                if not ok and err:
                    errors.append(f"rollback restart: {err}")
            except Exception as exc:
                errors.append(f"rollback restart error for {unit}: {exc}")
        return errors

    def apply(self, changes: Any) -> dict[str, Any]:
        """Validate, back up, persist, restart affected services, and auto-rollback on error."""
        with self._lock:
            _ver, current_effective, _sources = self.load_effective()
            coerced, val_errors = validate_changes(changes, current_effective)
            if val_errors:
                raise SettingsValidationError(val_errors)

            diff_list: list[dict[str, Any]] = [
                {"key": k, "old": current_effective[k], "new": new_val}
                for k, new_val in coerced.items()
            ]
            services = _affected_services(list(coerced.keys()))
            audit_id = secrets.token_hex(6)

            prev_existed = self.settings_file.is_file()
            prev_bytes = self.settings_file.read_bytes() if prev_existed else None
            pre_mtimes = self._capture_pre_mtimes()

            backup_id = self._create_backup()
            existing_raw = self._read_existing_raw_values()
            new_values = {**existing_raw, **coerced}

            try:
                _atomic_write_bytes(
                    self.settings_file, self._serialize_store(new_values), mode=0o600
                )
                run_errors = self._restart_and_verify(services, pre_mtimes)
            except Exception as exc:
                run_errors = [f"apply error: {exc}"]

            if run_errors:
                self._restore_previous_file(prev_existed, prev_bytes)
                rollback_errors = self._best_effort_restart(services)
                all_errors = run_errors + rollback_errors
                self._append_audit(
                    audit_id=audit_id,
                    action="apply",
                    changes=diff_list,
                    services=services,
                    result="rolled_back",
                    backup_id=backup_id,
                    note="; ".join(all_errors),
                )
                raise ApplyRollbackError(
                    errors=all_errors,
                    rolled_back=True,
                    backup_id=backup_id,
                    audit_id=audit_id,
                )

            self._append_audit(
                audit_id=audit_id,
                action="apply",
                changes=diff_list,
                services=services,
                result="ok",
                backup_id=backup_id,
                note="",
            )
            return {
                "ok": True,
                "changed": diff_list,
                "backup_id": backup_id,
                "restarted": services,
                "audit_id": audit_id,
            }

    def rollback(self, backup_id: str) -> dict[str, Any]:
        """Restore a chosen backup, restart affected services, and auto-revert on failure."""
        with self._lock:
            target_path = self._resolve_backup_path(backup_id)
            try:
                target_bytes = target_path.read_bytes()
                target_data = json.loads(target_bytes.decode("utf-8"))
            except (OSError, ValueError) as exc:
                raise BackupNotFoundError("backup unreadable") from exc

            if not isinstance(target_data, dict):
                raise BackupNotFoundError("invalid backup format")

            is_initial = bool(target_data.get("initial") is True)
            if is_initial:
                target_effective = {k: s.default for k, s in EDITABLE_SPECS.items()}
            else:
                raw_target_vals = target_data.get("values")
                if not isinstance(raw_target_vals, dict):
                    raise BackupNotFoundError("invalid backup format")
                target_effective, _ = _parse_override_values(raw_target_vals)

            _ver, current_effective, _sources = self.load_effective()
            diff_list: list[dict[str, Any]] = [
                {"key": k, "old": current_effective[k], "new": target_effective[k]}
                for k in EDITABLE_SPECS
                if current_effective[k] != target_effective[k]
            ]
            services = _affected_services([item["key"] for item in diff_list])
            audit_id = secrets.token_hex(6)

            prev_existed = self.settings_file.is_file()
            prev_bytes = self.settings_file.read_bytes() if prev_existed else None
            pre_mtimes = self._capture_pre_mtimes()

            pre_rollback_backup_id = self._create_backup()

            try:
                if is_initial:
                    try:
                        self.settings_file.unlink()
                    except FileNotFoundError:
                        pass
                else:
                    _atomic_write_bytes(self.settings_file, target_bytes, mode=0o600)

                run_errors = self._restart_and_verify(services, pre_mtimes)
            except Exception as exc:
                run_errors = [f"rollback error: {exc}"]

            if run_errors:
                self._restore_previous_file(prev_existed, prev_bytes)
                rollback_errors = self._best_effort_restart(services)
                all_errors = run_errors + rollback_errors
                self._append_audit(
                    audit_id=audit_id,
                    action="rollback",
                    changes=diff_list,
                    services=services,
                    result="rolled_back",
                    backup_id=pre_rollback_backup_id,
                    note=f"target={backup_id}; " + "; ".join(all_errors),
                )
                raise ApplyRollbackError(
                    errors=all_errors,
                    rolled_back=True,
                    backup_id=pre_rollback_backup_id,
                    audit_id=audit_id,
                )

            self._append_audit(
                audit_id=audit_id,
                action="rollback",
                changes=diff_list,
                services=services,
                result="ok",
                backup_id=pre_rollback_backup_id,
                note=f"restored from {backup_id}",
            )
            return {
                "ok": True,
                "changed": diff_list,
                "backup_id": pre_rollback_backup_id,
                "restarted": services,
                "audit_id": audit_id,
            }
