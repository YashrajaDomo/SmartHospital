"""Structured JSON logging (section 7.4 schema). Never pass personal data to log calls:
use patient_ref (keyed hash) and user_role only."""
import json
import logging
import sys
from datetime import datetime, timezone

from opentelemetry import trace

from .context import caller_role, correlation_id

_FIELDS = ("event", "patient_ref", "user_role", "operation", "duration_ms", "status", "error_code", "audit",
           "event_type", "event_id", "agent", "rule", "tool", "outcome", "resource", "action", "purpose",
           "subscription", "delivery_count", "test_group", "department", "path", "method", "reason")

SERVICE = {"name": "unknown"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        span = trace.get_current_span().get_span_context()
        out = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "service": SERVICE["name"],
            "event": getattr(record, "event", record.getMessage()),
            "message": record.getMessage(),
            "trace_id": format(span.trace_id, "032x") if span.is_valid else "",
            "correlation_id": getattr(record, "correlation_id", "") or correlation_id.get(),
        }
        role = getattr(record, "user_role", "") or caller_role.get()
        if role:
            out["user_role"] = role
        for f in _FIELDS:
            if f in ("event", "user_role"):
                continue
            v = getattr(record, f, None)
            if v is not None:
                out[f] = v
        if record.exc_info:
            out["exception"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


class ContextFilter(logging.Filter):
    """Adds correlation_id / user_role as record attributes so the Azure Monitor exporter
    stores them as custom dimensions (Properties.correlation_id in KQL)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "correlation_id", None):
            record.correlation_id = correlation_id.get()
        if not getattr(record, "user_role", None) and caller_role.get():
            record.user_role = caller_role.get()
        if not getattr(record, "event", None):
            record.event = record.getMessage()
        return True


def setup_logging(service: str, level: str = "INFO") -> None:
    SERVICE["name"] = service
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    h.addFilter(ContextFilter())
    root.addHandler(h)
    for noisy in ("uvicorn.access", "azure", "httpx", "httpcore", "mcp", "urllib3", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def log(event: str, level: int = logging.INFO, **fields) -> None:
    """Emit a structured event. Example: log('appointment.booked', patient_ref=ref, status=201)."""
    logging.getLogger("sh").log(level, event, extra={"event": event, **fields})
