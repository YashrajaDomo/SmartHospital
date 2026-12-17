"""Agent-to-Agent (A2A) protocol, JSON-RPC 2.0 binding (A2A spec 0.3):
  GET  /.well-known/agent-card.json  -> AgentCard (name, url, skills, capabilities)
  POST /a2a  method "message/send"    -> Task {id, contextId, status.state, artifacts[]}
The caller's bearer token travels in the HTTP Authorization header; trace context in traceparent."""
import asyncio
import os
import time
import uuid

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from shcommon.context import bearer_token, get_correlation_id
from shcommon.errors import DependencyTimeout, DependencyUnavailable
from shcommon.logging import log
from shcommon.telemetry import tracer

PROTOCOL_VERSION = "0.3.0"


def agent_card(name: str, description: str, skills: list[dict], url: str) -> dict:
    return {"protocolVersion": PROTOCOL_VERSION, "name": name, "description": description, "url": url,
            "preferredTransport": "JSONRPC", "version": "1.0.0", "provider": {"organization": "CityCare Smart Hospital (synthetic)"},
            "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": False},
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}},
            "security": [{"bearer": []}], "defaultInputModes": ["application/json", "text/plain"],
            "defaultOutputModes": ["application/json"], "skills": skills}


def server_router(card: dict, handler) -> APIRouter:
    """handler(skill: str, data: dict, request: Request) -> dict (async)."""
    r = APIRouter(tags=["a2a"])

    @r.get("/.well-known/agent-card.json")
    def get_card():
        return card

    @r.post("/a2a")
    async def rpc(request: Request):
        body = await request.json()
        rid = body.get("id")
        if body.get("jsonrpc") != "2.0" or body.get("method") != "message/send":
            return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Method not found"}})
        msg = body.get("params", {}).get("message", {})
        data = next((p.get("data") for p in msg.get("parts", []) if p.get("kind") == "data"), {}) or {}
        text = next((p.get("text") for p in msg.get("parts", []) if p.get("kind") == "text"), "")
        if text and "text" not in data:
            data["text"] = text
        task_id, ctx_id = uuid.uuid4().hex, msg.get("contextId") or uuid.uuid4().hex
        try:
            result = await handler(data.get("skill", ""), data, request)
            state = result.pop("_state", "completed") if isinstance(result, dict) else "completed"
        except Exception as exc:
            from shcommon.errors import AppError
            code = exc.code if isinstance(exc, AppError) else "INTERNAL_ERROR"
            msg_text = exc.message if isinstance(exc, AppError) else "Agent error"
            if not isinstance(exc, AppError):  # unexpected: record the class and location (no payload data)
                import traceback
                tb = traceback.extract_tb(exc.__traceback__)[-1]
                from shcommon.logging import log
                log("a2a.unhandled", 40, error_code=code, reason=f"{type(exc).__name__} at {tb.filename.rsplit('/', 1)[-1]}:{tb.lineno}")
            result, state = {"error": {"code": code, "message": msg_text}}, "failed"
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "kind": "task", "id": task_id, "contextId": ctx_id,
            "status": {"state": state, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
            "artifacts": [{"artifactId": uuid.uuid4().hex, "name": "result", "parts": [{"kind": "data", "data": result}]}]}}

    return r


_cards: dict[str, dict] = {}
_http = httpx.AsyncClient(timeout=60)
RETRY_STATUS = {502, 503, 504}   # platform answers while a scale-from-zero replica is starting
RETRY_DELAYS = (1, 2, 4, 8, 15)  # ~30 s: covers a cold start, still well under the caller's timeout


async def _request(method: str, url: str, agent: str, **kw) -> httpx.Response:
    """HTTP call to a peer agent with retry on transient platform errors; failures surface as 503/504, never 500."""
    for i, delay in enumerate((0, *RETRY_DELAYS)):
        if delay:
            await asyncio.sleep(delay)
        try:
            r = await _http.request(method, url, **kw)
        except httpx.TimeoutException:
            raise DependencyTimeout(f"agent {agent} timed out")
        except httpx.TransportError:
            r = None
        if r is not None and r.status_code not in RETRY_STATUS:
            return r
        log("a2a.retry", 30, agent=agent, attempt=i + 1, status=r.status_code if r is not None else "connect_error")
    raise DependencyUnavailable(f"agent {agent} unavailable")


async def discover(base_url: str) -> dict:
    if base_url not in _cards:
        r = await _request("GET", f"{base_url}/.well-known/agent-card.json", base_url.rsplit("/", 1)[-1], timeout=10)
        r.raise_for_status()
        _cards[base_url] = r.json()
    return _cards[base_url]


async def send(base_url: str, skill: str, data: dict, token: str | None = None, context_id: str | None = None) -> tuple[str, dict]:
    """Delegate a task to another agent; returns (state, result data)."""
    card = await discover(base_url)
    with tracer.start_as_current_span("a2a.send") as sp:
        sp.set_attribute("agent", card["name"])
        sp.set_attribute("skill", skill)
        payload = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": "message/send", "params": {"message": {
            "role": "user", "messageId": uuid.uuid4().hex, "contextId": context_id,
            "parts": [{"kind": "data", "data": {"skill": skill, **data}}]}}}
        headers = {"authorization": f"Bearer {token or bearer_token.get()}", "x-correlation-id": get_correlation_id()}
        r = await _request("POST", card.get("url", base_url).rstrip("/") + "/a2a" if card.get("url") else f"{base_url}/a2a",
                           card["name"], json=payload, headers=headers, timeout=float(os.environ.get("A2A_TIMEOUT", "60")))
        r.raise_for_status()
        body = r.json()
        if "error" in body:
            log("a2a.error", 40, agent=card["name"], reason=str(body["error"].get("code")))
            return "failed", {"error": body["error"]}
        task = body["result"]
        state = task["status"]["state"]
        sp.set_attribute("status", state)
        data_out = task["artifacts"][0]["parts"][0]["data"] if task.get("artifacts") else {}
        return state, data_out
