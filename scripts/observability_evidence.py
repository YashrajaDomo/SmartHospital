"""Collect timestamped observability evidence from the live Log Analytics workspace (no fabricated data):
privacy scan, end-to-end trace propagation for one business flow, application map (who calls whom),
saga progress, SLO figures and every dashboard query's row count. Output: docs/evidence/observability/.
Usage: python scripts/observability_evidence.py [hours]   (needs az login with Log Analytics Reader)"""
import json
import os
import subprocess

import httpx
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WS = json.loads((ROOT / "infra/.foundation-outputs.json").read_text())["lawCustomerId"]["value"]
HOURS = int(sys.argv[1]) if len(sys.argv) > 1 else 24
OUT = ROOT / "docs/evidence/observability"
OUT.mkdir(parents=True, exist_ok=True)


_TOKEN = None


def kql(q: str) -> list[dict]:
    """Run KQL through the Log Analytics REST API (az CLI via cmd.exe mangles multi-line queries and pipes)."""
    global _TOKEN
    if _TOKEN is None:
        _TOKEN = subprocess.run(["az", "account", "get-access-token", "--resource", "https://api.loganalytics.io",
                                 "--query", "accessToken", "-o", "tsv"], capture_output=True, text=True,
                                shell=os.name == "nt").stdout.strip()
    try:
        r = httpx.post(f"https://api.loganalytics.io/v1/workspaces/{WS}/query", timeout=300,
                       headers={"authorization": f"Bearer {_TOKEN}"}, json={"query": q, "timespan": f"PT{HOURS}H"})
    except httpx.HTTPError as e:
        return [{"error": f"{type(e).__name__}: query did not finish"}]
    if r.status_code != 200:
        return [{"error": r.text[:900]}]
    t = r.json()["tables"][0]
    cols = [c["name"] for c in t["columns"]]
    return [dict(zip(cols, row)) for row in t["rows"]]


ev = {"collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "workspace": WS, "window_hours": HOURS}

ev["privacy_scan"] = kql((ROOT / "monitoring/queries/q_privacy_scan.kql").read_text())
ev["privacy_scan_note"] = "Searches all telemetry for synthetic names/phones/emails used by the tests. Empty = no PII leaked."

# the widest real distributed trace (W3C traceparent propagated gateway -> services -> agents -> events)
top = kql("""union AppRequests, AppDependencies | summarize roles=dcount(AppRoleName) by OperationId | top 1 by roles desc""")
op = top[0].get("OperationId") if top and "OperationId" in top[0] else None
ev["trace_operation_id"] = op
if op:
    ev["trace_flow"] = kql(f"""union AppRequests, AppDependencies | where OperationId == "{op}"
| project TimeGenerated, service=AppRoleName, span=Name, table=Type, DurationMs, Success, ParentId, Id
| order by TimeGenerated asc | take 120""")
    ev["trace_services_touched"] = sorted({r.get("service") for r in ev["trace_flow"] if r.get("service")})

ev["application_map"] = kql("""AppDependencies | where DependencyType =~ "HTTP" | extend target = tostring(split(Target, ":")[0])
| summarize calls=count(), failed=countif(Success == false), p95_ms=round(percentile(DurationMs, 95), 0) by caller=AppRoleName, target
| order by calls desc | take 60""")
ev["w3c_traces_spanning_services"] = kql("""union AppRequests, AppDependencies | summarize roles=dcount(AppRoleName) by OperationId
| summarize traces=count(), multi_service=countif(roles >= 2), max_services=max(roles)""")
ev["saga_progress"] = kql((ROOT / "monitoring/queries/q_saga_progress.kql").read_text())
ev["slo"] = kql("""AppRequests | where AppRoleName endswith "api-gateway"
| summarize requests=count(), server_errors=countif(toint(ResultCode) >= 500), p95_ms=round(percentile(DurationMs, 95), 0)
| extend availability=round(1.0 - todouble(server_errors)/requests, 5)""")
ev["health_probes"] = kql("""AppAvailabilityResults | summarize runs=count(), ok=countif(Success == true) by Location""")
ev["exceptions_by_service"] = kql("""AppExceptions | summarize n=count() by AppRoleName, ProblemId | top 15 by n desc""")
ev["custom_metrics"] = kql("""AppMetrics | where Name startswith "sh." | summarize series=count() by Name | order by Name asc""")
ev["structured_log_sample"] = kql("""AppTraces | where AppRoleName endswith "appointment-service" and Message == "http.request"
| project TimeGenerated, Message, correlation_id=tostring(Properties.correlation_id), operation=tostring(Properties.operation),
  status=tostring(Properties.status), duration_ms=tostring(Properties.duration_ms) | take 5""")

dash = {}
for q in sorted((ROOT / "monitoring/queries").glob("d[1-6]_*.kql")):
    rows = kql(q.read_text())
    dash[q.stem] = {"rows": 0 if rows and "error" in rows[0] else len(rows), "sample": rows[:3]}
ev["dashboard_queries"] = dash

stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ")
(OUT / f"observability-{stamp}.json").write_text(json.dumps(ev, indent=1, default=str))
print(json.dumps({"file": f"observability-{stamp}.json", "privacy_hits": len([r for r in ev["privacy_scan"] if r.get("hits")]),
                  "trace_services": ev.get("trace_services_touched"), "multi_service_traces": ev["w3c_traces_spanning_services"],
                  "slo": ev["slo"], "metrics": len(ev["custom_metrics"]),
                  "dashboards_with_data": sum(1 for v in dash.values() if v["rows"]), "dashboard_queries": len(dash)}, indent=1))
