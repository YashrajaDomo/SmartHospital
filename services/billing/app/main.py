"""Billing and Insurance service: charges collected from events (consultation, lab, medicines, bed stay),
itemised invoices with a stored PDF, payments, claim pre-check and a mock insurer."""
import io
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, Float, Integer, LargeBinary, String, select
from sqlalchemy.orm import Mapped, mapped_column

from shcommon.app import create_app
from shcommon.audit import audit
from shcommon.auth import Caller, require_patient_scope, require_role
from shcommon.db import Base, get_session, session_scope, utcnow
from shcommon.errors import NotFound, ValidationFailed
from shcommon.events import add_event
from shcommon.http import client
from shcommon.logging import log
from shcommon.mcp import make_mcp, mcp_caller, tool_span
from shcommon.synthetic import DEPARTMENTS
from shcommon.telemetry import inc

FEES = {c: fee for c, _n, fee in DEPARTMENTS}
IPD_ROUND_FEE = 800.0


class Charge(Base):
    __tablename__ = "charges"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    source: Mapped[str] = mapped_column(String(16))  # consultation | lab | pharmacy | bed | ipd
    ref: Mapped[str] = mapped_column(String(40))
    description: Mapped[str] = mapped_column(String(120))
    amount: Mapped[float] = mapped_column(Float)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    invoice_id: Mapped[str] = mapped_column(String(16), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Invoice(Base):
    __tablename__ = "invoices"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(16), index=True)
    type: Mapped[str] = mapped_column(String(4))  # opd | ipd
    items: Mapped[list] = mapped_column(JSON)
    subtotal: Mapped[float] = mapped_column(Float)
    tax: Mapped[float] = mapped_column(Float)
    total: Mapped[float] = mapped_column(Float)
    paid: Mapped[float] = mapped_column(Float, default=0)
    status: Mapped[str] = mapped_column(String(12), default="issued")  # issued | paid | claimed
    pdf: Mapped[bytes] = mapped_column(LargeBinary)
    pdf_blob: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    invoice_id: Mapped[str] = mapped_column(String(16), index=True)
    amount: Mapped[float] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(12))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Claim(Base):
    __tablename__ = "claims"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    invoice_id: Mapped[str] = mapped_column(String(16), index=True)
    patient_id: Mapped[str] = mapped_column(String(16))
    findings: Mapped[list] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16))  # prechecked | submitted | accepted | rejected
    insurer_ref: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Admission(Base):
    __tablename__ = "admission_stays"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(16))
    ward_id: Mapped[str] = mapped_column(String(16))
    daily_rate: Mapped[float] = mapped_column(Float)


def inv_view(i: Invoice, with_items: bool = True) -> dict:
    out = {"id": i.id, "patient_id": i.patient_id, "type": i.type, "subtotal": i.subtotal, "tax": i.tax, "total": i.total,
           "paid": i.paid, "balance": round(i.total - i.paid, 2), "status": i.status, "created_at": i.created_at.isoformat(),
           "pdf_blob": i.pdf_blob}
    if with_items:
        out["items"] = i.items
    return out


def render_pdf(inv: Invoice) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(50, 800, "CityCare Multi-Specialty Hospital (fictional)")
    c.setFont("Helvetica", 10)
    c.drawString(50, 784, f"Invoice {inv.id}   Patient {inv.patient_id}   Type {inv.type.upper()}   {inv.created_at:%Y-%m-%d}")
    c.drawString(50, 770, "SYNTHETIC TRAINING DATA - NOT A REAL BILL")
    y = 740
    for it in inv.items:
        c.drawString(50, y, it["description"][:70])
        c.drawRightString(540, y, f"{it['amount']:.2f}")
        y -= 16
    c.line(50, y, 540, y)
    for label, v in (("Subtotal", inv.subtotal), ("GST 5% (services)", inv.tax), ("Total (INR)", inv.total)):
        y -= 16
        c.drawString(380, y, label)
        c.drawRightString(540, y, f"{v:.2f}")
    c.showPage()
    c.save()
    return buf.getvalue()


def store_pdf(inv_id: str, data: bytes) -> str:
    account = os.environ.get("STORAGE_ACCOUNT", "")
    if not account:
        return ""
    try:
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient

        cred = DefaultAzureCredential(managed_identity_client_id=os.environ.get("AZURE_CLIENT_ID") or None)
        svc = BlobServiceClient(f"https://{account}.blob.core.windows.net", credential=cred)
        name = f"{inv_id}.pdf"
        svc.get_blob_client("invoices", name).upload_blob(data, overwrite=True)
        return f"invoices/{name}"
    except Exception as e:
        log("invoice.pdf_upload_failed", 30, error_code="DEP_UNAVAILABLE", reason=type(e).__name__)
        return ""


