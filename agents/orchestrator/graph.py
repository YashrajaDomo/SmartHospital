"""Orchestrator agent: a LangGraph StateGraph
    START -> input_guard -> (escalate | route) -> agent (A2A) -> output_guard -> (approval | execute) -> execute -> audit -> END
with a Postgres checkpointer (workflow memory) and a human-approval interrupt: the workflow pauses in
`approval`, a task appears in the right role's queue, and the run resumes on approve / reject.
The orchestrator routes and coordinates only - it never changes clinical data itself; approved actions
are executed through the owning service's API with the approver's identity."""
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import JSON, DateTime, Integer, String, select
from sqlalchemy.orm import Mapped, mapped_column

from agentkit import a2a
from agentkit.base import env_url
from agentkit.guardrails import EMERGENCY_ADVICE, check_output, check_red_flags, screen_input
from shcommon.db import Base, FailedWork, session_scope, utcnow
from shcommon.http import client
from shcommon.logging import log
from shcommon.privacy import patient_ref
from shcommon.telemetry import inc, observe, tracer

APPROVAL_TIMEOUT_MIN = int(os.environ.get("APPROVAL_TIMEOUT_MIN", "120"))
AGENT_ROLES = {
    "concierge": ("patient", "receptionist"), "triage": ("nurse", "doctor"), "clinical-docs": ("doctor",),
    "lab-results": ("doctor",), "pharmacy-safety": ("pharmacist", "doctor"), "billing-insurance": ("patient", "billing_officer"),
    "operations": ("administrator",),
}
DEFAULT_SKILL = {"concierge": "chat", "triage": "triage", "clinical-docs": "draft_summary", "lab-results": "explain_result",
                 "pharmacy-safety": "check_prescription", "billing-insurance": "explain_bill", "operations": "daily_brief"}
TOKENS: dict[str, str] = {}  # thread id -> bearer token of the current actor (process memory only, never checkpointed)


class Approval(Base):
    __tablename__ = "approvals"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(80))
    agent: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))
    role: Mapped[str] = mapped_column(String(32), index=True)
    ref: Mapped[str] = mapped_column(String(40))
    patient_id: Mapped[str] = mapped_column(String(16), default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    reason: Mapped[str] = mapped_column(String(300), default="")
    requested_by: Mapped[str] = mapped_column(String(40), default="")
    decided_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict] = mapped_column(JSON, default=dict)


class Preference(Base):
    """Long-term memory: only non-clinical preferences, stored with consent."""
    __tablename__ = "preferences"
    sub: Mapped[str] = mapped_column(String(40), primary_key=True)
    language: Mapped[str] = mapped_column(String(8), default="en")
    reminder_channel: Mapped[str] = mapped_column(String(8), default="sms")
    consent: Mapped[bool] = mapped_column(default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AgentAudit(Base):
    __tablename__ = "agent_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    thread_id: Mapped[str] = mapped_column(String(80))
    actor: Mapped[str] = mapped_column(String(40))
    role: Mapped[str] = mapped_column(String(32))
    agent: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(40))
    outcome: Mapped[str] = mapped_column(String(20))
    patient_ref: Mapped[str] = mapped_column(String(32), default="")


class State(TypedDict, total=False):
    thread_id: str
    user: dict
    message: str
    agent: str
    skill: str
    input: dict
    flow: str
    conv_state: dict
    red_flags: list
    blocked: str
    result: dict
    approval: dict
    decision: dict
    executed: dict
    preferences: dict


# ------------------------------------------------------------------ nodes
async def input_guard(s: State) -> State:
    u = s["user"]
    text = s.get("message") or s.get("input", {}).get("symptoms", "") or ""
    flags = check_red_flags(text, "orchestrator") if u["role"] in ("patient", "nurse", "doctor", "receptionist") and text else []
    rule = screen_input(text, s.get("agent") or "orchestrator", u["role"], u.get("patient_id")) if text else None
    return {"red_flags": flags, "blocked": rule or ""}


def after_input(s: State) -> str:
    if s.get("blocked"):
        return "audit"
    if s.get("red_flags") and s.get("agent") != "triage":  # triage handles its own escalation with richer output
        return "escalate"
    return "route"


async def escalate(s: State) -> State:
    """Red flag in a conversation: rule-based escalation to a nurse, emergency guidance to the user."""
    u = s["user"]
    try:
        client("notification").post("/v1/notifications/staff", service_auth=True, json={
            "recipient_type": "staff", "recipient_id": "triage-nurse", "template": "custom",
            "source_event_id": f"redflag-{s['thread_id']}-{int(time.time())}",
            "params": {"message": f"Red-flag symptoms reported in chat ({', '.join(s['red_flags'])}); patient {u.get('patient_id') or 'unknown'} needs immediate callback."}})
    except Exception:
        pass
    inc("sh.agent.escalations", agent="orchestrator", rule="red_flag")
    return {"result": {"reply": EMERGENCY_ADVICE, "escalated": True, "red_flags": s["red_flags"], "escalate_to": "nurse",
                       "ai_generated": True}}


