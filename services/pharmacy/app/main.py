"""Pharmacy and Inventory service: verification queue (from PrescriptionIssued), AI safety review
attachment, pharmacist approve / override-with-reason / reject, dispensing with stock control,
MedicationDispensed and StockBelowReorderLevel events."""
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, Float, Integer, String, func, select
from sqlalchemy.orm import Mapped, mapped_column

from shcommon.app import create_app
from shcommon.audit import audit
from shcommon.auth import Caller, require_role
from shcommon.db import Base, get_session, session_scope, utcnow
from shcommon.errors import NotFound, ValidationFailed
from shcommon.events import add_event
from shcommon.logging import log
from shcommon.mcp import make_mcp, mcp_caller, tool_span
from shcommon.synthetic import DRUGS, INTERACTIONS
from shcommon.telemetry import gauge, inc


class Drug(Base):
    __tablename__ = "drugs"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    category: Mapped[str] = mapped_column(String(30))
    allergen_class: Mapped[str] = mapped_column(String(20), default="")
    unit_price: Mapped[float] = mapped_column(Float)
    stock: Mapped[int] = mapped_column(Integer)
    reorder_level: Mapped[int] = mapped_column(Integer)
    max_daily_mg: Mapped[float] = mapped_column(Float)
    unit_mg: Mapped[float] = mapped_column(Float)


class Interaction(Base):
    __tablename__ = "interactions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    drug_a: Mapped[str] = mapped_column(String(16))
    drug_b: Mapped[str] = mapped_column(String(16))
    severity: Mapped[str] = mapped_column(String(10))
    description: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(20))


class QueueItem(Base):
    __tablename__ = "rx_queue"
    prescription_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    encounter_id: Mapped[str] = mapped_column(String(16))
    items: Mapped[list] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | verified | rejected | dispensed
    safety_review: Mapped[dict] = mapped_column(JSON, default=dict)
    decision: Mapped[str] = mapped_column(String(16), default="")  # approved | overridden | rejected
    decision_reason: Mapped[str] = mapped_column(String(300), default="")
    decided_by: Mapped[str] = mapped_column(String(40), default="")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    dispensed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Dispense(Base):
    __tablename__ = "dispenses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prescription_id: Mapped[str] = mapped_column(String(16), index=True)
    drug_id: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[int] = mapped_column(Integer)
    amount: Mapped[float] = mapped_column(Float)
    dispensed_by: Mapped[str] = mapped_column(String(40))
    dispensed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def seed():
    with session_scope() as s:
        if s.execute(select(func.count()).select_from(Drug)).scalar_one():
            return
        for d in DRUGS:
            s.add(Drug(id=d[0], name=d[1], category=d[2], allergen_class=d[3], unit_price=d[4], stock=d[5],
                       reorder_level=d[6], max_daily_mg=d[7], unit_mg=d[8]))
        for a, b, sev, desc, src in INTERACTIONS:
            s.add(Interaction(drug_a=a, drug_b=b, severity=sev, description=desc, source=src))


def drug_view(d: Drug) -> dict:
    return {"id": d.id, "name": d.name, "category": d.category, "allergen_class": d.allergen_class,
            "unit_price": d.unit_price, "stock": d.stock, "reorder_level": d.reorder_level,
            "low_stock": d.stock <= d.reorder_level, "max_daily_mg": d.max_daily_mg}


def q_view(q: QueueItem) -> dict:
    return {"prescription_id": q.prescription_id, "patient_id": q.patient_id, "encounter_id": q.encounter_id,
            "items": q.items, "status": q.status, "safety_review": q.safety_review, "decision": q.decision,
            "decision_reason": q.decision_reason, "decided_by": q.decided_by, "received_at": q.received_at.isoformat(),
            "dispensed_at": q.dispensed_at.isoformat() if q.dispensed_at else None}


router = APIRouter(prefix="/v1", tags=["pharmacy"])


@router.get("/pharmacy/drugs")
def drugs(caller: Caller = Depends(require_role("doctor", "pharmacist", "administrator", "service")), s=Depends(get_session, scope="function")):
    return {"items": [drug_view(d) for d in s.execute(select(Drug).order_by(Drug.name)).scalars()]}


@router.get("/stock")
def stock(caller: Caller = Depends(require_role("pharmacist", "administrator", "service")), s=Depends(get_session, scope="function")):
    items = [drug_view(d) for d in s.execute(select(Drug).order_by(Drug.name)).scalars()]
    return {"items": items, "low_stock": [i for i in items if i["low_stock"]],
            "source": "pharmacy-service GET /v1/stock"}


