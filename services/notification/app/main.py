"""Notification service: templates, reminders 24 h and 2 h before a visit, mock SMS / email providers,
retries with backoff, delivery status, idempotent sending (one notification per event + template),
and the Azure Monitor action-group webhook receiver (alert inbox for the SRE console)."""
import os
import random
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, Integer, String, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from shcommon.app import create_app
from shcommon.audit import audit
from shcommon.auth import STAFF, Caller, require_role
from shcommon.db import Base, FailedWork, get_session, session_scope, utcnow
from shcommon.errors import AuthInvalid, NotFound
from shcommon.http import client
from shcommon.logging import log
from shcommon.privacy import mask_email, mask_phone, patient_ref
from shcommon.telemetry import inc

IST = timezone(timedelta(hours=5, minutes=30))
FAILURE_RATE = float(os.environ.get("MOCK_FAILURE_RATE", "0.1"))
MAX_ATTEMPTS = 5

TEMPLATES = {
    "welcome": "Welcome to CityCare. Your patient id is {patient_id}.",
    "appointment_confirmed": "Appointment {appointment_id} confirmed for {slot}.",
    "reminder_24h": "Reminder: your appointment {appointment_id} is tomorrow at {slot}.",
    "reminder_2h": "Reminder: your appointment {appointment_id} starts at {slot} (in about 2 hours).",
    "appointment_rescheduled": "Appointment {appointment_id} moved to {slot}.",
    "appointment_cancelled": "Appointment {appointment_id} on {slot} was cancelled.",
    "waitlist_offer": "A slot ({slot}) became available. Reply or use the portal to book it.",
    "lab_result_ready": "Lab order {order_id} has results ready for review.",
    "critical_lab_value": "CRITICAL lab value on order {order_id} ({test}). Please review and acknowledge now.",
    "stock_low": "Stock alert: {drug_id} at {level} (reorder level {reorder_level}).",
    "admitted": "Admission {admission_id} recorded, bed {bed_id}.",
    "discharged": "Discharge recorded for admission {admission_id}. Your bill and instructions will follow.",
    "invoice_generated": "Invoice {invoice_id} for INR {amount} is ready in the portal.",
    "payment_received": "Payment of INR {amount} received for invoice {invoice_id}. Thank you.",
    "discharge_instructions": "{message}",
    "bill_explanation": "{message}",
    "custom": "{message}",
}


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    source_event_id: Mapped[str] = mapped_column(String(64))
    template: Mapped[str] = mapped_column(String(32))
    recipient_type: Mapped[str] = mapped_column(String(12))  # patient | doctor | staff
    recipient_id: Mapped[str] = mapped_column(String(40), index=True)
    channel: Mapped[str] = mapped_column(String(8), default="sms")
    masked_address: Mapped[str] = mapped_column(String(80), default="")
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(12), default="scheduled")  # scheduled | sent | failed | cancelled
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(String(40), default="")
    ref: Mapped[str] = mapped_column(String(40), default="", index=True)  # e.g. appointment id
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("source_event_id", "template", "recipient_id", name="uq_notification_once"),)


class AlertEvent(Base):
    __tablename__ = "alert_inbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    alert_rule: Mapped[str] = mapped_column(String(120))
    severity: Mapped[str] = mapped_column(String(8))
    condition: Mapped[str] = mapped_column(String(16))  # Fired | Resolved
    fired_at: Mapped[str] = mapped_column(String(40))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)


def schedule(s, event_id: str, template: str, rtype: str, rid: str, params: dict, when: datetime | None = None,
             ref: str = "") -> None:
    n = Notification(id=f"N-{uuid.uuid4().hex[:8].upper()}", source_event_id=event_id, template=template,
                     recipient_type=rtype, recipient_id=rid, params=params, ref=ref,
                     scheduled_for=when or datetime.now(timezone.utc))
    try:
        with s.begin_nested():
            s.add(n)
            s.flush()
    except IntegrityError:
        log("notification.duplicate_ignored", resource=template)  # idempotent: already scheduled


def slot_utc(slot: str) -> datetime:
    return datetime.fromisoformat(slot).replace(tzinfo=IST).astimezone(timezone.utc)


