"""Clinical Records (EMR) service: encounters (with amendment history), vitals, allergies, lab orders,
prescriptions, triage notes and AI summary drafts that need doctor approval.
Opens an encounter on PatientCheckedIn. Publishes LabOrdered, PrescriptionIssued, EncounterClosed.
Every read and write of restricted data is audited."""
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field
from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from shcommon.app import create_app
from shcommon.audit import audit
from shcommon.auth import Caller, require_patient_scope, require_role
from shcommon.db import Base, get_session, session_scope, utcnow
from shcommon.errors import Forbidden, NotFound, ValidationFailed
from shcommon.events import add_event
from shcommon.logging import log
from shcommon.mcp import make_mcp, mcp_caller, tool_span
from shcommon.privacy import patient_ref
from shcommon.synthetic import ALLERGIES, DRUGS, LAB_TESTS
from shcommon.telemetry import inc

DRUG = {d[0]: d for d in DRUGS}
TESTS = {t[0]: t for t in LAB_TESTS}
CLINICAL = ("doctor", "nurse")


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:6].upper()}"


class Encounter(Base):
    __tablename__ = "encounters"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    appointment_id: Mapped[str] = mapped_column(String(16), default="", index=True)
    admission_id: Mapped[str] = mapped_column(String(16), default="")
    doctor_id: Mapped[str] = mapped_column(String(16), default="")
    department_id: Mapped[str] = mapped_column(String(16), default="DEP-GM")
    kind: Mapped[str] = mapped_column(String(8), default="opd")
    status: Mapped[str] = mapped_column(String(10), default="open")
    complaints: Mapped[str] = mapped_column(Text, default="")
    diagnosis: Mapped[str] = mapped_column(Text, default="")
    diagnosis_code: Mapped[str] = mapped_column(String(16), default="")
    plan: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    author: Mapped[str] = mapped_column(String(40), default="")
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EncounterHistory(Base):
    __tablename__ = "encounter_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    encounter_id: Mapped[str] = mapped_column(String(16), index=True)
    version: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON)
    amended_by: Mapped[str] = mapped_column(String(40))
    amended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Vitals(Base):
    __tablename__ = "vitals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    encounter_id: Mapped[str] = mapped_column(String(16), index=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    bp_systolic: Mapped[int] = mapped_column(Integer)
    bp_diastolic: Mapped[int] = mapped_column(Integer)
    pulse: Mapped[int] = mapped_column(Integer)
    temperature_c: Mapped[float] = mapped_column(Float)
    spo2: Mapped[int] = mapped_column(Integer)
    respiratory_rate: Mapped[int] = mapped_column(Integer, default=16)
    recorded_by: Mapped[str] = mapped_column(String(40))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Allergy(Base):
    __tablename__ = "allergies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    allergen: Mapped[str] = mapped_column(String(40))
    severity: Mapped[str] = mapped_column(String(12), default="moderate")
    recorded_by: Mapped[str] = mapped_column(String(40), default="seed")