@router.get("/pharmacy/queue")
def queue(status: str = "pending,verified", caller: Caller = Depends(require_role("pharmacist")), s=Depends(get_session, scope="function")):
    rows = s.execute(select(QueueItem).where(QueueItem.status.in_(status.split(",")))
                     .order_by(QueueItem.received_at.desc()).limit(100)).scalars()
    return {"items": [q_view(q) for q in rows]}


@router.get("/pharmacy/prescriptions/{prescription_id}")
def get_item(prescription_id: str, request: Request, caller: Caller = Depends(require_role("pharmacist", "service")),
             s=Depends(get_session, scope="function")):
    q = s.get(QueueItem, prescription_id)
    if not q:
        raise NotFound("Prescription not in pharmacy queue")
    audit(s, caller, "read", "prescription", q.prescription_id, q.patient_id, request=request)
    return q_view(q)


class SafetyIn(BaseModel):
    warnings: list[dict] = []
    summary: str = Field(default="", max_length=2000)
    agent: str = "pharmacy-safety-agent"


@router.post("/pharmacy/prescriptions/{prescription_id}/safety-review")
def attach_review(prescription_id: str, body: SafetyIn, caller: Caller = Depends(require_role("service", "pharmacist")),
                  s=Depends(get_session, scope="function")):
    q = s.get(QueueItem, prescription_id)
    if not q:
        raise NotFound("Prescription not in pharmacy queue")
    q.safety_review = {**body.model_dump(), "ai_generated": True, "at": datetime.now(timezone.utc).isoformat()}
    return q_view(q)


class VerifyIn(BaseModel):
    decision: str = Field(pattern="^(approved|overridden|rejected)$")
    reason: str = Field(default="", max_length=300)


@router.post("/pharmacy/prescriptions/{prescription_id}/verify")
def verify(prescription_id: str, body: VerifyIn, request: Request, caller: Caller = Depends(require_role("pharmacist")),
           s=Depends(get_session, scope="function")):
    q = s.get(QueueItem, prescription_id, with_for_update=True)
    if not q:
        raise NotFound("Prescription not in pharmacy queue")
    if q.status != "pending":
        raise ValidationFailed(f"Prescription is {q.status}")
    has_warnings = bool((q.safety_review or {}).get("warnings"))
    if body.decision == "overridden" and len(body.reason.strip()) < 5:
        raise ValidationFailed("An override needs a reason")
    if body.decision == "approved" and has_warnings and len(body.reason.strip()) < 5:
        raise ValidationFailed("Safety warnings exist: approve with a reason (override) or reject")
    q.decision, q.decision_reason, q.decided_by = body.decision, body.reason, caller.sub
    q.status = "rejected" if body.decision == "rejected" else "verified"
    inc("sh.pharmacy.verifications", outcome=body.decision)
    audit(s, caller, body.decision, "prescription_verification", q.prescription_id, q.patient_id, request=request)
    return q_view(q)


class DispenseIn(BaseModel):
    prescription_id: str


@router.post("/dispense")
def dispense(body: DispenseIn, request: Request, caller: Caller = Depends(require_role("pharmacist")), s=Depends(get_session, scope="function")):
    q = s.get(QueueItem, body.prescription_id, with_for_update=True)
    if not q:
        raise NotFound("Prescription not in pharmacy queue")
    if q.status != "verified":
        raise ValidationFailed("Prescription must be verified before dispensing")
    lines = []
    for it in q.items:
        d = s.get(Drug, it["drug_id"], with_for_update=True)
        qty = int(it.get("quantity", 1))
        if d.stock < qty:
            raise ValidationFailed(f"Insufficient stock for {d.name}")
        d.stock -= qty
        amount = round(qty * d.unit_price, 2)
        s.add(Dispense(prescription_id=q.prescription_id, drug_id=d.id, quantity=qty, amount=amount, dispensed_by=caller.sub))
        lines.append({"drug_id": d.id, "name": d.name, "quantity": qty, "amount": amount})
        if d.stock <= d.reorder_level:
            inc("sh.pharmacy.stock_low", category=d.category)
            add_event(s, "StockBelowReorderLevel", {"drug_id": d.id, "level": d.stock, "reorder_level": d.reorder_level,
                                                    "category": d.category})
            log("pharmacy.stock_low", 30, resource=d.id, status=d.stock)
    q.status, q.dispensed_at = "dispensed", datetime.now(timezone.utc)
    add_event(s, "MedicationDispensed", {"prescription_id": q.prescription_id, "patient_id": q.patient_id,
                                         "encounter_id": q.encounter_id, "items": lines,
                                         "amount": round(sum(x["amount"] for x in lines), 2)}, patient_id=q.patient_id)
    audit(s, caller, "dispense", "prescription", q.prescription_id, q.patient_id, request=request)
    inc("sh.pharmacy.dispensed")
    return q_view(q)


