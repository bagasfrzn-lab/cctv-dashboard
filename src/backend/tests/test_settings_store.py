"""Unit tests for app.settings_store (Phase 2A guarded settings store)."""

from __future__ import annotations

import json
import math
import stat
from pathlib import Path
from typing import Any

import pytest

from app.config import load_settings
from app.settings_store import (
    EDITABLE_SPECS,
    READONLY_KEYS,
    STORE_VERSION,
    ApplyRollbackError,
    BackupNotFoundError,
    SettingsStore,
    load_effective_values,
    read_audit_history,
    validate_changes,
)


def _make_settings(fixture_env: dict[str, Any], tmp_path: Path, allow_writes: bool = True):
    env = {
        **fixture_env["env"],
        "CCTV_DASH_SETTINGS_FILE": str(tmp_path / "cfg" / "settings.json"),
        "CCTV_DASH_SETTINGS_BACKUP_DIR": str(tmp_path / "cfg" / "settings.backups"),
        "CCTV_DASH_SETTINGS_AUDIT_FILE": str(tmp_path / "cfg" / "settings_audit.jsonl"),
        "CCTV_DASH_ALLOW_WRITES": "1" if allow_writes else "0",
    }
    return load_settings(env)


def _defaults() -> dict[str, int | float]:
    return {k: s.default for k, s in EDITABLE_SPECS.items()}


def test_editable_spec_counts_and_services() -> None:
    assert len(EDITABLE_SPECS) == 24
    bot_keys = [k for k, s in EDITABLE_SPECS.items() if s.service == "cctv-bot"]
    motion_keys = [k for k, s in EDITABLE_SPECS.items() if s.service == "cctv-motion"]
    assert len(bot_keys) == 12
    assert len(motion_keys) == 12
    assert set(bot_keys).isdisjoint(motion_keys)
    assert set(EDITABLE_SPECS).isdisjoint(READONLY_KEYS)


@pytest.mark.parametrize("key", sorted(EDITABLE_SPECS.keys()))
def test_validate_every_editable_key_bounds_and_types(key: str) -> None:
    spec = EDITABLE_SPECS[key]
    current = _defaults()

    # Below min
    _, errs = validate_changes({key: spec.min_val - spec.step}, current)
    assert any(e["key"] == key for e in errs)

    # Above max
    _, errs = validate_changes({key: spec.max_val + spec.step}, current)
    assert any(e["key"] == key for e in errs)

    # Invalid types
    for bad in ("0.5", True, False, None, math.nan, math.inf, -math.inf):
        _, errs = validate_changes({key: bad}, current)
        assert any(e["key"] == key for e in errs), f"{key} accepted {bad!r}"

    # Fractional float rejected for count and integer-valued time keys
    if spec.is_int:
        frac = float(spec.default) + 0.5
        if spec.min_val <= frac <= spec.max_val:
            _, errs = validate_changes({key: frac}, current)
            assert any(e["key"] == key for e in errs)
        # Integer-valued float coerced to int
        coerced, errs = validate_changes({key: float(spec.default)}, current)
        assert errs == []
        assert coerced[key] == spec.default
        assert isinstance(coerced[key], int)
    else:
        coerced, errs = validate_changes({key: spec.default}, current)
        assert errs == []
        assert isinstance(coerced[key], float)


@pytest.mark.parametrize("ro_key", sorted(READONLY_KEYS))
def test_validate_rejects_readonly_keys(ro_key: str) -> None:
    _, errs = validate_changes({ro_key: 1}, _defaults())
    assert len(errs) == 1
    assert errs[0]["key"] == ro_key
    assert "read-only" in errs[0]["error"]


def test_validate_rejects_unknown_and_empty() -> None:
    _, errs = validate_changes({"DOES_NOT_EXIST": 1}, _defaults())
    assert errs == [{"key": "DOES_NOT_EXIST", "error": "unknown setting key"}]

    _, errs = validate_changes({}, _defaults())
    assert errs[0]["key"] == "_all"

    _, errs = validate_changes(["KNOWN_SIM"], _defaults())
    assert errs[0]["key"] == "_all"


