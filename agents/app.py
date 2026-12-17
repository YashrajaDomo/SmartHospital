"""Entry point for every agent service. One image, one Container App per agent: AGENT_NAME selects
which agent this replica runs. Each agent exposes its A2A endpoint + agent card; event-driven agents
also run idempotent consumers; the orchestrator adds the LangGraph API; operations adds the telemetry API."""
import importlib
import os
from contextlib import asynccontextmanager
from pathlib import Path

from shcommon.app import create_app

AGENT = os.environ.get("AGENT_NAME", "concierge")
MODULES = {"concierge": "concierge", "triage": "triage", "clinical-docs": "clinical_docs", "lab-results": "lab_results",
           "pharmacy-safety": "pharmacy_safety", "billing-insurance": "billing_insurance", "operations": "operations",
           "orchestrator": "orchestrator"}
SERVICE = f"{AGENT}-agent"
os.environ.setdefault("SERVICE_NAME", SERVICE)
os.environ.setdefault("SUBSCRIPTION_NAME", AGENT)
BASE = Path(__file__).resolve().parent
service_dir = str(BASE / MODULES[AGENT])

if AGENT == "orchestrator":
    from agentkit.a2a import agent_card, server_router  # noqa: F401
    from orchestrator import api as orch_api
    from orchestrator import graph as G

    pool_holder = {}

    async def _start_graph():
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg_pool import AsyncConnectionPool

        uri = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
        pool = AsyncConnectionPool(uri, min_size=1, max_size=3, kwargs={"autocommit": True, "prepare_threshold": 0}, open=False)
        await pool.open()
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        orch_api.APP["graph"] = G.build(saver)
        pool_holder["pool"] = pool

    app = create_app(SERVICE, service_dir, [orch_api.router], on_startup=G.expire_loop,
                     description="Orchestrator agent: LangGraph routing, guardrails, approvals, A2A client")
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a):
        async with inner(a):
            await _start_graph()
            yield
            await pool_holder["pool"].close()

    app.router.lifespan_context = lifespan

    @app.get("/.well-known/agent-card.json")
    def card():
        return {"protocolVersion": "0.3.0", "name": "orchestrator", "description": "Routes requests to specialist agents over A2A",
                "url": os.environ.get("ORCHESTRATOR_URL", ""), "version": "1.0.0", "capabilities": {"streaming": False},
                "defaultInputModes": ["application/json"], "defaultOutputModes": ["application/json"], "skills": []}
else:
    from agentkit.a2a import agent_card, server_router

    mod = importlib.import_module(f"{MODULES[AGENT]}.agent")
    ag = mod.agent
    card = agent_card(ag.name, ag.description, ag.card_skills(), os.environ.get(f"{AGENT.upper().replace('-', '_')}_URL", ""))
    routers = [server_router(card, ag.handle)]
    if AGENT == "operations":
        routers.append(mod.ops_router)
    app = create_app(SERVICE, service_dir, routers, consumers=getattr(mod, "CONSUMERS", None) or None,
                     description=ag.description)
