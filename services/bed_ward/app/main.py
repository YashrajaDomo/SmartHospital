"""Bed and Ward service: wards, beds, admission / transfer / discharge (one patient per bed,
enforced by row lock + partial unique index), occupancy gauge, PatientAdmitted / PatientDischarged.
Cancelled admission = saga compensation (bed released, PatientDischarged with cancelled=true)."""
import math
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Float, Index, Integer, String, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from shcommon.app import create_app
from shcommon.audit import audit
from shcommon.auth import Caller, require_role
from shcommon.db import Base, get_session, session_scope, utcnow
from shcommon.errors import Conflict, NotFound, ValidationFailed
from shcommon.events import add_event
from shcommon.logging import log
from shcommon.privacy import patient_ref
from shcommon.synthetic import WARDS
from shcommon.telemetry import gauge


class Ward(Base):
    __tablename__ = "wards"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(40))
    daily_rate: Mapped[float] = mapped_column(Float)


class Bed(Base):
    __tablename__ = "beds"
    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    ward_id: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(12), default="available")  # available | occupied | cleaning | maintenance
    patient_id: Mapped[str] = mapped_column(String(16), default="")


class Admission(Base):
    __tablename__ = "admissions"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    bed_id: Mapped[str] = mapped_column(String(20))
    ward_id: Mapped[str] = mapped_column(String(16))
    department_id: Mapped[str] = mapped_column(String(16), default="DEP-GM")
    status: Mapped[str] = mapped_column(String(12), default="admitted")  # admitted | discharged | cancelled
    reason: Mapped[str] = mapped_column(String(200), default="")
    admitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    discharged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    transfers: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (
        Index("uq_bed_active", "bed_id", unique=True, postgresql_where=text("status = 'admitted'")),
        Index("uq_patient_active", "patient_id", unique=True, postgresql_where=text("status = 'admitted'")),
    )


def seed():
    with session_scope() as s:
        if s.execute(select(func.count()).select_from(Ward)).scalar_one():
            return
        for wid, name, beds, rate in WARDS:
            s.add(Ward(id=wid, name=name, daily_rate=rate))
            for i in range(beds):
                s.add(Bed(id=f"{wid}-{i + 1:02d}", ward_id=wid))


def occupancy(s) -> list[dict]:
    out = []
    for w in s.execute(select(Ward).order_by(Ward.id)).scalars():
        total = s.execute(select(func.count()).select_from(Bed).where(Bed.ward_id == w.id)).scalar_one()
        occ = s.execute(select(func.count()).select_from(Bed).where(Bed.ward_id == w.id, Bed.status == "occupied")).scalar_one()
        out.append({"ward_id": w.id, "ward": w.name, "beds": total, "occupied": occ,
                    "occupancy_ratio": round(occ / total, 3) if total else 0})
    return out


router = APIRouter(prefix="/v1", tags=["beds"])
WARD_STAFF = ("nurse", "doctor", "administrator", "receptionist")


def adm_view(a: Admission) -> dict:
    return {"id": a.id, "patient_id": a.patient_id, "bed_id": a.bed_id, "ward_id": a.ward_id, "status": a.status,
            "department_id": a.department_id, "admitted_at": a.admitted_at.isoformat(),
            "discharged_at": a.discharged_at.isoformat() if a.discharged_at else None, "transfers": a.transfers}


@router.get("/wards")
def wards(caller: Caller = Depends(require_role(*WARD_STAFF, "service")), s=Depends(get_session, scope="function")):
    return {"items": [{"id": w.id, "name": w.name, "daily_rate": w.daily_rate} for w in s.execute(select(Ward)).scalars()]}


@router.get("/beds")
def beds(ward_id: str = "", status: str = "", caller: Caller = Depends(require_role(*WARD_STAFF)), s=Depends(get_session, scope="function")):
    stmt = select(Bed).order_by(Bed.id)
    if ward_id:
        stmt = stmt.where(Bed.ward_id == ward_id)
    if status:
        stmt = stmt.where(Bed.status == status)
    return {"items": [{"id": b.id, "ward_id": b.ward_id, "status": b.status, "patient_id": b.patient_id}
                      for b in s.execute(stmt).scalars()]}


class BedUpdate(BaseModel):
    status: str = Field(pattern="^(available|cleaning|maintenance)$")


@router.put("/beds/{bed_id}")
def update_bed(bed_id: str, body: BedUpdate, caller: Caller = Depends(require_role("nurse", "administrator")), s=Depends(get_session, scope="function")):
    b = s.get(Bed, bed_id, with_for_update=True)
    if not b:
        raise NotFound("Bed not found")
    if b.status == "occupied":
        raise ValidationFailed("Bed is occupied; discharge or transfer first")
    b.status = body.status
    return {"id": b.id, "status": b.status}


@router.get("/occupancy")
def get_occupancy(caller: Caller = Depends(require_role(*WARD_STAFF, "service", "sre")), s=Depends(get_session, scope="function")):
    items = occupancy(s)
    total = sum(i["beds"] for i in items)
    occ = sum(i["occupied"] for i in items)
    return {"wards": items, "total_beds": total, "occupied": occ, "occupancy_ratio": round(occ / total, 3) if total else 0,
            "source": "bed-ward-service GET /v1/occupancy"}