def mock_send(channel: str, address: str, body: str) -> None:
    """Mock SMS / email provider: fails randomly at MOCK_FAILURE_RATE to exercise retries."""
    time.sleep(0.05)
    if random.random() < FAILURE_RATE:
        raise ConnectionError("mock provider unavailable")


def deliver(n: Notification) -> None:
    body = TEMPLATES[n.template].format(**{k: v for k, v in n.params.items()}) if n.template in TEMPLATES else ""
    address = ""
    if n.recipient_type == "patient":
        c = client("patient").get(f"/v1/patients/{n.recipient_id}/contact", service_auth=True)
        if not c.get("reminders_consent", True) and n.template.startswith("reminder"):
            n.status, n.last_error = "cancelled", "NO_CONSENT"
            return
        n.channel = c.get("preferred_channel", "sms")
        address = c["phone"] if n.channel == "sms" else c["email"]
        n.masked_address = mask_phone(address) if n.channel == "sms" else mask_email(address)
    else:
        n.channel, n.masked_address = "pager", f"{n.recipient_type}:{n.recipient_id}"
    mock_send(n.channel, address, body)


def sender_loop():
    while True:
        try:
            now = datetime.now(timezone.utc)
            with session_scope() as s:
                due = s.execute(select(Notification).where(Notification.status == "scheduled", Notification.scheduled_for <= now)
                                .order_by(Notification.scheduled_for).limit(20).with_for_update(skip_locked=True)).scalars().all()
                for n in due:
                    n.attempts += 1
                    try:
                        deliver(n)
                        if n.status == "scheduled":
                            n.status, n.sent_at = "sent", datetime.now(timezone.utc)
                            inc("sh.notifications.sent", channel=n.channel, template=n.template)
                            log("notification.sent", resource=n.template, status="sent")
                    except Exception as e:
                        n.last_error = type(e).__name__[:40]
                        if n.attempts >= MAX_ATTEMPTS:
                            n.status = "failed"
                            inc("sh.notifications.failed", template=n.template)
                            s.add(FailedWork(kind="notification", ref=n.id, error_code="DEP_UNAVAILABLE",
                                             payload={"template": n.template}))
                            log("notification.failed", 40, error_code="DEP_UNAVAILABLE", resource=n.template)
                        else:
                            n.scheduled_for = datetime.now(timezone.utc) + timedelta(seconds=5 * 2 ** n.attempts)
                            inc("sh.notifications.retried", template=n.template)
                            log("notification.retry", 30, error_code="DEP_UNAVAILABLE", resource=n.template,
                                attempt=n.attempts, next_try_s=5 * 2 ** n.attempts)
        except Exception as e:
            log("notification.loop_error", 40, reason=type(e).__name__)
        time.sleep(3)


# ---------------- event handlers ----------------
def on_registered(env):
    with session_scope() as s:
        schedule(s, env["event_id"], "welcome", "patient", env["data"]["patient_id"], {"patient_id": env["data"]["patient_id"]})


def _reminders(s, env, d):
    slot = d["slot"]
    params = {"appointment_id": d["appointment_id"], "slot": slot.replace("T", " ")}
    when = slot_utc(slot)
    now = datetime.now(timezone.utc)
    for tpl, delta in (("reminder_24h", timedelta(hours=24)), ("reminder_2h", timedelta(hours=2))):
        at = when - delta
        if at > now:
            schedule(s, env["event_id"], tpl, "patient", d["patient_id"], params, at, ref=d["appointment_id"])


def _cancel_pending(s, appointment_id: str):
    for n in s.execute(select(Notification).where(Notification.ref == appointment_id, Notification.status == "scheduled")).scalars():
        n.status = "cancelled"


def on_booked(env):
    d = env["data"]
    with session_scope() as s:
        schedule(s, env["event_id"], "appointment_confirmed", "patient", d["patient_id"],
                 {"appointment_id": d["appointment_id"], "slot": d["slot"].replace("T", " ")})
        _reminders(s, env, d)


def on_rescheduled(env):
    d = env["data"]
    with session_scope() as s:
        _cancel_pending(s, d["appointment_id"])
        schedule(s, env["event_id"], "appointment_rescheduled", "patient", d["patient_id"],
                 {"appointment_id": d["appointment_id"], "slot": d["slot"].replace("T", " ")})
        _reminders(s, env, d)


