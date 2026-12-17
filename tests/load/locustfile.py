"""Locust load test for the main read / search / booking flows through the API gateway.

Run (headless, 20 users, 60 s) from the repository root:
  locust -f tests/load/locustfile.py --headless -u 20 -r 5 -t 60s --host http://localhost:8088 \
         --csv docs/evidence/load/run --html docs/evidence/load/report.html
From a container on Docker Desktop use --host http://host.docker.internal:8088.
The demo password comes from DEMO_USER_PASSWORD or the git-ignored .env (tests/gw.py); it is never logged.

Each virtual user is pinned to one demo account (the gateway rate-limits per account and logins per IP), so
tokens are fetched once per account at start-up. Booking conflicts (409, slot already taken) are an expected
outcome under concurrency and are counted as successes; every booking made is cancelled again."""
import random
import sys
import threading
from datetime import date, timedelta
from pathlib import Path

import httpx
from locust import HttpUser, between, events, task

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gw import demo_password  # noqa: E402

ACCOUNTS = ["patient1", "patient2", "reception1", "doctor1", "nurse1", "admin1"]
DEPTS = ["General Medicine", "Dermatology", "Cardiology", "Orthopaedics", "Paediatrics", "ENT", "Neurology"]
TOKENS: dict[str, str] = {}
_lock = threading.Lock()
_n = {"i": 0}


@events.test_start.add_listener
def login_all(environment, **_):
    pw = demo_password()
    for u in ACCOUNTS:
        r = httpx.post(f"{environment.host}/api/v1/auth/login", json={"username": u, "password": pw}, timeout=30)
        r.raise_for_status()
        TOKENS[u] = r.json()["access_token"]


def day(n: int | None = None) -> str:
    d = date.today() + timedelta(days=n or random.randint(1, 5))
    return (d + timedelta(days=1) if d.weekday() == 6 else d).isoformat()


class HospitalUser(HttpUser):
    wait_time = between(1, 3)

    def on_start(self):
        with _lock:
            self.account = ACCOUNTS[_n["i"] % len(ACCOUNTS)]
            _n["i"] += 1
        self.client.headers.update({"authorization": f"Bearer {TOKENS[self.account]}"})
        self.role = {"patient1": "patient", "patient2": "patient", "reception1": "receptionist"}.get(self.account, "staff")

    # ---------------- read flows
    @task(4)
    def list_departments(self):
        self.client.get("/api/v1/departments", name="GET /departments")

    @task(4)
    def search_slots(self):
        self.client.get("/api/v1/slots", params={"department": random.choice(DEPTS), "date": day()}, name="GET /slots (search)")

    @task(3)
    def my_appointments(self):
        if self.role in ("patient", "receptionist") or self.account in ("doctor1", "nurse1", "admin1"):
            self.client.get("/api/v1/appointments", params={"limit": 20}, name="GET /appointments")

    @task(2)
    def staff_reads(self):
        if self.account == "doctor1":
            self.client.get("/api/v1/encounters", params={"limit": 20}, name="GET /encounters")
        elif self.account == "nurse1":
            self.client.get("/api/v1/beds", name="GET /beds")
        elif self.account == "admin1":
            self.client.get("/api/v1/occupancy", name="GET /occupancy")
        elif self.account == "reception1":
            self.client.get("/api/v1/patients", params={"q": random.choice(["sh", "ra", "P-10"])}, name="GET /patients (search)")
        else:
            self.client.get("/api/v1/patients/" + ("P-1001" if self.account == "patient1" else "P-1002"), name="GET /patients/{id}")

    # ---------------- booking flow: search -> book -> cancel
    @task(2)
    def book_and_cancel(self):
        if self.role not in ("patient", "receptionist"):
            return
        r = self.client.get("/api/v1/slots", params={"department": random.choice(DEPTS), "date": day()}, name="GET /slots (search)")
        items = r.json().get("items", []) if r.status_code == 200 else []
        if not items:
            return
        slot = random.choice(items[:10])
        pid = {"patient1": "P-1001", "patient2": "P-1002"}.get(self.account) or f"P-10{random.randint(10, 40)}"
        with self.client.post("/api/v1/appointments", json={"patient_id": pid, "slot_id": slot["slot_id"], "reason": "load test (synthetic)"},
                              name="POST /appointments (book)", catch_response=True) as b:
            if b.status_code == 409:
                b.success()  # slot taken by a concurrent user - correct behaviour
                return
            if b.status_code != 201:
                b.failure(f"booking -> {b.status_code}")
                return
        self.client.post(f"/api/v1/appointments/{b.json()['id']}/cancel", name="POST /appointments/{id}/cancel")