def generate_invoice(s, patient_id: str, kind: str) -> Invoice:
    charges = s.execute(select(Charge).where(Charge.patient_id == patient_id, Charge.invoice_id == "")
                        .order_by(Charge.created_at).with_for_update()).scalars().all()
    if not charges:
        raise ValidationFailed("No unbilled charges for this patient")
    inv = Invoice(id=f"INV-{uuid.uuid4().hex[:6].upper()}", patient_id=patient_id, type=kind, items=[], subtotal=0,
                  tax=0, total=0, paid=0, status="issued", pdf=b"", created_at=datetime.now(timezone.utc))
    items = [{"charge_id": c.id, "source": c.source, "ref": c.ref, "description": c.description, "amount": c.amount,
              "meta": c.meta} for c in charges]
    subtotal = round(sum(c.amount for c in charges), 2)
    taxable = sum(c.amount for c in charges if c.source in ("consultation", "lab", "ipd"))
    inv.items, inv.subtotal, inv.tax = items, subtotal, round(taxable * 0.05, 2)
    inv.total = round(inv.subtotal + inv.tax, 2)
    assert abs(sum(i["amount"] for i in items) - inv.subtotal) < 0.01  # totals reconcile
    for c in charges:
        c.invoice_id = inv.id
    inv.pdf = render_pdf(inv)
    inv.pdf_blob = store_pdf(inv.id, inv.pdf)
    s.add(inv)
    add_event(s, "InvoiceGenerated", {"invoice_id": inv.id, "patient_id": patient_id, "amount": inv.total, "type": kind},
              patient_id=patient_id)
    inc("sh.invoices.generated", type=kind)
    return inv


REQUIRED_DOCS = {"opd": ["consultation_record"], "ipd": ["discharge_summary", "consultation_record"]}


def precheck(s, invoice_id: str) -> dict:
    inv = s.get(Invoice, invoice_id)
    if not inv:
        raise NotFound("Invoice not found")
    findings = []
    contact = client("patient").get(f"/v1/patients/{inv.patient_id}/contact", service_auth=True)
    if not contact.get("insurance_id"):
        findings.append({"code": "MISSING_INSURANCE_ID", "severity": "blocker", "detail": "Patient has no insurance id on file"})
    sources = {i["source"] for i in inv.items}
    diag = [i["meta"].get("diagnosis_code") for i in inv.items if i["source"] in ("consultation", "ipd")]
    if not any(diag):
        findings.append({"code": "MISSING_DIAGNOSIS_CODE", "severity": "blocker",
                         "detail": "No ICD-10 diagnosis code recorded on the closed encounter"})
    record = client("emr").get(f"/v1/records/{inv.patient_id}", service_auth=True)
    if inv.type == "ipd" and not any(x["kind"] == "discharge" and x["status"] == "approved" for x in record["summaries"]):
        findings.append({"code": "MISSING_DISCHARGE_SUMMARY", "severity": "blocker",
                         "detail": "Approved discharge summary is required for in-patient claims"})
    if "lab" in sources and not any(o["status"] == "resulted" for o in record["lab_orders"]):
        findings.append({"code": "MISSING_LAB_REPORT", "severity": "warning", "detail": "Lab charge without a resulted report"})
    if "pharmacy" in sources and not record["prescriptions"]:
        findings.append({"code": "MISSING_PRESCRIPTION", "severity": "warning", "detail": "Medicine charge without a prescription"})
    if inv.total > 100000:
        findings.append({"code": "PREAUTH_REQUIRED", "severity": "warning", "detail": "Amount above the mock insurer pre-authorisation limit"})
    claim = Claim(id=f"CLM-{uuid.uuid4().hex[:6].upper()}", invoice_id=inv.id, patient_id=inv.patient_id, findings=findings,
                  status="prechecked")
    s.add(claim)
    return {"claim_id": claim.id, "invoice_id": inv.id, "ready": not any(f["severity"] == "blocker" for f in findings),
            "findings": findings, "insurer": contact.get("insurer", ""), "rules_source": "KB-TARIFF-002 claim rules"}


def charge(s, patient_id, source, ref, description, amount, meta=None):
    if s.execute(select(Charge).where(Charge.source == source, Charge.ref == ref)).first():
        return  # idempotent
    s.add(Charge(patient_id=patient_id, source=source, ref=ref, description=description, amount=round(float(amount), 2),
                 meta=meta or {}))


# ---------------- events -> charges ----------------
def on_encounter_closed(env):
    d = env["data"]
    with session_scope() as s:
        if d.get("kind") == "ipd":
            charge(s, d["patient_id"], "ipd", d["encounter_id"], "In-patient doctor rounds", IPD_ROUND_FEE,
                   {"diagnosis_code": d.get("diagnosis_code", "")})
        else:
            charge(s, d["patient_id"], "consultation", d["encounter_id"], f"Consultation ({d.get('department_id')})",
                   FEES.get(d.get("department_id"), 500), {"diagnosis_code": d.get("diagnosis_code", "")})


