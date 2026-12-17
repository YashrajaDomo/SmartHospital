"""Patient service: registration with duplicate check and consent, demographics, search.
Publishes PatientRegistered. MCP tool: get_patient_contact (masked)."""
from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, String, func, or_, select
from sqlalchemy.orm import Mapped, mapped_column

from shcommon.app import create_app
from shcommon.audit import audit
from shcommon.auth import STAFF, Caller, require_patient_scope, require_role
from shcommon.db import Base, get_session, session_scope, utcnow
from shcommon.errors import Conflict, NotFound
from shcommon.events import add_event
from shcommon.logging import log
from shcommon.mcp import make_mcp, mcp_caller, tool_span
from shcommon.privacy import mask_email, mask_phone, patient_ref
from shcommon.synthetic import patients as synthetic_patients


class Patient(Base):
    __tablename__ = "patients"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    first_name: Mapped[str] = mapped_column(String(60))
    last_name: Mapped[str] = mapped_column(String(60))
    date_of_birth: Mapped[str] = mapped_column(String(10))
    gender: Mapped[str] = mapped_column(String(16))
    phone: Mapped[str] = mapped_column(String(24))
    email: Mapped[str] = mapped_column(String(120), default="")
    address: Mapped[str] = mapped_column(String(200), default="")
    insurance_id: Mapped[str] = mapped_column(String(32), default="")
    insurer: Mapped[str] = mapped_column(String(60), default="")
    consent: Mapped[dict] = mapped_column(JSON, default=dict)
    preferred_channel: Mapped[str] = mapped_column(String(8), default="sms")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Consent(BaseModel):
    treatment: bool = True
    data_processing: bool = True
    reminders: bool = True
    ai_assistance: bool = True


class PatientIn(BaseModel):
    first_name: str = Field(min_length=1, max_length=60)
    last_name: str = Field(min_length=1, max_length=60)
    date_of_birth: date
    gender: str = Field(pattern="^(female|male|other)$")
    phone: str = Field(pattern=r"^\+?[0-9\- ]{7,20}$")
    email: str = Field(default="", max_length=120)
    address: str = Field(default="", max_length=200)
    insurance_id: str = Field(default="", max_length=32)
    insurer: str = Field(default="", max_length=60)
    consent: Consent = Consent()
    preferred_channel: str = Field(default="sms", pattern="^(sms|email)$")


class PatientUpdate(BaseModel):
    phone: str | None = Field(default=None, pattern=r"^\+?[0-9\- ]{7,20}$")
    email: str | None = Field(default=None, max_length=120)
    address: str | None = Field(default=None, max_length=200)
    insurance_id: str | None = Field(default=None, max_length=32)
    insurer: str | None = Field(default=None, max_length=60)
    preferred_channel: str | None = Field(default=None, pattern="^(sms|email)$")
    consent: Consent | None = None


def full(p: Patient) -> dict:
    return {"id": p.id, "first_name": p.first_name, "last_name": p.last_name, "date_of_birth": p.date_of_birth,
            "gender": p.gender, "phone": p.phone, "email": p.email, "address": p.address,
            "insurance_id": p.insurance_id, "insurer": p.insurer, "consent": p.consent,
            "preferred_channel": p.preferred_channel, "created_at": p.created_at.isoformat() if p.created_at else None}


def minimal(p: Patient) -> dict:
    """Minimum necessary view for lab / pharmacy / billing roles."""
    return {"id": p.id, "name": f"{p.first_name} {p.last_name[:1]}.", "date_of_birth": p.date_of_birth,
            "gender": p.gender, "insurer": p.insurer, "has_insurance": bool(p.insurance_id)}


def seed():
    with session_scope() as s:
        if s.execute(select(func.count()).select_from(Patient)).scalar_one():
            return
        for p in synthetic_patients():
            s.add(Patient(**p, consent=Consent().model_dump()))


router = APIRouter(prefix="/v1/patients", tags=["patients"])
FULL_ROLES = ("receptionist", "doctor", "nurse", "administrator")


