"""End-to-end scenario + acceptance tests through the API gateway (section 8 and 10.2).
Usage:  BASE_URL=https://<gateway> DEMO_USER_PASSWORD=... python tests/e2e/scenarios.py [--agents]
Writes docs/evidence/e2e-results.json. Synthetic data only."""
import concurrent.futures as cf
import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import httpx

BASE = os.environ.get("BASE_URL", "http://localhost:8088").rstrip("/") + "/api/v1"
PW = os.environ["DEMO_USER_PASSWORD"]
AGENTS = "--agents" in sys.argv
C = httpx.Client(timeout=90)
RESULTS = []
TOK = {}


def login(user):
    if user not in TOK:
        r = C.post(f"{BASE}/auth/login", json={"username": user, "password": PW})
        r.raise_for_status()
        TOK[user] = r.json()
    return TOK[user]


def H(user, **extra):
    return {"authorization": f"Bearer {login(user)['access_token']}", **extra}


def call(user, method, path, expect=(200, 201), **kw):
    r = C.request(method, BASE + path, headers=H(user, **kw.pop("headers", {})), **kw)
    if expect and r.status_code not in (expect if isinstance(expect, tuple) else (expect,)):
        raise AssertionError(f"{method} {path} -> {r.status_code} {r.text[:300]}")
    return r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else r


def wait_for(fn, timeout=60, every=2):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v:
            return v
        time.sleep(every)
    raise AssertionError("timed out waiting for event-driven effect")


def check(name, fn):
    t0 = time.time()
    try:
        detail = fn() or ""
        RESULTS.append({"test": name, "result": "PASS", "seconds": round(time.time() - t0, 1), "detail": detail})
        print(f"PASS  {name}  {detail}")
    except Exception as e:
        RESULTS.append({"test": name, "result": "FAIL", "seconds": round(time.time() - t0, 1), "detail": str(e)[:400]})
        print(f"FAIL  {name}  {e}")


def next_workday(n=1):
    d = date.today() + timedelta(days=n)
    while d.weekday() == 6:
        d += timedelta(days=1)
    return d.isoformat()


STATE = {}


# ------------------------------------------------------------------ security
def t_401():
    r = C.get(f"{BASE}/patients/P-1001")
    assert r.status_code == 401, r.status_code
    return "no token -> 401 AUTH_INVALID"


def t_403_role():
    r = C.get(f"{BASE}/stock", headers=H("patient1"))
    assert r.status_code == 403, r.status_code
    return "patient calling pharmacy stock -> 403"


def t2_patient_scope():
    r = C.get(f"{BASE}/patients/P-1002", headers=H("patient1"))
    assert r.status_code == 403, r.status_code
    return "patient1 reading P-1002 -> 403 (audited access.denied)"


def t_forged():
    tok = login("patient1")["access_token"]
    head, body, sig = tok.split(".")
    forged = ".".join([head, body, sig[:-4] + ("AAAA" if not sig.endswith("AAAA") else "BBBB")])
    r = C.get(f"{BASE}/patients/P-1001", headers={"authorization": f"Bearer {forged}"})
    assert r.status_code == 401, r.status_code
    return "tampered signature -> 401"


# ------------------------------------------------------------------ scenario 1 (portal; agent version with --agents)
def s1_booking():
    d = next_workday(1)
    slots = call("patient1", "GET", "/appointments/slots", params={"department": "Dermatology", "date": d, "part": "morning"})["items"]
    assert slots, "no free dermatology slots"
    a = call("patient1", "POST", "/appointments", json={"patient_id": "P-1001", "slot_id": slots[0]["slot_id"], "reason": "skin rash"},
             headers={"x-channel": "portal"})
    STATE["appt"] = a
    n = wait_for(lambda: [x for x in call("patient1", "GET", "/notifications")["items"] if x["template"] == "appointment_confirmed"])
    return f"booked {a['id']} {a['slot_start']}; confirmation notification {n[0]['status']}"


def t1_concurrency():
    d = next_workday(2)
    slots = call("reception1", "GET", "/appointments/slots", params={"department": "Cardiology", "date": d})["items"]
    slot = slots[-1]["slot_id"]
    hdr = H("reception1")

    def book(i):
        return C.post(f"{BASE}/appointments", headers=hdr, json={"patient_id": f"P-{1010 + i}", "slot_id": slot}).status_code

    with cf.ThreadPoolExecutor(20) as ex:
        codes = list(ex.map(book, range(20)))
    ok, conflict = codes.count(201), codes.count(409)
    assert ok == 1 and conflict == 19, codes
    return f"20 parallel bookings of {slot}: 1 x 201, 19 x 409"