def test_validate_cross_field_rules() -> None:
    base = _defaults()

    # SUGGEST_LOW > KNOWN_SIM
    _, errs = validate_changes({"SUGGEST_LOW": 0.55}, base)
    assert any(e["key"] == "SUGGEST_LOW" for e in errs)

    # Multi-key SUGGEST_LOW > KNOWN_SIM
    _, errs = validate_changes({"SUGGEST_LOW": 0.48, "KNOWN_SIM": 0.45}, base)
    assert any("SUGGEST_LOW" in e["error"] for e in errs)

    # Boundary SUGGEST_LOW == KNOWN_SIM is allowed
    coerced, errs = validate_changes({"SUGGEST_LOW": 0.50}, base)
    assert errs == []
    assert coerced["SUGGEST_LOW"] == 0.50

    # KNOWN_SIM >= AUTO_LEARN_SIM (both equal and greater)
    for val in (0.65, 0.70):
        _, errs = validate_changes({"KNOWN_SIM": val}, base)
        assert any("AUTO_LEARN_SIM" in e["error"] for e in errs)

    # Multi-key KNOWN_SIM >= AUTO_LEARN_SIM
    _, errs = validate_changes({"KNOWN_SIM": 0.60, "AUTO_LEARN_SIM": 0.60}, base)
    assert any("AUTO_LEARN_SIM" in e["error"] for e in errs)

    # STILL_TIMEOUT_KNOWN < STILL_TIMEOUT_UNKNOWN
    _, errs = validate_changes({"STILL_TIMEOUT_UNKNOWN": 630}, base)
    assert any(e["key"] == "STILL_TIMEOUT_UNKNOWN" or "STILL_TIMEOUT_KNOWN" in e["error"] for e in errs)

    _, errs = validate_changes({"STILL_TIMEOUT_KNOWN": 120}, base)
    assert any("STILL_TIMEOUT_KNOWN" in e["error"] for e in errs)

    # Boundary STILL_TIMEOUT_KNOWN == STILL_TIMEOUT_UNKNOWN is allowed
    coerced, errs = validate_changes(
        {"STILL_TIMEOUT_UNKNOWN": 300, "STILL_TIMEOUT_KNOWN": 300}, base
    )
    assert errs == []
    assert coerced["STILL_TIMEOUT_UNKNOWN"] == 300
    assert coerced["STILL_TIMEOUT_KNOWN"] == 300


