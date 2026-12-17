"""Doctor and Staff service: departments, doctors, weekly schedule and availability slots.
Consumes appointment events to keep its slot view in step (eventual consistency; the Appointment
service enforces no double booking with a unique index)."""
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import Integer, String, func, select
from sqlalchemy.orm import Mapped, mapped_column

from shcommon.app import create_app
from shcommon.audit import audit
from shcommon.auth import ROLES, Caller, require_role
from shcommon.db import Base, get_session, session_scope
from shcommon.errors import NotFound, ValidationFailed
from shcommon.synthetic import DEPARTMENTS, DOCTORS


class Department(Base):
    __tablename__ = "departments"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    consultation_fee: Mapped[int] = mapped_column(Integer)


class Doctor(Base):
    __tablename__ = "doctors"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    department_id: Mapped[str] = mapped_column(String(16), index=True)
    specialty: Mapped[str] = mapped_column(String(60))
    room: Mapped[str] = mapped_column(String(16))


class Slot(Base):
    __tablename__ = "slots"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    doctor_id: Mapped[str] = mapped_column(String(16), index=True)
    department_id: Mapped[str] = mapped_column(String(16), index=True)
    start: Mapped[str] = mapped_column(String(16), index=True)  # hospital local time, YYYY-MM-DDTHH:MM
    minutes: Mapped[int] = mapped_column(Integer, default=30)
    status: Mapped[str] = mapped_column(String(12), default="free")  # free | booked | blocked


WEEKLY = {"morning": ["09:00", "09:30", "10:00", "10:30", "11:00", "11:30"],
          "afternoon": ["14:00", "14:30", "15:00", "15:30", "16:00"]}


def _generate(s, doctor_id: str, dept: str, start: date, days: int) -> int:
    n = 0
    for d in range(days):
        day = start + timedelta(days=d)
        if day.weekday() == 6:  # Sunday OPD closed
            continue
        for t in WEEKLY["morning"] + WEEKLY["afternoon"]:
            sid = f"S-{doctor_id}-{day.strftime('%Y%m%d')}{t.replace(':', '')}"
            if not s.get(Slot, sid):
                s.add(Slot(id=sid, doctor_id=doctor_id, department_id=dept, start=f"{day.isoformat()}T{t}"))
                n += 1
    return n


def seed():
    with session_scope() as s:
        if not s.execute(select(func.count()).select_from(Department)).scalar_one():
            for code, name, fee in DEPARTMENTS:
                s.add(Department(id=code, name=name, consultation_fee=fee))
            for d in DOCTORS:
                s.add(Doctor(**d))
            s.flush()
        for d in DOCTORS:
            _generate(s, d["id"], d["department_id"], date.today(), 14)


def slot_view(sl: Slot, doc: Doctor | None = None) -> dict:
    out = {"slot_id": sl.id, "doctor_id": sl.doctor_id, "department_id": sl.department_id, "start": sl.start,
           "minutes": sl.minutes, "status": sl.status}
    if doc:
        out["doctor_name"], out["room"] = doc.name, doc.room
    return out


router = APIRouter(prefix="/v1", tags=["doctors"])
ANY = Depends(require_role(*ROLES))


def resolve_department(s, dep: str) -> Department | None:
    dep_l = dep.lower().strip()
    for d in s.execute(select(Department)).scalars():
        if dep_l in (d.id.lower(), d.name.lower()) or d.name.lower().startswith(dep_l):
            return d
    return None


@router.get("/departments")
def departments(caller: Caller = ANY, s=Depends(get_session, scope="function")):
    return {"items": [{"id": d.id, "name": d.name, "consultation_fee": d.consultation_fee}
                      for d in s.execute(select(Department).order_by(Department.name)).scalars()]}


@router.get("/departments/{dep}")
def department(dep: str, caller: Caller = ANY, s=Depends(get_session, scope="function")):
    d = resolve_department(s, dep)
    if not d:
        raise NotFound("Department not found")
    return {"id": d.id, "name": d.name, "consultation_fee": d.consultation_fee}


@router.get("/doctors")
def doctors(department: str = "", caller: Caller = ANY, s=Depends(get_session, scope="function")):
    stmt = select(Doctor).order_by(Doctor.id)
    if department:
        d = resolve_department(s, department)
        stmt = stmt.where(Doctor.department_id == (d.id if d else "-"))
    return {"items": [{"id": d.id, "name": d.name, "department_id": d.department_id, "specialty": d.specialty,
                       "room": d.room} for d in s.execute(stmt).scalars()]}


