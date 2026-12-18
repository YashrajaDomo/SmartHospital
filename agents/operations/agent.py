"""Operations agent (L1: advisory). Daily brief and surge warnings by parallel fan-out over appointments,
occupancy, pharmacy stock and Application Insights metrics; every figure carries the query or API it
came from. Also serves the read-only telemetry API used by the SRE / admin observability console
(aggregates only - no patient content)."""
import asyncio
import os
import time
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends

from agentkit import llm
from agentkit.base import BaseAgent
from agentkit.guardrails import check_output
from agentkit.mcp_tools import tools_for
from shcommon.auth import Caller, require_role
from shcommon.errors import NotFound
from shcommon.http import client
from shcommon.logging import log

agent = BaseAgent()
agent.name, agent.autonomy = "operations", "L1"
agent.description = "Daily operations brief, occupancy and no-show risk, surge warnings; every figure traces to a query."

WORKSPACE = os.environ.get("LOG_ANALYTICS_WORKSPACE_ID", "")
QDIR = Path(os.environ.get("QUERY_DIR", "/app/monitoring/queries"))
_lq = None


def logs_client():
    global _lq
    if _lq is None:
        from azure.identity import DefaultAzureCredential
        from azure.monitor.query import LogsQueryClient

        _lq = LogsQueryClient(DefaultAzureCredential(managed_identity_client_id=os.environ.get("AZURE_CLIENT_ID") or None))
    return _lq


SERVICES = ["identity", "patient", "doctor-staff", "appointment", "emr", "lab", "pharmacy", "billing", "bed-ward", "notification"]
AGENTS = ["orchestrator", "concierge", "triage", "clinical-docs", "lab-results", "pharmacy-safety", "billing-insurance"]


def _probe(names: list[str]) -> list[list]:
    import httpx

    rows = []
    for n in names:
        t0 = time.perf_counter()
        try:
            ok = httpx.get(f"{os.environ.get(n.upper().replace('-', '_') + '_URL', f'http://{n}:8000')}/ready", timeout=3).status_code == 200
        except Exception:
            ok = False
        rows.append([n, 0.0 if ok else 1.0, round((time.perf_counter() - t0) * 1000)])
    return rows


def local_query(name: str) -> dict:
    """Local backup for Log Analytics: live /ready probes for the health queries; other panels need Azure Monitor."""
    if name in ("ops_service_health", "d1_availability", "d1_failures"):
        return {"query": name, "columns": ["service", "failure_rate", "latency_ms"], "rows": _probe(SERVICES), "source": "local-probe"}
    if name == "ops_agent_health":
        return {"query": name, "columns": ["agent", "failure_rate", "latency_ms"], "rows": _probe(AGENTS), "source": "local-probe"}
    return {"query": name, "columns": [], "rows": [], "source": "local",
            "note": "Log Analytics unavailable; see docker compose logs / otel-collector output"}


def kql(name: str, hours: int = 24) -> dict:
    """Run a saved query from monitoring/queries/<name>.kql against Log Analytics."""
    f = QDIR / f"{name}.kql"
    if not f.exists():
        raise NotFound(f"Unknown query {name}")
    text = f.read_text()
    if not WORKSPACE:
        return local_query(name)
    try:
        res = logs_client().query_workspace(WORKSPACE, text, timespan=timedelta(hours=hours))
    except Exception as exc:  # Log Analytics down / deleted: local backup
        log("ops.kql_fallback", 30, error_code="DEP_UNAVAILABLE", reason=type(exc).__name__, resource=name)
        return local_query(name)
    tables = getattr(res, "tables", None) or getattr(res, "partial_data", None) or []
    if not tables:
        return {"query": name, "columns": [], "rows": []}
    t = tables[0]
    cols = [c if isinstance(c, str) else getattr(c, "name", str(c)) for c in t.columns]
    rows = [[(v.isoformat() if hasattr(v, "isoformat") else v) for v in r] for r in t.rows]
    return {"query": name, "columns": cols, "rows": rows[:500]}


async def gather(caller: Caller) -> dict:
    async def safe(name, fn):
        try:
            return name, await asyncio.to_thread(fn)
        except Exception as e:
            return name, {"error": type(e).__name__}

    tools = await tools_for("operations", caller.token, ["pharmacy"])
    stock = await tools.call("get_stock_alerts")
    results = dict(await asyncio.gather(  # parallel fan-out
        safe("appointments", lambda: client("appointment").get("/v1/appointments/stats")),
        safe("occupancy", lambda: client("bed-ward").get("/v1/occupancy")),
        safe("service_health", lambda: kql("ops_service_health", 24)),
        safe("agent_health", lambda: kql("ops_agent_health", 24)),
    ))
    results["stock_alerts"] = stock if isinstance(stock, list) else [stock] if isinstance(stock, dict) and stock.get("id") else []
    return results


