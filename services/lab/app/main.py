"""Lab service: consumes LabOrdered, records results against reference ranges, flags abnormal values
and raises CriticalLabValueDetected at once. Tracks critical-alert acknowledgement (late after the target)
and doctor-released patient explanations."""
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field
from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, func, select
from sqlalchemy.orm import Mapped, mapped_column

from shcommon.app import create_app
from shcommon.audit import audit
from shcommon.auth import Caller, require_patient_scope, require_role
from shcommon.db import Base, get_session, session_scope, utcnow
from shcommon.errors import NotFound, ValidationFailed
from shcommon.events import add_event
from shcommon.logging import log
from shcommon.mcp import make_mcp, mcp_caller, tool_span
from shcommon.privacy import patient_ref
from shcommon.synthetic import LAB_TESTS
from shcommon.telemetry import inc, observe

ACK_TARGET_MIN = int(os.environ.get("CRITICAL_ACK_TARGET_MIN", "5"))


class RefRange(Base):
    __tablename__ = "reference_ranges"
    code: Mapped[str] = mapped_column(String(10), primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    test_group: Mapped[str] = mapped_column(String(20))
    unit: Mapped[str] = mapped_column(String(16))
    low: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    critical_low: Mapped[float] = mapped_column(Float)
    critical_high: Mapped[float] = mapped_column(Float)
    price: Mapped[int] = mapped_column(Integer)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    encounter_id: Mapped[str] = mapped_column(String(16))
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    doctor_id: Mapped[str] = mapped_column(String(40))
    tests: Mapped[list] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="ordered")  # ordered | collected | resulted
    ordered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resulted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Result(Base):
    __tablename__ = "results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(16), index=True)
    code: Mapped[str] = mapped_column(String(10))
    value: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(16))
    flag: Mapped[str] = mapped_column(String(16))  # normal | low | high | critical_low | critical_high
    entered_by: Mapped[str] = mapped_column(String(40))
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CriticalAlert(Base):
    __tablename__ = "critical_alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(16), index=True)
    patient_id: Mapped[str] = mapped_column(String(16))
    doctor_id: Mapped[str] = mapped_column(String(40))
    code: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(16), default="raised")  # raised | sent | acknowledged | late
    raised_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    late_flagged: Mapped[bool] = mapped_column(Boolean, default=False)


class Explanation(Base):
    __tablename__ = "explanations"
    order_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="draft")  # draft | released | rejected
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=True)
    released_by: Mapped[str] = mapped_column(String(40), default="")
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def seed():
    with session_scope() as s:
        if s.execute(select(func.count()).select_from(RefRange)).scalar_one():
            return
        for c, n, g, u, lo, hi, cl, ch, pr in LAB_TESTS:
            s.add(RefRange(code=c, name=n, test_group=g, unit=u, low=lo, high=hi, critical_low=cl, critical_high=ch, price=pr))


def classify(r: RefRange, v: float) -> str:
    if r.critical_low >= 0 and v <= r.critical_low:
        return "critical_low"
    if v >= r.critical_high:
        return "critical_high"
    if v < r.low:
        return "low"
    if v > r.high:
        return "high"
    return "normal"


def order_view(s, o: Order, include_values: bool = True) -> dict:
    out = {"id": o.id, "encounter_id": o.encounter_id, "patient_id": o.patient_id, "doctor_id": o.doctor_id,
           "tests": o.tests, "status": o.status, "ordered_at": o.ordered_at.isoformat(),
           "resulted_at": o.resulted_at.isoformat() if o.resulted_at else None}
    if include_values:
        refs = {r.code: r for r in s.execute(select(RefRange)).scalars()}
        out["results"] = [{"code": r.code, "name": refs[r.code].name, "value": r.value, "unit": r.unit, "flag": r.flag,
                           "range": f"{refs[r.code].low}-{refs[r.code].high}"}
                          for r in s.execute(select(Result).where(Result.order_id == o.id)).scalars()]
    ex = s.get(Explanation, o.id)
    out["explanation"] = {"status": ex.status, "content": ex.content, "ai_generated": ex.ai_generated} if ex else None
    return out


router = APIRouter(prefix="/v1/lab", tags=["lab"])
LAB_READERS = ("lab_technician", "doctor", "nurse", "service")


