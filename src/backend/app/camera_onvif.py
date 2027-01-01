"""Pure-stdlib ONVIF SOAP 1.2 client and Phase 2B CameraManager."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import os
import secrets
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from xml.sax.saxutils import escape as xml_escape

import httpx

from app.config import Settings

WIB = timezone(timedelta(hours=7))

ONVIF_TIMEOUT_SECONDS = 5.0
INFO_CACHE_TTL_SECONDS = 2.0
DEFAULT_SETTLE_SECONDS = 2.0
DEFAULT_BITRATE_LIMIT = 4096
DEFAULT_PROFILE_TOKEN = "PROFILE_000"
DEFAULT_VIDEO_SOURCE_TOKEN = "V_SRC_000"
MAIN_ENCODER_TOKEN = "V_ENC_000"
SUB_ENCODER_TOKEN = "V_ENC_001"
STREAM_TO_ENCODER_TOKEN: dict[str, str] = {
    "main": MAIN_ENCODER_TOKEN,
    "sub": SUB_ENCODER_TOKEN,
}

GUARD_EXTRA_SECONDS = 15.0
AUTO_RETURN_OFF_UNTIL_SECONDS = 86400.0
MAX_AUDIT_LIMIT = 200
DEFAULT_AUDIT_LIMIT = 50

DEFAULT_ROI_POLYGON: list[list[float]] = [
    [0.5, 0.345],
    [1.0, 0.345],
    [1.0, 0.469],
    [0.5, 0.469],
]
ROI_MIN_POINTS = 3
ROI_MAX_POINTS = 8
ROI_MIN_AREA = 0.0001

PAN_TILT_VELOCITY_SPACE = "http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace"
ZOOM_VELOCITY_SPACE = "http://www.onvif.org/ver10/tptz/ZoomSpaces/VelocityGenericSpace"

SOAP_ENV_NS = "http://www.w3.org/2003/05/soap-envelope"
WSSE_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
PASSWORD_DIGEST_TYPE = (
    "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0"
    "#PasswordDigest"
)
BASE64_ENCODING_TYPE = (
    "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0"
    "#Base64Binary"
)
TT_NS = "http://www.onvif.org/ver10/schema"
TRT_NS = "http://www.onvif.org/ver10/media/wsdl"
TPTZ_NS = "http://www.onvif.org/ver20/ptz/wsdl"
TIMG_NS = "http://www.onvif.org/ver20/imaging/wsdl"

_STRIP_ENCODER_TAGS: frozenset[str] = frozenset({"Multicast", "SessionTimeout", "UseCount"})
_SENSITIVE_KEY_PARTS: tuple[str, ...] = ("password", "secret", "token_secret", "passwd")

TransportFn = Callable[[str, str, str | None], Awaitable[tuple[int, str]]]


class CameraUnreachableError(Exception):
    """Raised when the camera cannot be reached or returns HTTP 5xx."""


class CameraRejectedError(Exception):
    """Raised when the camera returns a SOAP Fault or fails readback verification."""

    def __init__(self, message: str = "camera rejected settings", errors: list[str] | None = None):
        super().__init__(message)
        self.errors: list[str] = list(errors or [message])


def _shoelace_area(points: list[list[float]]) -> float:
    n = len(points)
    total = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return abs(total) * 0.5


def validate_roi_polygon(polygon: Any) -> tuple[list[list[float]] | None, list[str]]:
    """Validate normalized ROI polygon: 3..8 finite [x, y] points in [0, 1] with area >= 0.0001."""
    if not isinstance(polygon, list):
        return None, ["polygon must be a list of [x, y] points"]
    if not (ROI_MIN_POINTS <= len(polygon) <= ROI_MAX_POINTS):
        return None, [
            f"polygon must have between {ROI_MIN_POINTS} and {ROI_MAX_POINTS} points"
        ]

    errors: list[str] = []
    cleaned: list[list[float]] = []
    for idx, pt in enumerate(polygon):
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            errors.append(f"point {idx} must be a 2-element [x, y] pair")
            continue
        x_raw, y_raw = pt[0], pt[1]
        if isinstance(x_raw, bool) or not isinstance(x_raw, (int, float)):
            errors.append(f"point {idx}.x must be a finite number")
            continue
        if isinstance(y_raw, bool) or not isinstance(y_raw, (int, float)):
            errors.append(f"point {idx}.y must be a finite number")
            continue
        x = float(x_raw)
        y = float(y_raw)
        if not math.isfinite(x) or not math.isfinite(y):
            errors.append(f"point {idx} coordinates must be finite")
            continue
        if not (0.0 <= x <= 1.0) or not (0.0 <= y <= 1.0):
            errors.append(f"point {idx} coordinates must be within 0..1")
            continue
        cleaned.append([x, y])

    if errors:
        return None, errors

    area = _shoelace_area(cleaned)
    if area < ROI_MIN_AREA:
        return None, [f"polygon area must be >= {ROI_MIN_AREA} (got {area:.6f})"]

    return cleaned, []


def _wib_now() -> str:
    return datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")


def _local(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    if ":" in tag:
        return tag.rsplit(":", 1)[1]
    return tag


def _find_first(elem: ET.Element | None, name: str) -> ET.Element | None:
    if elem is None:
        return None
    for node in elem.iter():
        if _local(node.tag) == name:
            return node
    return None


def _find_all(elem: ET.Element | None, name: str) -> list[ET.Element]:
    if elem is None:
        return []
    return [node for node in elem.iter() if _local(node.tag) == name]


def _child(elem: ET.Element | None, name: str) -> ET.Element | None:
    if elem is None:
        return None
    for node in list(elem):
        if _local(node.tag) == name:
            return node
    return None


def _text(elem: ET.Element | None, name: str, default: str | None = None) -> str | None:
    found = _child(elem, name)
    if found is None or found.text is None:
        return default
    return found.text.strip()


def _deep_text(elem: ET.Element | None, name: str, default: str | None = None) -> str | None:
    found = _find_first(elem, name)
    if found is None or found.text is None:
        return default
    return found.text.strip()


def _to_int(val: str | None) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(float(val))
    except ValueError:
        return None


def _to_float(val: str | None) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except ValueError:
        return None


def _ensure_child(parent: ET.Element, name: str, ns: str = TT_NS) -> ET.Element:
    existing = _child(parent, name)
    if existing is not None:
        return existing
    return ET.SubElement(parent, f"{{{ns}}}{name}")


def _set_child_text(parent: ET.Element, name: str, value: str, ns: str = TT_NS) -> ET.Element:
    node = _ensure_child(parent, name, ns=ns)
    node.text = value
    return node


def _strip_elements(elem: ET.Element, names: frozenset[str]) -> None:
    for child in list(elem):
        if _local(child.tag) in names:
            elem.remove(child)
        else:
            _strip_elements(child, names)


def _extract_fault_reason(root: ET.Element) -> str | None:
    fault = _find_first(root, "Fault")
    if fault is None:
        return None
    reason_text = _deep_text(fault, "Text") or _deep_text(fault, "faultstring")
    code = _deep_text(fault, "Value") or _deep_text(fault, "faultcode")
    if reason_text and code:
        return f"{code}: {reason_text}"
    return reason_text or code or "SOAP Fault"


def _build_wsse_header(username: str, password: str) -> str:
    if not username:
        return ""
    nonce_bytes = os.urandom(16)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    digest_raw = hashlib.sha1(
        nonce_bytes + created.encode("utf-8") + password.encode("utf-8")
    ).digest()
    digest_b64 = base64.b64encode(digest_raw).decode("ascii")
    nonce_b64 = base64.b64encode(nonce_bytes).decode("ascii")
    user_esc = xml_escape(username)
    return (
        f'<wsse:Security xmlns:wsse="{WSSE_NS}" xmlns:wsu="{WSU_NS}" '
        f's:mustUnderstand="1">'
        f"<wsse:UsernameToken>"
        f"<wsse:Username>{user_esc}</wsse:Username>"
        f'<wsse:Password Type="{PASSWORD_DIGEST_TYPE}">{digest_b64}</wsse:Password>'
        f'<wsse:Nonce EncodingType="{BASE64_ENCODING_TYPE}">{nonce_b64}</wsse:Nonce>'
        f"<wsu:Created>{created}</wsu:Created>"
        f"</wsse:UsernameToken>"
        f"</wsse:Security>"
    )


def _build_soap_envelope(body_xml: str, username: str = "", password: str = "") -> str:
    header_inner = _build_wsse_header(username, password)
    header_xml = f"<s:Header>{header_inner}</s:Header>" if header_inner else "<s:Header/>"
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<s:Envelope xmlns:s="{SOAP_ENV_NS}" '
        f'xmlns:tt="{TT_NS}" '
        f'xmlns:trt="{TRT_NS}" '
        f'xmlns:tptz="{TPTZ_NS}" '
        f'xmlns:timg="{TIMG_NS}">'
        f"{header_xml}"
        f"<s:Body>{body_xml}</s:Body>"
        f"</s:Envelope>"
    )


def _parse_encoder_config(cfg: ET.Element | None) -> dict[str, Any]:
    if cfg is None:
        return {
            "resolution": None,
            "fps": None,
            "bitrate_kbps": None,
            "gov_length": None,
            "quality": None,
            "encoding_interval": None,
        }
    res = _child(cfg, "Resolution")
    width = _to_int(_text(res, "Width"))
    height = _to_int(_text(res, "Height"))
    resolution = f"{width}x{height}" if width is not None and height is not None else None

    rc = _child(cfg, "RateControl")
    fps = _to_int(_text(rc, "FrameRateLimit"))
    bitrate_kbps = _to_int(_text(rc, "BitrateLimit"))
    encoding_interval = _to_int(_text(rc, "EncodingInterval"))

    h264 = _child(cfg, "H264")
    gov_length = _to_int(_text(h264, "GovLength"))

    quality_raw = _to_float(_text(cfg, "Quality"))
    quality: int | float | None
    if quality_raw is None:
        quality = None
    elif quality_raw.is_integer():
        quality = int(quality_raw)
    else:
        quality = quality_raw

    return {
        "resolution": resolution,
        "fps": fps,
        "bitrate_kbps": bitrate_kbps,
        "gov_length": gov_length,
        "quality": quality,
        "encoding_interval": encoding_interval,
    }


def _parse_encoder_options(root: ET.Element) -> dict[str, Any]:
    opts = _find_first(root, "Options")
    if opts is None:
        return {
            "fps": [1, 30],
            "gov_length": [10, 100],
            "quality": [0, 100],
            "resolutions": [],
            "h264_profiles": [],
        }

    q_range = _child(opts, "QualityRange")
    q_min = _to_int(_text(q_range, "Min"))
    q_max = _to_int(_text(q_range, "Max"))

    h264 = _child(opts, "H264")
    fps_range = _child(h264, "FrameRateRange")
    gov_range = _child(h264, "GovLengthRange")

    resolutions: list[str] = []
    for res in _find_all(h264, "ResolutionsAvailable"):
        w = _to_int(_text(res, "Width"))
        h = _to_int(_text(res, "Height"))
        if w is not None and h is not None:
            label = f"{w}x{h}"
            if label not in resolutions:
                resolutions.append(label)

    h264_profiles: list[str] = []
    for prof in _find_all(h264, "H264ProfilesSupported"):
        if prof.text and prof.text.strip():
            val = prof.text.strip()
            if val not in h264_profiles:
                h264_profiles.append(val)

    return {
        "fps": [
            _to_int(_text(fps_range, "Min")) if _to_int(_text(fps_range, "Min")) is not None else 1,
            _to_int(_text(fps_range, "Max")) if _to_int(_text(fps_range, "Max")) is not None else 30,
        ],
        "gov_length": [
            _to_int(_text(gov_range, "Min")) if _to_int(_text(gov_range, "Min")) is not None else 10,
            _to_int(_text(gov_range, "Max")) if _to_int(_text(gov_range, "Max")) is not None else 100,
        ],
        "quality": [
            q_min if q_min is not None else 0,
            q_max if q_max is not None else 100,
        ],
        "resolutions": resolutions,
        "h264_profiles": h264_profiles,
    }


def _parse_imaging_settings(img: ET.Element | None) -> dict[str, Any]:
    if img is None:
        return {}
    bl = _child(img, "BacklightCompensation")
    exp = _child(img, "Exposure")
    wdr = _child(img, "WideDynamicRange")
    wb = _child(img, "WhiteBalance")
    return {
        "brightness": _to_int(_text(img, "Brightness")),
        "contrast": _to_int(_text(img, "Contrast")),
        "saturation": _to_int(_text(img, "Saturation")),
        "sharpness": _to_int(_text(img, "Sharpness")),
        "backlight": _text(bl, "Mode"),
        "exposure": {
            "mode": _text(exp, "Mode"),
            "min_exposure_time": _to_int(_text(exp, "MinExposureTime")),
            "max_exposure_time": _to_int(_text(exp, "MaxExposureTime")),
            "min_gain": _to_int(_text(exp, "MinGain")),
            "max_gain": _to_int(_text(exp, "MaxGain")),
        },
        "ir_cut": _text(img, "IrCutFilter"),
        "wdr": {
            "mode": _text(wdr, "Mode"),
            "level": _to_int(_text(wdr, "Level")),
        },
        "white_balance": _text(wb, "Mode"),
    }


def _flatten_imaging_for_compare(parsed: dict[str, Any]) -> dict[str, Any]:
    exp = parsed.get("exposure") or {}
    wdr = parsed.get("wdr") or {}
    return {
        "brightness": parsed.get("brightness"),
        "contrast": parsed.get("contrast"),
        "saturation": parsed.get("saturation"),
        "sharpness": parsed.get("sharpness"),
        "backlight": parsed.get("backlight"),
        "wdr": wdr.get("mode"),
        "wdr_level": wdr.get("level"),
        "ir_cut": parsed.get("ir_cut"),
        "max_exposure_time": exp.get("max_exposure_time"),
        "max_gain": exp.get("max_gain"),
        "white_balance": parsed.get("white_balance"),
    }


def _redact_secrets(obj: Any, secret: str) -> Any:
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(part in kl for part in _SENSITIVE_KEY_PARTS):
                cleaned[k] = "***"
            else:
                cleaned[k] = _redact_secrets(v, secret)
        return cleaned
    if isinstance(obj, list):
        return [_redact_secrets(item, secret) for item in obj]
    if isinstance(obj, str) and secret and secret in obj:
        return obj.replace(secret, "***")
    return obj


def _atomic_write_json(
    path: Path,
    payload: dict[str, Any],
    *,
    file_mode: int = 0o600,
    dir_mode: int = 0o700,
) -> None:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(parent, dir_mode)
    except OSError:
        pass

    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, file_mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _append_jsonl_secure(
    path: Path,
    entry: dict[str, Any],
    *,
    file_mode: int = 0o600,
    dir_mode: int = 0o700,
) -> None:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(parent, dir_mode)
    except OSError:
        pass

    line = json.dumps(entry, ensure_ascii=False) + "\n"
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, file_mode)
    try:
        os.chmod(path, file_mode)
    except OSError:
        pass
    try:
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    except Exception:
        raise


class OnvifCameraClient:
    """Async SOAP 1.2 ONVIF client with injectable transport for testing."""

    def __init__(
        self,
        base_url: str,
        username: str = "",
        password: str = "",
        *,
        transport: TransportFn | None = None,
        timeout: float = ONVIF_TIMEOUT_SECONDS,
    ) -> None:
        self.base_url = base_url.rstrip("/") + "/"
        self.username = username
        self.password = password
        self._transport = transport
        self.timeout = timeout

    def service_url(self, service: str) -> str:
        """Return the full endpoint URL for a named ONVIF service."""
        return f"{self.base_url}{service.lstrip('/')}"

    @property
    def media_service(self) -> str:
        return self.service_url("media_service")

    @property
    def ptz_service(self) -> str:
        return self.service_url("ptz_service")

    @property
    def image_service(self) -> str:
        return self.service_url("image_service")

    @property
    def device_service(self) -> str:
        return self.service_url("device_service")

    async def _default_transport(
        self, url: str, body: str, soap_action: str | None
    ) -> tuple[int, str]:
        content_type = "application/soap+xml; charset=utf-8"
        if soap_action:
            content_type += f'; action="{soap_action}"'
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    url,
                    content=body.encode("utf-8"),
                    headers={"Content-Type": content_type},
                )
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError, OSError) as exc:
            raise CameraUnreachableError("camera unreachable") from exc
        except httpx.HTTPError as exc:
            raise CameraUnreachableError("camera unreachable") from exc
        return resp.status_code, resp.text

    async def _call(
        self,
        service: str,
        body_xml: str,
        soap_action: str | None = None,
    ) -> ET.Element:
        url = self.service_url(service)
        envelope = _build_soap_envelope(body_xml, self.username, self.password)
        transport = self._transport or self._default_transport
        try:
            status_code, response_text = await transport(url, envelope, soap_action)
        except CameraUnreachableError:
            raise
        except CameraRejectedError:
            raise
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError, OSError) as exc:
            raise CameraUnreachableError("camera unreachable") from exc

        if status_code >= 500:
            raise CameraUnreachableError(f"camera HTTP {status_code}")

        try:
            root = ET.fromstring(response_text)
        except ET.ParseError as exc:
            if status_code >= 400:
                raise CameraRejectedError(
                    "camera rejected settings", errors=[f"HTTP {status_code}"]
                ) from exc
            raise CameraRejectedError(
                "camera rejected settings", errors=["invalid SOAP XML response"]
            ) from exc

        fault_reason = _extract_fault_reason(root)
        if fault_reason is not None:
            raise CameraRejectedError("camera rejected settings", errors=[fault_reason])

        if status_code >= 400:
            raise CameraRejectedError(
                "camera rejected settings", errors=[f"HTTP {status_code}"]
            )

        return root

    async def get_profiles(self) -> list[dict[str, Any]]:
        root = await self._call(
            "media_service",
            "<trt:GetProfiles/>",
            "http://www.onvif.org/ver10/media/wsdl/GetProfiles",
        )
        profiles: list[dict[str, Any]] = []
        for prof in _find_all(root, "Profiles"):
            token = prof.attrib.get("token", "")
            name = _text(prof, "Name") or token
            vs_cfg = _child(prof, "VideoSourceConfiguration")
            vs_token = _text(vs_cfg, "SourceToken") or DEFAULT_VIDEO_SOURCE_TOKEN
            ve_cfg = _child(prof, "VideoEncoderConfiguration")
            enc_token = ve_cfg.attrib.get("token", "") if ve_cfg is not None else ""
            profiles.append(
                {
                    "token": token,
                    "name": name,
                    "video_source": vs_token,
                    "encoder_token": enc_token,
                    "encoder": _parse_encoder_config(ve_cfg),
                }
            )
        return profiles

    async def get_encoder_configuration_xml(self, encoder_token: str) -> ET.Element:
        token_esc = xml_escape(encoder_token)
        root = await self._call(
            "media_service",
            (
                "<trt:GetVideoEncoderConfiguration>"
                f"<trt:ConfigurationToken>{token_esc}</trt:ConfigurationToken>"
                "</trt:GetVideoEncoderConfiguration>"
            ),
            "http://www.onvif.org/ver10/media/wsdl/GetVideoEncoderConfiguration",
        )
        cfg = _find_first(root, "Configuration")
        if cfg is None:
            raise CameraRejectedError(
                "camera rejected settings",
                errors=[f"missing encoder configuration for {encoder_token}"],
            )
        return cfg

    async def get_encoder_options(self, profile_token: str = DEFAULT_PROFILE_TOKEN) -> dict[str, Any]:
        token_esc = xml_escape(profile_token)
        root = await self._call(
            "media_service",
            (
                "<trt:GetVideoEncoderConfigurationOptions>"
                f"<trt:ProfileToken>{token_esc}</trt:ProfileToken>"
                "</trt:GetVideoEncoderConfigurationOptions>"
            ),
            "http://www.onvif.org/ver10/media/wsdl/GetVideoEncoderConfigurationOptions",
        )
        return _parse_encoder_options(root)

    async def get_ptz_info(self, profile_token: str = DEFAULT_PROFILE_TOKEN) -> dict[str, Any]:
        nodes_root = await self._call(
            "ptz_service",
            "<tptz:GetNodes/>",
            "http://www.onvif.org/ver20/ptz/wsdl/GetNodes",
        )
        cfgs_root = await self._call(
            "ptz_service",
            "<tptz:GetConfigurations/>",
            "http://www.onvif.org/ver20/ptz/wsdl/GetConfigurations",
        )
        presets = await self.get_presets(profile_token)

        node_elem = _find_first(nodes_root, "PTZNode")
        node_token = node_elem.attrib.get("token") if node_elem is not None else None
        spaces_elem = _find_first(node_elem, "SupportedPTZSpaces")

        pt_range = [-1, 1]
        zoom_range = [0, 1]
        abs_pt = _find_first(spaces_elem, "AbsolutePanTiltPositionSpace")
        if abs_pt is not None:
            xr = _child(abs_pt, "XRange")
            mn = _to_float(_text(xr, "Min"))
            mx = _to_float(_text(xr, "Max"))
            if mn is not None and mx is not None:
                pt_range = [int(mn) if mn.is_integer() else mn, int(mx) if mx.is_integer() else mx]
        abs_z = _find_first(spaces_elem, "AbsoluteZoomPositionSpace")
        if abs_z is not None:
            xr = _child(abs_z, "XRange")
            mn = _to_float(_text(xr, "Min"))
            mx = _to_float(_text(xr, "Max"))
            if mn is not None and mx is not None:
                zoom_range = [
                    int(mn) if mn.is_integer() else mn,
                    int(mx) if mx.is_integer() else mx,
                ]

        cfg_elem = _find_first(cfgs_root, "PTZConfiguration")
        cfg_token = cfg_elem.attrib.get("token") if cfg_elem is not None else None

        return {
            "node": node_token,
            "configuration": cfg_token,
            "spaces": {
                "absolute_pan_tilt": pt_range,
                "absolute_zoom": zoom_range,
            },
            "presets": presets,
        }

    async def get_presets(self, profile_token: str = DEFAULT_PROFILE_TOKEN) -> list[dict[str, str]]:
        token_esc = xml_escape(profile_token)
        root = await self._call(
            "ptz_service",
            f"<tptz:GetPresets><tptz:ProfileToken>{token_esc}</tptz:ProfileToken></tptz:GetPresets>",
            "http://www.onvif.org/ver20/ptz/wsdl/GetPresets",
        )
        presets: list[dict[str, str]] = []
        for elem in _find_all(root, "Preset"):
            token = elem.attrib.get("token", "").strip()
            name = (_text(elem, "Name") or "").strip()
            if token:
                presets.append({"token": token, "name": name or token})
        return presets

    async def get_imaging_settings_xml(
        self, video_source_token: str = DEFAULT_VIDEO_SOURCE_TOKEN
    ) -> ET.Element:
        token_esc = xml_escape(video_source_token)
        root = await self._call(
            "image_service",
            (
                "<timg:GetImagingSettings>"
                f"<timg:VideoSourceToken>{token_esc}</timg:VideoSourceToken>"
                "</timg:GetImagingSettings>"
            ),
            "http://www.onvif.org/ver20/imaging/wsdl/GetImagingSettings",
        )
        img = _find_first(root, "ImagingSettings")
        if img is None:
            raise CameraRejectedError(
                "camera rejected settings", errors=["missing imaging settings"]
            )
        return img

    async def get_imaging_settings(
        self, video_source_token: str = DEFAULT_VIDEO_SOURCE_TOKEN
    ) -> dict[str, Any]:
        img_elem = await self.get_imaging_settings_xml(video_source_token)
        return _parse_imaging_settings(img_elem)

    async def get_info(self) -> dict[str, Any]:
        profiles = await self.get_profiles()
        primary_profile = profiles[0]["token"] if profiles else DEFAULT_PROFILE_TOKEN
        video_source_token = (
            profiles[0]["video_source"] if profiles else DEFAULT_VIDEO_SOURCE_TOKEN
        )

        # Refresh explicit encoder configs for main/sub tokens if present.
        for prof in profiles:
            enc_token = prof.get("encoder_token")
            if enc_token in (MAIN_ENCODER_TOKEN, SUB_ENCODER_TOKEN):
                cfg_xml = await self.get_encoder_configuration_xml(enc_token)
                prof["encoder"] = _parse_encoder_config(cfg_xml)

        ptz = await self.get_ptz_info(primary_profile)
        encoder_options = await self.get_encoder_options(primary_profile)
        imaging = await self.get_imaging_settings(video_source_token)

        return {
            "reachable": True,
            "error": None,
            "device": {"profile": primary_profile},
            "ptz": ptz,
            "profiles": profiles,
            "encoder_options": encoder_options,
            "imaging": imaging,
        }

    async def continuous_move(
        self,
        profile_token: str,
        vx: float,
        vy: float,
        vz: float,
    ) -> None:
        token_esc = xml_escape(profile_token)
        vel_parts: list[str] = []
        if vx != 0.0 or vy != 0.0 or vz == 0.0:
            vel_parts.append(
                f'<tt:PanTilt x="{vx:.3f}" y="{vy:.3f}" space="{PAN_TILT_VELOCITY_SPACE}"/>'
            )
        if vz != 0.0:
            vel_parts.append(f'<tt:Zoom x="{vz:.3f}" space="{ZOOM_VELOCITY_SPACE}"/>')
        body_xml = (
            "<tptz:ContinuousMove>"
            f"<tptz:ProfileToken>{token_esc}</tptz:ProfileToken>"
            f"<tptz:Velocity>{''.join(vel_parts)}</tptz:Velocity>"
            "<tptz:Timeout>PT5S</tptz:Timeout>"
            "</tptz:ContinuousMove>"
        )
        await self._call(
            "ptz_service",
            body_xml,
            "http://www.onvif.org/ver20/ptz/wsdl/ContinuousMove",
        )

    async def ptz_stop(self, profile_token: str) -> None:
        token_esc = xml_escape(profile_token)
        body_xml = (
            "<tptz:Stop>"
            f"<tptz:ProfileToken>{token_esc}</tptz:ProfileToken>"
            "<tptz:PanTilt>true</tptz:PanTilt>"
            "<tptz:Zoom>true</tptz:Zoom>"
            "</tptz:Stop>"
        )
        await self._call(
            "ptz_service",
            body_xml,
            "http://www.onvif.org/ver20/ptz/wsdl/Stop",
        )

    async def goto_preset(self, profile_token: str, preset_token: str) -> None:
        prof_esc = xml_escape(profile_token)
        preset_esc = xml_escape(preset_token)
        body_xml = (
            "<tptz:GotoPreset>"
            f"<tptz:ProfileToken>{prof_esc}</tptz:ProfileToken>"
            f"<tptz:PresetToken>{preset_esc}</tptz:PresetToken>"
            "</tptz:GotoPreset>"
        )
        await self._call(
            "ptz_service",
            body_xml,
            "http://www.onvif.org/ver20/ptz/wsdl/GotoPreset",
        )

    async def set_preset(
        self,
        profile_token: str,
        name: str,
        existing_token: str | None = None,
    ) -> str:
        prof_esc = xml_escape(profile_token)
        name_esc = xml_escape(name)
        token_part = (
            f"<tptz:PresetToken>{xml_escape(existing_token)}</tptz:PresetToken>"
            if existing_token
            else ""
        )
        body_xml = (
            "<tptz:SetPreset>"
            f"<tptz:ProfileToken>{prof_esc}</tptz:ProfileToken>"
            f"<tptz:PresetName>{name_esc}</tptz:PresetName>"
            f"{token_part}"
            "</tptz:SetPreset>"
        )
        root = await self._call(
            "ptz_service",
            body_xml,
            "http://www.onvif.org/ver20/ptz/wsdl/SetPreset",
        )
        token = _deep_text(root, "PresetToken") or existing_token
        if not token:
            raise CameraRejectedError(
                "camera rejected settings", errors=["camera did not return PresetToken"]
            )
        return token

    async def remove_preset(self, profile_token: str, preset_token: str) -> None:
        prof_esc = xml_escape(profile_token)
        preset_esc = xml_escape(preset_token)
        body_xml = (
            "<tptz:RemovePreset>"
            f"<tptz:ProfileToken>{prof_esc}</tptz:ProfileToken>"
            f"<tptz:PresetToken>{preset_esc}</tptz:PresetToken>"
            "</tptz:RemovePreset>"
        )
        await self._call(
            "ptz_service",
            body_xml,
            "http://www.onvif.org/ver20/ptz/wsdl/RemovePreset",
        )

    async def set_encoder_config(
        self,
        encoder_token: str,
        updates: dict[str, int],
    ) -> dict[str, Any]:
        cfg_elem = await self.get_encoder_configuration_xml(encoder_token)
        old_values = _parse_encoder_config(cfg_elem)

        # Update only provided fields while keeping all others intact.
        if "bitrate_kbps" in updates:
            rc = _ensure_child(cfg_elem, "RateControl")
            _set_child_text(rc, "BitrateLimit", str(int(updates["bitrate_kbps"])))
        if "fps" in updates:
            rc = _ensure_child(cfg_elem, "RateControl")
            _set_child_text(rc, "FrameRateLimit", str(int(updates["fps"])))
        if "gov_length" in updates:
            h264 = _ensure_child(cfg_elem, "H264")
            _set_child_text(h264, "GovLength", str(int(updates["gov_length"])))
        if "quality" in updates:
            _set_child_text(cfg_elem, "Quality", str(int(updates["quality"])))

        # Strip read-only / problematic elements before SetVideoEncoderConfiguration.
        _strip_elements(cfg_elem, _STRIP_ENCODER_TAGS)

        cfg_elem.tag = f"{{{TRT_NS}}}Configuration"
        cfg_xml = ET.tostring(cfg_elem, encoding="unicode")
        body_xml = (
            "<trt:SetVideoEncoderConfiguration>"
            f"{cfg_xml}"
            "<trt:ForcePersistence>true</trt:ForcePersistence>"
            "</trt:SetVideoEncoderConfiguration>"
        )
        await self._call(
            "media_service",
            body_xml,
            "http://www.onvif.org/ver10/media/wsdl/SetVideoEncoderConfiguration",
        )

        # Readback verification.
        rb_elem = await self.get_encoder_configuration_xml(encoder_token)
        readback = _parse_encoder_config(rb_elem)

        mismatches: list[str] = []
        for field, expected in updates.items():
            actual = readback.get(field)
            if actual is None or int(actual) != int(expected):
                mismatches.append(f"{field}: expected {expected}, got {actual}")
        if mismatches:
            raise CameraRejectedError("camera rejected settings", errors=mismatches)

        return {"old": old_values, "applied": dict(updates), "readback": readback}

    async def set_imaging_settings(
        self,
        video_source_token: str,
        updates: dict[str, Any],
    ) -> dict[str, Any]:
        img_elem = await self.get_imaging_settings_xml(video_source_token)
        old_parsed = _parse_imaging_settings(img_elem)

        # Merge only requested fields; preserve all unrelated existing XML nodes.
        for key in ("brightness", "contrast", "saturation", "sharpness"):
            if key in updates:
                _set_child_text(img_elem, key.capitalize(), str(int(updates[key])))
        if "backlight" in updates:
            bl = _ensure_child(img_elem, "BacklightCompensation")
            _set_child_text(bl, "Mode", str(updates["backlight"]))
        if "wdr" in updates or "wdr_level" in updates:
            wdr = _ensure_child(img_elem, "WideDynamicRange")
            if "wdr" in updates:
                _set_child_text(wdr, "Mode", str(updates["wdr"]))
            if "wdr_level" in updates:
                _set_child_text(wdr, "Level", str(int(updates["wdr_level"])))
        if "ir_cut" in updates:
            _set_child_text(img_elem, "IrCutFilter", str(updates["ir_cut"]))
        if "max_exposure_time" in updates or "max_gain" in updates:
            exp = _ensure_child(img_elem, "Exposure")
            if "max_exposure_time" in updates:
                _set_child_text(exp, "MaxExposureTime", str(int(updates["max_exposure_time"])))
            if "max_gain" in updates:
                _set_child_text(exp, "MaxGain", str(int(updates["max_gain"])))
        if "white_balance" in updates:
            wb = _ensure_child(img_elem, "WhiteBalance")
            _set_child_text(wb, "Mode", str(updates["white_balance"]))

        img_elem.tag = f"{{{TIMG_NS}}}ImagingSettings"
        img_xml = ET.tostring(img_elem, encoding="unicode")
        token_esc = xml_escape(video_source_token)
        body_xml = (
            "<timg:SetImagingSettings>"
            f"<timg:VideoSourceToken>{token_esc}</timg:VideoSourceToken>"
            f"{img_xml}"
            "<timg:ForcePersistence>true</timg:ForcePersistence>"
            "</timg:SetImagingSettings>"
        )
        await self._call(
            "image_service",
            body_xml,
            "http://www.onvif.org/ver20/imaging/wsdl/SetImagingSettings",
        )

        rb_elem = await self.get_imaging_settings_xml(video_source_token)
        readback = _parse_imaging_settings(rb_elem)
        flat_rb = _flatten_imaging_for_compare(readback)

        mismatches: list[str] = []
        for field, expected in updates.items():
            actual = flat_rb.get(field)
            if actual != expected:
                mismatches.append(f"{field}: expected {expected}, got {actual}")
        if mismatches:
            raise CameraRejectedError("camera rejected settings", errors=mismatches)

        return {"old": old_parsed, "applied": dict(updates), "readback": readback}


class CameraManager:
    """Coordinates ONVIF client, 2 s info cache, guard file, auto-return, camera.json, and audit."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: OnvifCameraClient | None = None,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        settle_seconds: float = DEFAULT_SETTLE_SECONDS,
        info_cache_ttl: float = INFO_CACHE_TTL_SECONDS,
    ) -> None:
        self.settings = settings
        self.client = client or OnvifCameraClient(
            base_url=settings.camera_onvif_url,
            username=settings.camera_user,
            password=settings.camera_password,
        )
        self._clock = clock or time.time
        self._sleep_fn = sleep_fn or asyncio.sleep
        self._settle_seconds = settle_seconds
        self._info_cache_ttl = info_cache_ttl

        self._info_cache: tuple[float, dict[str, Any]] | None = None
        self._return_at: float | None = None
        self._return_task: asyncio.Task[None] | None = None
        self._clear_task: asyncio.Task[None] | None = None

    def invalidate_cache(self) -> None:
        self._info_cache = None

    def now(self) -> float:
        return float(self._clock())

    async def sleep(self, seconds: float) -> None:
        await self._sleep_fn(max(0.0, seconds))

    def _read_camera_state_values(self) -> dict[str, Any]:
        path = self.settings.camera_state_file
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        values = data.get("values")
        if isinstance(values, dict):
            return dict(values)
        return {}

    def _write_camera_state_values(self, updates: dict[str, Any]) -> dict[str, Any]:
        values = self._read_camera_state_values()
        values.update(updates)
        payload = {
            "version": 1,
            "updated_at": _wib_now(),
            "values": values,
        }
        _atomic_write_json(self.settings.camera_state_file, payload, file_mode=0o600, dir_mode=0o700)
        return values

    def read_bitrate_state(self) -> dict[str, int]:
        values = self._read_camera_state_values()
        val = values.get("CAMERA_BITRATE_LIMIT")
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return {"desired": val}
        return {"desired": DEFAULT_BITRATE_LIMIT}

    def write_bitrate_state(self, bitrate_kbps: int) -> None:
        self._write_camera_state_values({"CAMERA_BITRATE_LIMIT": int(bitrate_kbps)})

    def read_auto_return(self) -> bool:
        values = self._read_camera_state_values()
        val = values.get("CAMERA_AUTO_RETURN")
        if isinstance(val, bool):
            return val
        return True

    def write_auto_return(self, enabled: bool) -> bool:
        flag = bool(enabled)
        self._write_camera_state_values({"CAMERA_AUTO_RETURN": flag})
        return flag

    def read_roi(self) -> dict[str, Any]:
        default_payload: dict[str, Any] = {
            "polygon": [list(pt) for pt in DEFAULT_ROI_POLYGON],
            "source": "default",
            "updated_at": None,
        }
        path = self.settings.camera_roi_file
        if not path.is_file():
            return default_payload
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default_payload
        if not isinstance(data, dict):
            return default_payload
        cleaned, errors = validate_roi_polygon(data.get("polygon"))
        if errors or cleaned is None:
            return default_payload
        updated_at = data.get("updated_at")
        return {
            "polygon": cleaned,
            "source": "file",
            "updated_at": updated_at if isinstance(updated_at, str) else None,
        }

    def write_roi(self, polygon: list[list[float]]) -> dict[str, Any]:
        updated_at = _wib_now()
        payload = {
            "version": 1,
            "polygon": polygon,
            "updated_at": updated_at,
        }
        _atomic_write_json(self.settings.camera_roi_file, payload, file_mode=0o600, dir_mode=0o700)
        return {"polygon": polygon, "updated_at": updated_at}

    def read_guard(self) -> dict[str, Any]:
        path = self.settings.camera_guard_file
        auto_return = self.read_auto_return()
        base = {
            "active": False,
            "until": None,
            "return_at": None,
            "auto_return": auto_return,
            "home_preset": self.settings.camera_home_preset,
            "return_seconds": self.settings.camera_return_seconds,
        }
        if not path.is_file():
            return base
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return base
        if not isinstance(data, dict):
            return base
        until = data.get("until")
        active = bool(data.get("active")) and (
            isinstance(until, (int, float)) and self.now() < float(until)
        )
        return {
            "active": active,
            "until": float(until) if active and isinstance(until, (int, float)) else None,
            "return_at": (
                float(data["return_at"])
                if active and isinstance(data.get("return_at"), (int, float))
                else None
            ),
            "auto_return": auto_return,
            "home_preset": self.settings.camera_home_preset,
            "return_seconds": self.settings.camera_return_seconds,
        }

    def write_guard_active(
        self,
        now: float | None = None,
        *,
        auto_return: bool | None = None,
    ) -> dict[str, Any]:
        ts = self.now() if now is None else float(now)
        if auto_return is None:
            auto_return = self.read_auto_return()
        if auto_return:
            return_at: float | None = ts + float(self.settings.camera_return_seconds)
            until = return_at + GUARD_EXTRA_SECONDS
        else:
            return_at = None
            until = ts + AUTO_RETURN_OFF_UNTIL_SECONDS
        payload = {
            "active": True,
            "until": until,
            "return_at": return_at,
            "reason": "ptz",
        }
        _atomic_write_json(self.settings.camera_guard_file, payload, file_mode=0o600, dir_mode=0o700)
        return {
            "active": True,
            "until": until,
            "return_at": return_at,
            "auto_return": auto_return,
            "home_preset": self.settings.camera_home_preset,
            "return_seconds": self.settings.camera_return_seconds,
        }

    def write_guard_stay(self, now: float | None = None) -> dict[str, Any]:
        """Cancel pending auto-return and keep guard active far in the future."""
        self.cancel_auto_return()
        ts = self.now() if now is None else float(now)
        until = ts + AUTO_RETURN_OFF_UNTIL_SECONDS
        payload = {
            "active": True,
            "until": until,
            "return_at": None,
            "reason": "ptz",
        }
        _atomic_write_json(self.settings.camera_guard_file, payload, file_mode=0o600, dir_mode=0o700)
        return {
            "active": True,
            "until": until,
            "return_at": None,
            "auto_return": self.read_auto_return(),
            "home_preset": self.settings.camera_home_preset,
            "return_seconds": self.settings.camera_return_seconds,
        }

    def write_guard_cleared(
        self,
        now: float | None = None,
        *,
        reason: str = "ptz",
    ) -> dict[str, Any]:
        ts = self.now() if now is None else float(now)
        payload = {
            "active": False,
            "until": ts - 1.0,
            "return_at": None,
            "reason": reason,
        }
        _atomic_write_json(self.settings.camera_guard_file, payload, file_mode=0o600, dir_mode=0o700)
        return {
            "active": False,
            "until": ts - 1.0,
            "return_at": None,
            "auto_return": self.read_auto_return(),
            "home_preset": self.settings.camera_home_preset,
            "return_seconds": self.settings.camera_return_seconds,
        }

    def append_audit(
        self,
        action: str,
        details: dict[str, Any] | None = None,
        *,
        result: str = "ok",
        note: str | None = None,
    ) -> dict[str, Any]:
        safe_details = _redact_secrets(details or {}, self.settings.camera_password)
        safe_note = _redact_secrets(note, self.settings.camera_password) if note else None
        entry = {
            "id": secrets.token_hex(8),
            "ts": _wib_now(),
            "actor": "dashboard",
            "action": action,
            "details": safe_details,
            "result": result,
            "note": safe_note,
        }
        _append_jsonl_secure(self.settings.camera_audit_file, entry, file_mode=0o600, dir_mode=0o700)
        return entry

    def read_audit(self, limit: int = DEFAULT_AUDIT_LIMIT) -> list[dict[str, Any]]:
        clamped = max(1, min(MAX_AUDIT_LIMIT, int(limit)))
        path = self.settings.camera_audit_file
        if not path.is_file():
            return []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        items: list[dict[str, Any]] = []
        for raw in reversed(lines):
            raw = raw.strip()
            if not raw:
                continue
            try:
                parsed = json.loads(raw)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                items.append(parsed)
            if len(items) >= clamped:
                break
        return items

    async def get_info_cached(self) -> dict[str, Any]:
        now = self.now()
        if self._info_cache is not None:
            cached_at, cached_payload = self._info_cache
            if (now - cached_at) < self._info_cache_ttl:
                return {
                    **cached_payload,
                    "guard": self.read_guard(),
                    "bitrate_state": self.read_bitrate_state(),
                    "writes_enabled": bool(self.settings.allow_camera_control),
                }

        try:
            info = await self.client.get_info()
            self._info_cache = (now, info)
            return {
                **info,
                "guard": self.read_guard(),
                "bitrate_state": self.read_bitrate_state(),
                "writes_enabled": bool(self.settings.allow_camera_control),
            }
        except (CameraUnreachableError, CameraRejectedError) as exc:
            error_msg = str(exc)
            if isinstance(exc, CameraRejectedError) and exc.errors:
                error_msg = "; ".join(exc.errors)
            return {
                "reachable": False,
                "error": _redact_secrets(error_msg, self.settings.camera_password),
                "writes_enabled": bool(self.settings.allow_camera_control),
                "device": None,
                "ptz": None,
                "profiles": [],
                "encoder_options": None,
                "imaging": None,
                "guard": self.read_guard(),
                "bitrate_state": self.read_bitrate_state(),
            }

    def schedule_auto_return(self, profile_token: str, return_at: float) -> None:
        self._cancel_clear_task()
        self._return_at = return_at
        if self._return_task is not None and not self._return_task.done():
            self._return_task.cancel()
        self._return_task = asyncio.create_task(self._auto_return_worker(profile_token))

    def schedule_home_clear(self) -> None:
        self._cancel_return_task()
        self._cancel_clear_task()
        self._clear_task = asyncio.create_task(self._home_clear_worker())

    def cancel_auto_return(self) -> None:
        self._cancel_return_task()
        self._return_at = None

    def _cancel_return_task(self) -> None:
        if self._return_task is not None and not self._return_task.done():
            self._return_task.cancel()
        self._return_task = None

    def _cancel_clear_task(self) -> None:
        if self._clear_task is not None and not self._clear_task.done():
            self._clear_task.cancel()
        self._clear_task = None

    async def _auto_return_worker(self, profile_token: str) -> None:
        try:
            while True:
                target = self._return_at
                if target is None:
                    return
                delay = target - self.now()
                if delay > 0:
                    await self.sleep(delay)
                    # Re-check in case another PTZ move pushed return_at forward.
                    continue
                break

            home_name = self.settings.camera_home_preset.strip().lower()
            try:
                presets = await self.client.get_presets(profile_token)
            except (CameraUnreachableError, CameraRejectedError) as exc:
                self.write_guard_cleared()
                self.append_audit(
                    "auto_return",
                    {"profile": profile_token, "home_preset": self.settings.camera_home_preset},
                    result="failed",
                    note=str(exc),
                )
                return

            home_preset = next(
                (p for p in presets if p.get("name", "").strip().lower() == home_name),
                None,
            )
            if home_preset is None:
                self.write_guard_cleared()
                self.append_audit(
                    "auto_return",
                    {"profile": profile_token, "home_preset": self.settings.camera_home_preset},
                    result="ok",
                    note="home_preset_missing",
                )
                return

            try:
                await self.client.goto_preset(profile_token, home_preset["token"])
            except (CameraUnreachableError, CameraRejectedError) as exc:
                self.write_guard_cleared()
                self.append_audit(
                    "auto_return",
                    {
                        "profile": profile_token,
                        "preset_token": home_preset["token"],
                        "preset_name": home_preset["name"],
                    },
                    result="failed",
                    note=str(exc),
                )
                return

            await self.sleep(self._settle_seconds)
            self.write_guard_cleared()
            self.append_audit(
                "auto_return",
                {
                    "profile": profile_token,
                    "preset_token": home_preset["token"],
                    "preset_name": home_preset["name"],
                },
                result="ok",
            )
        except asyncio.CancelledError:
            return
        finally:
            self._return_at = None

    async def _home_clear_worker(self) -> None:
        try:
            await self.sleep(self._settle_seconds)
            self.write_guard_cleared()
        except asyncio.CancelledError:
            return

    async def shutdown(self) -> None:
        tasks: list[asyncio.Task[None]] = []
        if self._return_task is not None and not self._return_task.done():
            self._return_task.cancel()
            tasks.append(self._return_task)
        if self._clear_task is not None and not self._clear_task.done():
            self._clear_task.cancel()
            tasks.append(self._clear_task)
        self._return_task = None
        self._clear_task = None
        self._return_at = None
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