def figures(raw: dict) -> list[dict]:
    f = []
    ap = raw.get("appointments", {})
    if "by_department" in ap:
        booked = sum(v.get("booked", 0) + v.get("checked_in", 0) + v.get("completed", 0) + v.get("in_consultation", 0) for v in ap["by_department"].values())
        noshow = sum(v.get("no_show", 0) for v in ap["by_department"].values())
        f.append({"name": "appointments_today", "value": booked, "source": ap["source"]})
        f.append({"name": "no_show_rate", "value": round(noshow / booked, 3) if booked else 0, "source": ap["source"]})
        f.append({"name": "patients_waiting_now", "value": sum(ap.get("waiting_now", {}).values()), "source": ap["source"]})
        if ap.get("avg_wait_minutes"):
            f.append({"name": "max_avg_wait_minutes", "value": max(ap["avg_wait_minutes"].values()), "source": ap["source"],
                      "detail": ap["avg_wait_minutes"]})
    oc = raw.get("occupancy", {})
    if "occupancy_ratio" in oc:
        f.append({"name": "bed_occupancy", "value": oc["occupancy_ratio"], "source": oc["source"],
                  "detail": {w["ward_id"]: w["occupancy_ratio"] for w in oc["wards"]}})
    f.append({"name": "drugs_below_reorder", "value": len(raw.get("stock_alerts", [])), "source": "pharmacy MCP get_stock_alerts",
              "detail": [s["name"] for s in raw.get("stock_alerts", [])]})
    sh = raw.get("service_health", {})
    if sh.get("rows"):
        worst = max(sh["rows"], key=lambda r: r[sh["columns"].index("failure_rate")] or 0)
        f.append({"name": "worst_service_failure_rate", "value": worst[sh["columns"].index("failure_rate")],
                  "detail": worst[0], "source": "KQL monitoring/queries/ops_service_health.kql"})
    return f


def surge(figs: list[dict]) -> list[str]:
    v = {x["name"]: x["value"] for x in figs}
    w = []
    if v.get("bed_occupancy", 0) >= 0.85:
        w.append("Bed occupancy at or above 85% - open surge beds and expedite discharges.")
    if v.get("patients_waiting_now", 0) >= 10:
        w.append("10 or more patients waiting in OPD - add a floating doctor or open an extra counter.")
    if v.get("max_avg_wait_minutes", 0) >= 30:
        w.append("Average OPD wait above 30 minutes in at least one department.")
    if v.get("drugs_below_reorder", 0) > 0:
        w.append("Some medicines are below reorder level - raise purchase orders.")
    if (v.get("worst_service_failure_rate") or 0) > 0.05:
        w.append("A platform service is failing more than 5% of requests - SRE on-call should check the runbook.")
    return w


@agent.skill("daily_brief", ("administrator",), "Daily operations brief with surge warnings; figures cite their query")
async def daily_brief(data: dict, caller) -> dict:
    raw = await gather(caller)
    figs = figures(raw)
    warnings = surge(figs)
    try:
        text = llm.invoke("operations", [
            ("system", "Write a crisp daily operations brief (max 150 words) for the hospital administrator from these figures and "
                       "rule-based warnings. Quote figures exactly and name the figure in brackets, e.g. [bed_occupancy]. Add 2-3 "
                       "practical recommendations. No patient-level data."),
            ("user", f"Figures: {figs}\nWarnings: {warnings}")])
        if check_output(text, "operations", patient_facing=False):
            raise ValueError("filtered")
    except Exception:
        text = "Operations brief (template): " + "; ".join(f"{x['name']}={x['value']}" for x in figs) + ". " + " ".join(warnings)
    return {"brief": text, "figures": figs, "surge_warnings": warnings, "surge": bool(warnings)}


# ---------------- telemetry API for the observability console ----------------
ops_router = APIRouter(prefix="/v1/ops", tags=["ops"])
DASHBOARD_QUERIES = {
    "platform": ["d1_requests_by_service", "d1_latency_p95", "d1_failures", "d1_container_restarts", "d1_availability"],
    "api": ["d2_slow_operations", "d2_errors_by_code", "d2_dependency_failures", "d2_db_duration"],
    "clinical": ["d3_bookings_by_channel", "d3_opd_wait", "d3_lab_turnaround", "d3_critical_alerts", "d3_bed_occupancy", "d3_stock_alerts"],
    "messaging": ["d4_events_published_consumed", "d4_dead_lettered", "d4_event_latency", "d4_consumer_retries"],
    "agents": ["d5_agent_runs", "d5_agent_duration", "d5_guardrail_blocks", "d5_approvals", "d5_tokens_cost", "d5_llm_errors", "d5_rag"],
    "security": ["d6_auth_failures", "d6_forbidden_by_role", "d6_restricted_access_by_role", "d6_after_hours", "d6_audit_volume"],
}


@ops_router.get("/dashboards")
def dashboards(caller: Caller = Depends(require_role("sre", "administrator"))):
    return {"dashboards": DASHBOARD_QUERIES}


@ops_router.get("/telemetry/{name}")
def telemetry(name: str, hours: int = 24, caller: Caller = Depends(require_role("sre", "administrator"))):
    if name.startswith("d6_") and caller.role != "administrator" and caller.role != "sre":
        raise NotFound("Unknown query")
    try:
        return kql(name, min(max(hours, 1), 168))
    except NotFound:
        raise
    except Exception as e:
        log("ops.query_failed", 40, error_code="DEP_UNAVAILABLE", reason=type(e).__name__, resource=name)
        return {"query": name, "columns": [], "rows": [], "error": type(e).__name__}


CONSUMERS = {"AppointmentBooked": lambda e: None, "AppointmentRescheduled": lambda e: None, "AppointmentCancelled": lambda e: None,
             "PatientCheckedIn": lambda e: None, "PatientAdmitted": lambda e: None, "PatientDischarged": lambda e: None,
             "StockBelowReorderLevel": lambda e: log("ops.stock_signal", agent="operations", resource=e["data"].get("drug_id"))}