class AdmitIn(BaseModel):
    patient_id: str
    bed_id: str
    department_id: str = "DEP-GM"
    reason: str = Field(default="", max_length=200)


@router.post("/admissions", status_code=201)
def admit(body: AdmitIn, request: Request, caller: Caller = Depends(require_role("nurse", "doctor")), s=Depends(get_session, scope="function")):
    b = s.get(Bed, body.bed_id, with_for_update=True)
    if not b:
        raise NotFound("Bed not found")
    if b.status != "available":
        raise Conflict(f"Bed is {b.status}", "BED_UNAVAILABLE")
    w = s.get(Ward, b.ward_id)
    a = Admission(id=f"ADM-{uuid.uuid4().hex[:6].upper()}", patient_id=body.patient_id, bed_id=b.id, ward_id=b.ward_id,
                  department_id=body.department_id, reason=body.reason)
    try:
        with s.begin_nested():
            s.add(a)
            s.flush()
    except IntegrityError:
        raise Conflict("Patient already admitted or bed taken", "DB_CONFLICT")
    b.status, b.patient_id = "occupied", body.patient_id
    add_event(s, "PatientAdmitted", {"admission_id": a.id, "patient_id": a.patient_id, "bed_id": b.id, "ward_id": b.ward_id,
                                     "department_id": a.department_id, "daily_rate": w.daily_rate}, patient_id=a.patient_id)
    audit(s, caller, "create", "admission", a.id, a.patient_id, request=request)
    log("bed.admitted", patient_ref=patient_ref(a.patient_id), resource=b.ward_id)
    return adm_view(a)


@router.get("/admissions")
def admissions(status: str = "admitted", patient_id: str = "", caller: Caller = Depends(require_role(*WARD_STAFF, "billing_officer")),
               s=Depends(get_session, scope="function")):
    stmt = select(Admission).order_by(Admission.admitted_at.desc()).limit(100)
    if status:
        stmt = stmt.where(Admission.status == status)
    if patient_id:
        stmt = stmt.where(Admission.patient_id == patient_id)
    return {"items": [adm_view(a) for a in s.execute(stmt).scalars()]}


class TransferIn(BaseModel):
    bed_id: str


@router.post("/admissions/{admission_id}/transfer")
def transfer(admission_id: str, body: TransferIn, request: Request, caller: Caller = Depends(require_role("nurse", "doctor")),
             s=Depends(get_session, scope="function")):
    a = s.get(Admission, admission_id, with_for_update=True)
    if not a or a.status != "admitted":
        raise NotFound("Active admission not found")
    new = s.get(Bed, body.bed_id, with_for_update=True)
    if not new or new.status != "available":
        raise Conflict("Target bed not available", "BED_UNAVAILABLE")
    old = s.get(Bed, a.bed_id, with_for_update=True)
    old.status, old.patient_id = "cleaning", ""
    new.status, new.patient_id = "occupied", a.patient_id
    a.bed_id, a.ward_id, a.transfers = new.id, new.ward_id, a.transfers + 1
    audit(s, caller, "update", "admission", a.id, a.patient_id, purpose="transfer", request=request)
    return adm_view(a)


def _release(s, caller, a: Admission, request, cancelled: bool):
    b = s.get(Bed, a.bed_id, with_for_update=True)
    b.status, b.patient_id = "cleaning", ""
    a.status, a.discharged_at = ("cancelled" if cancelled else "discharged"), datetime.now(timezone.utc)
    days = 0 if cancelled else max(1, math.ceil((a.discharged_at - a.admitted_at).total_seconds() / 86400))
    w = s.get(Ward, a.ward_id)
    add_event(s, "PatientDischarged", {"admission_id": a.id, "patient_id": a.patient_id, "bed_id": a.bed_id,
                                       "ward_id": a.ward_id, "days": days, "daily_rate": w.daily_rate,
                                       "cancelled": cancelled}, patient_id=a.patient_id)
    audit(s, caller, "update", "admission", a.id, a.patient_id, purpose="cancel" if cancelled else "discharge", request=request)
    return adm_view(a)


@router.post("/admissions/{admission_id}/discharge")
def discharge(admission_id: str, request: Request, caller: Caller = Depends(require_role("nurse", "doctor")), s=Depends(get_session, scope="function")):
    a = s.get(Admission, admission_id, with_for_update=True)
    if not a or a.status != "admitted":
        raise NotFound("Active admission not found")
    return _release(s, caller, a, request, cancelled=False)


@router.post("/admissions/{admission_id}/cancel")
def cancel_admission(admission_id: str, request: Request, caller: Caller = Depends(require_role("nurse", "doctor")),
                     s=Depends(get_session, scope="function")):
    """Saga compensation: admission recorded in error - release the bed, no bed charge."""
    a = s.get(Admission, admission_id, with_for_update=True)
    if not a or a.status != "admitted":
        raise NotFound("Active admission not found")
    return _release(s, caller, a, request, cancelled=True)


def startup():
    seed()

    def occ_cb():
        with session_scope() as s:
            return [(i["occupancy_ratio"], {"ward": i["ward_id"]}) for i in occupancy(s)]

    gauge("sh.beds.occupancy_ratio", occ_cb)


app = create_app("bed-ward-service", str(Path(__file__).resolve().parents[1]), [router], publishes=True, on_startup=startup,
                 description="Wards, beds, admission, transfer, discharge, occupancy")