@router.get("/doctors/{doctor_id}")
def doctor(doctor_id: str, caller: Caller = ANY, s=Depends(get_session, scope="function")):
    d = s.get(Doctor, doctor_id)
    if not d:
        raise NotFound("Doctor not found")
    dep = s.get(Department, d.department_id)
    return {"id": d.id, "name": d.name, "department_id": d.department_id, "specialty": d.specialty, "room": d.room,
            "consultation_fee": dep.consultation_fee if dep else 0}


@router.get("/doctors/{doctor_id}/slots")
def doctor_slots(doctor_id: str, on: date = Query(alias="date"), caller: Caller = ANY, s=Depends(get_session, scope="function")):
    rows = s.execute(select(Slot).where(Slot.doctor_id == doctor_id, Slot.start.like(f"{on.isoformat()}%"))
                     .order_by(Slot.start)).scalars()
    return {"items": [slot_view(x) for x in rows]}


@router.get("/slots")
def search_slots(department: str = "", on: date = Query(alias="date"), part: str = Query("", pattern="^(|morning|afternoon)$"),
                 doctor_id: str = "", status: str = "free", limit: int = Query(50, le=200), caller: Caller = ANY,
                 s=Depends(get_session, scope="function")):
    stmt = select(Slot).where(Slot.start.like(f"{on.isoformat()}%"))
    if department:
        d = resolve_department(s, department)
        if not d:
            raise NotFound(f"Unknown department '{department}'")
        stmt = stmt.where(Slot.department_id == d.id)
    if doctor_id:
        stmt = stmt.where(Slot.doctor_id == doctor_id)
    if status:
        stmt = stmt.where(Slot.status == status)
    rows = s.execute(stmt.order_by(Slot.start).limit(limit)).scalars().all()
    if part:
        rows = [r for r in rows if r.start[11:16] in WEEKLY[part]]
    docs = {d.id: d for d in s.execute(select(Doctor)).scalars()}
    return {"items": [slot_view(r, docs.get(r.doctor_id)) for r in rows]}


@router.get("/slots/{slot_id}")
def get_slot(slot_id: str, caller: Caller = ANY, s=Depends(get_session, scope="function")):
    sl = s.get(Slot, slot_id)
    if not sl:
        raise NotFound("Slot not found")
    return slot_view(sl, s.get(Doctor, sl.doctor_id))


class GenerateIn(BaseModel):
    doctor_id: str
    start: date
    days: int = Field(7, ge=1, le=31)


@router.post("/slots", status_code=201)
def create_slots(body: GenerateIn, request: Request, caller: Caller = Depends(require_role("administrator", "receptionist")),
                 s=Depends(get_session, scope="function")):
    d = s.get(Doctor, body.doctor_id)
    if not d:
        raise NotFound("Doctor not found")
    n = _generate(s, d.id, d.department_id, body.start, body.days)
    audit(s, caller, "create", "slots", d.id, purpose="schedule", request=request)
    return {"created": n}


class BlockIn(BaseModel):
    blocked: bool = True


@router.put("/slots/{slot_id}/block")
def block_slot(slot_id: str, body: BlockIn, request: Request,
               caller: Caller = Depends(require_role("administrator", "receptionist")), s=Depends(get_session, scope="function")):
    sl = s.get(Slot, slot_id)
    if not sl:
        raise NotFound("Slot not found")
    if sl.status == "booked" and body.blocked:
        raise ValidationFailed("Slot is booked; reschedule the appointment first")
    sl.status = "blocked" if body.blocked else "free"
    audit(s, caller, "update", "slot", slot_id, purpose="schedule", request=request)
    return slot_view(sl)


# ---------------- events ----------------
def _set(slot_id: str | None, status: str):
    if not slot_id:
        return
    with session_scope() as s:
        sl = s.get(Slot, slot_id)
        if sl and sl.status != "blocked":
            sl.status = status


def on_booked(env):
    _set(env["data"].get("slot_id"), "booked")


def on_cancelled(env):
    _set(env["data"].get("slot_id"), "free")


def on_rescheduled(env):
    _set(env["data"].get("old_slot_id"), "free")
    _set(env["data"].get("slot_id"), "booked")


app = create_app("doctor-staff-service", str(Path(__file__).resolve().parents[1]), [router], on_startup=seed,
                 consumers={"AppointmentBooked": on_booked, "AppointmentCancelled": on_cancelled,
                            "AppointmentRescheduled": on_rescheduled},
                 description="Departments, doctors, schedules and availability slots")
