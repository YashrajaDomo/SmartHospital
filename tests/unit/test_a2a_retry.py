"""Regression: a peer agent starting from zero replicas answered 503 and the orchestrator returned 500 (Azure e2e AG-2/AG-3)."""
import asyncio

import httpx
import pytest

from agentkit import a2a
from shcommon.errors import DependencyUnavailable


def _transport(statuses):
    calls = iter(statuses)

    def handler(request):
        return httpx.Response(next(calls), json={"ok": True})
    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(a2a, "RETRY_DELAYS", (0, 0, 0))


def test_cold_start_503_is_retried(monkeypatch):
    monkeypatch.setattr(a2a, "_http", httpx.AsyncClient(transport=_transport([503, 503, 200])))
    r = asyncio.run(a2a._request("GET", "http://sh-triage/x", "triage"))
    assert r.status_code == 200


def test_persistent_503_becomes_dependency_unavailable(monkeypatch):
    monkeypatch.setattr(a2a, "_http", httpx.AsyncClient(transport=_transport([503] * 4)))
    with pytest.raises(DependencyUnavailable):
        asyncio.run(a2a._request("GET", "http://sh-triage/x", "triage"))


def test_client_errors_are_not_retried(monkeypatch):
    monkeypatch.setattr(a2a, "_http", httpx.AsyncClient(transport=_transport([403])))
    assert asyncio.run(a2a._request("GET", "http://sh-triage/x", "triage")).status_code == 403