def test_load_effective_missing_corrupt_and_invalid_overrides(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    ver, eff, src = load_effective_values(missing)
    assert ver is None
    assert eff["KNOWN_SIM"] == 0.50
    assert all(v == "default" for v in src.values())

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not-json", encoding="utf-8")
    ver, eff, src = load_effective_values(corrupt)
    assert ver is None
    assert all(v == "default" for v in src.values())

    mixed = tmp_path / "mixed.json"
    mixed.write_text(
        json.dumps(
            {
                "version": 1,
                "values": {
                    "KNOWN_SIM": 0.52,
                    "KNOWN_MARGIN": 9.99,  # out of range -> ignored
                    "POPUP_W": 320.5,  # non-integer -> ignored
                    "AUTO_TEMPLATE_MAX": True,  # bool -> ignored
                    "ROI": [[0, 0]],  # read-only -> ignored
                    "UNKNOWN_KEY": 123,  # unknown -> ignored
                },
            }
        ),
        encoding="utf-8",
    )
    ver, eff, src = load_effective_values(mixed)
    assert ver == 1
    assert eff["KNOWN_SIM"] == 0.52
    assert src["KNOWN_SIM"] == "file"
    assert eff["KNOWN_MARGIN"] == 0.12
    assert src["KNOWN_MARGIN"] == "default"
    assert eff["POPUP_W"] == 320
    assert src["POPUP_W"] == "default"
    assert eff["AUTO_TEMPLATE_MAX"] == 25
    assert src["AUTO_TEMPLATE_MAX"] == "default"


def test_apply_permissions_order_backups_and_audit(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings = _make_settings(fixture_env, tmp_path)
    restarted: list[str] = []
    checked: list[str] = []

    store = SettingsStore(
        settings,
        restart_runner=lambda u: (restarted.append(u) or True, None),
        health_checker=lambda u, _m: (checked.append(u) or True, None),
    )

    # First apply touches both services (motion key listed first to verify deterministic order)
    res = store.apply({"PERSIST_POLL": 10, "KNOWN_SIM": 0.52})
    assert res["ok"] is True
    assert res["restarted"] == ["cctv-bot.service", "cctv-motion.service"]
    assert restarted == ["cctv-bot.service", "cctv-motion.service"]
    assert checked == ["cctv-bot.service", "cctv-motion.service"]

    # File permissions: dir 0700, file 0600
    assert stat.S_IMODE(settings.settings_file.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(settings.settings_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(settings.settings_backup_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(settings.settings_audit_file.stat().st_mode) == 0o600

    # File content schema
    data = json.loads(settings.settings_file.read_text(encoding="utf-8"))
    assert data["version"] == STORE_VERSION
    assert data["updated_by"] == "dashboard"
    assert data["values"] == {"PERSIST_POLL": 10, "KNOWN_SIM": 0.52}

    # Initial backup marker created when file did not exist before
    init_backup = settings.settings_backup_dir / f"{res['backup_id']}.json"
    assert init_backup.is_file()
    assert json.loads(init_backup.read_text(encoding="utf-8"))["initial"] is True

    # Bot-only apply restarts only cctv-bot.service
    restarted.clear()
    res2 = store.apply({"KNOWN_REPEAT": 360})
    assert res2["restarted"] == ["cctv-bot.service"]
    assert restarted == ["cctv-bot.service"]

    # Audit log newest-first
    history = read_audit_history(settings.settings_audit_file, limit=50)
    assert len(history) == 2
    assert history[0]["id"] == res2["audit_id"]
    assert history[0]["action"] == "apply"
    assert history[0]["result"] == "ok"
    assert history[0]["actor"] == "dashboard"
    assert history[1]["id"] == res["audit_id"]
    assert history[1]["backup_id"] == res["backup_id"]


def test_backup_pruning_keeps_last_10(fixture_env: dict[str, Any], tmp_path: Path) -> None:
    settings = _make_settings(fixture_env, tmp_path)
    store = SettingsStore(
        settings,
        restart_runner=lambda _u: (True, None),
        health_checker=lambda _u, _m: (True, None),
    )

    for i in range(13):
        store.apply({"POPUP_TITLE_SIZE": 9 + (i % 10)})

    backups = list(settings.settings_backup_dir.glob("*.json"))
    assert len(backups) == 10


def test_apply_restart_and_health_failures_auto_rollback(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings = _make_settings(fixture_env, tmp_path)

    # Case 1: file did not exist prior; restart failure removes newly written file
    restart_calls: list[str] = []

    def fail_restart(unit: str) -> tuple[bool, str | None]:
        restart_calls.append(unit)
        if len(restart_calls) == 1:
            return False, "systemctl exit 1"
        return True, None

    store_fail_restart = SettingsStore(
        settings,
        restart_runner=fail_restart,
        health_checker=lambda _u, _m: (True, None),
    )
    with pytest.raises(ApplyRollbackError) as exc_info:
        store_fail_restart.apply({"KNOWN_SIM": 0.55})

    assert exc_info.value.rolled_back is True
    assert not settings.settings_file.exists()
    assert len(restart_calls) == 2  # initial attempt + rollback restart
    hist = read_audit_history(settings.settings_audit_file)
    assert hist[0]["result"] == "rolled_back"

    # Case 2: existing file preserved when healthcheck fails
    ok_store = SettingsStore(
        settings,
        restart_runner=lambda _u: (True, None),
        health_checker=lambda _u, _m: (True, None),
    )
    ok_store.apply({"KNOWN_SIM": 0.52})
    before_bytes = settings.settings_file.read_bytes()

    rollback_restarts: list[str] = []
    fail_health_store = SettingsStore(
        settings,
        restart_runner=lambda u: (rollback_restarts.append(u) or True, None),
        health_checker=lambda _u, _m: (False, "healthcheck timed out"),
    )
    with pytest.raises(ApplyRollbackError) as exc_info2:
        fail_health_store.apply({"KNOWN_SIM": 0.60})

    assert exc_info2.value.rolled_back is True
    assert settings.settings_file.read_bytes() == before_bytes
    assert rollback_restarts == ["cctv-bot.service", "cctv-bot.service"]
    hist2 = read_audit_history(settings.settings_audit_file)
    assert hist2[0]["result"] == "rolled_back"
    assert "healthcheck timed out" in hist2[0]["note"]


def test_rollback_happy_path_initial_and_traversal(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings = _make_settings(fixture_env, tmp_path)
    store = SettingsStore(
        settings,
        restart_runner=lambda _u: (True, None),
        health_checker=lambda _u, _m: (True, None),
    )

    first = store.apply({"KNOWN_SIM": 0.53})
    second = store.apply({"KNOWN_SIM": 0.58})

    # Rollback to backup created before second apply (restores 0.53)
    rb1 = store.rollback(second["backup_id"])
    assert rb1["ok"] is True
    assert rb1["restarted"] == ["cctv-bot.service"]
    _, eff, _ = store.load_effective()
    assert eff["KNOWN_SIM"] == 0.53

    # Rollback to initial marker backup removes settings file
    rb2 = store.rollback(first["backup_id"])
    assert rb2["ok"] is True
    assert not settings.settings_file.exists()
    _, eff, src = store.load_effective()
    assert eff["KNOWN_SIM"] == 0.50
    assert src["KNOWN_SIM"] == "default"

    # Traversal and invalid IDs rejected
    outside = tmp_path / "evil.json"
    outside.write_text('{"version":1,"values":{}}', encoding="utf-8")
    for bad_id in ("../evil", "a/b", "evil.json", "", ".."):
        with pytest.raises(BackupNotFoundError):
            store.rollback(bad_id)

    # Symlink escaping backup dir rejected
    link = settings.settings_backup_dir / "escape.json"
    link.symlink_to(outside)
    with pytest.raises(BackupNotFoundError):
        store.rollback("escape")
