"""API gateway (the only externally reachable app). Validates JWTs (RS256, JWKS from the identity
service), applies per-caller rate limits and request-size limits, adds the correlation id, routes
/api/v1/* to internal services, emits gateway.request spans, and serves the web UI.

Azure API Management is the reference gateway; this subscription cannot register the
Microsoft.ApiManagement provider, so the same policies (validate-jwt, rate-limit-by-key,
request size, correlation header) are implemented here. infra/apim/ holds the equivalent APIM policy."""
import os
import threading
import time
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from opentelemetry import trace

from shcommon.auth import decode_token
from shcommon.config import settings
from shcommon.context import new_correlation_id, set_context
from shcommon.errors import AuthInvalid
from shcommon.logging import log, setup_logging
from shcommon.telemetry import inc, setup_telemetry, tracer

SERVICE = "api-gateway"
os.environ.setdefault("SERVICE_NAME", SERVICE)
setup_logging(SERVICE)
setup_telemetry(SERVICE)

ROUTES = {  # first path segment after /api/v1 -> internal service
    "auth": "identity", "roles": "identity", "users": "identity",
    "patients": "patient",
    "departments": "doctor-staff", "doctors": "doctor-staff", "slots": "doctor-staff",
    "appointments": "appointment", "waitlist": "appointment",
    "encounters": "emr", "prescriptions": "emr", "summaries": "emr", "records": "emr",
    "lab": "lab",
    "pharmacy": "pharmacy", "stock": "pharmacy", "dispense": "pharmacy",
    "charges": "billing", "invoices": "billing", "payments": "billing", "claims": "billing",
    "wards": "bed-ward", "beds": "bed-ward", "occupancy": "bed-ward", "admissions": "bed-ward",
    "notifications": "notification", "alerts": "notification",
    "chat": "orchestrator", "approvals": "orchestrator", "agents": "orchestrator", "flows": "orchestrator",
    "preferences": "orchestrator",
    "ops": "operations",
}
PUBLIC = {("POST", "/v1/auth/login"), ("POST", "/v1/auth/register"), ("POST", "/v1/alerts/webhook")}
MAX_BODY = 1_000_000
RATE = int(os.environ.get("RATE_LIMIT_PER_MIN", "300"))
LOGIN_RATE = int(os.environ.get("LOGIN_RATE_LIMIT_PER_MIN", "20"))
REGISTER_RATE = int(os.environ.get("REGISTER_RATE_LIMIT_PER_MIN", "10"))  # account creation: own, stricter bucket
SLOW = {"orchestrator", "operations"}

app = FastAPI(title=SERVICE, version="1.0.0", docs_url=None)

SECURITY_HEADERS = {
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
    "content-security-policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                               "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'",
}


@app.middleware("http")
async def security_headers(request, call_next):
    resp = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        resp.headers.setdefault(k, v)
    return resp
http = httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=3.0))
STATIC = Path(os.environ.get("STATIC_DIR", "/app/static"))


class Bucket:
    def __init__(self):
        self.hits: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str, limit: int) -> bool:
        now = time.time()
        with self.lock:
            h = [t for t in self.hits.get(key, []) if now - t < 60]
            if len(h) >= limit:
                self.hits[key] = h
                return False
            h.append(now)
            self.hits[key] = h
            return True


buckets = Bucket()


def err(status: int, code: str, msg: str, cid: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": msg, "correlation_id": cid}}, status_code=status,
                        headers={"x-correlation-id": cid})


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE}