def on_cancelled(env):
    d = env["data"]
    with session_scope() as s:
        _cancel_pending(s, d["appointment_id"])
        schedule(s, env["event_id"], "appointment_cancelled", "patient", d["patient_id"],
                 {"appointment_id": d["appointment_id"], "slot": d["slot"].replace("T", " ")})
        if d.get("offered_to_patient_id"):
            schedule(s, env["event_id"], "waitlist_offer", "patient", d["offered_to_patient_id"], {"slot": d["slot"].replace("T", " ")})


def on_lab_ready(env):
    d = env["data"]
    with session_scope() as s:
        schedule(s, env["event_id"], "lab_result_ready", "doctor", d.get("doctor_id") or "on-call", {"order_id": d["order_id"]})


def on_critical(env):
    d = env["data"]
    with session_scope() as s:
        schedule(s, env["event_id"], "critical_lab_value", "doctor", d.get("doctor_id") or "on-call",
                 {"order_id": d["order_id"], "test": d["test"]})


def on_stock(env):
    d = env["data"]
    with session_scope() as s:
        schedule(s, env["event_id"], "stock_low", "staff", "pharmacy", d)


def on_admitted(env):
    d = env["data"]
    with session_scope() as s:
        schedule(s, env["event_id"], "admitted", "patient", d["patient_id"], {"admission_id": d["admission_id"], "bed_id": d["bed_id"]})


def on_discharged(env):
    d = env["data"]
    if d.get("cancelled"):
        return
    with session_scope() as s:
        schedule(s, env["event_id"], "discharged", "patient", d["patient_id"], {"admission_id": d["admission_id"]})


def on_invoice(env):
    d = env["data"]
    with session_scope() as s:
        schedule(s, env["event_id"], "invoice_generated", "patient", d["patient_id"], {"invoice_id": d["invoice_id"], "amount": d["amount"]})


def on_payment(env):
    d = env["data"]
    with session_scope() as s:
        schedule(s, env["event_id"], "payment_received", "patient", d["patient_id"], {"invoice_id": d["invoice_id"], "amount": d["amount"]})


# ---------------- REST ----------------
router = APIRouter(prefix="/v1", tags=["notifications"])


def n_view(n: Notification) -> dict:
    return {"id": n.id, "template": n.template, "recipient_type": n.recipient_type, "recipient_id": n.recipient_id,
            "channel": n.channel, "masked_address": n.masked_address, "status": n.status, "attempts": n.attempts,
            "scheduled_for": n.scheduled_for.isoformat(), "sent_at": n.sent_at.isoformat() if n.sent_at else None,
            "last_error": n.last_error, "text": TEMPLATES.get(n.template, "").format(**n.params) if n.params is not None else ""}


class NotifyIn(BaseModel):
    patient_id: str
    template: str = Field(default="custom", pattern="^(custom|discharge_instructions|bill_explanation)$")
    message: str = Field(min_length=3, max_length=1000)
    ref: str = ""


@router.post("/notifications", status_code=201)
def create(body: NotifyIn, request: Request, caller: Caller = Depends(require_role("doctor", "nurse", "billing_officer", "receptionist", "service")),
           s=Depends(get_session, scope="function")):
    eid = f"manual-{uuid.uuid4().hex}"
    schedule(s, eid, body.template, "patient", body.patient_id, {"message": body.message}, ref=body.ref)
    audit(s, caller, "create", "notification", body.template, body.patient_id, purpose="patient-communication", request=request)
    n = s.execute(select(Notification).where(Notification.source_event_id == eid)).scalar_one()
    return n_view(n)


class StaffNotifyIn(BaseModel):
    recipient_type: str = Field(default="doctor", pattern="^(doctor|staff)$")
    recipient_id: str = Field(min_length=1, max_length=40)
    template: str = Field(pattern="^(critical_lab_value|lab_result_ready|custom|stock_low)$")
    params: dict = {}
    source_event_id: str = Field(default="", max_length=64)


