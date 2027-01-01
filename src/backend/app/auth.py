"""Authentication, session cookies, rate limiting, and CLI helpers."""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import secrets
import sys
import time
from collections import deque
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from app.config import Settings, get_settings

COOKIE_NAME = "cctv_session"
SESSION_USER = "admin"
PBKDF2_ALGO = "pbkdf2_sha256"
DEFAULT_ITERATIONS = 310_000

router = APIRouter()


class LoginRequest(BaseModel):
    password: str = ""


def hash_password(password: str, iterations: int = DEFAULT_ITERATIONS) -> str:
    """Hash a password with stdlib PBKDF2-HMAC-SHA256."""
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{PBKDF2_ALGO}${iterations}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored pbkdf2_sha256 hash in constant time."""
    if not password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != PBKDF2_ALGO:
        return False
    try:
        iterations = int(parts[1])
        if iterations <= 0:
            return False
        salt = bytes.fromhex(parts[2])
        expected = bytes.fromhex(parts[3])
    except ValueError:
        return False
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(derived, expected)


def generate_secret(nbytes: int = 32) -> str:
    """Generate a cryptographically random hex secret."""
    return secrets.token_hex(nbytes)


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def _sign(payload_b64: str, secret: str) -> str:
    digest = hmac.new(
        secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256
    ).digest()
    return _b64encode(digest)


def create_session_token(
    secret: str,
    user: str = SESSION_USER,
    ttl_seconds: int = 86400 * 7,
) -> tuple[str, str]:
    """Return (signed_token, sid)."""
    now = int(time.time())
    sid = secrets.token_hex(16)
    payload = {"user": user, "iat": now, "exp": now + ttl_seconds, "sid": sid}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64encode(raw)
    sig_b64 = _sign(payload_b64, secret)
    return f"{payload_b64}.{sig_b64}", sid


def verify_session_token(
    token: str | None,
    secret: str,
    revoked_sids: set[str],
) -> dict[str, Any] | None:
    """Return the decoded session payload if valid and not revoked, else None."""
    if not token or not secret:
        return None
    parts = token.split(".")
    if len(parts) != 2:
        return None
    payload_b64, sig_b64 = parts
    expected_sig = _sign(payload_b64, secret)
    if not hmac.compare_digest(sig_b64, expected_sig):
        return None
    try:
        payload = json.loads(_b64decode(payload_b64).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    exp = payload.get("exp")
    sid = payload.get("sid")
    user = payload.get("user")
    if not isinstance(exp, int) or exp <= int(time.time()):
        return None
    if not isinstance(sid, str) or not sid or sid in revoked_sids:
        return None
    if user != SESSION_USER:
        return None
    return payload


def _get_revoked_sids(request: Request) -> set[str]:
    revoked = getattr(request.app.state, "revoked_sids", None)
    if revoked is None:
        revoked = set()
        request.app.state.revoked_sids = revoked
    return revoked


def _check_and_record_login_attempt(request: Request, settings: Settings) -> None:
    attempts_map: dict[str, deque[float]] | None = getattr(
        request.app.state, "login_attempts", None
    )
    if attempts_map is None:
        attempts_map = {}
        request.app.state.login_attempts = attempts_map

    client_ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    window_start = now - settings.login_rate_window_seconds

    dq = attempts_map.get(client_ip)
    if dq is None:
        dq = deque()
        attempts_map[client_ip] = dq

    while dq and dq[0] <= window_start:
        dq.popleft()

    if len(dq) >= settings.login_rate_limit:
        raise HTTPException(status_code=429, detail="too many login attempts")

    dq.append(now)


def require_auth(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> str:
    """FastAPI dependency validating the session cookie and returning the user."""
    token = request.cookies.get(settings.session_cookie_name)
    payload = verify_session_token(
        token, settings.session_secret, _get_revoked_sids(request)
    )
    if payload is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    return str(payload["user"])


@router.post("/api/login", status_code=204)
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
) -> Response:
    """Authenticate the admin password and set the signed session cookie."""
    _check_and_record_login_attempt(request, settings)

    if (
        not settings.password_hash
        or not settings.session_secret
        or not verify_password(body.password, settings.password_hash)
    ):
        raise HTTPException(status_code=401, detail="invalid credentials")

    token, _sid = create_session_token(
        secret=settings.session_secret,
        user=SESSION_USER,
        ttl_seconds=settings.session_ttl_seconds,
    )
    response = Response(status_code=204)
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=settings.session_ttl_seconds,
        path="/",
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )
    return response


@router.post("/api/logout", status_code=204)
def logout(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Revoke the current session token and clear the session cookie."""
    token = request.cookies.get(settings.session_cookie_name)
    revoked = _get_revoked_sids(request)
    payload = verify_session_token(token, settings.session_secret, revoked)
    if payload is not None:
        revoked.add(str(payload["sid"]))

    response = Response(status_code=204)
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )
    return response


@router.get("/api/me")
def me(user: str = Depends(require_auth)) -> dict[str, Any]:
    """Return the authenticated session identity."""
    return {"authenticated": True, "user": user}


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CCTV Dashboard auth utilities")
    sub = parser.add_subparsers(dest="command", required=True)

    hash_cmd = sub.add_parser("hash-password", help="Generate PBKDF2-SHA256 password hash")
    hash_cmd.add_argument("--password", help="Password to hash (avoid in shell history)")
    hash_cmd.add_argument(
        "--iterations",
        type=int,
        default=DEFAULT_ITERATIONS,
        help=f"PBKDF2 iterations (default: {DEFAULT_ITERATIONS})",
    )

    secret_cmd = sub.add_parser("generate-secret", help="Generate random hex session secret")
    secret_cmd.add_argument("--bytes", type=int, default=32, help="Number of random bytes")

    args = parser.parse_args(argv)

    if args.command == "hash-password":
        if args.password is not None:
            password = args.password
        elif sys.stdin.isatty():
            password = getpass.getpass("Password: ")
        else:
            password = sys.stdin.readline().rstrip("\r\n")
        if not password:
            print("Error: password must not be empty", file=sys.stderr)
            return 1
        print(hash_password(password, iterations=args.iterations))
        return 0

    if args.command == "generate-secret":
        print(generate_secret(args.bytes))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(_main())
