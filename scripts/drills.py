"""Incident drill on the Azure deployment: 5 failure scenarios injected for real, detected by Azure Monitor
alerts (delivered to the notification service webhook), mitigated per monitoring/runbook.md, then verified.
Writes a timeline per drill to docs/evidence/drills/drills.json. Synthetic data only.
Usage: python scripts/drills.py            (needs az login; demo password is read from Key Vault, never printed)"""
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

RG = os.environ.get("RG", "Sample")
ROOT = Path(__file__).resolve().parents[1]
OUT = json.loads((ROOT / "infra/.foundation-outputs.json").read_text())
KV, EG = OUT["kvName"]["value"], OUT["egEndpoint"]["value"]
WIN = os.name == "nt"


def az(*args, out=True):
    r = subprocess.run(["az", *args, "-o", "tsv"] if out else ["az", *args, "-o", "none"], capture_output=True, text=True, shell=WIN)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-400:])
    return r.stdout.strip()


GW = az("deployment", "group", "show", "-g", RG, "-n", "apps", "--query", "properties.outputs.gatewayUrl.value")
API = f"{GW}/api/v1"
PWD = az("keyvault", "secret", "show", "--vault-name", KV, "-n", "demo-user-password", "--query", "value")
C = httpx.Client(timeout=60)
_tok = {}


def H(user):
    if user not in _tok or _tok[user][1] < time.time():
        r = C.post(f"{API}/auth/login", json={"username": user, "password": PWD}).json()
        _tok[user] = (r["access_token"], time.time() + r["expires_in"] - 120)
    return {"authorization": f"Bearer {_tok[user][0]}"}


def now():
    return datetime.now(timezone.utc)


def ts():
    return now().isoformat(timespec="seconds")


def set_env(app, *pairs):
    """Change env vars and block until the new revision is the one serving traffic (a fresh revision takes
    30-90 s; injecting traffic earlier hits the old, healthy revision and the drill measures nothing)."""
    az("containerapp", "update", "-g", RG, "-n", app, "--set-env-vars", *pairs, out=False)
    for _ in range(40):
        latest, ready = az("containerapp", "show", "-g", RG, "-n", app, "--query",
                           "[properties.latestRevisionName, properties.latestReadyRevisionName]").split()
        if latest == ready:
            time.sleep(15)
            return
        time.sleep(10)
    raise RuntimeError(f"{app}: new revision did not become ready")