@router.post("/notifications/staff", status_code=201)
def notify_staff(body: StaffNotifyIn, caller: Caller = Depends(require_role("service", "doctor", "nurse")), s=Depends(get_session, scope="function")):
    """Page a doctor or staff queue (used by agents, e.g. critical lab value). Idempotent per source event + template."""
    eid = body.source_event_id or f"staff-{uuid.uuid4().hex}"
    schedule(s, eid, body.template, body.recipient_type, body.recipient_id, body.params)
    n = s.execute(select(Notification).where(Notification.source_event_id == eid, Notification.template == body.template,
                                             Notification.recipient_id == body.recipient_id)).scalar_one()
    return n_view(n)


@router.get("/notifications")
def list_notifications(recipient_id: str = "", status: str = "", limit: int = Query(50, le=200),
                       caller: Caller = Depends(require_role("patient", "doctor", *STAFF, "sre")), s=Depends(get_session, scope="function")):
    if caller.role == "patient":
        recipient_id = caller.patient_id
    stmt = select(Notification).order_by(Notification.created_at.desc()).limit(limit)
    if recipient_id:
        stmt = stmt.where(Notification.recipient_id == recipient_id)
    if status:
        stmt = stmt.where(Notification.status.in_(status.split(",")))
    rows = [n_view(n) for n in s.execute(stmt).scalars()]
    if caller.role == "sre":  # no patient content for SRE
        rows = [{k: v for k, v in r.items() if k in ("id", "template", "channel", "status", "attempts", "last_error", "scheduled_for")} for r in rows]
    return {"items": rows}


@router.get("/notifications/{notification_id}")
def get_notification(notification_id: str, caller: Caller = Depends(require_role("patient", *STAFF)), s=Depends(get_session, scope="function")):
    n = s.get(Notification, notification_id)
    if not n or (caller.role == "patient" and n.recipient_id != caller.patient_id):
        raise NotFound("Notification not found")
    return n_view(n)


@router.post("/notifications/{notification_id}/redrive")
def redrive(notification_id: str, caller: Caller = Depends(require_role("administrator", "sre")), s=Depends(get_session, scope="function")):
    n = s.get(Notification, notification_id)
    if not n:
        raise NotFound("Notification not found")
    n.status, n.attempts, n.scheduled_for = "scheduled", 0, datetime.now(timezone.utc)
    return n_view(n)


@router.post("/alerts/webhook", include_in_schema=False)
async def alert_webhook(request: Request, token: str = ""):
    """Azure Monitor action group webhook (common alert schema). Protected by a shared token from Key Vault."""
    if not token or token != os.environ.get("ALERT_WEBHOOK_TOKEN", "\x00"):
        raise AuthInvalid("Bad webhook token")
    body = await request.json()
    ess = body.get("data", {}).get("essentials", {})
    with session_scope() as s:
        s.add(AlertEvent(alert_rule=ess.get("alertRule", "unknown")[:120], severity=ess.get("severity", "")[:8],
                         condition=ess.get("monitorCondition", "")[:16], fired_at=ess.get("firedDateTime", "")[:40],
                         payload={"essentials": ess}))
    log("alert.received", 30, resource=ess.get("alertRule"), status=ess.get("monitorCondition"))
    return {"status": "received"}


@router.get("/alerts")
def alert_inbox(caller: Caller = Depends(require_role("sre", "administrator")), s=Depends(get_session, scope="function")):
    return {"items": [{"id": a.id, "alert_rule": a.alert_rule, "severity": a.severity, "condition": a.condition,
                       "fired_at": a.fired_at, "received_at": a.received_at.isoformat()}
                      for a in s.execute(select(AlertEvent).order_by(AlertEvent.id.desc()).limit(100)).scalars()]}


def startup():
    threading.Thread(target=sender_loop, daemon=True, name="sender").start()


app = create_app("notification-service", str(Path(__file__).resolve().parents[1]), [router], on_startup=startup,
                 consumers={"PatientRegistered": on_registered, "AppointmentBooked": on_booked,
                            "AppointmentRescheduled": on_rescheduled, "AppointmentCancelled": on_cancelled,
                            "LabResultReady": on_lab_ready, "CriticalLabValueDetected": on_critical,
                            "StockBelowReorderLevel": on_stock, "PatientAdmitted": on_admitted,
                            "PatientDischarged": on_discharged, "InvoiceGenerated": on_invoice,
                            "PaymentReceived": on_payment},
                 description="Templates, reminders, mock SMS/email, delivery status, alert webhook")
