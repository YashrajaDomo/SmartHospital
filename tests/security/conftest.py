"""Collects every security test outcome (plus recorded observations) into docs/evidence/security-results.json."""
import json
import time
from pathlib import Path

import pytest

from gw import BASE_URL, Gateway

RESULTS = []
OUT = Path(__file__).resolve().parents[2] / "docs" / "evidence" / "security-results.json"


@pytest.fixture(scope="session")
def gw():
    g = Gateway(timeout=60)
    try:
        g.c.get(BASE_URL + "/health", timeout=5).raise_for_status()
    except Exception:
        pytest.skip(f"gateway not reachable at {BASE_URL}")
    return g


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    out = yield
    rep = out.get_result()
    if rep.when == "call" or (rep.when == "setup" and rep.outcome != "passed"):
        RESULTS.append({"test": item.nodeid.split("::", 1)[1], "outcome": rep.outcome,
                        "seconds": round(rep.duration, 2),
                        "observed": dict(rep.user_properties).get("observed", ""),
                        "error": str(rep.longrepr).splitlines()[-1][:300] if rep.failed else ""})


def pytest_sessionfinish(session):
    if RESULTS:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        summary = {s: sum(r["outcome"] == s for r in RESULTS) for s in ("passed", "failed", "skipped")}
        OUT.write_text(json.dumps({"target": BASE_URL, "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                   "summary": summary, "results": RESULTS}, indent=1))