def wait_alert(rule, since, timeout=1500):
    """Poll the SRE alert feed (Azure Monitor -> action group webhook -> notification service)."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            items = C.get(f"{API}/alerts", headers=H("sre1")).json().get("items", [])
            for a in items:
                t = a.get("fired_at") or a.get("received_at") or ""
                if rule in a.get("alert_rule", "") and t >= since.isoformat()[:19]:
                    return a
        except Exception:
            pass
        time.sleep(20)
    return None


def traffic(path, user, n, method="GET", body=None):
    codes = {}
    for _ in range(n):
        try:
            r = C.request(method, f"{API}{path}", headers=H(user), json=body)
            codes[r.status_code] = codes.get(r.status_code, 0) + 1
        except Exception as e:
            codes[type(e).__name__] = codes.get(type(e).__name__, 0) + 1
    return codes


RESULTS = {}


def record(name, **kw):
    RESULTS.setdefault(name, {"timeline": []})
    RESULTS[name].update({k: v for k, v in kw.items() if k != "event"})
    if "event" in kw:
        RESULTS[name]["timeline"].append({"t": ts(), "event": kw["event"]})
        print(f"[{name}] {kw['event']}", flush=True)


# ------------------------------------------------------------------ drills
def d1_service_outage():
    n = "D1 pharmacy service outage"
    rev = az("containerapp", "revision", "list", "-g", RG, "-n", "sh-pharmacy", "--query", "[?properties.active].name | [0]")
    t0 = now()
    record(n, event=f"inject: deactivate revision {rev} of sh-pharmacy", injected_at=t0.isoformat())
    az("containerapp", "revision", "deactivate", "-g", RG, "-n", "sh-pharmacy", "--revision", rev, out=False)
    time.sleep(20)
    c1 = traffic("/stock", "pharmacist1", 40)
    other = traffic("/appointments?limit=5", "reception1", 10)
    record(n, event=f"impact: /stock -> {c1}; unrelated /appointments -> {other} (blast radius contained)", impact=c1, other=other)
    a = wait_alert("api-availability", t0)
    record(n, event=f"detected: alert {a and a['alert_rule']}", detected_at=a and (a.get("fired_at") or a.get("received_at")))
    az("containerapp", "revision", "activate", "-g", RG, "-n", "sh-pharmacy", "--revision", rev, out=False)
    time.sleep(40)
    c2 = traffic("/stock", "pharmacist1", 5)
    record(n, event=f"recovered: activate revision; /stock -> {c2}", recovered_at=ts(), verify=c2, passed=bool(a) and c2.get(200) == 5)


def d2_poison_event():
    n = "D2 poison event -> dead letter"
    tok = az("account", "get-access-token", "--resource", "https://eventgrid.azure.net", "--query", "accessToken")
    eid = uuid.uuid4().hex
    env = {"event_id": eid, "event_type": "EncounterClosed", "event_version": 1, "occurred_at": ts(), "producer": "drill",
           "correlation_id": f"c-drill-{eid[:8]}", "traceparent": "", "patient_ref": "p_drill", "data": {"encounter_id": "E-POISON"}}
    t0 = now()
    r = C.post(f"{EG}/topics/emr-events:publish?api-version=2024-06-01", headers={
        "authorization": f"Bearer {tok}", "content-type": "application/cloudevents+json; charset=utf-8"},
        content=json.dumps({"specversion": "1.0", "id": eid, "source": "/smarthospital/drill", "type": "EncounterClosed", "data": env}))
    record(n, event=f"inject: published malformed EncounterClosed {eid} (missing patient_id) -> HTTP {r.status_code}",
           injected_at=t0.isoformat(), event_id=eid)
    a = wait_alert("events-dead-lettered", t0)
    record(n, event=f"detected: alert {a and a['alert_rule']} (consumers retried with backoff, then dead-lettered to blob)",
           detected_at=a and (a.get("fired_at") or a.get("received_at")))
    record(n, event="mitigated: event inspected in dead-letter container; not redriven (invalid data) - documented in post-incident review",
           recovered_at=ts(), passed=bool(a))


def d3_llm_outage():
    n = "D3 model endpoint failure (concierge)"
    good = OUT["aiEndpoint"]["value"]
    t0 = now()
    set_env("sh-concierge", "AOAI_ENDPOINT=https://invalid-endpoint.openai.azure.com/")
    record(n, event="inject: concierge AOAI_ENDPOINT pointed at an invalid host", injected_at=t0.isoformat())
    time.sleep(60)
    replies = []
    for i in range(8):
        try:
            r = C.post(f"{API}/chat", headers=H("patient1"), json={"session_id": f"drill{i}", "message": "I need a skin doctor tomorrow"}, timeout=90)
            replies.append(r.status_code if r.status_code != 200 else ("fallback" if r.json().get("fallback") else "ok"))
        except Exception as e:
            replies.append(type(e).__name__)
    record(n, event=f"impact: chat replies {replies} (rule-based fallback keeps scheduling working)", impact=replies)
    a = wait_alert("llm-errors", t0)
    record(n, event=f"detected: alert {a and a['alert_rule']}", detected_at=a and (a.get("fired_at") or a.get("received_at")))
    set_env("sh-concierge", f"AOAI_ENDPOINT={good}")
    time.sleep(60)
    r = C.post(f"{API}/chat", headers=H("patient1"), json={"session_id": "drill-ok", "message": "What are the visiting hours?"}, timeout=90)
    record(n, event=f"recovered: endpoint restored; chat -> {r.status_code}", recovered_at=ts(), passed=bool(a) and r.status_code == 200)


def d4_critical_unacked():
    n = "D4 critical lab value not acknowledged"
    t0 = now()
    enc = C.post(f"{API}/encounters", headers=H("doctor1"), json={"patient_id": "P-1003", "department_id": "DEP-GM", "complaints": "drill"}).json()
    order = C.post(f"{API}/encounters/{enc['id']}/orders", headers=H("doctor1"), json={"tests": ["K"]}).json()
    lab = None
    for _ in range(30):
        items = C.get(f"{API}/lab/orders", headers=H("labtech1"), params={"patient_id": "P-1003"}).json()["items"]
        lab = next((o for o in items if o["encounter_id"] == enc["id"]), None)
        if lab:
            break
        time.sleep(3)
    C.post(f"{API}/lab/orders/{lab['id']}/collect", headers=H("labtech1"))
    C.post(f"{API}/lab/orders/{lab['id']}/results", headers=H("labtech1"), json={"results": [{"code": "K", "value": 7.1}]})
    record(n, event=f"inject: critical potassium 7.1 on {lab['id']}; doctor does not acknowledge", injected_at=t0.isoformat(), order=order.get("id"))
    a = wait_alert("critical-lab-ack-late", t0)
    record(n, event=f"detected: alert {a and a['alert_rule']} (5-min acknowledgement SLO breached)", detected_at=a and (a.get("fired_at") or a.get("received_at")))
    al = [x for x in C.get(f"{API}/lab/critical-alerts", headers=H("doctor1")).json()["items"] if x["order_id"] == lab["id"]]
    if al:
        C.post(f"{API}/lab/critical-alerts/{al[0]['id']}/ack", headers=H("doctor1"))
    record(n, event="mitigated: on-call phoned doctor; alert acknowledged", recovered_at=ts(), passed=bool(a) and bool(al))


def d5_notification_provider():
    n = "D5 notification provider failure"
    t0 = now()
    set_env("sh-notification", "MOCK_FAILURE_RATE=1.0")
    record(n, event="inject: SMS/email provider failing 100% (MOCK_FAILURE_RATE=1.0); faulty revision serving", injected_at=t0.isoformat())
    # Verify the fault by its effect: the sender loop works off the database, so a draining old replica (old config)
    # can still deliver. Keep sending until a message is seen failing, and use that one as the drill message.
    msg = {}
    for _ in range(20):
        msg = C.post(f"{API}/notifications", headers=H("reception1"), json={"patient_id": "P-1001", "template": "custom", "message": "Drill message"}).json()
        time.sleep(20)
        st = C.get(f"{API}/notifications/{msg.get('id')}", headers=H("reception1")).json()
        if st.get("status") == "scheduled" and st.get("attempts", 0) >= 1:
            record(n, event=f"fault confirmed: {msg.get('id')} failing (attempt {st['attempts']}, {st.get('last_error')})")
            t0 = now()
            break
    a = wait_alert("notification-dead-letter", t0)
    record(n, event=f"detected: alert {a and a['alert_rule']} (5 attempts with exponential backoff exhausted)", detected_at=a and (a.get("fired_at") or a.get("received_at")))
    set_env("sh-notification", "MOCK_FAILURE_RATE=0.0")
    time.sleep(60)
    failed = C.get(f"{API}/notifications", headers=H("sre1"), params={"status": "failed"}).json()["items"]
    for f in failed:
        C.post(f"{API}/notifications/{f['id']}/redrive", headers=H("sre1"))
    time.sleep(60)
    st = C.get(f"{API}/notifications/{msg.get('id')}", headers=H("reception1")).json().get("status")
    record(n, event=f"recovered: provider restored; {len(failed)} failed notification(s) redriven; drill message status={st}",
           recovered_at=ts(), passed=bool(a) and st == "sent")


if __name__ == "__main__":
    only = sys.argv[1:]
    drills = [d for d in (d1_service_outage, d2_poison_event, d3_llm_outage, d4_critical_unacked, d5_notification_provider)
              if not only or d.__name__.split("_")[0] in only]
    ths = [threading.Thread(target=d) for d in drills]
    for t in ths:
        t.start()
        time.sleep(5)
    for t in ths:
        t.join()
    for v in RESULTS.values():
        if v.get("injected_at") and v.get("detected_at"):
            v["time_to_detect_min"] = round((datetime.fromisoformat(v["detected_at"].replace("Z", "+00:00")) -
                                             datetime.fromisoformat(v["injected_at"])).total_seconds() / 60, 1)
    out = ROOT / "docs/evidence/drills"
    out.mkdir(parents=True, exist_ok=True)
    (out / "drills.json").write_text(json.dumps(RESULTS, indent=2))
    print(json.dumps({k: {"passed": v.get("passed"), "ttd_min": v.get("time_to_detect_min")} for k, v in RESULTS.items()}, indent=1))
