"""OpenAPI contract tests. Each service's FastAPI app is imported (no database or broker is touched at
import time), its OpenAPI document is exported to docs/openapi/<service>.json, and the paths and request
fields the web UI, the gateway and other services depend on are asserted."""
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "openapi"
SERVICES = ["identity", "patient", "doctor_staff", "appointment", "emr", "lab", "pharmacy", "billing", "bed_ward",
            "notification"]
AGENT_APPS = ["orchestrator", "operations"]


def _load(name: str, path: Path, env: dict | None = None):
    os.environ.update(env or {})
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


EXPORT = """import importlib.util, json, sys
sys.path[:0] = [sys.argv[3], sys.argv[4]]
spec = importlib.util.spec_from_file_location("exported_app", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
open(sys.argv[2], "w").write(json.dumps(mod.app.openapi(), indent=1, sort_keys=True))"""


def _export(name: str, path: Path, env: dict | None = None) -> dict:
    """Each app is imported in its own interpreter: services share one SQLAlchemy metadata registry."""
    target = OUT / f"{name}.json"
    subprocess.run([sys.executable, "-c", EXPORT, str(path), str(target), str(ROOT / "common"), str(ROOT / "agents")],
                   env={**os.environ, "SERVICE_NAME": f"{name}-service", **(env or {})}, check=True,
                   capture_output=True, timeout=120)
    return json.loads(target.read_text())


@pytest.fixture(scope="session")
def specs() -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    out = {s.replace("_", "-"): _export(s.replace("_", "-"), ROOT / "services" / s / "app" / "main.py") for s in SERVICES}
    for a in AGENT_APPS:
        out[a] = _export(a, ROOT / "agents" / "app.py", {"AGENT_NAME": a})
    return out


@pytest.fixture(scope="session")
def gateway_routes() -> dict:
    return _load("gateway_main", ROOT / "gateway" / "app" / "main.py").ROUTES


def _norm(p: str) -> str:
    return re.sub(r"\{[^}]+\}", "{x}", p)


def _paths(spec) -> set[str]:
    return {_norm(p) for p in spec["paths"]}


# paths called by the web UI (web/src), relative to /api/v1
UI_PATHS = """/admissions /admissions/{x}/discharge /agents/{x}/invoke /alerts /appointments /appointments/{x}/cancel
/appointments/{x}/checkin /appointments/{x}/complete /appointments/{x}/noshow /appointments/{x}/start /appointments/slots
/appointments/stats /approvals /approvals/{x}/decision /auth/login /auth/me /beds /charges /chat /claims /dispense /encounters
/encounters/{x}/close /encounters/{x}/orders /encounters/{x}/vitals /flows/discharge /invoices /invoices/{x}
/lab/critical-alerts /lab/critical-alerts/{x}/ack /lab/orders /lab/orders/{x}/collect /lab/orders/{x}/results
/lab/patients/{x}/results /notifications /notifications/{x}/redrive /occupancy /ops/dashboards /ops/telemetry/{x} /patients
/payments /pharmacy/prescriptions/{x}/verify /pharmacy/queue /preferences /prescriptions /records/{x} /stock
/stock/restock""".split()


@pytest.mark.parametrize("path", UI_PATHS)
def test_ui_path_is_served_by_routed_service(specs, gateway_routes, path):
    target = gateway_routes[path.strip("/").split("/")[0]]
    paths = _paths(specs[target])
    assert _norm("/v1" + path) in paths or _norm("/v1" + path).rstrip("/") + "/" in paths or \
        ("/v1" + path).rstrip("/") in {p.rstrip("/") for p in paths}, f"{path} not in {target}"


def test_every_gateway_segment_has_a_backing_route(specs, gateway_routes):
    for seg, target in gateway_routes.items():
        assert any(p.startswith(f"/v1/{seg}") for p in specs[target]["paths"]), f"/v1/{seg} missing in {target}"


@pytest.mark.parametrize("name", [s.replace("_", "-") for s in SERVICES] + AGENT_APPS)
def test_health_and_ready_probes(specs, name):
    assert {"/health", "/ready"} <= set(specs[name]["paths"])


def _body_schema(spec, path, method="post"):
    ref = spec["paths"][path][method]["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    return spec["components"]["schemas"][ref.split("/")[-1]]


@pytest.mark.parametrize("svc,path,required", [
    ("orchestrator", "/v1/chat", {"session_id", "message"}),
    ("orchestrator", "/v1/flows/discharge", {"patient_id"}),
    ("orchestrator", "/v1/approvals/{approval_id}/decision", {"approve"}),
    ("emr", "/v1/prescriptions", {"encounter_id", "items"}),
    ("emr", "/v1/encounters", {"patient_id"}),
])
def test_request_body_contracts(specs, svc, path, required):
    assert required <= set(_body_schema(specs[svc], path).get("required", []))


def test_agent_invoke_accepts_skill_and_input(specs):
    props = _body_schema(specs["orchestrator"], "/v1/agents/{agent}/invoke")["properties"]
    assert {"skill", "input"} <= set(props)


def test_login_route_and_jwks_exposed(specs):
    assert "post" in specs["identity"]["paths"]["/v1/auth/login"]
    assert "/.well-known/jwks.json" in specs["identity"]["paths"]


def test_a2a_agent_card_on_operations(specs):
    assert {"/a2a", "/.well-known/agent-card.json", "/v1/ops/dashboards"} <= set(specs["operations"]["paths"])
