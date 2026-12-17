"""Request-scoped context (correlation id, caller) carried through logs, spans, outgoing calls and events."""
import uuid
from contextvars import ContextVar
from typing import Optional

correlation_id: ContextVar[str] = ContextVar("correlation_id", default="")
caller_role: ContextVar[str] = ContextVar("caller_role", default="")
bearer_token: ContextVar[str] = ContextVar("bearer_token", default="")


def new_correlation_id() -> str:
    return "c-" + uuid.uuid4().hex[:12]


def get_correlation_id() -> str:
    cid = correlation_id.get()
    if not cid:
        cid = new_correlation_id()
        correlation_id.set(cid)
    return cid


def set_context(cid: Optional[str] = None, role: Optional[str] = None, token: Optional[str] = None) -> None:
    if cid is not None:
        correlation_id.set(cid)
    if role is not None:
        caller_role.set(role)
    if token is not None:
        bearer_token.set(token)
