"""Gateway regressions found in the incident drill and the security suite."""
import importlib.util
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def gw(monkeypatch):
    spec = importlib.util.spec_from_file_location("gateway_main", ROOT / "gateway/app/main.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["gateway_main"] = mod
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "decode_token", lambda t: {"sub": "U-test", "role": "pharmacist"})
    return mod


def _fake(status, headers=None):
    async def request(*a, **k):
        return httpx.Response(status, content=b"not ours", headers=headers or {})
    return request


def test_ingress_404_becomes_503(gw, monkeypatch):
    """Drill D1: a deactivated app answers 404 from the platform ingress; it must surface as an outage."""
    monkeypatch.setattr(gw.http, "request", _fake(404))
    r = TestClient(gw.app).get("/api/v1/stock", headers={"authorization": "Bearer dummy"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "DEP_UNAVAILABLE"


def test_service_404_passes_through(gw, monkeypatch):
    monkeypatch.setattr(gw.http, "request", _fake(404, {"x-correlation-id": "c-test", "content-type": "application/json"}))
    r = TestClient(gw.app).get("/api/v1/stock", headers={"authorization": "Bearer dummy"})
    assert r.status_code == 404


def test_security_headers_present(gw):
    r = TestClient(gw.app).get("/health")
    for h in ("strict-transport-security", "x-content-type-options", "x-frame-options", "content-security-policy"):
        assert h in r.headers


def test_spoofed_forwarded_for_does_not_reset_login_limit(gw, monkeypatch):
    """Security finding: the login limit must key on the ingress-appended (last) X-Forwarded-For hop."""
    monkeypatch.setattr(gw.http, "request", _fake(401, {"x-correlation-id": "c", "content-type": "application/json"}))
    c = TestClient(gw.app)
    codes = [c.post("/api/v1/auth/login", json={"username": "x", "password": "dummy"},
                    headers={"x-forwarded-for": f"10.0.0.{i}, 203.0.113.7"}).status_code for i in range(30)]
    assert 429 in codes