async def route(s: State) -> State:
    agent = s.get("agent") or "concierge"
    if s["user"]["role"] not in AGENT_ROLES.get(agent, ()):
        inc("sh.agent.guardrail_blocks", agent=agent, rule="role_not_allowed")
        return {"blocked": "role_not_allowed", "agent": agent}
    return {"agent": agent, "skill": s.get("skill") or DEFAULT_SKILL[agent]}


def after_route(s: State) -> str:
    return "audit" if s.get("blocked") else "agent"


async def call_agent(s: State) -> State:
    data = {"input": s.get("input") or {}, "text": s.get("message", ""), "state": s.get("conv_state") or {},
            "patient_id": (s.get("input") or {}).get("patient_id", ""), "preferences": s.get("preferences") or {}}
    with tracer.start_as_current_span("agent.run") as span:
        span.set_attribute("agent", "orchestrator")
        span.set_attribute("intent", f"{s['agent']}.{s['skill']}")
        state, out = await a2a.send(env_url(s["agent"]), s["skill"], data, token=TOKENS.get(s["thread_id"]),
                                    context_id=s["thread_id"])
        span.set_attribute("status", state)
    upd: State = {"result": out}
    if isinstance(out, dict) and "state" in out:
        upd["conv_state"] = out.get("state") or {}
    return upd


async def output_guard(s: State) -> State:
    r = s.get("result") or {}
    text = r.get("reply") or r.get("explanation") or r.get("content") or r.get("brief") or ""
    patient_facing = s["user"]["role"] == "patient"
    if text and r.get("agent") != "clinical-docs" and check_output(text, s.get("agent", "orchestrator"), patient_facing):
        r = {**r, "reply": "I can't provide medical advice or a diagnosis. Please book a consultation, or call 108 in an emergency.",
             "blocked": True}
        for k in ("explanation", "brief"):
            r.pop(k, None)
    return {"result": r}


def after_output(s: State) -> str:
    return "approval" if (s.get("result") or {}).get("needs_approval") else "execute"


async def approval(s: State) -> State:
    """Human-in-the-loop: persist the task, then interrupt until a person decides."""
    r = s["result"]
    appr = s.get("approval")
    if not appr:
        with session_scope() as db:
            a = Approval(id=f"AP-{uuid.uuid4().hex[:6].upper()}", thread_id=s["thread_id"], agent=s.get("agent", r.get("agent", "")),
                         kind=r.get("approval_kind", "action"), role=r.get("approval_role", "doctor"),
                         ref=r.get("summary_id") or r.get("order_id") or r.get("claim_id") or r.get("invoice_id") or "",
                         patient_id=r.get("patient_id", ""), requested_by=s["user"]["sub"],
                         payload={k: r.get(k) for k in ("content", "sources", "citations", "findings", "recommendations", "invoice_id",
                                                        "claim_id", "summary_id", "order_id", "dropped_ungrounded") if r.get(k) is not None},
                         expires_at=datetime.now(timezone.utc) + timedelta(minutes=APPROVAL_TIMEOUT_MIN))
            db.add(a)
            db.flush()
            appr = {"id": a.id, "role": a.role, "kind": a.kind, "agent": a.agent, "payload": a.payload, "status": "pending"}
        log("approval.requested", agent=appr["agent"], operation=appr["kind"], user_role=appr["role"])
    with tracer.start_as_current_span("approval.wait") as span:
        span.set_attribute("agent", appr["agent"])
        span.set_attribute("role", appr["role"])
        decision = interrupt({"approval": appr})  # pauses here; resumes with Command(resume=decision)
        span.set_attribute("outcome", "approved" if decision.get("approve") else "rejected")
    return {"approval": appr, "decision": decision}