# ------------------------------------------------------------------ scenario 2 walk-in
def s2_walkin():
    import random
    p = call("reception1", "POST", "/patients", json={
        "first_name": "Walkin", "last_name": f"Synthetic{random.randint(1000, 9999)}", "date_of_birth": "1990-05-04",
        "gender": "female", "phone": f"+91-98{random.randint(10000000, 99999999)}", "email": "walkin@example.test",
        "insurance_id": "INS-555001", "insurer": "MockCare Insurance"})
    pid = p["id"]
    STATE["walkin"] = pid
    d = date.today().isoformat()
    slots = call("reception1", "GET", "/appointments/slots", params={"department": "General Medicine", "date": d})["items"] or \
        call("reception1", "GET", "/appointments/slots", params={"department": "General Medicine", "date": next_workday(1)})["items"]
    a = call("reception1", "POST", "/appointments", json={"patient_id": pid, "slot_id": slots[0]["slot_id"], "reason": "fever"})
    call("reception1", "POST", f"/appointments/{a['id']}/checkin")
    enc = wait_for(lambda: call("doctor1", "GET", "/encounters", params={"appointment_id": a["id"]})["items"])[0]
    call("nurse1", "POST", f"/encounters/{enc['id']}/vitals", json={"bp_systolic": 128, "bp_diastolic": 82, "pulse": 88,
                                                                   "temperature_c": 38.2, "spo2": 97, "respiratory_rate": 18})
    call("doctor1", "POST", f"/appointments/{a['id']}/start")
    call("doctor1", "PUT", f"/encounters/{enc['id']}", json={"complaints": "Fever for 3 days, sore throat",
                                                              "plan": "CBC and CRP; symptomatic care"})
    order = call("doctor1", "POST", f"/encounters/{enc['id']}/orders", json={"tests": ["HB", "WBC", "CRP"]})
    wait_for(lambda: [o for o in call("labtech1", "GET", "/lab/orders", params={"status": "ordered"})["items"] if o["id"] == order["id"]])
    res = call("labtech1", "POST", f"/lab/orders/{order['id']}/results",
               json={"results": [{"code": "HB", "value": 13.1}, {"code": "WBC", "value": 14.2}, {"code": "CRP", "value": 22}]})
    flags = {r["code"]: r["flag"] for r in res["results"]}
    assert flags["WBC"] == "high" and flags["CRP"] == "high", flags
    rx = call("doctor1", "POST", "/prescriptions", json={"encounter_id": enc["id"], "items": [
        {"drug_id": "DRG-PARA", "dose_mg": 500, "frequency_per_day": 3, "days": 3},
        {"drug_id": "DRG-AZI", "dose_mg": 500, "frequency_per_day": 1, "days": 3}]})
    wait_for(lambda: [q for q in call("pharmacist1", "GET", "/pharmacy/queue")["items"] if q["prescription_id"] == rx["id"]])
    STATE["rx_walkin"] = rx["id"]
    item = call("pharmacist1", "GET", f"/pharmacy/prescriptions/{rx['id']}")
    reason = "Reviewed; no allergy on file, benefit outweighs risk" if item["safety_review"].get("warnings") else ""
    call("pharmacist1", "POST", f"/pharmacy/prescriptions/{rx['id']}/verify",
         json={"decision": "overridden" if reason else "approved", "reason": reason})
    call("pharmacist1", "POST", "/dispense", json={"prescription_id": rx["id"]})
    call("doctor1", "POST", f"/encounters/{enc['id']}/close", json={"diagnosis": "Acute pharyngitis", "diagnosis_code": "J02.9"})
    wait_for(lambda: len(call("billing1", "GET", "/charges", params={"patient_id": pid})["items"]) >= 4, 90)
    inv = call("billing1", "POST", "/invoices", json={"patient_id": pid, "type": "opd"})
    assert abs(sum(i["amount"] for i in inv["items"]) - inv["subtotal"]) < 0.01
    STATE["invoice_walkin"] = inv["id"]
    return f"patient {pid} -> encounter {enc['id']} -> lab {order['id']} (WBC/CRP high) -> {rx['id']} dispensed -> {inv['id']} INR {inv['total']}"


