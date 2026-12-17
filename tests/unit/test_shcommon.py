"""Unit tests for the shared library: pseudonymisation, JWT/role checks, event envelopes and the
idempotent consumer (retry / dead-letter / duplicate handling) - no database or network."""
import time
from datetime import datetime

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.requests import Request

from shcommon import auth, events, privacy
from shcommon.config import settings
from shcommon.errors import AuthInvalid, Forbidden


# ------------------------------------------------------------------ privacy
def test_patient_ref_is_deterministic_and_pseudonymous():
    a, b = privacy.patient_ref("P-1001"), privacy.patient_ref("P-1001")
    assert a == b and a.startswith("p_") and len(a) == 12
    assert "1001" not in a


def test_patient_ref_differs_per_patient_and_empty_for_none():
    assert privacy.patient_ref("P-1001") != privacy.patient_ref("P-1002")
    assert privacy.patient_ref(None) == "" and privacy.patient_ref("") == ""


def test_patient_ref_depends_on_key(monkeypatch):
    before = privacy.patient_ref("P-1001")
    monkeypatch.setattr(settings(), "patient_ref_key", "another-dummy-key")
    assert privacy.patient_ref("P-1001") != before


@pytest.mark.parametrize("phone,expected", [("+91-9000010000", "***********000"), ("12", "12"), ("", ""), (None, "")])
def test_mask_phone(phone, expected):
    assert privacy.mask_phone(phone) == expected


@pytest.mark.parametrize("email,expected", [("patient1@example.test", "p***@example.test"), ("bad", ""), (None, "")])
def test_mask_email(email, expected):
    assert privacy.mask_email(email) == expected


# ------------------------------------------------------------------ auth
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _token(**over):
    s = settings()
    claims = {"sub": "U-test", "role": "patient", "patient_id": "P-1001", "iss": s.jwt_issuer, "aud": s.jwt_audience,
              "exp": int(time.time()) + 300}
    claims.update(over)
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, KEY, algorithm="RS256", headers={"kid": "test"})


@pytest.fixture
def jwks(monkeypatch):
    monkeypatch.setattr(auth._jwks, "key", lambda kid: KEY.public_key())


def _req(token: str | None = None) -> Request:
    headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
    return Request({"type": "http", "method": "GET", "path": "/v1/x", "headers": headers, "query_string": b""})


def test_decode_valid_token(jwks):
    assert auth.decode_token(_token())["role"] == "patient"


@pytest.mark.parametrize("over,msg", [({"exp": int(time.time()) - 10}, "expired"), ({"aud": "other-api"}, "Invalid"),
                                      ({"iss": "evil"}, "Invalid"), ({"role": None}, "Invalid")])
def test_decode_rejects_bad_claims(jwks, over, msg):
    with pytest.raises(AuthInvalid) as e:
        auth.decode_token(_token(**over))
    assert msg in e.value.message


def test_decode_rejects_alg_none_and_foreign_key(jwks):
    none_tok = jwt.encode({"sub": "x", "role": "administrator", "exp": int(time.time()) + 60}, None, algorithm="none")
    with pytest.raises(AuthInvalid):
        auth.decode_token(none_tok)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode({"sub": "x", "role": "administrator", "exp": int(time.time()) + 60}, other, algorithm="RS256",
                        headers={"kid": "test"})
    with pytest.raises(AuthInvalid):
        auth.decode_token(forged)


def test_require_role_allows_listed_role(jwks):
    caller = auth.require_role("patient", "doctor")(_req(_token()))
    assert caller.role == "patient" and caller.patient_id == "P-1001"


def test_require_role_denies_other_role(jwks):
    with pytest.raises(Forbidden):
        auth.require_role("pharmacist")(_req(_token()))


def test_require_role_missing_token_is_401():
    with pytest.raises(AuthInvalid):
        auth.require_role("patient")(_req(None))


def test_patient_scope_with_fake_callers():
    me = auth.Caller(sub="U-1", role="patient", patient_id="P-1001")
    doc = auth.Caller(sub="U-2", role="doctor")
    assert me.can_access_patient("P-1001") and not me.can_access_patient("P-1002")
    assert doc.can_access_patient("P-1002")
    auth.require_patient_scope(_req(), me, "P-1001")
    with pytest.raises(Forbidden):
        auth.require_patient_scope(_req(), me, "P-1002")


