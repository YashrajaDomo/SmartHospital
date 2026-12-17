"""Scenario S5 step 1-2: a real "morning surge" through the public APIs (synthetic data only), then the Operations
agent's daily brief. Evidence -> docs/evidence/surge/surge-<ts>.json.

  python scripts/surge.py            # create the surge (walk-ins checked in + admissions) and ask for the brief
  python scripts/surge.py --cleanup  # discharge the surge admissions (frees the beds again)
"""
import json
import os
import random
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
RG = os.environ.get("RG", "Sample")
WIN = os.name == "nt"
GW = os.environ.get("BASE_URL") or subprocess.run(
    ["az", "deployment", "group", "show", "-g", RG, "-n", "apps", "--query", "properties.outputs.gatewayUrl.value", "-o", "tsv"],
    capture_output=True, text=True, shell=WIN).stdout.strip()
API = f"{GW.rstrip('/')}/api/v1"
PW = os.environ["DEMO_USER_PASSWORD"]
OUT = ROOT / "docs/evidence/surge"
STATE = OUT / "surge-state.json"
C = httpx.Client(timeout=120)
_tok: dict[str, str] = {}


def H(user):
    if user not in _tok:
        _tok[user] = C.post(f"{API}/auth/login", json={"username": user, "password": PW}).json()["access_token"]
    return {"authorization": f"Bearer {_tok[user]}"}


def call(user, method, path, **kw):
    r = C.request(method, API + path, headers=H(user), **kw)
    r.raise_for_status()
    return r.json()


def new_patient(kind):
    return call("reception1", "POST", "/patients", json={
        "first_name": kind, "last_name": f"Surge{random.randint(1000, 9999)}", "date_of_birth": "1988-03-02", "gender": "female",
        "phone": f"+91-96{random.randint(10000000, 99999999)}", "email": "surge@example.test"})["id"]


def surge(walkins=12, target_occupancy=0.87):
    t0 = datetime.now(timezone.utc)
    st = {"started_at": t0.isoformat(timespec="seconds"), "appointments": [], "admissions": []}
    before = call("admin1", "POST", "/agents/operations/invoke", json={"skill": "daily_brief", "input": {}})
    st["figures_before"] = before.get("figures")
    # 1. walk-in wave: register, book the next free General Medicine slot, check in
    d = date.today()
    for _ in range(walkins):
        pid = new_patient("Walkin")
        slots = []
        for off in range(0, 4):
            slots = call("reception1", "GET", "/appointments/slots", params={"department": "General Medicine",
                                                                             "date": (d + timedelta(days=off)).isoformat()})["items"]
            if slots:
                break
        a = call("reception1", "POST", "/appointments", json={"patient_id": pid, "slot_id": slots[0]["slot_id"], "reason": "fever (surge)"})
        call("reception1", "POST", f"/appointments/{a['id']}/checkin")
        st["appointments"].append(a["id"])
    # 2. admissions until general-ward occupancy crosses the surge threshold
    while call("admin1", "GET", "/occupancy")["occupancy_ratio"] < target_occupancy:
        beds = call("nurse1", "GET", "/beds", params={"status": "available"})["items"]
        if not beds:
            break
        adm = call("nurse1", "POST", "/admissions", json={"patient_id": new_patient("Inpatient"), "bed_id": beds[0]["id"],
                                                          "reason": "Observation (surge)"})
        st["admissions"].append(adm["id"])
    STATE.write_text(json.dumps(st, indent=1))
    time.sleep(20)  # events consumed, metrics emitted
    brief = call("admin1", "POST", "/agents/operations/invoke", json={"skill": "daily_brief", "input": {}})
    st["occupancy_after"] = call("admin1", "GET", "/occupancy")
    st["brief"] = brief
    st["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    STATE.write_text(json.dumps(st, indent=1))
    stamp = t0.strftime("%Y%m%dT%H%MZ")
    (OUT / f"surge-{stamp}.json").write_text(json.dumps(st, indent=1, default=str))
    res = brief
    print(json.dumps({"file": f"surge-{stamp}.json", "walkins_checked_in": len(st["appointments"]), "admissions": len(st["admissions"]),
                      "occupancy": st["occupancy_after"].get("occupancy_ratio"), "surge": res.get("surge"),
                      "warnings": res.get("surge_warnings"), "brief": (res.get("brief") or "")[:600]}, indent=1))


def cleanup():
    st = json.loads(STATE.read_text())
    for a in st["admissions"]:
        try:
            call("nurse1", "POST", f"/admissions/{a}/discharge")
        except httpx.HTTPStatusError as e:
            print("discharge", a, e.response.status_code)
    print(f"cleanup: {len(st['admissions'])} surge admissions discharged (beds freed); checked-in walk-ins stay in the OPD queue")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    cleanup() if "--cleanup" in sys.argv else surge()