@router.get("/reference-ranges")
def ranges(caller: Caller = Depends(require_role(*LAB_READERS, "pharmacist")), s=Depends(get_session, scope="function")):
    return {"items": [{"code": r.code, "name": r.name, "group": r.test_group, "unit": r.unit, "low": r.low, "high": r.high,
                       "critical_low": r.critical_low, "critical_high": r.critical_high, "price": r.price}
                      for r in s.execute(select(RefRange)).scalars()]}


@router.get("/orders")
def orders(status: str = "", patient_id: str = "", caller: Caller = Depends(require_role(*LAB_READERS)), s=Depends(get_session, scope="function")):
    stmt = select(Order).order_by(Order.ordered_at.desc()).limit(100)
    if status:
        stmt = stmt.where(Order.status.in_(status.split(",")))
    if patient_id:
        stmt = stmt.where(Order.patient_id == patient_id)
    return {"items": [order_view(s, o, include_values=caller.role != "lab_technician" or True) for o in s.execute(stmt).scalars()]}


@router.get("/orders/{order_id}")
def get_order(order_id: str, request: Request, caller: Caller = Depends(require_role(*LAB_READERS)), s=Depends(get_session, scope="function")):
    o = s.get(Order, order_id)
    if not o:
        raise NotFound("Order not found")
    audit(s, caller, "read", "lab_result", o.id, o.patient_id, request=request)
    return order_view(s, o)


@router.post("/orders/{order_id}/collect")
def collect(order_id: str, caller: Caller = Depends(require_role("lab_technician", "nurse")), s=Depends(get_session, scope="function")):
    o = s.get(Order, order_id)
    if not o:
        raise NotFound("Order not found")
    o.status, o.collected_at = "collected", datetime.now(timezone.utc)
    return order_view(s, o, False)


class ResultItem(BaseModel):
    code: str
    value: float = Field(ge=-1000, le=100000)


class ResultsIn(BaseModel):
    results: list[ResultItem] = Field(min_length=1, max_length=20)


@router.post("/orders/{order_id}/results")
def enter_results(order_id: str, body: ResultsIn, request: Request, caller: Caller = Depends(require_role("lab_technician")),
                  s=Depends(get_session, scope="function")):
    o = s.get(Order, order_id, with_for_update=True)
    if not o:
        raise NotFound("Order not found")
    if o.status == "resulted":
        raise ValidationFailed("Results already entered")
    refs = {r.code: r for r in s.execute(select(RefRange)).scalars()}
    abnormal, criticals = False, []
    for item in body.results:
        r = refs.get(item.code)
        if not r or item.code not in o.tests:
            raise ValidationFailed(f"Test {item.code} is not part of this order")
        flag = classify(r, item.value)
        abnormal |= flag != "normal"
        s.add(Result(order_id=o.id, code=item.code, value=item.value, unit=r.unit, flag=flag, entered_by=caller.sub))
        if flag.startswith("critical"):
            criticals.append((item.code, flag))
    o.status, o.resulted_at = "resulted", datetime.now(timezone.utc)
    groups = {refs[i.code].test_group for i in body.results}
    for g in groups:
        observe("sh.lab.turnaround_ms", (o.resulted_at - o.ordered_at).total_seconds() * 1000, test_group=g)
    price = sum(refs[i.code].price for i in body.results)
    add_event(s, "LabResultReady", {"order_id": o.id, "encounter_id": o.encounter_id, "patient_id": o.patient_id,
                                    "doctor_id": o.doctor_id, "result_ref": f"lab:{o.id}", "abnormal": abnormal,
                                    "critical": bool(criticals), "tests": [i.code for i in body.results],
                                    "amount": price}, patient_id=o.patient_id)
    for code, flag in criticals:
        s.add(CriticalAlert(order_id=o.id, patient_id=o.patient_id, doctor_id=o.doctor_id, code=code))
        add_event(s, "CriticalLabValueDetected", {"order_id": o.id, "patient_id": o.patient_id, "doctor_id": o.doctor_id,
                                                  "test": code, "direction": flag, "value_ref": f"lab:{o.id}:{code}"},
                  patient_id=o.patient_id)
        log("lab.critical_detected", 30, patient_ref=patient_ref(o.patient_id), test_group=refs[code].test_group)
    audit(s, caller, "create", "lab_result", o.id, o.patient_id, request=request)
    return order_view(s, o)