class RestockIn(BaseModel):
    drug_id: str
    quantity: int = Field(ge=1, le=10000)


@router.post("/stock/restock")
def restock(body: RestockIn, caller: Caller = Depends(require_role("pharmacist", "administrator")), s=Depends(get_session, scope="function")):
    d = s.get(Drug, body.drug_id, with_for_update=True)
    if not d:
        raise NotFound("Drug not found")
    d.stock += body.quantity
    return drug_view(d)


def on_prescription(env):
    d = env["data"]
    with session_scope() as s:
        if not s.get(QueueItem, d["prescription_id"]):
            drugs = {x.id: x for x in s.execute(select(Drug)).scalars()}
            items = [{**i, "name": drugs[i["drug_id"]].name if i["drug_id"] in drugs else i["drug_id"]} for i in d["items"]]
            s.add(QueueItem(prescription_id=d["prescription_id"], patient_id=d["patient_id"],
                            encounter_id=d.get("encounter_id", ""), items=items))


def startup():
    seed()

    def low_stock_gauge():
        with session_scope() as s:
            n = s.execute(select(func.count()).select_from(Drug).where(Drug.stock <= Drug.reorder_level)).scalar_one()
        return [(n, {})]

    gauge("sh.pharmacy.low_stock_items", low_stock_gauge)


# ---------------- MCP tools ----------------
mcp = make_mcp("pharmacy-mcp")


@mcp.tool()
def get_drug_info(drug_ids: list[str], ctx: Context) -> list[dict]:
    """Drug reference data: allergen class, maximum daily dose (mg), unit strength and category."""
    mcp_caller(ctx, "pharmacist", "doctor", "service")
    with tool_span("get_drug_info"), session_scope() as s:
        return [{"id": d.id, "name": d.name, "category": d.category, "allergen_class": d.allergen_class,
                 "max_daily_mg": d.max_daily_mg, "unit_mg": d.unit_mg}
                for d in s.execute(select(Drug).where(Drug.id.in_(drug_ids))).scalars()]


@mcp.tool()
def check_interactions(drug_ids: list[str], ctx: Context) -> list[dict]:
    """Known interactions between the given drugs, with severity and knowledge-base source id."""
    mcp_caller(ctx, "pharmacist", "doctor", "service")
    with tool_span("check_interactions"), session_scope() as s:
        ids = set(drug_ids)
        return [{"drugs": [i.drug_a, i.drug_b], "severity": i.severity, "description": i.description, "source": i.source}
                for i in s.execute(select(Interaction)).scalars() if i.drug_a in ids and i.drug_b in ids]


@mcp.tool()
def check_stock(drug_ids: list[str], ctx: Context) -> list[dict]:
    """Current stock and reorder level for drugs."""
    mcp_caller(ctx, "pharmacist", "administrator", "service")
    with tool_span("check_stock"), session_scope() as s:
        return [{"id": d.id, "name": d.name, "stock": d.stock, "reorder_level": d.reorder_level}
                for d in s.execute(select(Drug).where(Drug.id.in_(drug_ids))).scalars()]


@mcp.tool()
def get_stock_alerts(ctx: Context) -> list[dict]:
    """Drugs at or below their reorder level."""
    mcp_caller(ctx, "administrator", "pharmacist", "service")
    with tool_span("get_stock_alerts"), session_scope() as s:
        return [drug_view(d) for d in s.execute(select(Drug).where(Drug.stock <= Drug.reorder_level)).scalars()]


app = create_app("pharmacy-service", str(Path(__file__).resolve().parents[1]), [router], publishes=True, on_startup=startup,
                 consumers={"PrescriptionIssued": on_prescription}, mcp_server=mcp,
                 description="Prescription verification, dispensing, stock and reorder levels")
