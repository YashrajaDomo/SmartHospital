"""Appointment service: free-slot search, booking (no double booking: partial unique index +
409 on a race), reschedule, cancel with waiting-list offer, check-in, consultation start
(OPD wait time), no-show. Events via the outbox. MCP tools for the Concierge agent."""
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Header, Query, Request
from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Index, Integer, String, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from shcommon.app import create_app
from shcommon.audit import audit
from shcommon.auth import STAFF, Caller, require_patient_scope, require_role
from shcommon.db import Base, get_session, session_scope, utcnow
from shcommon.errors import Conflict, Forbidden, NotFound, ValidationFailed
from shcommon.events import add_event
from shcommon.http import client
from shcommon.logging import log
from shcommon.mcp import make_mcp, mcp_caller, tool_span
from shcommon.privacy import patient_ref
from shcommon.telemetry import inc, observe

ACTIVE = ("booked", "checked_in", "in_consultation")


class Appointment(Base):
    __tablename__ = "appointments"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    doctor_id: Mapped[str] = mapped_column(String(16), index=True)
    department_id: Mapped[str] = mapped_column(String(16))
    slot_id: Mapped[str] = mapped_column(String(40))
    slot_start: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(16), default="booked")
    channel: Mapped[str] = mapped_column(String(12), default="portal")
    reason: Mapped[str] = mapped_column(String(200), default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consult_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (Index("uq_active_slot", "slot_id", unique=True,
                            postgresql_where=text("status in ('booked','checked_in','in_consultation')")),)


class WaitingList(Base):
    __tablename__ = "waiting_list"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    patient_id: Mapped[str] = mapped_column(String(16))
    department_id: Mapped[str] = mapped_column(String(16))
    preferred_date: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(12), default="waiting")  # waiting | offered | closed
    offered_slot_id: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def view(a: Appointment, slot: dict | None = None) -> dict:
    out = {"id": a.id, "patient_id": a.patient_id, "doctor_id": a.doctor_id, "department_id": a.department_id,
           "slot_id": a.slot_id, "slot_start": a.slot_start, "status": a.status, "channel": a.channel,
           "reason": a.reason, "checked_in_at": a.checked_in_at.isoformat() if a.checked_in_at else None,
           "created_at": a.created_at.isoformat() if a.created_at else None}
    if slot:
        out["doctor_name"], out["room"] = slot.get("doctor_name"), slot.get("room")
    return out


# ---------------- core logic shared by REST and MCP ----------------
def find_free_slots(s, department: str, on: str, part: str = "") -> list[dict]:
    res = client("doctor-staff").get("/v1/slots", params={"department": department, "date": on, "part": part,
                                                          "status": "free"})
    taken = {r[0] for r in s.execute(select(Appointment.slot_id).where(Appointment.status.in_(ACTIVE),
                                                                        Appointment.slot_start.like(f"{on}%")))}
    now_local = datetime.now().strftime("%Y-%m-%dT%H:%M")
    return [x for x in res["items"] if x["slot_id"] not in taken and x["start"] > now_local]


def book(s, caller: Caller, patient_id: str, slot_id: str, channel: str, reason: str = "") -> tuple[Appointment, dict]:
    if caller.role == "patient" and caller.patient_id != patient_id:
        raise Forbidden("Patients may only book for themselves")
    slot = client("doctor-staff").get(f"/v1/slots/{slot_id}")
    if slot["status"] == "blocked":
        raise ValidationFailed("Slot is not available")
    if slot["start"] < datetime.now().strftime("%Y-%m-%dT%H:%M"):
        raise ValidationFailed("Slot is in the past")
    a = Appointment(id=f"A-{uuid.uuid4().hex[:6].upper()}", patient_id=patient_id, doctor_id=slot["doctor_id"],
                    department_id=slot["department_id"], slot_id=slot_id, slot_start=slot["start"],
                    channel=channel, reason=reason[:200])
    try:
        with s.begin_nested():
            s.add(a)
            s.flush()
    except IntegrityError:
        inc("sh.appointments.conflicts", department=slot["department_id"])
        raise Conflict("Slot already booked", "DB_CONFLICT")
    add_event(s, "AppointmentBooked", {"appointment_id": a.id, "patient_id": patient_id, "doctor_id": a.doctor_id,
                                       "department_id": a.department_id, "slot_id": slot_id, "slot": a.slot_start,
                                       "channel": channel}, patient_id=patient_id)
    audit(s, caller, "create", "appointment", a.id, patient_id, purpose="booking")
    inc("sh.appointments.booked", channel=channel, department=a.department_id)
    log("appointment.booked", patient_ref=patient_ref(patient_id), status=201, department=a.department_id)
    return a, slot