@router.get("/critical-alerts")
def critical_alerts(status: str = "", caller: Caller = Depends(require_role("doctor", "lab_technician", "nurse", "administrator", "service")),
                    s=Depends(get_session, scope="function")):
    stmt = select(CriticalAlert).order_by(CriticalAlert.raised_at.desc()).limit(100)
    if status:
        stmt = stmt.where(CriticalAlert.status.in_(status.split(",")))
    return {"items": [{"id": a.id, "order_id": a.order_id, "patient_id": a.patient_id, "doctor_id": a.doctor_id,
                       "test": a.code, "status": a.status, "raised_at": a.raised_at.isoformat(),
                       "sent_at": a.sent_at.isoformat() if a.sent_at else None,
                       "acknowledged_at": a.acknowledged_at.isoformat() if a.acknowledged_at else None,
                       "ack_seconds": (a.acknowledged_at - a.raised_at).total_seconds() if a.acknowledged_at else None}
                      for a in s.execute(stmt).scalars()]}


@router.post("/critical-alerts/{alert_id}/sent")
def mark_sent(alert_id: int, caller: Caller = Depends(require_role("service")), s=Depends(get_session, scope="function")):
    a = s.get(CriticalAlert, alert_id)
    if not a:
        raise NotFound("Alert not found")
    if a.status == "raised":
        a.status, a.sent_at = "sent", datetime.now(timezone.utc)
        inc("sh.lab.critical_alerts", status="sent")
        observe("sh.lab.critical_delivery_ms", (a.sent_at - a.raised_at).total_seconds() * 1000)
    return {"id": a.id, "status": a.status}


@router.post("/critical-alerts/{alert_id}/ack")
def acknowledge(alert_id: int, request: Request, caller: Caller = Depends(require_role("doctor")), s=Depends(get_session, scope="function")):
    a = s.get(CriticalAlert, alert_id)
    if not a:
        raise NotFound("Alert not found")
    if a.status in ("raised", "sent", "late"):
        now = datetime.now(timezone.utc)
        within = (now - a.raised_at) <= timedelta(minutes=ACK_TARGET_MIN)
        a.status, a.acknowledged_at = "acknowledged", now
        inc("sh.lab.critical_alerts", status="acknowledged")
        observe("sh.lab.critical_ack_ms", (now - a.raised_at).total_seconds() * 1000)
        log("lab.critical_acknowledged", patient_ref=patient_ref(a.patient_id), status=200,
            outcome="within_target" if within else "late")
        audit(s, caller, "acknowledge", "critical_alert", str(a.id), a.patient_id, request=request)
    return {"id": a.id, "status": a.status}


class ExplanationIn(BaseModel):
    content: str = Field(min_length=10, max_length=4000)


@router.post("/orders/{order_id}/explanation")
def draft_explanation(order_id: str, body: ExplanationIn, caller: Caller = Depends(require_role("service", "doctor")),
                      s=Depends(get_session, scope="function")):
    o = s.get(Order, order_id)
    if not o:
        raise NotFound("Order not found")
    ex = s.get(Explanation, order_id) or Explanation(order_id=order_id, patient_id=o.patient_id, content="")
    ex.content, ex.status, ex.ai_generated = body.content, "draft", True
    s.add(ex)
    audit(s, caller, "create", "explanation_draft", order_id, o.patient_id, purpose="ai-draft")
    return {"order_id": order_id, "status": "draft"}


class ReleaseIn(BaseModel):
    content: str = Field(min_length=10, max_length=4000)
    release: bool = True


@router.post("/orders/{order_id}/explanation/decision")
def release_explanation(order_id: str, body: ReleaseIn, request: Request, caller: Caller = Depends(require_role("doctor")),
                        s=Depends(get_session, scope="function")):
    ex = s.get(Explanation, order_id)
    if not ex:
        raise NotFound("No draft explanation")
    ex.content = body.content
    ex.status = "released" if body.release else "rejected"
    ex.released_by, ex.released_at = caller.sub, datetime.now(timezone.utc)
    audit(s, caller, "release" if body.release else "reject", "explanation", order_id, ex.patient_id, request=request)
    return {"order_id": order_id, "status": ex.status}