@router.post("", status_code=201)
def register(body: PatientIn, request: Request, caller: Caller = Depends(require_role("receptionist", "administrator", "service")),
             s=Depends(get_session, scope="function")):
    dup = s.execute(select(Patient).where(func.lower(Patient.first_name) == body.first_name.lower(),
                                          func.lower(Patient.last_name) == body.last_name.lower(),
                                          Patient.date_of_birth == body.date_of_birth.isoformat(),
                                          Patient.phone == body.phone)).scalar_one_or_none()
    if dup:
        raise Conflict(f"Possible duplicate of existing patient {dup.id}", "DUPLICATE_PATIENT")
    n = s.execute(select(func.count()).select_from(Patient)).scalar_one()
    pid = f"P-{1001 + n}"
    while s.get(Patient, pid):
        n += 1
        pid = f"P-{1001 + n}"
    p = Patient(id=pid, **body.model_dump(exclude={"consent", "date_of_birth"}),
                date_of_birth=body.date_of_birth.isoformat(), consent=body.consent.model_dump())
    s.add(p)
    add_event(s, "PatientRegistered", {"patient_id": pid}, patient_id=pid)
    audit(s, caller, "create", "patient", pid, pid, purpose="registration", request=request)
    log("patient.registered", patient_ref=patient_ref(pid), status=201)
    return full(p)


@router.get("")
def search(q: str = Query("", max_length=60), limit: int = Query(20, le=100), offset: int = 0,
           caller: Caller = Depends(require_role(*STAFF)), s=Depends(get_session, scope="function")):
    stmt = select(Patient)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(or_(func.lower(Patient.first_name).like(like), func.lower(Patient.last_name).like(like),
                              func.lower(Patient.id).like(like), Patient.phone.like(f"%{q}%")))
    total = s.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = s.execute(stmt.order_by(Patient.id).limit(limit).offset(offset)).scalars().all()
    view = full if caller.role in FULL_ROLES else minimal
    return {"items": [view(p) for p in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/{patient_id}")
def get_patient(patient_id: str, request: Request,
                caller: Caller = Depends(require_role("patient", *STAFF, "service")), s=Depends(get_session, scope="function")):
    require_patient_scope(request, caller, patient_id)
    p = s.get(Patient, patient_id)
    if not p:
        raise NotFound("Patient not found")
    audit(s, caller, "read", "patient", patient_id, patient_id, request=request)
    return full(p) if caller.role in FULL_ROLES + ("patient",) else minimal(p)


@router.put("/{patient_id}")
def update_patient(patient_id: str, body: PatientUpdate, request: Request,
                   caller: Caller = Depends(require_role("patient", "receptionist", "administrator")),
                   s=Depends(get_session, scope="function")):
    require_patient_scope(request, caller, patient_id)
    p = s.get(Patient, patient_id)
    if not p:
        raise NotFound("Patient not found")
    changes = body.model_dump(exclude_none=True)
    for k, v in changes.items():
        setattr(p, k, v.model_dump() if hasattr(v, "model_dump") else v)
    audit(s, caller, "update", "patient", patient_id, patient_id, purpose="contact-update", request=request)
    log("patient.updated", patient_ref=patient_ref(patient_id), operation=",".join(sorted(changes)))
    return full(p)


@router.get("/{patient_id}/contact")
def contact(patient_id: str, request: Request,
            caller: Caller = Depends(require_role("service", "receptionist", "billing_officer")),
            s=Depends(get_session, scope="function")):
    """Contact details for notification delivery and billing (service-to-service)."""
    p = s.get(Patient, patient_id)
    if not p:
        raise NotFound("Patient not found")
    audit(s, caller, "read", "patient_contact", patient_id, patient_id, purpose="notification", request=request)
    return {"id": p.id, "phone": p.phone, "email": p.email, "preferred_channel": p.preferred_channel,
            "reminders_consent": bool(p.consent.get("reminders", True)), "insurance_id": p.insurance_id,
            "insurer": p.insurer, "first_name": p.first_name}


# ---------------- MCP tools (patient-lite) ----------------
mcp = make_mcp("patient-mcp")


@mcp.tool()
def get_patient_contact(patient_id: str, ctx: Context) -> dict:
    """Masked contact details and reminder preference of a patient (the caller must be allowed to see them)."""
    caller = mcp_caller(ctx, "patient", "receptionist", "doctor", "nurse", "administrator")
    with tool_span("get_patient_contact"), session_scope() as s:
        if caller.role == "patient" and caller.patient_id != patient_id:
            raise PermissionError("Patients may only access their own record")
        p = s.get(Patient, patient_id)
        if not p:
            return {"error": "not found"}
        audit(s, caller, "read", "patient_contact", patient_id, patient_id, purpose="agent-tool")
        return {"patient_id": p.id, "phone": mask_phone(p.phone), "email": mask_email(p.email),
                "preferred_channel": p.preferred_channel}


app = create_app("patient-service", str(Path(__file__).resolve().parents[1]), [router], publishes=True,
                 on_startup=seed, mcp_server=mcp, description="Patient registration, demographics, consent")