@app.get("/ready")
async def ready():
    try:
        r = await http.get(f"{settings().url('identity')}/health", timeout=3)
        ok = r.status_code == 200
    except Exception:
        ok = False
    return JSONResponse({"status": "ready" if ok else "not-ready", "checks": {"identity": "ok" if ok else "down"}},
                        status_code=200 if ok else 503)


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy(path: str, request: Request):
    cid = request.headers.get("x-correlation-id") or new_correlation_id()
    set_context(cid=cid, role="")
    sub_path = "/" + path
    parts = sub_path.strip("/").split("/")
    # The Container Apps ingress appends the real peer address as the LAST X-Forwarded-For hop; earlier hops
    # are client-supplied and must not be trusted (otherwise the login rate limit could be bypassed).
    xff = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    client_ip = xff[-1] if xff else (request.client.host if request.client else "?")
    with tracer.start_as_current_span("gateway.request", kind=trace.SpanKind.SERVER) as span:
        span.set_attribute("route", "/" + "/".join(parts[:2]))
        if len(parts) < 2 or parts[0] != "v1" or parts[1] not in ROUTES:
            span.set_attribute("status", 404)
            return err(404, "NOT_FOUND", "Unknown route", cid)
        target = ROUTES[parts[1]]
        role = "anonymous"
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            return err(413, "VALIDATION_ERROR", "Request too large", cid)
        if (request.method, sub_path) in PUBLIC:
            bucket, limit = ("register", REGISTER_RATE) if sub_path == "/v1/auth/register" else ("login", LOGIN_RATE)
            if not buckets.allow(f"{bucket}:{client_ip}", limit):
                inc("sh.gateway.throttled", reason=bucket)
                return err(429, "RATE_LIMITED", "Too many sign-in attempts", cid)
        else:
            auth = request.headers.get("authorization", "")
            try:
                if not auth.lower().startswith("bearer "):
                    raise AuthInvalid("Missing bearer token")
                claims = decode_token(auth[7:])
                role = claims["role"]
                key = claims["sub"]
            except AuthInvalid as e:
                inc("sh.auth.failures", reason="gateway_invalid_token", service=SERVICE)
                log("access.denied", 30, audit=True, user_role="anonymous", operation=f"{request.method} {sub_path}",
                    status=401, reason="invalid_token", resource=client_ip)
                span.set_attribute("status", 401)
                return err(401, "AUTH_INVALID", e.message, cid)
            if not buckets.allow(key, RATE):
                inc("sh.gateway.throttled", reason="rate")
                return err(429, "RATE_LIMITED", "Rate limit exceeded", cid)
        span.set_attribute("role", role)
        set_context(role=role)
        body = await request.body()
        headers = {k: v for k, v in request.headers.items()
                   if k in ("authorization", "content-type", "x-channel", "accept")}
        headers["x-correlation-id"] = cid
        headers["x-forwarded-for"] = client_ip
        url = f"{settings().url(target)}{sub_path}"
        t0 = time.perf_counter()
        try:
            r = await http.request(request.method, url, params=request.query_params, content=body, headers=headers,
                                   timeout=60.0 if target in SLOW else 15.0)
        except httpx.TimeoutException:
            span.set_attribute("status", 504)
            log("gateway.upstream_timeout", 40, error_code="DEP_TIMEOUT", resource=target)
            return err(504, "DEP_TIMEOUT", f"{target} timed out", cid)
        except httpx.TransportError:
            span.set_attribute("status", 503)
            log("gateway.upstream_unavailable", 40, error_code="DEP_UNAVAILABLE", resource=target)
            return err(503, "DEP_UNAVAILABLE", f"{target} unavailable", cid)
        if r.status_code in (404, 502, 503) and "x-correlation-id" not in r.headers:
            # Response came from the platform ingress, not from our service (every service echoes x-correlation-id):
            # the app has no active/healthy revision. Surface it as an outage so the availability SLO alert sees it.
            span.set_attribute("status", 503)
            inc("sh.gateway.upstream_missing", target=target)
            log("gateway.upstream_unavailable", 40, error_code="DEP_UNAVAILABLE", resource=target, status=r.status_code)
            return err(503, "DEP_UNAVAILABLE", f"{target} unavailable", cid)
        span.set_attribute("status", r.status_code)
        log("gateway.request", operation=f"{request.method} /{parts[1]}", status=r.status_code, resource=target,
            duration_ms=round((time.perf_counter() - t0) * 1000, 1))
        out_headers = {"x-correlation-id": cid}
        for h in ("content-type", "content-disposition"):
            if h in r.headers:
                out_headers[h] = r.headers[h]
        return Response(r.content, status_code=r.status_code, headers=out_headers)


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str):
    f = STATIC / path
    if path and f.is_file() and STATIC in f.resolve().parents:
        if "/assets/" in f.as_posix():
            return FileResponse(f, headers={"cache-control": "public, max-age=31536000, immutable"})
        return FileResponse(f, headers={
            "cache-control": "no-store, no-cache, must-revalidate, max-age=0",
            "pragma": "no-cache",
            "expires": "0",
        })
    index = STATIC / "index.html"
    if index.exists():
        return FileResponse(index, headers={
            "cache-control": "no-store, no-cache, must-revalidate, max-age=0",
            "pragma": "no-cache",
            "expires": "0",
        })
    return JSONResponse({"service": SERVICE, "ui": "not built"})