def on_lab_result(env):
    d = env["data"]
    with session_scope() as s:
        charge(s, d["patient_id"], "lab", d["order_id"], f"Laboratory tests: {', '.join(d.get('tests', []))}", d.get("amount", 0))


def on_dispensed(env):
    d = env["data"]
    with session_scope() as s:
        for it in d["items"]:
            charge(s, d["patient_id"], "pharmacy", f"{d['prescription_id']}:{it['drug_id']}",
                   f"{it['name']} x{it['quantity']}", it["amount"])


def on_admitted(env):
    d = env["data"]
    with session_scope() as s:
        if not s.get(Admission, d["admission_id"]):
            s.add(Admission(id=d["admission_id"], patient_id=d["patient_id"], ward_id=d.get("ward_id", ""),
                            daily_rate=float(d.get("daily_rate", 2500))))


def on_discharged(env):
    d = env["data"]
    if d.get("cancelled"):  # saga compensation: cancelled admission is not billed
        return
    with session_scope() as s:
        a = s.get(Admission, d["admission_id"])
        rate = a.daily_rate if a else float(d.get("daily_rate", 2500))
        days = max(1, int(d.get("days", 1)))
        charge(s, d["patient_id"], "bed", d["admission_id"], f"Bed stay {d.get('ward_id', '')} x{days} day(s)", rate * days)


# ---------------- REST ----------------
router = APIRouter(prefix="/v1", tags=["billing"])
OFFICER = ("billing_officer",)


@router.get("/charges")
def get_charges(patient_id: str, request: Request, caller: Caller = Depends(require_role("billing_officer", "administrator", "patient")),
                s=Depends(get_session, scope="function")):
    require_patient_scope(request, caller, patient_id)
    rows = s.execute(select(Charge).where(Charge.patient_id == patient_id).order_by(Charge.created_at)).scalars()
    return {"items": [{"id": c.id, "source": c.source, "ref": c.ref, "description": c.description, "amount": c.amount,
                       "invoice_id": c.invoice_id, "created_at": c.created_at.isoformat()} for c in rows]}


class InvoiceIn(BaseModel):
    patient_id: str
    type: str = Field(default="opd", pattern="^(opd|ipd)$")


@router.post("/invoices", status_code=201)
def create_invoice(body: InvoiceIn, request: Request, caller: Caller = Depends(require_role(*OFFICER)), s=Depends(get_session, scope="function")):
    inv = generate_invoice(s, body.patient_id, body.type)
    audit(s, caller, "create", "invoice", inv.id, body.patient_id, purpose="billing", request=request)
    return inv_view(inv)


@router.get("/invoices")
def list_invoices(request: Request, patient_id: str = "", caller: Caller = Depends(require_role("billing_officer", "administrator", "patient")),
                  s=Depends(get_session, scope="function")):
    if caller.role == "patient":
        patient_id = caller.patient_id
    stmt = select(Invoice).order_by(Invoice.created_at.desc()).limit(100)
    if patient_id:
        stmt = stmt.where(Invoice.patient_id == patient_id)
    return {"items": [inv_view(i, False) for i in s.execute(stmt).scalars()]}


@router.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: str, request: Request,
                caller: Caller = Depends(require_role("billing_officer", "administrator", "patient", "service")), s=Depends(get_session, scope="function")):
    inv = s.get(Invoice, invoice_id)
    if not inv:
        raise NotFound("Invoice not found")
    require_patient_scope(request, caller, inv.patient_id)
    audit(s, caller, "read", "invoice", inv.id, inv.patient_id, request=request)
    return inv_view(inv)


@router.get("/invoices/{invoice_id}/pdf")
def get_pdf(invoice_id: str, request: Request, caller: Caller = Depends(require_role("billing_officer", "patient")),
            s=Depends(get_session, scope="function")):
    inv = s.get(Invoice, invoice_id)
    if not inv:
        raise NotFound("Invoice not found")
    require_patient_scope(request, caller, inv.patient_id)
    return Response(inv.pdf, media_type="application/pdf", headers={"content-disposition": f"inline; filename={inv.id}.pdf"})


class PaymentIn(BaseModel):
    invoice_id: str
    amount: float = Field(gt=0, le=10_000_000)
    method: str = Field(default="card", pattern="^(card|cash|upi|insurance)$")


