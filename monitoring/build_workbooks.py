"""Generate the 6 Azure Monitor Workbooks from the shared KQL query pack (monitoring/queries/*.kql).
The same queries back the in-app observability console, so the portal and the UI always agree."""
import json
from pathlib import Path

ROOT = Path(__file__).parent
DASH = {  # file -> (title, [queries])
    "d1-platform": ("1 - Platform health", ["d1_requests_by_service", "d1_latency_p95", "d1_failures", "d1_container_restarts", "d1_availability"]),
    "d2-api": ("2 - API performance", ["d2_slow_operations", "d2_errors_by_code", "d2_dependency_failures", "d2_db_duration"]),
    "d3-clinical": ("3 - Clinical workflow", ["d3_bookings_by_channel", "d3_opd_wait", "d3_lab_turnaround", "d3_critical_alerts", "d3_bed_occupancy", "d3_stock_alerts"]),
    "d4-messaging": ("4 - Messaging and integration", ["d4_events_published_consumed", "d4_dead_lettered", "d4_event_latency", "d4_consumer_retries"]),
    "d5-agents": ("5 - Agent health", ["d5_agent_runs", "d5_agent_duration", "d5_guardrail_blocks", "d5_approvals", "d5_tokens_cost", "d5_llm_errors", "d5_rag"]),
    "d6-security": ("6 - Security and privacy", ["d6_auth_failures", "d6_forbidden_by_role", "d6_restricted_access_by_role", "d6_after_hours", "d6_audit_volume"]),
}


def item(q: str) -> dict:
    text = (ROOT / "queries" / f"{q}.kql").read_text()
    viz = "timechart" if "bin(TimeGenerated" in text else ("barchart" if "summarize" in text and "by" in text and q.startswith(("d3", "d5")) else "table")
    return {"type": 3, "name": q, "customWidth": "50", "content": {
        "version": "KqlItem/1.0", "query": text, "size": 0, "title": q.replace("_", " "), "queryType": 0,
        "resourceType": "microsoft.operationalinsights/workspaces", "visualization": viz,
        "timeContextFromParameter": "TimeRange"}}


for f, (title, qs) in DASH.items():
    wb = {"version": "Notebook/1.0", "fallbackResourceIds": [], "items": [
        {"type": 1, "name": "title", "content": {"json": f"# CityCare Smart Hospital - {title}\nSynthetic data. Aggregates only; no patient content."}},
        {"type": 9, "name": "params", "content": {"version": "KqlParameterItem/1.0", "parameters": [
            {"id": "tr", "version": "KqlParameterItem/1.0", "name": "TimeRange", "type": 4, "isRequired": True,
             "value": {"durationMs": 86400000}, "typeSettings": {"selectableValues": [{"durationMs": d} for d in (3600000, 21600000, 86400000, 604800000)]}}]}},
        *[item(q) for q in qs]]}
    (ROOT / "workbooks" / f"{f}.json").write_text(json.dumps(wb, indent=1))
print("workbooks:", len(DASH))