async def execute(s: State) -> State:
    """Carry out the approved action through the owning service, with the approver's token."""
    d, r = s.get("decision"), s.get("result") or {}
    if not d:
        return {"executed": {"status": "no-action-needed"}}
    if not d.get("approve"):
        return {"executed": {"status": "rejected", "reason": d.get("reason", "")}}
    token = TOKENS.get(s["thread_id"])
    hdr = {"authorization": f"Bearer {token}"}
    kind = s["approval"]["kind"]
    out: dict[str, Any] = {"status": "done", "kind": kind}
    content = d.get("content") or r.get("content") or s["approval"]["payload"].get("content", "")
    from agentkit.a2a import _http
    if kind == "summary":
        x = await _http.post(f"{env_url('emr')}/v1/summaries/{r.get('summary_id') or s['approval']['payload'].get('summary_id')}/decision",
                             headers=hdr, json={"content": content, "approve": True})
        x.raise_for_status()
        out["summary"] = x.json()["status"]
        if s.get("flow") == "discharge":  # sequential chain: documentation -> billing -> notification
            pid = r["patient_id"]
            inv = await _http.get(f"{env_url('billing')}/v1/invoices", params={"patient_id": pid}, headers={"authorization": f"Bearer {_svc()}"})
            out["billing"] = "no invoice yet - billing officer will generate it from accumulated charges"
            if inv.status_code == 200 and inv.json().get("items"):
                out["billing"] = f"latest invoice {inv.json()['items'][0]['id']} ready for claim pre-check"
            n = await _http.post(f"{env_url('notification')}/v1/notifications", headers=hdr, json={
                "patient_id": pid, "template": "discharge_instructions", "ref": s["approval"]["id"],
                "message": "Your discharge summary has been approved by your doctor. Follow-up and medicine instructions "
                           "are in the patient portal. Call the ward if you feel unwell."})
            out["notification"] = n.json().get("status") if n.status_code < 300 else "failed"
    elif kind == "lab_explanation":
        x = await _http.post(f"{env_url('lab')}/v1/lab/orders/{s['approval']['payload'].get('order_id') or r.get('order_id')}/explanation/decision",
                             headers=hdr, json={"content": content, "release": True})
        x.raise_for_status()
        out["explanation"] = x.json()["status"]
    elif kind == "claim_submission":
        x = await _http.post(f"{env_url('billing')}/v1/claims/submit", headers=hdr, json={"claim_id": r.get("claim_id") or s['approval']['payload'].get('claim_id')})
        x.raise_for_status()
        out["claim"] = x.json()
    with session_scope() as db:
        a = db.get(Approval, s["approval"]["id"])
        if a:
            a.result = out
    return {"executed": out}


def _svc() -> str:
    from shcommon.auth import service_token
    return service_token()


async def audit(s: State) -> State:
    u = s["user"]
    outcome = "blocked" if s.get("blocked") else ("escalated" if (s.get("result") or {}).get("escalated") else
                                                  (s.get("executed") or {}).get("status", "ok"))
    with session_scope() as db:
        db.add(AgentAudit(thread_id=s["thread_id"], actor=u["sub"], role=u["role"], agent=s.get("agent", "orchestrator"),
                          action=s.get("skill") or "chat", outcome=outcome,
                          patient_ref=patient_ref((s.get("input") or {}).get("patient_id") or u.get("patient_id"))))
    log("agent.audit", audit=True, agent=s.get("agent", "orchestrator"), operation=s.get("skill") or "chat", outcome=outcome,
        user_role=u["role"])
    if s.get("blocked"):
        return {"result": {"reply": "This request can't be processed. Ask about appointments or hospital services, or speak to staff.",
                           "blocked": True, "rule": s["blocked"], "ai_generated": True}}
    return {}


def build(checkpointer):
    g = StateGraph(State)
    for name, fn in [("input_guard", input_guard), ("escalate", escalate), ("route", route), ("agent", call_agent),
                     ("output_guard", output_guard), ("approval", approval), ("execute", execute), ("audit", audit)]:
        g.add_node(name, fn)
    # event-driven approvals (e.g. lab explanation drafted by an agent) enter with a preset result
    g.add_conditional_edges(START, lambda s: "output_guard" if s.get("result") else "input_guard",
                            {"output_guard": "output_guard", "input_guard": "input_guard"})
    g.add_conditional_edges("input_guard", after_input, {"route": "route", "escalate": "escalate", "audit": "audit"})
    g.add_edge("escalate", "audit")
    g.add_conditional_edges("route", after_route, {"agent": "agent", "audit": "audit"})
    g.add_edge("agent", "output_guard")
    g.add_conditional_edges("output_guard", after_output, {"approval": "approval", "execute": "execute"})
    g.add_edge("approval", "execute")
    g.add_edge("execute", "audit")
    g.add_edge("audit", END)
    return g.compile(checkpointer=checkpointer)


def expire_loop():
    """Approvals not decided in time expire (APPROVAL_EXPIRED) and are escalated via failed_work."""
    import threading

    def loop():
        while True:
            try:
                with session_scope() as db:
                    for a in db.execute(select(Approval).where(Approval.status == "pending",
                                                               Approval.expires_at < datetime.now(timezone.utc))).scalars():
                        a.status = "expired"
                        inc("sh.agent.approvals", agent=a.agent, outcome="expired")
                        db.add(FailedWork(kind="approval_expired", ref=a.id, error_code="APPROVAL_EXPIRED", payload={"kind": a.kind}))
                        log("approval.expired", 30, error_code="APPROVAL_EXPIRED", agent=a.agent, operation=a.kind)
            except Exception:
                pass
            time.sleep(60)

    threading.Thread(target=loop, daemon=True).start()


def record_decision(a: Approval, approve: bool) -> None:
    wait = (datetime.now(timezone.utc) - a.created_at).total_seconds() * 1000
    inc("sh.agent.approvals", agent=a.agent, outcome="approved" if approve else "rejected")
    observe("sh.agent.approval_wait_ms", wait, agent=a.agent)
