"""FastAPI application factory + auth + CORS + WebSocket."""
from __future__ import annotations

import asyncio
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text

from backend.api.deps import require_token, token_matches
from backend.api.routers import (
    agents, chat, coding, commands as commands_api, computer, computer_local, connectors, email, files, history,
    icons as icons_api, images as images_api, mcp as mcp_api, models, providers, quarantine, quick, remediation, scheduler,
    schedules, security, settings as settings_api, tasks, memory, custom_connector, system,
    agent_manager, themes, voice, workflows, operator, skills_api, storage as storage_api,
)
from backend.core.config import APP_VERSION, get_settings
from backend.core.errors import LoopError
from backend.core.events import get_bus
from backend.core.logging import get_logger, setup_logging
from backend.services.container import get_services

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
_log = get_logger("api")


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.logs_dir)
    svc = get_services()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        loop = asyncio.get_running_loop()
        svc.bus.bind_loop(loop)
        svc.jobs.bind_loop(loop)
        if settings.scheduler_enabled:
            await svc.scheduler.start()
        # The scheduling agent runs approved, enabled tasks only.
        await svc.schedules.start()
        try:
            yield
        finally:
            for name, stop_fn in (
                ("schedules", svc.schedules.stop),
                ("scheduler", svc.scheduler.stop),
            ):
                try:
                    await stop_fn()
                except Exception as exc:  # noqa: BLE001 - best-effort graceful shutdown
                    _log.warning("Shutdown hook %s failed: %s", name, exc)
            try:
                svc.jobs.shutdown()
            except Exception as exc:  # noqa: BLE001
                _log.warning("Shutdown hook jobs failed: %s", exc)
            try:
                svc.db.engine.dispose()
            except Exception as exc:  # noqa: BLE001
                _log.warning("Shutdown DB dispose failed: %s", exc)

    app = FastAPI(title="LOOP", version=APP_VERSION, docs_url="/api/docs", openapi_url="/api/openapi.json", lifespan=_lifespan)

    @app.exception_handler(LoopError)
    async def _loop_error_handler(_request: Request, exc: LoopError):
        return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status)

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1", "http://localhost", f"http://127.0.0.1:{settings.port}", f"http://localhost:{settings.port}"],
        allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
    )

    # bootstrap: returns the local service token to loopback clients only
    @app.get("/api/bootstrap")
    def bootstrap(request: Request):
        client_host = request.client.host if request.client else ""
        if client_host not in _LOOPBACK_HOSTS:
            return JSONResponse({"detail": "Bootstrap is only available from loopback"}, status_code=403)
        return {"token": settings.api_token, "version": APP_VERSION}

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": APP_VERSION}

    @app.get("/api/ready")
    def ready():
        checks: dict[str, object] = {}
        ok = True
        try:
            with svc.db.session() as s:
                s.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["database"] = f"error: {type(exc).__name__}"
            ok = False
        checks["scheduler_enabled"] = bool(settings.scheduler_enabled)
        checks["storage"] = "sqlite" if settings.db_url.startswith("sqlite") else "postgresql"
        payload = {"status": "ok" if ok else "degraded", "version": APP_VERSION, "checks": checks}
        return JSONResponse(payload, status_code=200 if ok else 503)

    # routers (all require token except bootstrap/health)
    app.include_router(agents.router, prefix="/api/agents")
    app.include_router(chat.router, prefix="/api/chat")
    app.include_router(providers.router, prefix="/api/providers")
    app.include_router(models.router, prefix="/api/models")
    app.include_router(connectors.router, prefix="/api/connectors")
    # Browser OAuth redirect lands here without a token header; guarded by the
    # single-use state issued by the token-protected /google/auth-url instead.
    app.include_router(connectors.public_router, prefix="/api/connectors")
    app.include_router(security.router, prefix="/api/security")
    app.include_router(remediation.router, prefix="/api/remediation")
    app.include_router(quarantine.router, prefix="/api/quarantine")
    app.include_router(files.router, prefix="/api/files")
    app.include_router(email.router, prefix="/api/email")
    app.include_router(computer.router, prefix="/api/computer")
    app.include_router(computer_local.router, prefix="/api/computer")
    app.include_router(tasks.router, prefix="/api/tasks")
    app.include_router(icons_api.router, prefix="/api/icons")

    app.include_router(memory.router, prefix="/api/memory")
    app.include_router(mcp_api.router, prefix="/api/mcp")
    app.include_router(mcp_api.public_router, prefix="/api/mcp")
    app.include_router(commands_api.router, prefix="/api/commands")
    app.include_router(custom_connector.router, prefix="/api/custom_connectors")
    app.include_router(quick.router, prefix="/api/quick")
    app.include_router(scheduler.router, prefix="/api/scheduler")
    app.include_router(schedules.router, prefix="/api/schedules")
    app.include_router(voice.router, prefix="/api/voice")
    app.include_router(coding.router, prefix="/api/coding")
    app.include_router(images_api.router, prefix="/api/images")
    app.include_router(themes.router, prefix="/api/themes")
    app.include_router(agent_manager.router, prefix="/api/agent-manager")
    app.include_router(workflows.router, prefix="/api/workflows")
    app.include_router(skills_api.router, prefix="/api/skills")
    app.include_router(storage_api.router, prefix="/api/storage")
    app.include_router(operator.router, prefix="/api/operator")
    app.include_router(settings_api.router, prefix="/api/settings")
    app.include_router(system.router, prefix="/api/system")
    app.include_router(history.router, prefix="/api/history")

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        token = ws.query_params.get("token", "")
        if not token_matches(token, settings.api_token):
            await ws.close(code=4401)
            return
        await ws.accept()
        q = svc.bus.subscribe()
        try:
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=30)
                    await ws.send_json(event)
                except asyncio.TimeoutError:
                    await ws.send_json({"type": "ping", "ts": asyncio.get_event_loop().time()})
        except WebSocketDisconnect:
            pass
        finally:
            svc.bus.unsubscribe(q)

    # serve frontend static build if present
    static_root = (Path(__file__).resolve().parents[2] / "frontend" / "out").resolve()

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def spa(path: str):
        if not static_root.is_dir():
            return JSONResponse({"message": "LOOP API is running. Frontend not built yet — run the frontend dev server or build.", "docs": "/api/docs"}, status_code=200)
        candidate = (static_root / path.lstrip("/\\")).resolve()
        if not candidate.is_relative_to(static_root):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if candidate.is_file():
            media, _ = mimetypes.guess_type(str(candidate))
            return FileResponse(candidate, media_type=media or "application/octet-stream")
        if candidate.is_dir():
            index = candidate / "index.html"
            if index.is_file():
                return FileResponse(index, media_type="text/html; charset=utf-8")
        # Next.js static export also emits `<route>.html` alongside `<route>/`.
        flat = (static_root / f"{path.strip('/')}.html").resolve()
        if flat.is_relative_to(static_root) and flat.is_file():
            return FileResponse(flat, media_type="text/html; charset=utf-8")
        # Unknown asset (has an extension) → honest 404; other paths → SPA index.
        if "." in Path(path).name:
            return JSONResponse({"detail": "Not found"}, status_code=404)
        index = static_root / "index.html"
        if index.is_file():
            return FileResponse(index, media_type="text/html; charset=utf-8")
        return JSONResponse({"detail": "Not found"}, status_code=404)

    return app


_default_app: FastAPI | None = None


def __getattr__(name: str):
    """Lazily construct ``app`` so importing ``create_app`` has no side effects."""
    global _default_app
    if name == "app":
        if _default_app is None:
            _default_app = create_app()
        return _default_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")