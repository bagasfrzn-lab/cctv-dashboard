"""FastAPI application factory, security headers, dynamic routers, and SPA serving."""

from __future__ import annotations

import importlib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Callable

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from app.addons import include_addon_routers
from app.config import Settings, get_settings, load_settings
from app.routers import status as status_router
from app import auth as auth_router
from app.site_profile import build_public_site_info

OPTIONAL_ROUTERS: tuple[str, ...] = (
    "events",
    "persons",
    "strangers",
    "reports",
    "logs",
    "tv",
    "live",
    "settings",
    "camera",
)

CSP_POLICY = (
    "default-src 'self'; "
    "img-src 'self' data: blob:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self'"
)


def _include_optional_routers(app: FastAPI) -> None:
    for mod_name in OPTIONAL_ROUTERS:
        full_name = f"app.routers.{mod_name}"
        try:
            module = importlib.import_module(full_name)
        except ModuleNotFoundError as exc:
            if exc.name == full_name:
                continue
            raise
        router = getattr(module, "router", None)
        if router is not None:
            app.include_router(router)


def _resolve_static_file(frontend_dir: Path, rel_path: str) -> Path | None:
    if not frontend_dir.is_dir():
        return None
    root = frontend_dir.resolve()
    if rel_path:
        try:
            candidate = (root / rel_path).resolve()
            candidate.relative_to(root)
        except (ValueError, OSError):
            return None
        if candidate.is_file():
            return candidate
    index_html = (root / "index.html").resolve()
    try:
        index_html.relative_to(root)
    except ValueError:
        return None
    return index_html if index_html.is_file() else None


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a FastAPI instance for the CCTV Dashboard."""
    resolved_settings = load_settings() if settings is None else settings

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            camera_manager = getattr(app.state, "camera_manager", None)
            if camera_manager is not None:
                await camera_manager.shutdown()

    app = FastAPI(
        title="CCTV Dashboard API",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.revoked_sids = set()
    app.state.login_attempts = {}

    @app.middleware("http")
    async def security_headers_middleware(
        request: Request,
        call_next: Callable[[Request], Response],
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = CSP_POLICY
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/api/site")
    def public_site_info(request: Request) -> dict[str, str]:
        """Public site branding metadata (no secrets, URLs, paths, or chat_id)."""
        return build_public_site_info(request.app.state.settings)

    app.include_router(auth_router.router)
    app.include_router(status_router.router)
    _include_optional_routers(app)
    include_addon_routers(app)

    @app.api_route(
        "/api/{api_path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    )
    def unknown_api_route(api_path: str) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "not found"})

    @app.get("/{full_path:path}")
    def serve_frontend(full_path: str, request: Request) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="not found")
        frontend_dir: Path = request.app.state.settings.frontend_dir
        target = _resolve_static_file(frontend_dir, full_path)
        if target is None:
            raise HTTPException(status_code=404, detail="not found")
        return FileResponse(target)

    return app


app = create_app()
