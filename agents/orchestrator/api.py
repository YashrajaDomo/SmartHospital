"""Orchestrator HTTP API (reached through the gateway): chat, agent invocation, discharge chain,
approval queue and decisions, consented preferences."""
import os
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from langgraph.types import Command
from pydantic import BaseModel, Field
from sqlalchemy import select

from shcommon.auth import ROLES, Caller, require_role
from shcommon.db import session_scope
from shcommon.errors import Forbidden, NotFound, ValidationFailed

from . import graph as G

router = APIRouter(prefix="/v1", tags=["orchestrator"])
APP = {"graph": None}


def user_of(c: Caller) -> dict:
    return {"sub": c.sub, "role": c.role, "patient_id": c.patient_id}


def prefs(sub: str) -> dict:
    with session_scope() as db:
        p = db.get(G.Preference, sub)
        return {"language": p.language, "reminder_channel": p.reminder_channel} if p and p.consent else {}


async def run(thread_id: str, state: dict, caller: Caller) -> dict:
    G.TOKENS[thread_id] = caller.token
    cfg = {"configurable": {"thread_id": thread_id}}
    out = await APP["graph"].ainvoke({"thread_id": thread_id, "user": user_of(caller), **state}, cfg)
    resp = dict(out.get("result") or {})
    if "__interrupt__" in out:
        resp["approval"] = out["__interrupt__"][0].value["approval"]
        resp["status"] = "awaiting_approval"
    resp["thread_id"] = thread_id
    return resp


class ChatIn(BaseModel):
    session_id: str = Field(min_length=1, max_length=40)
    message: str = Field(min_length=1, max_length=1000)
    patient_id: str = ""


@router.post("/chat")
async def chat(body: ChatIn, caller: Caller = Depends(require_role("patient", "receptionist"))):
    thread = f"chat:{caller.sub}:{body.session_id}"
    return await run(thread, {"message": body.message, "agent": "concierge", "skill": "chat",
                              "input": {"patient_id": body.patient_id}, "result": None, "decision": None, "approval": None,
                              "executed": None, "blocked": "", "preferences": prefs(caller.sub)}, caller)


class InvokeIn(BaseModel):
    skill: str = ""
    input: dict = {}


@router.post("/agents/{agent}/invoke")
async def invoke(agent: str, body: InvokeIn, caller: Caller = Depends(require_role(*ROLES))):
    if agent not in G.AGENT_ROLES or agent == "concierge":
        raise NotFound("Unknown agent")
    if caller.role not in G.AGENT_ROLES[agent]:
        raise Forbidden(f"Role '{caller.role}' may not use the {agent} agent")
    text = body.input.get("symptoms", "") if agent == "triage" else ""
    return await run(f"{agent}:{uuid.uuid4().hex[:12]}", {"agent": agent, "skill": body.skill, "input": body.input,
                                                          "message": text}, caller)


class DischargeIn(BaseModel):
    patient_id: str
    admission_id: str = ""


@router.post("/flows/discharge")
async def discharge_flow(body: DischargeIn, caller: Caller = Depends(require_role("doctor"))):
    """Sequential chain: Clinical Documentation (draft) -> doctor approval -> Billing check -> Notification."""
    return await run(f"discharge:{uuid.uuid4().hex[:12]}", {"agent": "clinical-docs", "skill": "draft_summary", "flow": "discharge",
                                                            "input": {"patient_id": body.patient_id, "kind": "discharge",
                                                                      "admission_id": body.admission_id}}, caller)


class ApprovalIn(BaseModel):
    agent: str
    kind: str
    role: str
    ref: str
    patient_id: str = ""
    payload: dict = {}


@router.post("/approvals", status_code=201)
async def create_approval(body: ApprovalIn, caller: Caller = Depends(require_role("service"))):
    """Agents running on events (no user session) place drafts in the approval queue."""
    result = {"needs_approval": True, "approval_kind": body.kind, "approval_role": body.role, "agent": body.agent,
              "patient_id": body.patient_id, "order_id": body.ref, **body.payload}
    return await run(f"event:{body.kind}:{uuid.uuid4().hex[:10]}", {"agent": body.agent, "result": result}, caller)


