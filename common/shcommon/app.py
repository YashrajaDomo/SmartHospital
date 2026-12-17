"""Service template: every service is created with create_app(), which gives it the platform
standards - /health and /ready probes, correlation-id middleware, JSON logs, telemetry, error format,
migrations at start-up, the outbox relay and event consumers."""
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Callable

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from .config import settings
from .context import new_correlation_id, set_context
from .db import check_database, migrate
from .errors import install_error_handlers
from .events import check_bus, start_consumers, start_relay
from .logging import log, setup_logging
from .telemetry import setup_telemetry


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        cid = request.headers.get("x-correlation-id") or new_correlation_id()
        set_context(cid=cid, role="", token="")
        start = time.perf_counter()
        response = await call_next(request)
        response.headers["x-correlation-id"] = cid
        if request.url.path not in ("/health", "/ready"):
            log("http.request", operation=f"{request.method} {request.scope.get('route').path if request.scope.get('route') else request.url.path}",
                duration_ms=round((time.perf_counter() - start) * 1000, 1), status=response.status_code)
        return response


def create_app(service: str, service_dir: str, routers: list[APIRouter], consumers: dict | None = None,
               publishes: bool = False, on_startup: Callable | None = None, mcp_server=None,
               description: str = "") -> FastAPI:
    os.environ.setdefault("SERVICE_NAME", service)
    setup_logging(service, settings().log_level)
    setup_telemetry(service)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings().database_url:  # stateless agents have no database
            migrate(service_dir)
        if on_startup:
            on_startup()
        if publishes:
            start_relay()
        if consumers:
            start_consumers(consumers)
        log("service.started", status="ok")
        if mcp_server is not None:
            async with mcp_server.session_manager.run():
                yield
        else:
            yield

    app = FastAPI(title=service, version="1.0.0", description=description, lifespan=lifespan,
                  docs_url="/docs", openapi_url="/openapi.json")
    app.add_middleware(CorrelationIdMiddleware)
    install_error_handlers(app)
    # HTTP server spans come from the Azure Monitor distro's FastAPI auto-instrumentation.

    @app.get("/health", tags=["health"])
    def health():
        return {"status": "ok", "service": service}

    @app.get("/ready", tags=["health"])
    def ready():
        checks = {}
        if settings().database_url:
            try:
                check_database()
                checks["database"] = "ok"
            except Exception as e:
                checks["database"] = type(e).__name__
        if publishes or consumers:
            try:
                check_bus()
                checks["bus"] = "ok"
            except Exception as e:
                checks["bus"] = type(e).__name__
        checks["config"] = "ok" if settings().appinsights_cs or settings().environment == "local" else "missing-telemetry"
        ok = all(v == "ok" for v in checks.values())
        return JSONResponse({"status": "ready" if ok else "not-ready", "checks": checks}, status_code=200 if ok else 503)

    for r in routers:
        app.include_router(r)
    if mcp_server is not None:  # MCP server (streamable HTTP) at /mcp on the same app
        for route in mcp_server.streamable_http_app().routes:
            app.router.routes.append(route)
    return app