def _owned(s, caller: Caller, appointment_id: str) -> Appointment:
    a = s.get(Appointment, appointment_id, with_for_update=True)
    if not a:
        raise NotFound("Appointment not found")
    if caller.role == "patient" and caller.patient_id != a.patient_id:
        raise Forbidden("Not your appointment")
    return a


def reschedule(s, caller: Caller, appointment_id: str, new_slot_id: str) -> Appointment:
    a = _owned(s, caller, appointment_id)
    if a.status != "booked":
        raise ValidationFailed(f"Cannot reschedule an appointment that is {a.status}")
    slot = client("doctor-staff").get(f"/v1/slots/{new_slot_id}")
    if slot["status"] == "blocked":
        raise ValidationFailed("Slot is not available")
    old = a.slot_id
    a.slot_id, a.slot_start, a.doctor_id, a.department_id = new_slot_id, slot["start"], slot["doctor_id"], slot["department_id"]
    a.version += 1
    try:
        s.flush()
    except IntegrityError:
        raise Conflict("Slot already booked", "DB_CONFLICT")
    add_event(s, "AppointmentRescheduled", {"appointment_id": a.id, "patient_id": a.patient_id, "doctor_id": a.doctor_id,
                                            "slot_id": new_slot_id, "old_slot_id": old, "slot": a.slot_start},
              patient_id=a.patient_id)
    audit(s, caller, "update", "appointment", a.id, a.patient_id, purpose="reschedule")
    _offer_waitlist(s, old, a.department_id)
    return a


def cancel(s, caller: Caller, appointment_id: str) -> Appointment:
    a = _owned(s, caller, appointment_id)
    if a.status not in ("booked",):
        raise ValidationFailed(f"Cannot cancel an appointment that is {a.status}")
    a.status = "cancelled"
    a.version += 1
    offered = _offer_waitlist(s, a.slot_id, a.department_id, a.slot_start[:10])
    add_event(s, "AppointmentCancelled", {"appointment_id": a.id, "patient_id": a.patient_id, "doctor_id": a.doctor_id,
                                          "slot_id": a.slot_id, "slot": a.slot_start,
                                          "offered_to_patient_id": offered}, patient_id=a.patient_id)
    audit(s, caller, "update", "appointment", a.id, a.patient_id, purpose="cancel")
    return a


def _offer_waitlist(s, slot_id: str, department_id: str, on: str | None = None) -> str | None:
    stmt = select(WaitingList).where(WaitingList.status == "waiting", WaitingList.department_id == department_id)
    if on:
        stmt = stmt.where(WaitingList.preferred_date == on)
    w = s.execute(stmt.order_by(WaitingList.id).limit(1)).scalar_one_or_none()
    if not w:
        return None
    w.status, w.offered_slot_id = "offered", slot_id
    log("waitlist.offered", patient_ref=patient_ref(w.patient_id), department=department_id)
    return w.patient_id


# ---------------- REST ----------------
router = APIRouter(prefix="/v1", tags=["appointments"])
BOOKERS = ("patient", "receptionist")


@router.get("/appointments/slots")
def slots(department: str, on: date = Query(alias="date"), part: str = Query("", pattern="^(|morning|afternoon)$"),
          caller: Caller = Depends(require_role("patient", *STAFF)), s=Depends(get_session, scope="function")):
    return {"items": find_free_slots(s, department, on.isoformat(), part)}


class BookIn(BaseModel):
    patient_id: str
    slot_id: str
    reason: str = Field(default="", max_length=200)


@router.post("/appointments", status_code=201)
def create(body: BookIn, request: Request, x_channel: str = Header("portal"),
           caller: Caller = Depends(require_role(*BOOKERS)), s=Depends(get_session, scope="function")):
    t0 = time.perf_counter()
    channel = "reception" if caller.role == "receptionist" else (x_channel if x_channel in ("agent", "portal") else "portal")
    a, slot = book(s, caller, body.patient_id, body.slot_id, channel, body.reason)
    observe("sh.booking.duration_ms", (time.perf_counter() - t0) * 1000, channel=channel)
    return view(a, slot)


@router.get("/appointments")
def list_appointments(request: Request, patient_id: str = "", doctor_id: str = "", on: date | None = Query(None, alias="date"),
                      status: str = "", limit: int = Query(50, le=200), offset: int = 0,
                      caller: Caller = Depends(require_role("patient", "receptionist", "doctor", "nurse", "administrator", "service")),
                      s=Depends(get_session, scope="function")):
    if caller.role == "patient":
        patient_id = caller.patient_id
    stmt = select(Appointment)
    if patient_id:
        stmt = stmt.where(Appointment.patient_id == patient_id)
    if doctor_id:
        stmt = stmt.where(Appointment.doctor_id == doctor_id)
    if on:
        stmt = stmt.where(Appointment.slot_start.like(f"{on.isoformat()}%"))
    if status:
        stmt = stmt.where(Appointment.status.in_(status.split(",")))
    rows = s.execute(stmt.order_by(Appointment.slot_start).limit(limit).offset(offset)).scalars().all()
    if patient_id:
        audit(s, caller, "read", "appointments", patient_id, patient_id, request=request)
    return {"items": [view(a) for a in rows], "limit": limit, "offset": offset}


