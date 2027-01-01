"""Shared offline import helpers and dependency stubs for pipeline tests.

Heavy runtime dependencies (cv2, onnxruntime, insightface, psutil, requests,
telegram) are stubbed so pipeline/bot.py and pipeline/motion.py can be imported
without touching /opt/cctv, live cameras, PiPup, Telegram, or SQLite DBs.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

import pytest

PIPELINE_DIR = Path(__file__).resolve().parent.parent


def _make_stub_module(name: str, attrs: dict[str, Any] | None = None) -> types.ModuleType:
    mod = types.ModuleType(name)
    if attrs:
        for k, v in attrs.items():
            setattr(mod, k, v)
    return mod


def _stub_common_deps(monkeypatch: pytest.MonkeyPatch, tmp_root: Path) -> None:
    """Install lightweight stubs for optional/heavy runtime dependencies."""
    bot_base = tmp_root / "cctv-bot"
    motion_base = tmp_root / "cctv-motion"
    config_dir = tmp_root / "config"
    bot_base.mkdir(parents=True, exist_ok=True)
    motion_base.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)

    cv2_stub = _make_stub_module("cv2", {"setNumThreads": lambda *a, **kw: None})
    class _DummySessionOptions:
        intra_op_num_threads = 1
        inter_op_num_threads = 1

    class _DummyInferenceSession:
        def __init__(self, *a, **kw):
            pass

        def get_inputs(self):
            return [types.SimpleNamespace(name="images")]

        def run(self, *a, **kw):
            raise RuntimeError("offline test: inference disabled")

    ort_stub = _make_stub_module(
        "onnxruntime",
        {
            "SessionOptions": _DummySessionOptions,
            "InferenceSession": _DummyInferenceSession,
        },
    )
    insightface_stub = _make_stub_module("insightface")
    psutil_stub = _make_stub_module("psutil", {"Process": object})

    class _DummySession:
        def get(self, *a, **kw):
            raise RuntimeError("offline test: network disabled")

        def post(self, *a, **kw):
            raise RuntimeError("offline test: network disabled")

    requests_stub = _make_stub_module(
        "requests",
        {
            "Session": _DummySession,
            "get": _DummySession().get,
            "post": _DummySession().post,
        },
    )
    telegram_stub = _make_stub_module("telegram")

    class _DummyFaceEngine:
        def __init__(self, *a, **kw):
            pass

    face_stub = _make_stub_module(
        "face",
        {
            "FaceEngine": _DummyFaceEngine,
            "match": lambda *a, **kw: None,
            "match_ranked": lambda *a, **kw: [],
        },
    )

    fake_profile = {
        "site": {"name": "Test Site", "language": "en", "utc_offset_hours": 7},
        "paths": {
            "bot_base": str(bot_base),
            "motion_base": str(motion_base),
            "config_dir": str(config_dir),
        },
        "urls": {
            "motion": "http://127.0.0.1:8099",
            "go2rtc": "http://127.0.0.1:1984",
            "pipup": "http://127.0.0.1:7979",
        },
        "telegram": {"chat_id": 0},
    }
    site_profile_stub = _make_stub_module(
        "site_profile",
        {"load_site_profile": lambda *a, **kw: fake_profile},
    )
    settings_loader_stub = _make_stub_module(
        "settings_loader",
        {"load_settings": lambda *a, **kw: {}},
    )

    stubs = {
        "cv2": cv2_stub,
        "onnxruntime": ort_stub,
        "insightface": insightface_stub,
        "psutil": psutil_stub,
        "requests": requests_stub,
        "telegram": telegram_stub,
        "face": face_stub,
        "site_profile": site_profile_stub,
        "settings_loader": settings_loader_stub,
    }
    for name, mod in stubs.items():
        monkeypatch.setitem(sys.modules, name, mod)

    # Prevent bot/motion from importing real /opt/cctv/cctv-settings
    monkeypatch.setenv("CCTV_CAPTURE_MODE", "presence")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")


def _load_module(mod_name: str, filename: str) -> types.ModuleType:
    path = PIPELINE_DIR / filename
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def bot_mod(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> types.ModuleType:
    """Import pipeline/bot.py offline with isolated tmp_path directories."""
    _stub_common_deps(monkeypatch, tmp_path)
    # Remove any prior test instance so module globals start clean.
    sys.modules.pop("pipeline_bot_under_test", None)
    mod = _load_module("pipeline_bot_under_test", "bot.py")
    yield mod
    sys.modules.pop("pipeline_bot_under_test", None)


@pytest.fixture
def motion_mod(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> types.ModuleType:
    """Import pipeline/motion.py offline with isolated tmp_path directories."""
    _stub_common_deps(monkeypatch, tmp_path)
    sys.modules.pop("pipeline_motion_under_test", None)
    mod = _load_module("pipeline_motion_under_test", "motion.py")
    yield mod
    sys.modules.pop("pipeline_motion_under_test", None)
