"""Unit tests for deterministic agent logic: billing number grounding, pharmacy safety checks (with fake
MCP tools), operations figures / surge rules, triage vitals, concierge rule-based intent, clinical grounding."""
import asyncio

import pytest

from billing_insurance import agent as billing
from clinical_docs import agent as clinical
from concierge import agent as concierge
from operations import agent as ops
from pharmacy_safety import agent as pharm
from triage import agent as triage

INV = {"id": "INV-C70444", "patient_id": "P-1043", "type": "opd", "subtotal": 1273.0, "tax": 57.5, "total": 1330.5,
       "paid": 0.0, "balance": 1330.5,
       "items": [{"description": "Consultation - General Medicine", "amount": 500.0},
                 {"description": "Lab test CRP x1", "amount": 350.0}, {"description": "Paracetamol 500 mg x15", "amount": 30.0}]}


# ------------------------------------------------------------------ billing grounding
def test_template_explanation_is_grounded():
    text = billing.template(INV)
    assert "INR 1330.50" in text and "INV-C70444 (OPD)" in text
    assert billing.grounded(text, INV)


@pytest.mark.parametrize("text,ok", [
    ("Your total is INR 1,330.50 and you have paid 0.", True),
    ("The consultation cost 500 and GST was 57.5.", True),
    ("Please pay within 7 days.", True),                    # small integers (days/dates) are allowed
    ("Your total is INR 1,450.00.", False),                 # invented amount
    ("You received a discount of 200.", False),
    ("Balance due: 1330.51", False),
])
def test_grounded_detects_invented_amounts(text, ok):
    assert billing.grounded(text, INV) is ok


def test_allowed_numbers_include_item_amounts_and_ids():
    nums = billing.allowed_numbers(INV)
    assert {500.0, 350.0, 1330.5, 57.5, 1043.0, 15.0} <= nums


# ------------------------------------------------------------------ pharmacy safety (fake MCP tools)
DRUGS = {"DRG-AMOX": {"id": "DRG-AMOX", "name": "Amoxicillin 500 mg", "allergen_class": "penicillin", "max_daily_mg": 3000},
         "DRG-ASP": {"id": "DRG-ASP", "name": "Aspirin 75 mg", "allergen_class": "nsaid", "max_daily_mg": 300},
         "DRG-WARF": {"id": "DRG-WARF", "name": "Warfarin 5 mg", "allergen_class": "", "max_daily_mg": 15},
         "DRG-PARA": {"id": "DRG-PARA", "name": "Paracetamol 500 mg", "allergen_class": "", "max_daily_mg": 4000}}
PAIRS = {frozenset({"DRG-WARF", "DRG-ASP"}): {"drugs": ["DRG-WARF", "DRG-ASP"], "severity": "major",
                                              "description": "Increased bleeding risk", "source": "KB-DRUG-001"}}


class FakeTools:
    def __init__(self, items, allergies, stock=1000):
        self.items, self.allergies, self.stock = items, allergies, stock

    async def call(self, name, **kw):
        if name == "get_prescription":
            return {"id": kw["prescription_id"], "patient_id": "P-1001", "items": self.items}
        if name == "get_allergies":
            return self.allergies
        if name == "get_drug_info":
            return [DRUGS[i] for i in kw["drug_ids"]]
        if name == "check_interactions":
            ids = kw["drug_ids"]
            return [v for k, v in PAIRS.items() if k <= set(ids)]
        if name == "check_stock":
            return [{"id": i, "stock": self.stock} for i in kw["drug_ids"]]