@router.get("/patients/{patient_id}/results")
def patient_results(patient_id: str, request: Request,
                    caller: Caller = Depends(require_role("patient", "doctor", "nurse")), s=Depends(get_session, scope="function")):
    """Patients see only results whose explanation a doctor has released."""
    require_patient_scope(request, caller, patient_id)
    out = []
    for o in s.execute(select(Order).where(Order.patient_id == patient_id).order_by(Order.ordered_at.desc())).scalars():
        ex = s.get(Explanation, o.id)
        if caller.role == "patient" and (not ex or ex.status != "released"):
            out.append({"id": o.id, "tests": o.tests, "status": "pending-doctor-review" if o.status == "resulted" else o.status})
            continue
        out.append(order_view(s, o))
    audit(s, caller, "read", "lab_results", patient_id, patient_id, request=request)
    return {"items": out}


# ---------------- events + late-alert watchdog ----------------
def on_lab_ordered(env):
    d = env["data"]
    with session_scope() as s:
        if not s.get(Order, d["order_id"]):
            s.add(Order(id=d["order_id"], encounter_id=d["encounter_id"], patient_id=d["patient_id"],
                        doctor_id=d.get("doctor_id", ""), tests=d["tests"]))


def watchdog():
    """Critical alerts not acknowledged within the target are marked late (alert rule: Critical lab alert late)."""
    def loop():
        while True:
            try:
                cutoff = datetime.now(timezone.utc) - timedelta(minutes=ACK_TARGET_MIN)
                with session_scope() as s:
                    for a in s.execute(select(CriticalAlert).where(CriticalAlert.status.in_(("raised", "sent")),
                                                                   CriticalAlert.raised_at < cutoff,
                                                                   CriticalAlert.late_flagged.is_(False))).scalars():
                        a.status, a.late_flagged = "late", True
                        inc("sh.lab.critical_alerts", status="late")
                        log("lab.critical_alert_late", 40, error_code="CRITICAL_ACK_LATE",
                            patient_ref=patient_ref(a.patient_id), status="late")
            except Exception:
                pass
            time.sleep(30)

    threading.Thread(target=loop, daemon=True).start()


def startup():
    seed()
    watchdog()


# ---------------- MCP tools ----------------
mcp = make_mcp("lab-mcp")


@mcp.tool()
def get_result(order_id: str, ctx: Context) -> dict:
    """Lab order with results, flags and reference ranges."""
    caller = mcp_caller(ctx, "doctor", "nurse", "service")
    with tool_span("get_result"), session_scope() as s:
        o = s.get(Order, order_id)
        if not o:
            return {"error": "not found"}
        audit(s, caller, "read", "lab_result", o.id, o.patient_id, purpose="agent-tool")
        return order_view(s, o)


@mcp.tool()
def get_results_for_patient(patient_id: str, ctx: Context) -> list[dict]:
    """All lab orders and results of a patient (clinical staff)."""
    caller = mcp_caller(ctx, "doctor", "nurse")
    with tool_span("get_results"), session_scope() as s:
        audit(s, caller, "read", "lab_results", patient_id, patient_id, purpose="agent-tool")
        return [order_view(s, o) for o in s.execute(select(Order).where(Order.patient_id == patient_id)).scalars()]


@mcp.tool()
def get_reference_range(code: str, ctx: Context) -> dict:
    """Reference and critical range for a lab test code (HB, WBC, PLT, GLU, K, NA, CREAT, TROP, CRP)."""
    mcp_caller(ctx)
    with tool_span("get_reference_range"), session_scope() as s:
        r = s.get(RefRange, code.upper())
        return {"error": "unknown test"} if not r else {
            "code": r.code, "name": r.name, "unit": r.unit, "low": r.low, "high": r.high,
            "critical_low": r.critical_low, "critical_high": r.critical_high}


@mcp.tool()
def save_explanation_draft(order_id: str, content: str, ctx: Context) -> dict:
    """Store a patient-friendly explanation as a DRAFT; a doctor must release it before the patient sees it."""
    caller = mcp_caller(ctx, "service", "doctor")
    with tool_span("save_explanation_draft"), session_scope() as s:
        return draft_explanation(order_id, ExplanationIn(content=content), caller, s)


app = create_app("lab-service", str(Path(__file__).resolve().parents[1]), [router], publishes=True, on_startup=startup,
                 consumers={"LabOrdered": on_lab_ordered}, mcp_server=mcp,
                 description="Lab orders, results, reference ranges, critical values")