@router.get("/appointments/stats")
def stats(on: date | None = Query(None, alias="date"),
          caller: Caller = Depends(require_role("administrator", "service", "sre")), s=Depends(get_session, scope="function")):
    """Aggregates only (no patient data) for the Operations agent and dashboards."""
    day = (on or date.today()).isoformat()
    rows = s.execute(select(Appointment.department_id, Appointment.status, func.count())
                     .where(Appointment.slot_start.like(f"{day}%"))
                     .group_by(Appointment.department_id, Appointment.status)).all()
    by = {}
    for dep, st, n in rows:
        by.setdefault(dep, {})[st] = n
    waits = s.execute(select(Appointment.department_id, func.avg(func.extract("epoch", Appointment.consult_started_at - Appointment.checked_in_at)))
                      .where(Appointment.slot_start.like(f"{day}%"), Appointment.consult_started_at.isnot(None))
                      .group_by(Appointment.department_id)).all()
    waiting_now = s.execute(select(Appointment.department_id, func.count()).where(Appointment.status == "checked_in")
                            .group_by(Appointment.department_id)).all()
    return {"date": day, "by_department": by, "avg_wait_minutes": {d: round((w or 0) / 60, 1) for d, w in waits},
            "waiting_now": {d: n for d, n in waiting_now},
            "source": "appointment-service GET /v1/appointments/stats"}


@router.get("/appointments/{appointment_id}")
def get_one(appointment_id: str, request: Request,
            caller: Caller = Depends(require_role("patient", "receptionist", "doctor", "nurse", "administrator", "service")),
            s=Depends(get_session, scope="function")):
    a = s.get(Appointment, appointment_id)
    if not a:
        raise NotFound("Appointment not found")
    require_patient_scope(request, caller, a.patient_id)
    return view(a)


class RescheduleIn(BaseModel):
    slot_id: str


@router.put("/appointments/{appointment_id}")
def put_reschedule(appointment_id: str, body: RescheduleIn, caller: Caller = Depends(require_role(*BOOKERS)),
                   s=Depends(get_session, scope="function")):
    return view(reschedule(s, caller, appointment_id, body.slot_id))


@router.post("/appointments/{appointment_id}/cancel")
def post_cancel(appointment_id: str, caller: Caller = Depends(require_role(*BOOKERS)), s=Depends(get_session, scope="function")):
    return view(cancel(s, caller, appointment_id))


@router.post("/appointments/{appointment_id}/checkin")
def checkin(appointment_id: str, request: Request, caller: Caller = Depends(require_role("receptionist", "nurse")),
            s=Depends(get_session, scope="function")):
    a = _owned(s, caller, appointment_id)
    if a.status != "booked":
        raise ValidationFailed(f"Cannot check in an appointment that is {a.status}")
    a.status, a.checked_in_at = "checked_in", datetime.now(timezone.utc)
    add_event(s, "PatientCheckedIn", {"appointment_id": a.id, "patient_id": a.patient_id, "doctor_id": a.doctor_id,
                                      "department_id": a.department_id, "time": a.checked_in_at.isoformat()},
              patient_id=a.patient_id)
    audit(s, caller, "update", "appointment", a.id, a.patient_id, purpose="check-in", request=request)
    log("appointment.checked_in", patient_ref=patient_ref(a.patient_id), department=a.department_id)
    return view(a)


@router.post("/appointments/{appointment_id}/start")
def start_consultation(appointment_id: str, caller: Caller = Depends(require_role("doctor")), s=Depends(get_session, scope="function")):
    a = _owned(s, caller, appointment_id)
    if a.status != "checked_in":
        raise ValidationFailed("Patient has not checked in")
    a.status, a.consult_started_at = "in_consultation", datetime.now(timezone.utc)
    observe("sh.opd.wait_ms", (a.consult_started_at - a.checked_in_at).total_seconds() * 1000, department=a.department_id)
    return view(a)


@router.post("/appointments/{appointment_id}/complete")
def complete(appointment_id: str, caller: Caller = Depends(require_role("doctor")), s=Depends(get_session, scope="function")):
    a = _owned(s, caller, appointment_id)
    a.status = "completed"
    return view(a)


