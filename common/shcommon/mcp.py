"""MCP server helper: each service exposes a curated set of typed tools at /mcp (streamable HTTP).
Tools run with the identity of the calling user (the agent forwards the user's bearer token),
so role and patient-scope rules are enforced exactly as for the REST API."""
import time

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from .auth import Caller, decode_token
from .context import set_context
from .errors import Forbidden
from .logging import log
from .telemetry import inc, observe, tracer


def make_mcp(name: str) -> FastMCP:
    # FastMCP turns on DNS-rebinding protection for localhost-only hosts by default, which rejects the in-cluster
    # Host header (e.g. "emr:8000") with 421. The endpoint is internal-only and every tool call needs a valid JWT.
    return FastMCP(name, stateless_http=True, json_response=True, streamable_http_path="/mcp",
                   transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))


def mcp_caller(ctx: Context, *roles: str) -> Caller:
    req = ctx.request_context.request
    hdr = req.headers.get("authorization", "") if req is not None else ""
    if not hdr.lower().startswith("bearer "):
        raise Forbidden("MCP call without user identity")
    claims = decode_token(hdr[7:])
    caller = Caller(sub=claims["sub"], role=claims["role"], patient_id=claims.get("patient_id"), token=hdr[7:])
    cid = req.headers.get("x-correlation-id") if req is not None else None
    set_context(cid=cid, role=caller.role, token=caller.token)
    if roles and caller.role not in roles:
        inc("sh.auth.failures", reason="mcp_role_not_allowed", service=name_of(ctx))
        log("access.denied", 30, audit=True, user_role=caller.role, operation="mcp", reason="role_not_allowed")
        raise Forbidden(f"Role '{caller.role}' may not use this tool")
    return caller


def name_of(ctx: Context) -> str:
    try:
        return ctx.fastmcp.name
    except Exception:
        return "mcp"


class tool_span:
    """with tool_span('search_slots'): ... -> tool.call span + duration metric."""

    def __init__(self, tool: str):
        self.tool = tool

    def __enter__(self):
        self.t0 = time.perf_counter()
        self.cm = tracer.start_as_current_span("tool.call")
        self.span = self.cm.__enter__()
        self.span.set_attribute("tool", self.tool)
        return self.span

    def __exit__(self, et, ev, tb):
        status = "error" if et else "ok"
        self.span.set_attribute("status", status)
        dur = (time.perf_counter() - self.t0) * 1000
        self.span.set_attribute("duration_ms", dur)
        observe("sh.tool.duration_ms", dur, tool=self.tool)
        inc("sh.tool.calls", tool=self.tool, status=status)
        return self.cm.__exit__(et, ev, tb)
