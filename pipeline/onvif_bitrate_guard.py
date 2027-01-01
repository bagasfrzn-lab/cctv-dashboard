#!/usr/bin/env python3
"""Keep Camera main-stream BitrateLimit at desired value (ONVIF), re-apply after camera-side reset."""
import re, os, time, json, base64, hashlib, subprocess, sys
from datetime import datetime, timezone

DESIRED_DEFAULT = 4096
CAMERA_STATE_FILE = os.environ.get("CCTV_CAMERA_STATE_FILE", "/opt/cctv/.config/cctv/camera.json")


def desired_bitrate():
    """Desired main BitrateLimit: from camera.json values.CAMERA_BITRATE_LIMIT (512..8192), else 4096."""
    try:
        with open(CAMERA_STATE_FILE) as f:
            v = (json.load(f).get("values") or {}).get("CAMERA_BITRATE_LIMIT")
        iv = int(v)
        if 512 <= iv <= 8192:
            return iv
    except Exception:
        pass
    return DESIRED_DEFAULT
CFG = "/opt/cctv/cctv-motion/go2rtc.yaml"
LOG = "/opt/cctv/cctv-motion/logs/bitrate_guard.log"
URL = "http://192.0.2.41:8000/onvif/media_service"

def log(msg):
    with open(LOG, "a") as f:
        f.write(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")

def creds():
    txt = open(CFG).read()
    m = re.search(r"rtsp://([^:@]+):([^@]+)@10\.10\.10\.41", txt)
    return m.group(1), m.group(2)

def soap(inner, user, pw):
    nonce = os.urandom(16)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    dig = base64.b64encode(hashlib.sha1(nonce + created.encode() + pw.encode()).digest()).decode()
    wsse = ('<s:Header><wsse:Security xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd" '
            'xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"><wsse:UsernameToken>'
            f'<wsse:Username>{user}</wsse:Username><wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{dig}</wsse:Password>'
            f'<wsse:Nonce>{base64.b64encode(nonce).decode()}</wsse:Nonce><wsu:Created>{created}</wsu:Created>'
            '</wsse:UsernameToken></wsse:Security></s:Header>')
    env = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
           + wsse + '<s:Body>' + inner + '</s:Body></s:Envelope>')
    p = subprocess.run(['curl', '-s', '--max-time', '8', '-H', 'Content-Type: text/xml; charset=utf-8', '-d', env, URL],
                       capture_output=True, text=True, timeout=12)
    b = re.search(r'<s:Body>(.*)</s:Body>', re.sub(r'\s+', ' ', p.stdout))
    return b.group(1) if b else p.stdout

def get_cfg(user, pw):
    b = soap('<trt:GetVideoEncoderConfiguration xmlns:trt="http://www.onvif.org/ver10/media/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">'
             '<trt:ConfigurationToken>V_ENC_000</trt:ConfigurationToken></trt:GetVideoEncoderConfiguration>', user, pw)
    return re.search(r'(<trt:Configuration.*?</trt:Configuration>)', b, re.S).group(1)

def main():
    try:
        user, pw = creds()
        DESIRED = desired_bitrate()
        cfg = get_cfg(user, pw)
        cur = int(re.search(r'<tt:BitrateLimit>(\d+)</tt:BitrateLimit>', cfg).group(1))
        if cur == DESIRED:
            return 0
        new = re.sub(r'<tt:BitrateLimit>\d+</tt:BitrateLimit>', f'<tt:BitrateLimit>{DESIRED}</tt:BitrateLimit>', cfg)
        r = soap('<trt:SetVideoEncoderConfiguration xmlns:trt="http://www.onvif.org/ver10/media/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">'
                 + new + '<trt:ForcePersistence>true</trt:ForcePersistence></trt:SetVideoEncoderConfiguration>', user, pw)
        ok = 'Fault' not in r
        time.sleep(1)
        rb = int(re.search(r'<tt:BitrateLimit>(\d+)</tt:BitrateLimit>', get_cfg(user, pw)).group(1))
        log(f"bitrate {cur} -> re-apply {DESIRED}: set_ok={ok} readback={rb}")
        return 0 if rb == DESIRED else 1
    except Exception as e:
        log(f"ERR {e!r}")
        return 1

if __name__ == '__main__':
    sys.exit(main())