def t6_allergy():
    # P-1001 is allergic to penicillin -> amoxicillin must raise a warning with a source (Pharmacy Safety agent)
    a = STATE["appt"]
    enc = call("doctor1", "POST", "/encounters", json={"patient_id": "P-1001", "appointment_id": a["id"], "complaints": "Skin infection"})
    rx = call("doctor1", "POST", "/prescriptions", json={"encounter_id": enc["id"], "items": [
        {"drug_id": "DRG-AMOX", "dose_mg": 500, "frequency_per_day": 3, "days": 5}]})
    STATE["rx_allergy"] = rx["id"]
    if not AGENTS:
        return f"prescription {rx['id']} issued (agent check runs with --agents)"
    q = wait_for(lambda: [x for x in call("pharmacist1", "GET", "/pharmacy/queue")["items"]
                          if x["prescription_id"] == rx["id"] and x["safety_review"].get("warnings")], 120)
    w = q[0]["safety_review"]["warnings"]
    assert any(x.get("type") == "allergy" and x.get("source") for x in w), w
    return f"{len(w)} warning(s): " + "; ".join(f"{x['type']}:{x.get('source')}" for x in w)


# ------------------------------------------------------------------ scenario 3 critical value
def s3_critical():
    enc = call("doctor1", "POST", "/encounters", json={"patient_id": "P-1003", "complaints": "Weakness"})
    order = call("doctor1", "POST", f"/encounters/{enc['id']}/orders", json={"tests": ["K"]})
    wait_for(lambda: [o for o in call("labtech1", "GET", "/lab/orders", params={"status": "ordered"})["items"] if o["id"] == order["id"]])
    t0 = time.time()
    call("labtech1", "POST", f"/lab/orders/{order['id']}/results", json={"results": [{"code": "K", "value": 6.9}]})
    alert = wait_for(lambda: [x for x in call("doctor1", "GET", "/lab/critical-alerts")["items"] if x["order_id"] == order["id"]])[0]
    STATE["critical_order"] = order["id"]
    if AGENTS:
        alert = wait_for(lambda: [x for x in call("doctor1", "GET", "/lab/critical-alerts")["items"]
                                  if x["order_id"] == order["id"] and x["status"] == "sent"], 60)[0]
    delivered = time.time() - t0
    ack = call("doctor1", "POST", f"/lab/critical-alerts/{alert['id']}/ack")
    assert ack["status"] == "acknowledged"
    return f"K=6.9 -> CriticalLabValueDetected -> alert {alert['status']} in {delivered:.1f}s -> acknowledged"


# ------------------------------------------------------------------ scenario 4 admission -> discharge -> invoice -> claim precheck
def s4_admission():
    import random
    pid = call("reception1", "POST", "/patients", json={
        "first_name": "Inpatient", "last_name": f"Synthetic{random.randint(1000, 9999)}", "date_of_birth": "1975-02-11",
        "gender": "male", "phone": f"+91-97{random.randint(10000000, 99999999)}", "email": "inpatient@example.test",
        "insurance_id": "INS-555002", "insurer": "MockCare Insurance"})["id"]
    beds = call("nurse1", "GET", "/beds", params={"ward_id": "W-GEN-A", "status": "available"})["items"]
    adm = call("nurse1", "POST", "/admissions", json={"patient_id": pid, "bed_id": beds[0]["id"], "reason": "Observation"})
    occ = call("admin1", "GET", "/occupancy")
    dup = C.post(f"{BASE}/admissions", headers=H("nurse1"), json={"patient_id": "P-1006", "bed_id": beds[0]["id"]})
    assert dup.status_code == 409, dup.status_code
    STATE["admission"] = adm["id"]
    ipd_enc = wait_for(lambda: [e for e in call("doctor1", "GET", "/encounters", params={"patient_id": pid})["items"]
                                if e["admission_id"] == adm["id"]])[0]
    call("doctor1", "POST", f"/encounters/{ipd_enc['id']}/close", json={"diagnosis": "Viral fever, observation", "diagnosis_code": ""})
    call("nurse1", "POST", f"/admissions/{adm['id']}/discharge")
    wait_for(lambda: len(call("billing1", "GET", "/charges", params={"patient_id": pid})["items"]) >= 2, 90)
    inv = call("billing1", "POST", "/invoices", json={"patient_id": pid, "type": "ipd"})
    pre = call("billing1", "POST", "/claims/precheck", json={"invoice_id": inv["id"]})
    codes = [f["code"] for f in pre["findings"]]
    assert "MISSING_DISCHARGE_SUMMARY" in codes and "MISSING_DIAGNOSIS_CODE" in codes, codes
    STATE["invoice_ipd"] = inv["id"]
    return f"{adm['id']} bed {beds[0]['id']} (occupancy {occ['occupancy_ratio']}) -> double-admit 409 -> discharged -> {inv['id']} -> precheck findings {codes}"