def a_view(a) -> dict:
    return {"id": a.id, "agent": a.agent, "kind": a.kind, "role": a.role, "ref": a.ref, "patient_id": a.patient_id,
            "payload": a.payload, "status": a.status, "reason": a.reason, "created_at": a.created_at.isoformat(),
            "decided_at": a.decided_at.isoformat() if a.decided_at else None, "decided_by": a.decided_by, "result": a.result,
            "expires_at": a.expires_at.isoformat()}


@router.get("/approvals")
def list_approvals(status: str = "pending", caller: Caller = Depends(require_role(*ROLES))):
    with session_scope() as db:
        stmt = select(G.Approval).order_by(G.Approval.created_at.desc()).limit(100)
        if status:
            stmt = stmt.where(G.Approval.status.in_(status.split(",")))
        if caller.role not in ("administrator",):
            stmt = stmt.where(G.Approval.role == caller.role)
        return {"items": [a_view(a) for a in db.execute(stmt).scalars()]}


class DecisionIn(BaseModel):
    approve: bool
    content: str = Field(default="", max_length=8000)
    reason: str = Field(default="", max_length=300)


@router.post("/approvals/{approval_id}/decision")
async def decide(approval_id: str, body: DecisionIn, caller: Caller = Depends(require_role(*ROLES))):
    with session_scope() as db:
        a = db.get(G.Approval, approval_id, with_for_update=True)
        if not a:
            raise NotFound("Approval not found")
        if a.role != caller.role:
            raise Forbidden(f"This approval needs role {a.role}")
        if a.status != "pending":
            raise ValidationFailed(f"Approval is {a.status}")
        if not body.approve and len(body.reason.strip()) < 3:
            raise ValidationFailed("A rejection needs a reason")
        a.status = "approved" if body.approve else "rejected"
        a.decided_by, a.decided_at, a.reason = caller.sub, datetime.now(timezone.utc), body.reason
        G.record_decision(a, body.approve)
        thread = a.thread_id
    G.TOKENS[thread] = caller.token
    out = await APP["graph"].ainvoke(Command(resume=body.model_dump()), {"configurable": {"thread_id": thread}})
    with session_scope() as db:
        return {**a_view(db.get(G.Approval, approval_id)), "result": (out.get("executed") or {})}


class PrefIn(BaseModel):
    language: str = Field(default="en", pattern="^(en|hi|mr|ta|te|bn)$")
    reminder_channel: str = Field(default="sms", pattern="^(sms|email)$")
    consent: bool


@router.get("/preferences")
def get_prefs(caller: Caller = Depends(require_role(*ROLES))):
    with session_scope() as db:
        p = db.get(G.Preference, caller.sub)
        return {"language": p.language, "reminder_channel": p.reminder_channel, "consent": p.consent} if p else \
            {"language": "en", "reminder_channel": "sms", "consent": False}


@router.put("/preferences")
def put_prefs(body: PrefIn, caller: Caller = Depends(require_role(*ROLES))):
    with session_scope() as db:
        p = db.get(G.Preference, caller.sub)
        if not body.consent:  # withdrawing consent deletes long-term memory
            if p:
                db.delete(p)
            return {"consent": False, "stored": False}
        if not p:
            p = G.Preference(sub=caller.sub)
            db.add(p)
        p.language, p.reminder_channel, p.consent = body.language, body.reminder_channel, True
        return {"language": p.language, "reminder_channel": p.reminder_channel, "consent": True, "stored": True}


@router.get("/agents/ai-status")
async def ai_status(probe: bool = False, caller: Caller = Depends(require_role("administrator", "sre"))):
    """Model provider chain and health (no secrets). probe=true sends a tiny completion to every provider."""
    import asyncio

    from agentkit import llm
    from agentkit import rag
    out = await asyncio.to_thread(llm.probe) if probe else llm.status()
    out["retrieval"] = {"primary": "azure-ai-search" if rag.ENDPOINT else None,
                        "fallback": "local-kb" if rag.KB_LOCAL.exists() else None}
    out["fallback_policy"] = "If no provider answers, agents use deterministic rules and mark replies fallback=true."
    return out