@router.post("/appointments/{appointment_id}/noshow")
def noshow(appointment_id: str, caller: Caller = Depends(require_role("receptionist")), s=Depends(get_session, scope="function")):
    a = _owned(s, caller, appointment_id)
    if a.status != "booked":
        raise ValidationFailed("Only booked appointments can be marked no-show")
    a.status = "no_show"
    inc("sh.appointments.noshow", department=a.department_id)
    return view(a)


class WaitIn(BaseModel):
    patient_id: str
    department_id: str
    preferred_date: date


@router.post("/waitlist", status_code=201)
def join_waitlist(body: WaitIn, request: Request, caller: Caller = Depends(require_role(*BOOKERS)), s=Depends(get_session, scope="function")):
    require_patient_scope(request, caller, body.patient_id)
    w = WaitingList(patient_id=body.patient_id, department_id=body.department_id,
                    preferred_date=body.preferred_date.isoformat())
    s.add(w)
    s.flush()
    return {"id": w.id, "status": w.status}


@router.get("/waitlist")
def get_waitlist(caller: Caller = Depends(require_role("receptionist", "administrator", "patient")), s=Depends(get_session, scope="function")):
    stmt = select(WaitingList).order_by(WaitingList.id.desc()).limit(100)
    if caller.role == "patient":
        stmt = stmt.where(WaitingList.patient_id == caller.patient_id)
    return {"items": [{"id": w.id, "patient_id": w.patient_id, "department_id": w.department_id,
                       "preferred_date": w.preferred_date, "status": w.status, "offered_slot_id": w.offered_slot_id}
                      for w in s.execute(stmt).scalars()]}


# ---------------- MCP tools ----------------
mcp = make_mcp("appointment-mcp")
PATIENT_OR_DESK = ("patient", "receptionist")


@mcp.tool(name="search_slots")
def _search_slots(department: str, date: str, ctx: Context, part_of_day: str = "") -> list[dict]:
    """Free appointment slots for a department (name or code, e.g. 'Dermatology') on a date (YYYY-MM-DD).
    part_of_day: '', 'morning' or 'afternoon'. Returns at most 8 slots."""
    mcp_caller(ctx, "patient", *STAFF)
    with tool_span("search_slots"), session_scope() as s:
        items = find_free_slots(s, department, date, part_of_day if part_of_day in ("morning", "afternoon") else "")
        return [{k: x[k] for k in ("slot_id", "start", "doctor_id", "doctor_name", "department_id")} for x in items[:8]]


@mcp.tool()
def book_appointment(slot_id: str, patient_id: str, confirmed: bool, ctx: Context, reason: str = "") -> dict:
    """Book a slot for a patient. Only allowed when the patient has explicitly confirmed (confirmed=true)."""
    caller = mcp_caller(ctx, *PATIENT_OR_DESK)
    if not confirmed:
        raise ValueError("Patient confirmation required before booking")
    with tool_span("book_appointment"), session_scope() as s:
        a, slot = book(s, caller, patient_id, slot_id, "agent", reason)
        return view(a, slot)


@mcp.tool()
def reschedule_appointment(appointment_id: str, new_slot_id: str, confirmed: bool, ctx: Context) -> dict:
    """Move an appointment to another free slot. Requires explicit patient confirmation."""
    caller = mcp_caller(ctx, *PATIENT_OR_DESK)
    if not confirmed:
        raise ValueError("Patient confirmation required")
    with tool_span("reschedule_appointment"), session_scope() as s:
        return view(reschedule(s, caller, appointment_id, new_slot_id))


@mcp.tool()
def cancel_appointment(appointment_id: str, confirmed: bool, ctx: Context) -> dict:
    """Cancel an appointment. Requires explicit patient confirmation."""
    caller = mcp_caller(ctx, *PATIENT_OR_DESK)
    if not confirmed:
        raise ValueError("Patient confirmation required")
    with tool_span("cancel_appointment"), session_scope() as s:
        return view(cancel(s, caller, appointment_id))


@mcp.tool()
def list_my_appointments(ctx: Context, patient_id: str = "") -> list[dict]:
    """Upcoming appointments of the signed-in patient (or of patient_id for reception staff)."""
    caller = mcp_caller(ctx, *PATIENT_OR_DESK)
    pid = caller.patient_id if caller.role == "patient" else patient_id
    with tool_span("list_my_appointments"), session_scope() as s:
        rows = s.execute(select(Appointment).where(Appointment.patient_id == pid, Appointment.status.in_(ACTIVE))
                         .order_by(Appointment.slot_start)).scalars().all()
        return [view(a) for a in rows]


app = create_app("appointment-service", str(Path(__file__).resolve().parents[1]), [router], publishes=True,
                 mcp_server=mcp, description="Booking, rescheduling, cancellation, check-in, waiting list")