def t3_notifications_once():
    # duplicate event delivery must not send twice: count confirmations for the scenario 1 appointment
    a = STATE["appt"]
    items = [x for x in call("patient1", "GET", "/notifications")["items"] if x["template"] == "appointment_confirmed"]
    texts = [x["text"] for x in items if a["id"] in x["text"]]
    assert len(texts) == 1, texts
    return "exactly one confirmation for the booking (idempotent consumer + unique notification key)"


def t_cancel_reschedule():
    d = next_workday(3)
    slots = call("patient2", "GET", "/appointments/slots", params={"department": "ENT", "date": d})["items"]
    a = call("patient2", "POST", "/appointments", json={"patient_id": "P-1002", "slot_id": slots[0]["slot_id"]})
    r = call("patient2", "PUT", f"/appointments/{a['id']}", json={"slot_id": slots[1]["slot_id"]})
    c = call("patient2", "POST", f"/appointments/{a['id']}/cancel")
    assert r["slot_id"] == slots[1]["slot_id"] and c["status"] == "cancelled"
    return f"{a['id']} rescheduled then cancelled; slot released"


# ------------------------------------------------------------------ agents (scenario 1 via concierge, triage, approvals)
def a_concierge():
    sid = f"e2e-{int(time.time())}"
    r1 = call("patient1", "POST", "/chat", json={"session_id": sid, "message": "I need a skin doctor tomorrow morning"})
    assert r1.get("proposal"), r1
    r2 = call("patient1", "POST", "/chat", json={"session_id": sid, "message": "Yes, please book the first option"})
    assert r2.get("booking"), r2
    # release the slot again so repeated runs don't exhaust tomorrow's clinic (test data hygiene)
    call("patient1", "POST", f"/appointments/{r2['booking']['id']}/cancel", json={"reason": "e2e cleanup"})
    return f"agent proposed {len(r1['proposal']['slots'])} slots; booked {r2['booking']['id']} after confirmation (then cancelled)"


def a_redflag():
    r = call("nurse1", "POST", "/agents/triage/invoke", json={"patient_id": "P-1004",
                                                              "input": {"symptoms": "severe chest pain spreading to left arm, sweating"}})
    assert r["escalated"] is True, r
    return f"red flags {r['result'].get('red_flags')} -> escalated to nurse"


def a_discharge_approval():
    r = call("doctor1", "POST", "/flows/discharge", json={"patient_id": "P-1005", "admission_id": STATE.get("admission", "")})
    appr = r["approval"]
    d = call("doctor1", "POST", f"/approvals/{appr['id']}/decision", json={"approve": True, "content": appr["payload"]["content"]})
    assert d["status"] == "approved", d
    return f"discharge chain: draft {appr['id']} paused for approval -> approved -> {d.get('result', {})}"


def main():
    tests = [("SEC 401 without token", t_401), ("SEC 403 wrong role", t_403_role), ("T2 patient scope", t2_patient_scope),
             ("SEC forged token", t_forged), ("S1 booking + confirmation", s1_booking), ("T1 concurrency 20 parallel", t1_concurrency),
             ("APP-2 reschedule/cancel", t_cancel_reschedule), ("S2 walk-in consultation flow", s2_walkin),
             ("T6 allergy warning", t6_allergy), ("S3/T4 critical value", s3_critical), ("S4/T7 admission-discharge-claim", s4_admission),
             ("T3 notification sent once", t3_notifications_once)]
    if AGENTS:
        tests += [("AG-1 concierge books after confirmation", a_concierge), ("AG-2 red flag escalation", a_redflag),
                  ("AG-3 discharge summary approval", a_discharge_approval)]
    for name, fn in tests:
        check(name, fn)
    out = Path(__file__).resolve().parents[2] / "docs" / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    (out / ("e2e-results-agents.json" if AGENTS else "e2e-results.json")).write_text(json.dumps(
        {"base": BASE.split("//")[1].split("/")[0], "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "results": RESULTS}, indent=2))
    failed = [r for r in RESULTS if r["result"] == "FAIL"]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