# ------------------------------------------------------------------ events
def test_envelope_has_required_fields_and_pseudonymised_patient():
    env = events.envelope("AppointmentBooked", {"appointment_id": "A-1"}, patient_id="P-1001")
    assert all(k in env for k in events.REQUIRED)
    assert env["patient_ref"] == privacy.patient_ref("P-1001") and "P-1001" not in str(env["patient_ref"])
    datetime.fromisoformat(env["occurred_at"])
    assert events.validate_envelope(env) is env


def test_validate_envelope_accepts_json_and_rejects_malformed():
    import json
    env = events.envelope("PaymentReceived", {"invoice_id": "INV-1"})
    assert events.validate_envelope(json.dumps(env))["event_type"] == "PaymentReceived"
    for bad in ({}, {**env, "data": "x"}, {k: v for k, v in env.items() if k != "event_id"}, [1, 2]):
        with pytest.raises(events.PoisonMessage):
            events.validate_envelope(bad)


def test_every_catalogued_type_has_a_topic():
    assert set(events.TOPIC_OF) == {t for ts in events.CATALOG["topics"].values() for t in ts}


class FakeBus:
    def __init__(self):
        self.calls = []

    def ack(self, t, s, tok):
        self.calls.append(("ack", tok))

    def release(self, t, s, tok, delay=10):
        self.calls.append(("release", tok, delay))

    def dead_letter(self, t, s, tok):
        self.calls.append(("dead_letter", tok))


class FakeDB:
    def __init__(self):
        self.processed, self.failed = {}, []

    def scope(self):
        db = self

        class S:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def get(self, model, key):
                return db.processed.get(key)

            def add(self, obj):
                if isinstance(obj, events.ProcessedEvent):
                    db.processed[obj.event_id] = obj
                else:
                    db.failed.append(obj)
        return S()


@pytest.fixture
def consumer(monkeypatch):
    b, d = FakeBus(), FakeDB()
    monkeypatch.setattr(events, "bus", lambda: b)
    monkeypatch.setattr(events, "session_scope", d.scope)
    return b, d


def test_consumer_processes_once_and_ignores_duplicate(consumer):
    b, d = consumer
    seen = []
    env = events.envelope("AppointmentBooked", {"appointment_id": "A-1"})
    events._process("t", "s", {"AppointmentBooked": seen.append}, 1, 1, env, "AppointmentBooked")
    events._process("t", "s", {"AppointmentBooked": seen.append}, 2, 1, env, "AppointmentBooked")
    assert len(seen) == 1 and env["event_id"] in d.processed
    assert b.calls == [("ack", 1), ("ack", 2)]


def test_consumer_retries_with_backoff_then_dead_letters(consumer):
    b, d = consumer

    def boom(e):
        raise RuntimeError("transient")
    env = events.envelope("LabOrdered", {"order_id": "LO-1"})
    events._process("t", "s", {"LabOrdered": boom}, 7, 2, env, "LabOrdered")
    assert b.calls[-1] == ("release", 7, 4)
    events._process("t", "s", {"LabOrdered": boom}, 8, 5, env, "LabOrdered")
    assert b.calls[-1] == ("dead_letter", 8) and d.failed and env["event_id"] not in d.processed


def test_consumer_poison_and_malformed_go_straight_to_dead_letter(consumer):
    b, d = consumer

    def poison(e):
        raise events.PoisonMessage("never")
    env = events.envelope("LabOrdered", {"order_id": "LO-1"})
    events._process("t", "s", {"LabOrdered": poison}, 1, 1, env, "LabOrdered")
    events._process("t", "s", {}, 2, 1, {"junk": True}, "LabOrdered")
    assert b.calls == [("dead_letter", 1), ("dead_letter", 2)] and len(d.failed) == 2


# ------------------------------------------------------------------ MCP transport (regression)
def test_mcp_endpoint_accepts_in_cluster_host_header():
    """Regression: FastMCP's default DNS-rebinding protection answered 421 to Host 'emr:8000'."""
    from starlette.testclient import TestClient

    from shcommon.mcp import make_mcp
    m = make_mcp("unit")
    with TestClient(m.streamable_http_app()) as c:
        r = c.post("/mcp", headers={"host": "emr:8000", "accept": "application/json, text/event-stream"},
                   json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert r.status_code != 421, r.text
