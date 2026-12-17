"""Append-only audit trail for every read and write of restricted data (who, role, what, when, why, where).
Stored in the service's own audit_log table and emitted as an audit=true log event (routed to the
Security and Audit dashboard). Contains references only - never clinical content."""
from fastapi import Request

from .auth import Caller
from .context import get_correlation_id
from .db import AuditLog
from .logging import log
from .privacy import patient_ref


def audit(session, caller: Caller | None, action: str, resource: str, resource_id: str,
          patient_id: str | None = None, purpose: str = "care", request: Request | None = None,
          outcome: str = "allowed") -> None:
    pref = patient_ref(patient_id)
    src = ""
    if request is not None:
        src = request.headers.get("x-forwarded-for", request.client.host if request.client else "")[:64]
    session.add(AuditLog(actor=caller.sub if caller else "system", role=caller.role if caller else "service",
                         action=action, resource=resource, resource_id=str(resource_id), patient_ref=pref,
                         purpose=purpose, source=src, outcome=outcome, correlation_id=get_correlation_id()))
    log("audit.record_access", audit=True, action=action, resource=resource, patient_ref=pref or None,
        user_role=caller.role if caller else "service", purpose=purpose, outcome=outcome)