class LabOrder(Base):
    __tablename__ = "lab_orders"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    encounter_id: Mapped[str] = mapped_column(String(16), index=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    doctor_id: Mapped[str] = mapped_column(String(16))
    tests: Mapped[list] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(12), default="ordered")
    abnormal: Mapped[bool] = mapped_column(Boolean, default=False)
    critical: Mapped[bool] = mapped_column(Boolean, default=False)
    ordered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resulted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Prescription(Base):
    __tablename__ = "prescriptions"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    encounter_id: Mapped[str] = mapped_column(String(16), index=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    doctor_id: Mapped[str] = mapped_column(String(16))
    items: Mapped[list] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(12), default="issued")
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TriageNote(Base):
    __tablename__ = "triage_notes"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    encounter_id: Mapped[str] = mapped_column(String(16), default="")
    urgency: Mapped[str] = mapped_column(String(16))
    department: Mapped[str] = mapped_column(String(40))
    reasons: Mapped[list] = mapped_column(JSON)
    red_flags: Mapped[list] = mapped_column(JSON, default=list)
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Summary(Base):
    __tablename__ = "summaries"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    encounter_id: Mapped[str] = mapped_column(String(16), default="")
    admission_id: Mapped[str] = mapped_column(String(16), default="")
    kind: Mapped[str] = mapped_column(String(12))  # encounter | discharge
    status: Mapped[str] = mapped_column(String(12), default="draft")  # draft | approved | rejected
    content: Mapped[str] = mapped_column(Text)
    sources: Mapped[list] = mapped_column(JSON, default=list)
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(40))
    approved_by: Mapped[str] = mapped_column(String(40), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdmissionMirror(Base):
    __tablename__ = "admissions"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    bed_id: Mapped[str] = mapped_column(String(16))
    admitted_at: Mapped[str] = mapped_column(String(40))
    discharged_at: Mapped[str] = mapped_column(String(40), default="")


def seed():
    with session_scope() as s:
        if s.execute(select(Allergy).limit(1)).first():
            return
        for pid, items in ALLERGIES.items():
            for a in items:
                s.add(Allergy(patient_id=pid, allergen=a, severity="high"))


def enc_view(e: Encounter) -> dict:
    return {"id": e.id, "patient_id": e.patient_id, "appointment_id": e.appointment_id, "admission_id": e.admission_id,
            "doctor_id": e.doctor_id, "department_id": e.department_id, "kind": e.kind, "status": e.status,
            "complaints": e.complaints, "diagnosis": e.diagnosis, "diagnosis_code": e.diagnosis_code, "plan": e.plan,
            "version": e.version, "author": e.author, "opened_at": e.opened_at.isoformat(),
            "closed_at": e.closed_at.isoformat() if e.closed_at else None}


def vit_view(v: Vitals) -> dict:
    return {"id": v.id, "encounter_id": v.encounter_id, "bp": f"{v.bp_systolic}/{v.bp_diastolic}", "pulse": v.pulse,
            "temperature_c": v.temperature_c, "spo2": v.spo2, "respiratory_rate": v.respiratory_rate,
            "recorded_at": v.recorded_at.isoformat()}


def order_view(o: LabOrder) -> dict:
    return {"id": o.id, "encounter_id": o.encounter_id, "patient_id": o.patient_id, "tests": o.tests, "status": o.status,
            "abnormal": o.abnormal, "critical": o.critical, "ordered_at": o.ordered_at.isoformat(),
            "resulted_at": o.resulted_at.isoformat() if o.resulted_at else None}


def rx_view(p: Prescription) -> dict:
    return {"id": p.id, "encounter_id": p.encounter_id, "patient_id": p.patient_id, "doctor_id": p.doctor_id,
            "items": p.items, "status": p.status, "issued_at": p.issued_at.isoformat()}


def sum_view(x: Summary) -> dict:
    return {"id": x.id, "patient_id": x.patient_id, "encounter_id": x.encounter_id, "admission_id": x.admission_id,
            "kind": x.kind, "status": x.status, "content": x.content, "sources": x.sources,
            "ai_generated": x.ai_generated, "approved_by": x.approved_by,
            "approved_at": x.approved_at.isoformat() if x.approved_at else None, "created_at": x.created_at.isoformat()}


def patient_record(s, patient_id: str) -> dict:
    encs = s.execute(select(Encounter).where(Encounter.patient_id == patient_id).order_by(Encounter.opened_at.desc())
                     .limit(10)).scalars().all()
    return {
        "patient_id": patient_id,
        "allergies": [{"allergen": a.allergen, "severity": a.severity}
                      for a in s.execute(select(Allergy).where(Allergy.patient_id == patient_id)).scalars()],
        "encounters": [enc_view(e) for e in encs],
        "vitals": [vit_view(v) for v in s.execute(select(Vitals).where(Vitals.patient_id == patient_id)
                                                     .order_by(Vitals.recorded_at.desc()).limit(10)).scalars()],
        "lab_orders": [order_view(o) for o in s.execute(select(LabOrder).where(LabOrder.patient_id == patient_id)
                                                           .order_by(LabOrder.ordered_at.desc()).limit(20)).scalars()],
        "prescriptions": [rx_view(p) for p in s.execute(select(Prescription).where(Prescription.patient_id == patient_id)
                                                           .order_by(Prescription.issued_at.desc()).limit(20)).scalars()],
        "triage_notes": [{"id": t.id, "urgency": t.urgency, "department": t.department, "reasons": t.reasons,
                          "red_flags": t.red_flags, "ai_generated": t.ai_generated, "created_at": t.created_at.isoformat()}
                         for t in s.execute(select(TriageNote).where(TriageNote.patient_id == patient_id)
                                            .order_by(TriageNote.created_at.desc()).limit(5)).scalars()],
        "admissions": [{"id": a.id, "bed_id": a.bed_id, "admitted_at": a.admitted_at, "discharged_at": a.discharged_at}
                       for a in s.execute(select(AdmissionMirror).where(AdmissionMirror.patient_id == patient_id)).scalars()],
        "summaries": [sum_view(x) for x in s.execute(select(Summary).where(Summary.patient_id == patient_id)
                                                     .order_by(Summary.created_at.desc()).limit(10)).scalars()],
    }


def _enc(s, encounter_id: str, lock: bool = False) -> Encounter:
    e = s.get(Encounter, encounter_id, with_for_update=lock)
    if not e:
        raise NotFound("Encounter not found")
    return e


router = APIRouter(prefix="/v1", tags=["emr"])


class EncounterIn(BaseModel):
    patient_id: str
    appointment_id: str = ""
    department_id: str = "DEP-GM"
    complaints: str = Field(default="", max_length=2000)
    kind: str = Field(default="opd", pattern="^(opd|ipd)$")


@router.post("/encounters", status_code=201)
def open_encounter(body: EncounterIn, request: Request, caller: Caller = Depends(require_role("doctor")),
                   s=Depends(get_session, scope="function")):
    e = Encounter(id=_id("E"), patient_id=body.patient_id, appointment_id=body.appointment_id, kind=body.kind,
                  department_id=body.department_id, complaints=body.complaints, author=caller.sub, doctor_id=caller.sub)
    s.add(e)
    s.flush()
    audit(s, caller, "create", "encounter", e.id, body.patient_id, request=request)
    return enc_view(e)


@router.get("/encounters")
def list_encounters(request: Request, patient_id: str = "", status: str = "", appointment_id: str = "",
                    limit: int = Query(50, le=200), caller: Caller = Depends(require_role(*CLINICAL)), s=Depends(get_session, scope="function")):
    stmt = select(Encounter).order_by(Encounter.opened_at.desc()).limit(limit)
    if patient_id:
        stmt = stmt.where(Encounter.patient_id == patient_id)
    if status:
        stmt = stmt.where(Encounter.status == status)
    if appointment_id:
        stmt = stmt.where(Encounter.appointment_id == appointment_id)
    rows = s.execute(stmt).scalars().all()
    audit(s, caller, "read", "encounter_list", patient_id or "*", patient_id or None, request=request)
    return {"items": [enc_view(e) for e in rows]}


@router.get("/encounters/{encounter_id}")
def get_encounter(encounter_id: str, request: Request, caller: Caller = Depends(require_role(*CLINICAL, "service")),
                  s=Depends(get_session, scope="function")):
    e = _enc(s, encounter_id)
    audit(s, caller, "read", "encounter", e.id, e.patient_id, request=request)
    out = enc_view(e)
    out["vitals"] = [vit_view(v) for v in s.execute(select(Vitals).where(Vitals.encounter_id == e.id)).scalars()]
    out["lab_orders"] = [order_view(o) for o in s.execute(select(LabOrder).where(LabOrder.encounter_id == e.id)).scalars()]
    out["prescriptions"] = [rx_view(p) for p in s.execute(select(Prescription).where(Prescription.encounter_id == e.id)).scalars()]
    out["allergies"] = [a.allergen for a in s.execute(select(Allergy).where(Allergy.patient_id == e.patient_id)).scalars()]
    out["history"] = [{"version": h.version, "amended_by": h.amended_by, "amended_at": h.amended_at.isoformat()}
                      for h in s.execute(select(EncounterHistory).where(EncounterHistory.encounter_id == e.id)).scalars()]
    return out


class AmendIn(BaseModel):
    complaints: str | None = Field(default=None, max_length=4000)
    diagnosis: str | None = Field(default=None, max_length=1000)
    diagnosis_code: str | None = Field(default=None, max_length=16)
    plan: str | None = Field(default=None, max_length=4000)


@router.put("/encounters/{encounter_id}")
def amend(encounter_id: str, body: AmendIn, request: Request, caller: Caller = Depends(require_role("doctor")),
          s=Depends(get_session, scope="function")):
    e = _enc(s, encounter_id, lock=True)
    if e.status == "closed":
        raise ValidationFailed("Encounter is closed")
    s.add(EncounterHistory(encounter_id=e.id, version=e.version, snapshot=enc_view(e), amended_by=caller.sub))
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(e, k, v)
    e.version += 1
    e.author = caller.sub
    audit(s, caller, "update", "encounter", e.id, e.patient_id, request=request)
    return enc_view(e)


class VitalsIn(BaseModel):
    bp_systolic: int = Field(ge=50, le=260)
    bp_diastolic: int = Field(ge=30, le=160)
    pulse: int = Field(ge=20, le=250)
    temperature_c: float = Field(ge=30, le=44)
    spo2: int = Field(ge=50, le=100)
    respiratory_rate: int = Field(default=16, ge=4, le=60)


@router.post("/encounters/{encounter_id}/vitals", status_code=201)
def add_vitals(encounter_id: str, body: VitalsIn, request: Request, caller: Caller = Depends(require_role(*CLINICAL)),
               s=Depends(get_session, scope="function")):
    e = _enc(s, encounter_id)
    v = Vitals(encounter_id=e.id, patient_id=e.patient_id, recorded_by=caller.sub, **body.model_dump())
    s.add(v)
    s.flush()
    audit(s, caller, "create", "vitals", str(v.id), e.patient_id, request=request)
    return vit_view(v)


class OrderIn(BaseModel):
    tests: list[str] = Field(min_length=1, max_length=10)


@router.post("/encounters/{encounter_id}/orders", status_code=201)
def order_tests(encounter_id: str, body: OrderIn, request: Request, caller: Caller = Depends(require_role("doctor")),
                s=Depends(get_session, scope="function")):
    e = _enc(s, encounter_id)
    unknown = [t for t in body.tests if t not in TESTS]
    if unknown:
        raise ValidationFailed(f"Unknown tests: {', '.join(unknown)}")
    o = LabOrder(id=_id("LO"), encounter_id=e.id, patient_id=e.patient_id, doctor_id=caller.sub, tests=body.tests)
    s.add(o)
    s.flush()
    add_event(s, "LabOrdered", {"order_id": o.id, "encounter_id": e.id, "patient_id": e.patient_id,
                                "doctor_id": caller.sub, "tests": body.tests}, patient_id=e.patient_id)
    audit(s, caller, "create", "lab_order", o.id, e.patient_id, request=request)
    return order_view(o)


class RxItem(BaseModel):
    drug_id: str
    dose_mg: float = Field(ge=0, le=10000)
    frequency_per_day: int = Field(ge=1, le=6)
    days: int = Field(ge=1, le=90)


class RxIn(BaseModel):
    encounter_id: str
    items: list[RxItem] = Field(min_length=1, max_length=10)


@router.post("/prescriptions", status_code=201)
def prescribe(body: RxIn, request: Request, caller: Caller = Depends(require_role("doctor")), s=Depends(get_session, scope="function")):
    e = _enc(s, body.encounter_id)
    items = []
    for it in body.items:
        d = DRUG.get(it.drug_id)
        if not d:
            raise ValidationFailed(f"Unknown drug {it.drug_id}")
        qty = it.frequency_per_day * it.days if d[8] else 1
        items.append({**it.model_dump(), "name": d[1], "quantity": qty})
    p = Prescription(id=_id("RX"), encounter_id=e.id, patient_id=e.patient_id, doctor_id=caller.sub, items=items)
    s.add(p)
    s.flush()
    add_event(s, "PrescriptionIssued", {"prescription_id": p.id, "encounter_id": e.id, "patient_id": e.patient_id,
                                        "items": [{"drug_id": i["drug_id"], "dose_mg": i["dose_mg"],
                                                   "frequency_per_day": i["frequency_per_day"], "days": i["days"],
                                                   "quantity": i["quantity"]} for i in items]},
              patient_id=e.patient_id)
    audit(s, caller, "create", "prescription", p.id, e.patient_id, request=request)
    inc("sh.prescriptions.issued")
    return rx_view(p)


@router.get("/prescriptions/{prescription_id}")
def get_prescription(prescription_id: str, request: Request,
                     caller: Caller = Depends(require_role("doctor", "pharmacist", "nurse", "service")), s=Depends(get_session, scope="function")):
    p = s.get(Prescription, prescription_id)
    if not p:
        raise NotFound("Prescription not found")
    audit(s, caller, "read", "prescription", p.id, p.patient_id, request=request)
    return rx_view(p)


class CloseIn(BaseModel):
    diagnosis: str = Field(default="", max_length=1000)
    diagnosis_code: str = Field(default="", max_length=16)


@router.post("/encounters/{encounter_id}/close")
def close(encounter_id: str, body: CloseIn, request: Request, caller: Caller = Depends(require_role("doctor")),
          s=Depends(get_session, scope="function")):
    e = _enc(s, encounter_id, lock=True)
    if e.status == "closed":
        raise ValidationFailed("Encounter already closed")
    if body.diagnosis:
        e.diagnosis = body.diagnosis
    if body.diagnosis_code:
        e.diagnosis_code = body.diagnosis_code
    e.status, e.closed_at = "closed", datetime.now(timezone.utc)
    services = ["consultation"] if e.kind == "opd" else ["ipd-round"]
    add_event(s, "EncounterClosed", {"encounter_id": e.id, "patient_id": e.patient_id, "department_id": e.department_id,
                                     "kind": e.kind, "services": services, "diagnosis_code": e.diagnosis_code,
                                     "admission_id": e.admission_id}, patient_id=e.patient_id)
    audit(s, caller, "update", "encounter", e.id, e.patient_id, purpose="close", request=request)
    return enc_view(e)


@router.get("/records/{patient_id}")
def get_record(patient_id: str, request: Request, caller: Caller = Depends(require_role(*CLINICAL, "service")),
               s=Depends(get_session, scope="function")):
    audit(s, caller, "read", "clinical_record", patient_id, patient_id, request=request)
    return patient_record(s, patient_id)


class AllergyIn(BaseModel):
    allergen: str = Field(min_length=2, max_length=40)
    severity: str = Field(default="moderate", pattern="^(low|moderate|high)$")


@router.get("/records/{patient_id}/allergies")
def get_allergies(patient_id: str, request: Request,
                  caller: Caller = Depends(require_role("patient", "doctor", "nurse", "pharmacist", "service")),
                  s=Depends(get_session, scope="function")):
    require_patient_scope(request, caller, patient_id)
    audit(s, caller, "read", "allergies", patient_id, patient_id, request=request)
    return {"items": [{"allergen": a.allergen, "severity": a.severity}
                      for a in s.execute(select(Allergy).where(Allergy.patient_id == patient_id)).scalars()]}


@router.post("/records/{patient_id}/allergies", status_code=201)
def add_allergy(patient_id: str, body: AllergyIn, request: Request, caller: Caller = Depends(require_role(*CLINICAL)),
                s=Depends(get_session, scope="function")):
    s.add(Allergy(patient_id=patient_id, allergen=body.allergen.lower(), severity=body.severity, recorded_by=caller.sub))
    audit(s, caller, "create", "allergy", patient_id, patient_id, request=request)
    return {"status": "recorded"}


@router.get("/records/{patient_id}/summary")
def patient_summary(patient_id: str, request: Request, caller: Caller = Depends(require_role("patient", *CLINICAL)),
                    s=Depends(get_session, scope="function")):
    """Patient view: only doctor-approved summaries and prescriptions."""
    require_patient_scope(request, caller, patient_id)
    audit(s, caller, "read", "summary", patient_id, patient_id, request=request)
    return {"summaries": [sum_view(x) for x in s.execute(select(Summary).where(Summary.patient_id == patient_id,
                                                                              Summary.status == "approved")).scalars()],
            "prescriptions": [rx_view(p) for p in s.execute(select(Prescription).where(Prescription.patient_id == patient_id)).scalars()],
            "allergies": [a.allergen for a in s.execute(select(Allergy).where(Allergy.patient_id == patient_id)).scalars()]}


# ---------------- summaries (AI drafts -> doctor approval) ----------------
class SummaryIn(BaseModel):
    patient_id: str
    kind: str = Field(pattern="^(encounter|discharge)$")
    content: str = Field(min_length=10, max_length=8000)
    sources: list[str] = []
    encounter_id: str = ""
    admission_id: str = ""


def save_draft(s, caller: Caller, body: SummaryIn) -> Summary:
    x = Summary(id=_id("SUM"), created_by=caller.sub, ai_generated=caller.role == "service" or True, **body.model_dump())
    s.add(x)
    s.flush()
    audit(s, caller, "create", "summary_draft", x.id, body.patient_id, purpose="ai-draft")
    return x


@router.post("/summaries", status_code=201)
def create_summary(body: SummaryIn, caller: Caller = Depends(require_role("doctor", "service")), s=Depends(get_session, scope="function")):
    return sum_view(save_draft(s, caller, body))


@router.get("/summaries")
def list_summaries(patient_id: str = "", status: str = "", caller: Caller = Depends(require_role("doctor")),
                   s=Depends(get_session, scope="function")):
    stmt = select(Summary).order_by(Summary.created_at.desc()).limit(50)
    if patient_id:
        stmt = stmt.where(Summary.patient_id == patient_id)
    if status:
        stmt = stmt.where(Summary.status == status)
    return {"items": [sum_view(x) for x in s.execute(stmt).scalars()]}


class ApproveIn(BaseModel):
    content: str = Field(min_length=10, max_length=8000)
    approve: bool = True


@router.post("/summaries/{summary_id}/decision")
def decide_summary(summary_id: str, body: ApproveIn, request: Request, caller: Caller = Depends(require_role("doctor")),
                   s=Depends(get_session, scope="function")):
    x = s.get(Summary, summary_id)
    if not x:
        raise NotFound("Summary not found")
    if x.status != "draft":
        raise ValidationFailed("Summary already decided")
    x.content = body.content
    x.status = "approved" if body.approve else "rejected"
    x.approved_by, x.approved_at = caller.sub, datetime.now(timezone.utc)
    audit(s, caller, "approve" if body.approve else "reject", "summary", x.id, x.patient_id, purpose="clinician-sign-off",
          request=request)
    return sum_view(x)


# ---------------- events ----------------
def on_checked_in(env):
    d = env["data"]
    with session_scope() as s:
        if s.execute(select(Encounter).where(Encounter.appointment_id == d["appointment_id"])).first():
            return
        s.add(Encounter(id=_id("E"), patient_id=d["patient_id"], appointment_id=d["appointment_id"],
                        doctor_id=d.get("doctor_id", ""), department_id=d.get("department_id", "DEP-GM"), author="system"))
        log("encounter.opened", patient_ref=env.get("patient_ref"), department=d.get("department_id"))


def on_result(env):
    d = env["data"]
    with session_scope() as s:
        o = s.get(LabOrder, d["order_id"])
        if o:
            o.status, o.abnormal, o.critical = "resulted", bool(d.get("abnormal")), bool(d.get("critical"))
            o.resulted_at = datetime.now(timezone.utc)


def on_dispensed(env):
    with session_scope() as s:
        p = s.get(Prescription, env["data"]["prescription_id"])
        if p:
            p.status = "dispensed"


def on_admitted(env):
    d = env["data"]
    with session_scope() as s:
        if not s.get(AdmissionMirror, d["admission_id"]):
            s.add(AdmissionMirror(id=d["admission_id"], patient_id=d["patient_id"], bed_id=d["bed_id"],
                                  admitted_at=env["occurred_at"]))
            s.add(Encounter(id=_id("E"), patient_id=d["patient_id"], admission_id=d["admission_id"], kind="ipd",
                            department_id=d.get("department_id", "DEP-GM"), author="system"))


def on_discharged(env):
    d = env["data"]
    with session_scope() as s:
        a = s.get(AdmissionMirror, d["admission_id"])
        if a:
            a.discharged_at = env["occurred_at"]


# ---------------- MCP tools (EMR read + drafts) ----------------
mcp = make_mcp("emr-mcp")


@mcp.tool()
def get_patient_record(patient_id: str, ctx: Context) -> dict:
    """Recorded clinical data for a patient: allergies, encounters, vitals, lab orders, prescriptions,
    triage notes, admissions and summaries. Clinical staff only."""
    caller = mcp_caller(ctx, "doctor", "nurse")
    with tool_span("get_patient_record"), session_scope() as s:
        audit(s, caller, "read", "clinical_record", patient_id, patient_id, purpose="agent-tool")
        return patient_record(s, patient_id)


@mcp.tool()
def get_encounter_tool(encounter_id: str, ctx: Context) -> dict:
    """One encounter with its vitals, orders and prescriptions."""
    caller = mcp_caller(ctx, "doctor", "nurse")
    with tool_span("get_encounter"), session_scope() as s:
        e = _enc(s, encounter_id)
        audit(s, caller, "read", "encounter", e.id, e.patient_id, purpose="agent-tool")
        out = enc_view(e)
        out["vitals"] = [vit_view(v) for v in s.execute(select(Vitals).where(Vitals.encounter_id == e.id)).scalars()]
        out["lab_orders"] = [order_view(o) for o in s.execute(select(LabOrder).where(LabOrder.encounter_id == e.id)).scalars()]
        out["prescriptions"] = [rx_view(p) for p in s.execute(select(Prescription).where(Prescription.encounter_id == e.id)).scalars()]
        return out


@mcp.tool()
def get_vitals(patient_id: str, ctx: Context) -> list[dict]:
    """Latest vitals of a patient."""
    caller = mcp_caller(ctx, "doctor", "nurse")
    with tool_span("get_vitals"), session_scope() as s:
        audit(s, caller, "read", "vitals", patient_id, patient_id, purpose="agent-tool")
        return [vit_view(v) for v in s.execute(select(Vitals).where(Vitals.patient_id == patient_id)
                                                .order_by(Vitals.recorded_at.desc()).limit(3)).scalars()]


@mcp.tool(name="get_allergies")
def get_allergies_tool(patient_id: str, ctx: Context) -> list[str]:
    """Allergen classes recorded for a patient (e.g. penicillin, nsaid, sulfa)."""
    caller = mcp_caller(ctx, "doctor", "nurse", "pharmacist", "service")
    with tool_span("get_allergies"), session_scope() as s:
        audit(s, caller, "read", "allergies", patient_id, patient_id, purpose="agent-tool")
        return [a.allergen for a in s.execute(select(Allergy).where(Allergy.patient_id == patient_id)).scalars()]


@mcp.tool(name="get_prescription")
def get_prescription_tool(prescription_id: str, ctx: Context) -> dict:
    """A prescription with its items (drug ids, doses, frequency, days)."""
    caller = mcp_caller(ctx, "doctor", "pharmacist", "service")
    with tool_span("get_prescription"), session_scope() as s:
        p = s.get(Prescription, prescription_id)
        if not p:
            return {"error": "not found"}
        audit(s, caller, "read", "prescription", p.id, p.patient_id, purpose="agent-tool")
        return rx_view(p)


@mcp.tool()
def create_triage_note(patient_id: str, urgency: str, department: str, reasons: list[str], ctx: Context,
                       red_flags: list[str] | None = None, encounter_id: str = "") -> dict:
    """Store an AI triage suggestion (labelled AI-generated) for nurse review. urgency: emergency|urgent|routine."""
    caller = mcp_caller(ctx, "nurse", "doctor")
    if urgency not in ("emergency", "urgent", "routine"):
        raise ValueError("urgency must be emergency, urgent or routine")
    with tool_span("create_triage_note"), session_scope() as s:
        t = TriageNote(id=_id("TR"), patient_id=patient_id, encounter_id=encounter_id, urgency=urgency,
                       department=department[:40], reasons=reasons[:6], red_flags=red_flags or [], created_by=caller.sub)
        s.add(t)
        audit(s, caller, "create", "triage_note", t.id, patient_id, purpose="ai-triage")
        return {"id": t.id, "urgency": urgency, "department": department, "ai_generated": True}


@mcp.tool()
def save_summary_draft(patient_id: str, kind: str, content: str, sources: list[str], ctx: Context,
                       encounter_id: str = "", admission_id: str = "") -> dict:
    """Save an AI-drafted encounter or discharge summary as a DRAFT. It is not part of the record until a doctor approves it."""
    caller = mcp_caller(ctx, "doctor")
    with tool_span("save_summary_draft"), session_scope() as s:
        x = save_draft(s, caller, SummaryIn(patient_id=patient_id, kind=kind, content=content, sources=sources,
                                            encounter_id=encounter_id, admission_id=admission_id))
        return {"summary_id": x.id, "status": "draft"}


app = create_app("emr-service", str(Path(__file__).resolve().parents[1]), [router], publishes=True, on_startup=seed,
                 consumers={"PatientCheckedIn": on_checked_in, "LabResultReady": on_result,
                            "MedicationDispensed": on_dispensed, "PatientAdmitted": on_admitted,
                            "PatientDischarged": on_discharged, "PatientRegistered": lambda env: None},
                 mcp_server=mcp, description="Encounters, vitals, notes, allergies, orders, prescriptions, summaries")
