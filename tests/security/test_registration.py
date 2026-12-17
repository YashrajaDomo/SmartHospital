"""Public self-registration: always a patient, never a staff role; strong passwords; scoped to its own record."""
import random
import time

import httpx
import pytest

from gw import API


def _body(**over):
    n = f"{int(time.time())}{random.randint(100, 999)}"
    b = {"username": f"sec{n}", "password": "Dummy-pass-123", "first_name": "Test", "last_name": f"Synthetic{n}",
         "date_of_birth": "1990-01-01", "gender": "other", "phone": f"+91-95{random.randint(10000000, 99999999)}",
         "email": "test@example.test"}
    b.update(over)
    return b


def test_register_creates_patient_and_scopes_access():
    c = httpx.Client(timeout=30)
    b = _body()
    r = c.post(f"{API}/auth/register", json=b)
    assert r.status_code == 201 and r.json()["role"] == "patient"
    pid = r.json()["patient_id"]
    tok = c.post(f"{API}/auth/login", json={"username": b["username"], "password": b["password"]}).json()
    assert tok["user"]["role"] == "patient" and tok["user"]["patient_id"] == pid
    h = {"authorization": f"Bearer {tok['access_token']}"}
    assert c.get(f"{API}/patients/{pid}", headers=h).status_code == 200
    assert c.get(f"{API}/patients/P-1001", headers=h).status_code == 403          # another patient
    assert c.get(f"{API}/stock", headers=h).status_code == 403           # staff-only API


@pytest.mark.parametrize("role", ["doctor", "administrator"])
def test_register_cannot_choose_a_role(role):
    r = httpx.post(f"{API}/auth/register", json=_body(role=role), timeout=30)
    assert r.status_code == 422


@pytest.mark.parametrize("pw", ["short1", "onlyletterspassword"])
def test_register_rejects_weak_passwords(pw):
    assert httpx.post(f"{API}/auth/register", json=_body(password=pw), timeout=30).status_code == 422


def test_register_duplicate_username_conflicts():
    b = _body()
    assert httpx.post(f"{API}/auth/register", json=b, timeout=30).status_code == 201
    r = httpx.post(f"{API}/auth/register", json=_body(username=b["username"]), timeout=30)
    assert r.status_code == 409