def _review(monkeypatch, items, allergies, stock=1000):
    async def fake_tools_for(*a, **k):
        return FakeTools(items, allergies, stock)
    monkeypatch.setattr(pharm, "tools_for", fake_tools_for)
    monkeypatch.setattr(pharm.rag, "retrieve", lambda *a, **k: [])
    monkeypatch.setattr(pharm.llm, "invoke", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no llm in unit tests")))
    return asyncio.run(pharm.review("RX-TEST", "dummy-token"))


def _item(drug, dose, freq=1, qty=5):
    return {"drug_id": drug, "dose_mg": dose, "frequency_per_day": freq, "quantity": qty}


def test_pharmacy_allergy_warning_cites_source(monkeypatch):
    out = _review(monkeypatch, [_item("DRG-AMOX", 500, 3)], ["penicillin"])
    w = [x for x in out["warnings"] if x["type"] == "allergy"]
    assert w and w[0]["severity"] == "major" and w[0]["source"] == "KB-DRUG-004"


def test_pharmacy_interaction_and_dose_warnings(monkeypatch):
    out = _review(monkeypatch, [_item("DRG-WARF", 10, 2), _item("DRG-ASP", 75)], [])
    types = {w["type"] for w in out["warnings"]}
    assert types == {"interaction", "dose"}  # warfarin 20 mg/day > 15 mg/day max
    assert "KB-DRUG-001" in out["citations"] and "KB-DRUG-007" in out["citations"]
    assert "[KB-DRUG-001]" in out["summary"]  # template summary when the model is unavailable


def test_pharmacy_clean_prescription_and_low_stock(monkeypatch):
    assert _review(monkeypatch, [_item("DRG-PARA", 500, 3)], ["sulfa"])["warnings"] == []
    low = _review(monkeypatch, [_item("DRG-PARA", 500, 3, qty=15)], [], stock=4)
    assert [w["type"] for w in low["warnings"]] == ["stock"]


# ------------------------------------------------------------------ operations
RAW = {"appointments": {"source": "GET /v1/appointments/stats",
                        "by_department": {"DEP-GM": {"booked": 8, "completed": 2, "no_show": 1}, "DEP-DERM": {"booked": 10}},
                        "waiting_now": {"DEP-GM": 7, "DEP-DERM": 4}, "avg_wait_minutes": {"DEP-GM": 35, "DEP-DERM": 12}},
       "occupancy": {"source": "GET /v1/occupancy", "occupancy_ratio": 0.9,
                     "wards": [{"ward_id": "W-ICU", "occupancy_ratio": 1.0}]},
       "stock_alerts": [{"id": "DRG-HCORT", "name": "Hydrocortisone cream 1%"}],
       "service_health": {"columns": ["service", "failure_rate"], "rows": [["emr", 0.01], ["lab", 0.08]]}}


def test_figures_compute_and_cite_sources():
    f = {x["name"]: x for x in ops.figures(RAW)}
    assert f["appointments_today"]["value"] == 20 and f["no_show_rate"]["value"] == 0.05
    assert f["patients_waiting_now"]["value"] == 11 and f["max_avg_wait_minutes"]["value"] == 35
    assert f["worst_service_failure_rate"]["detail"] == "lab"
    assert all(x.get("source") for x in f.values())


def test_surge_rules_fire_on_thresholds():
    w = ops.surge(ops.figures(RAW))
    assert len(w) == 5 and any("85%" in x for x in w)


def test_surge_quiet_day_and_missing_sources():
    figs = ops.figures({"occupancy": {"source": "x", "occupancy_ratio": 0.4, "wards": []}})
    assert ops.surge(figs) == []
    assert {x["name"] for x in figs} == {"bed_occupancy", "drugs_below_reorder"}


# ------------------------------------------------------------------ triage / concierge / clinical docs
@pytest.mark.parametrize("v,flags", [({"bp": "120/80", "spo2": 98, "pulse": 80, "temperature_c": 37}, []),
                                     ({"bp": "190/100", "spo2": 89, "pulse": 140, "temperature_c": 40.2},
                                      ["low_oxygen_saturation", "blood_pressure_extreme", "heart_rate_extreme", "very_high_fever"]),
                                     (None, [])])
def test_triage_vitals_flags(v, flags):
    assert triage.vitals_flags(v) == flags


@pytest.mark.parametrize("text,intent,dept", [("I need a skin doctor tomorrow morning", "book", "Dermatology"),
                                              ("cancel my appointment A-1B2C3D", "cancel", ""),
                                              ("show my upcoming appointments", "list", ""),
                                              ("what are the visiting hours?", "faq", "")])
def test_concierge_rule_intent(text, intent, dept):
    i = concierge.rule_intent(text, None)
    assert i.intent == intent and i.department == dept


def test_concierge_confirmation_needs_pending_proposal():
    assert concierge.rule_intent("yes, the second option", {"slots": []}).model_dump()["option"] == 2
    assert concierge.rule_intent("no thanks", {"slots": []}).intent == "decline"
    assert concierge.rule_intent("yes", None).intent == "faq"  # no proposal -> nothing to confirm


def test_clinical_source_ids_for_grounding():
    rec = {"encounters": [{"id": "E-1"}], "lab_orders": [{"id": "LO-1"}], "prescriptions": [{"id": "RX-1"}],
           "vitals": [{"id": 7}], "admissions": [], "triage_notes": []}
    ids = clinical.source_ids(rec, [{"id": "LO-2"}, "junk"])
    assert ids == {"E-1", "LO-1", "RX-1", "V-7", "LO-2", "ALLERGIES"}


@pytest.mark.parametrize("text,faq", [("How do I reschedule an appointment?", True), ("Can I cancel an appointment online?", True),
                                      ("What is the process for refunds?", True), ("Cancel my appointment A-1B2C3D", False),
                                      ("How do I get an appointment tomorrow morning?", False), ("Reschedule my appointment", False)])
def test_process_questions_go_to_faq(text, faq):
    """Eval concierge-035/045: process questions were routed into the booking flow instead of the cited FAQ."""
    from concierge.agent import rule_intent
    assert (rule_intent(text, None).intent == "faq") is faq


def test_llm_provider_chain_falls_back_and_opens_circuit(monkeypatch):
    """Foundry deployment deleted -> next provider answers; the dead one is skipped while its circuit is open."""
    from agentkit import llm
    monkeypatch.setenv("LLM_PROVIDERS", "azure,openai")
    monkeypatch.setenv("AOAI_ENDPOINT", "https://deleted.example.test/")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://backup.example.test/v1")
    llm._state.clear()
    calls = []

    def fake(provider, agent, messages, schema):
        calls.append(provider)
        if provider == "azure":
            raise RuntimeError("DeploymentNotFound 404")
        return type("Raw", (), {"usage_metadata": {}})(), "answer from backup"

    monkeypatch.setattr(llm, "_call", fake)
    assert llm.invoke("concierge", [("user", "hi")]) == "answer from backup"
    assert llm.invoke("concierge", [("user", "hi")]) == "answer from backup"
    assert calls == ["azure", "openai", "openai"]  # azure skipped on the 2nd call (circuit open)
    assert llm.status()["providers"]["azure"]["available"] is False


def test_llm_no_provider_raises_unavailable(monkeypatch):
    from agentkit import llm
    monkeypatch.setenv("LLM_PROVIDERS", "azure")
    monkeypatch.setenv("AOAI_ENDPOINT", "https://deleted.example.test/")
    llm._state.clear()
    monkeypatch.setattr(llm, "_call", lambda *a: (_ for _ in ()).throw(RuntimeError("getaddrinfo failed")))
    with pytest.raises(llm.LLMError) as e:
        llm.invoke("triage", [("user", "hi")])
    assert e.value.code == "LLM_UNAVAILABLE"


def test_rag_local_fallback_returns_cited_passages(monkeypatch):
    from pathlib import Path
    from agentkit import rag
    monkeypatch.setattr(rag, "KB_LOCAL", Path(__file__).resolve().parents[2] / "data/kb/knowledge_base.json")
    monkeypatch.setattr(rag, "_local", None)
    monkeypatch.setattr(rag, "ENDPOINT", "")
    hits = rag.retrieve("What are the visiting hours?", k=3, agent="concierge")
    assert hits and hits[0]["source"] == "KB-FAQ-001"
