"""MCP client: agents reach service data only through the curated MCP servers of the services
(streamable HTTP at <service>/mcp), loaded as LangChain tools with langchain-mcp-adapters and filtered
by the per-agent allow-list. The user's bearer token is forwarded, so every tool call runs with the
caller's identity, role and patient scope."""
import json
import os

from langchain_mcp_adapters.client import MultiServerMCPClient

from shcommon.context import get_correlation_id
from shcommon.errors import Forbidden
from shcommon.telemetry import current_traceparent, tracer

from .guardrails import allowed_tools

SERVERS = {
    "appointment": "APPOINTMENT_URL", "patient": "PATIENT_URL", "emr": "EMR_URL", "lab": "LAB_URL",
    "pharmacy": "PHARMACY_URL", "billing": "BILLING_URL",
}


class Tools:
    def __init__(self, agent: str, token: str, servers: list[str]):
        self.agent = agent
        headers = {"authorization": f"Bearer {token}", "x-correlation-id": get_correlation_id()}
        tp = current_traceparent()
        if tp:
            headers["traceparent"] = tp
        self.client = MultiServerMCPClient({
            s: {"url": os.environ.get(SERVERS[s], f"http://{s}") + "/mcp", "transport": "streamable_http", "headers": headers}
            for s in servers})
        self.tools = {}

    async def load(self):
        tools = await self.client.get_tools()
        self.tools = {t.name: t for t in allowed_tools(self.agent, tools)}
        return self

    async def call(self, name: str, **args):
        if name not in self.tools:
            raise Forbidden(f"Tool {name} is not allowed for {self.agent}")
        with tracer.start_as_current_span("tool.call") as sp:
            sp.set_attribute("tool", name)
            sp.set_attribute("agent", self.agent)
            out = await self.tools[name].ainvoke(args)
            sp.set_attribute("status", "ok")
        return parse(out)


def parse(out):
    """langchain-mcp-adapters returns text content (JSON) or a list of content blocks."""
    if isinstance(out, (dict, list)) and not (isinstance(out, list) and out and isinstance(out[0], dict) and "type" in out[0]):
        return out
    if isinstance(out, tuple):
        out = out[0]
    if isinstance(out, list):
        texts = [b.get("text", "") if isinstance(b, dict) else getattr(b, "text", str(b)) for b in out]
        if len(texts) == 1:
            out = texts[0]
        else:
            vals = []
            for t in texts:
                try:
                    vals.append(json.loads(t))
                except Exception:
                    vals.append(t)
            return vals
    if isinstance(out, str):
        try:
            return json.loads(out)
        except Exception:
            return out
    return out


async def tools_for(agent: str, token: str, servers: list[str]) -> Tools:
    return await Tools(agent, token, servers).load()