@router.post("/payments", status_code=201)
def pay(body: PaymentIn, request: Request, caller: Caller = Depends(require_role(*OFFICER)), s=Depends(get_session, scope="function")):
    inv = s.get(Invoice, body.invoice_id, with_for_update=True)
    if not inv:
        raise NotFound("Invoice not found")
    if body.amount > round(inv.total - inv.paid, 2) + 0.001:
        raise ValidationFailed("Payment exceeds balance")
    p = Payment(id=f"PAY-{uuid.uuid4().hex[:6].upper()}", invoice_id=inv.id, amount=body.amount, method=body.method)
    s.add(p)
    inv.paid = round(inv.paid + body.amount, 2)
    if inv.paid >= inv.total - 0.001:
        inv.status = "paid"
    add_event(s, "PaymentReceived", {"invoice_id": inv.id, "patient_id": inv.patient_id, "amount": body.amount},
              patient_id=inv.patient_id)
    audit(s, caller, "create", "payment", p.id, inv.patient_id, request=request)
    return {"payment_id": p.id, "invoice": inv_view(inv, False)}


class PrecheckIn(BaseModel):
    invoice_id: str


@router.post("/claims/precheck")
def claim_precheck(body: PrecheckIn, request: Request, caller: Caller = Depends(require_role(*OFFICER, "service")),
                   s=Depends(get_session, scope="function")):
    res = precheck(s, body.invoice_id)
    audit(s, caller, "precheck", "claim", res["claim_id"], s.get(Invoice, body.invoice_id).patient_id, request=request)
    return res


class SubmitIn(BaseModel):
    claim_id: str


@router.post("/claims/submit")
def submit_claim(body: SubmitIn, request: Request, caller: Caller = Depends(require_role(*OFFICER)), s=Depends(get_session, scope="function")):
    c = s.get(Claim, body.claim_id, with_for_update=True)
    if not c:
        raise NotFound("Claim not found")
    blockers = [f for f in c.findings if f["severity"] == "blocker"]
    c.status = "rejected" if blockers else "accepted"  # mock insurer decision
    c.insurer_ref = f"MOCK-{uuid.uuid4().hex[:8].upper()}"
    inv = s.get(Invoice, c.invoice_id)
    if c.status == "accepted":
        inv.status = "claimed"
    audit(s, caller, "submit", "claim", c.id, c.patient_id, request=request)
    return {"claim_id": c.id, "status": c.status, "insurer_ref": c.insurer_ref, "insurer": "MockCare (mock)",
            "reasons": [f["code"] for f in blockers]}


@router.get("/claims")
def list_claims(caller: Caller = Depends(require_role(*OFFICER)), s=Depends(get_session, scope="function")):
    return {"items": [{"id": c.id, "invoice_id": c.invoice_id, "patient_id": c.patient_id, "status": c.status,
                       "findings": c.findings, "insurer_ref": c.insurer_ref, "created_at": c.created_at.isoformat()}
                      for c in s.execute(select(Claim).order_by(Claim.created_at.desc()).limit(100)).scalars()]}


# ---------------- MCP tools ----------------
mcp = make_mcp("billing-mcp")


@mcp.tool(name="get_invoice")
def get_invoice_tool(invoice_id: str, ctx: Context) -> dict:
    """Itemised invoice (items, subtotal, tax, total, paid, balance). Patients may read only their own."""
    caller = mcp_caller(ctx, "billing_officer", "patient", "administrator")
    with tool_span("get_invoice"), session_scope() as s:
        inv = s.get(Invoice, invoice_id)
        if not inv or (caller.role == "patient" and caller.patient_id != inv.patient_id):
            return {"error": "not found"}
        audit(s, caller, "read", "invoice", inv.id, inv.patient_id, purpose="agent-tool")
        return inv_view(inv)


@mcp.tool(name="get_charges")
def get_charges_tool(patient_id: str, ctx: Context) -> list[dict]:
    """All charges for a patient (billed and unbilled)."""
    caller = mcp_caller(ctx, "billing_officer", "patient")
    if caller.role == "patient" and caller.patient_id != patient_id:
        return []
    with tool_span("get_charges"), session_scope() as s:
        return [{"source": c.source, "description": c.description, "amount": c.amount, "invoice_id": c.invoice_id}
                for c in s.execute(select(Charge).where(Charge.patient_id == patient_id)).scalars()]


@mcp.tool(name="precheck_claim")
def precheck_claim_tool(invoice_id: str, ctx: Context) -> dict:
    """Run the insurance claim pre-check for an invoice: lists missing documents and coding issues."""
    mcp_caller(ctx, "billing_officer")
    with tool_span("precheck_claim"), session_scope() as s:
        return precheck(s, invoice_id)


app = create_app("billing-service", str(Path(__file__).resolve().parents[1]), [router], publishes=True,
                 consumers={"EncounterClosed": on_encounter_closed, "LabResultReady": on_lab_result,
                            "MedicationDispensed": on_dispensed, "PatientAdmitted": on_admitted,
                            "PatientDischarged": on_discharged, "PatientRegistered": lambda env: None},
                 mcp_server=mcp, description="Charges, invoices, payments, claim pre-check (mock insurer)")
