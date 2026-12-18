"""Event envelope (section 4.3), outbox writer + relay (publish reliably after commit),
and idempotent consumers with retry / dead-letter handling.

Backends:
  eventgrid - Azure Event Grid namespace topics, queue (pull) delivery, max delivery count 5,
              dead-letter to blob storage. Used in Azure.
  pgbus     - a small PostgreSQL-backed broker with the same semantics, used by docker compose.
With BUS_BACKEND=eventgrid and BUS_DATABASE_URL both set, pgbus is the automatic backup (_Failover).
"""
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from .config import settings
from .context import get_correlation_id, set_context
from .db import FailedWork, Outbox, ProcessedEvent, session_scope
from .logging import log
from .privacy import patient_ref
from .telemetry import current_traceparent, inc, observe, tracer

REQUIRED = ("event_id", "event_type", "event_version", "occurred_at", "producer", "correlation_id", "data")


def _catalog() -> dict:
    for p in (Path(__file__).resolve().parents[2] / "events" / "subscriptions.json",
              Path("/app/events/subscriptions.json")):
        if p.exists():
            return json.loads(p.read_text())
    raise RuntimeError("events/subscriptions.json not found")


CATALOG = _catalog()
TOPIC_OF = {t: topic for topic, types in CATALOG["topics"].items() for t in types}


def envelope(event_type: str, data: dict, patient_id: str | None = None, version: int = 1) -> dict:
    return {
        "event_id": uuid.uuid4().hex,
        "event_type": event_type,
        "event_version": version,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "producer": settings().service_name,
        "correlation_id": get_correlation_id(),
        "traceparent": current_traceparent(),
        "patient_ref": patient_ref(patient_id),
        "data": data,
    }


def add_event(session, event_type: str, data: dict, patient_id: str | None = None) -> dict:
    """Write the event to the outbox in the caller's transaction (outbox pattern).
    `data` must hold identifiers/references only - never names or clinical free text."""
    env = envelope(event_type, data, patient_id)
    session.add(Outbox(event_id=env["event_id"], topic=TOPIC_OF[event_type], event_type=event_type, payload=env))
    return env


# ------------------------------------------------------------------ backends
class _EventGrid:
    def __init__(self):
        from azure.identity import DefaultAzureCredential

        self.cred = DefaultAzureCredential(managed_identity_client_id=settings().azure_client_id or None)
        self.endpoint = settings().eventgrid_endpoint
        self._pubs, self._cons = {}, {}

    def publish(self, topic: str, env: dict) -> None:
        from azure.core.messaging import CloudEvent
        from azure.eventgrid import EventGridPublisherClient

        if topic not in self._pubs:
            self._pubs[topic] = EventGridPublisherClient(self.endpoint, self.cred, namespace_topic=topic)
        self._pubs[topic].send(CloudEvent(source=f"/smarthospital/{env['producer']}", type=env["event_type"],
                                          data=env, id=env["event_id"]))

    def _consumer(self, topic, sub):
        from azure.eventgrid import EventGridConsumerClient

        key = (topic, sub)
        if key not in self._cons:
            self._cons[key] = EventGridConsumerClient(self.endpoint, self.cred, namespace_topic=topic, subscription=sub)
        return self._cons[key]

    def receive(self, topic, sub, n=10, wait=10):
        out = []
        for d in self._consumer(topic, sub).receive(max_events=n, max_wait_time=wait):
            out.append((d.broker_properties.lock_token, d.broker_properties.delivery_count, d.event.data, d.event.type))
        return out

    def ack(self, topic, sub, token):
        self._consumer(topic, sub).acknowledge(lock_tokens=[token])

    def release(self, topic, sub, token, delay=10):
        self._consumer(topic, sub).release(lock_tokens=[token], release_delay=10 if delay <= 10 else 60)

    def dead_letter(self, topic, sub, token):
        self._consumer(topic, sub).reject(lock_tokens=[token])  # rejected -> dead-letter destination


class _PgBus:
    """Local development broker with topic fan-out, locks, delivery counts and a dead-letter status."""
    MAX_DELIVERY = 5

    def __init__(self):
        from sqlalchemy import create_engine, text

        self.text = text
        self.eng = create_engine(settings().bus_database_url, pool_size=2, max_overflow=2, pool_pre_ping=True)
        with self.eng.begin() as c:
            c.execute(text("select pg_advisory_xact_lock(777)"))
            c.execute(text("""create table if not exists bus_messages(
                id bigserial primary key, topic text, subscription text, event_type text, payload jsonb,
                delivery_count int default 0, locked_until timestamptz, status text default 'active',
                created_at timestamptz default now())"""))

    def publish(self, topic, env):
        subs = [s["name"] for s in CATALOG["subscriptions"] if s["topic"] == topic and env["event_type"] in s["types"]]
        with self.eng.begin() as c:
            for s in subs:
                c.execute(self.text("insert into bus_messages(topic, subscription, event_type, payload) "
                                    "values (:t,:s,:e,cast(:p as jsonb))"),
                          {"t": topic, "s": s, "e": env["event_type"], "p": json.dumps(env)})

    def receive(self, topic, sub, n=10, wait=10):
        with self.eng.begin() as c:
            rows = c.execute(self.text("""update bus_messages set delivery_count = delivery_count + 1,
                    locked_until = now() + interval '60 seconds' where id in (
                    select id from bus_messages where topic=:t and subscription=:s and status='active'
                    and (locked_until is null or locked_until < now()) order by id limit :n for update skip locked)
                    returning id, delivery_count, payload, event_type"""), {"t": topic, "s": sub, "n": n}).fetchall()
        if not rows:
            time.sleep(1.0)
        out = []
        for r in rows:
            if r[1] > self.MAX_DELIVERY:
                self.dead_letter(topic, sub, r[0])
                continue
            out.append((r[0], r[1], r[2], r[3]))
        return out

    def ack(self, topic, sub, token):
        with self.eng.begin() as c:
            c.execute(self.text("delete from bus_messages where id=:i"), {"i": token})

    def release(self, topic, sub, token, delay=10):
        with self.eng.begin() as c:
            c.execute(self.text(f"update bus_messages set locked_until = now() + interval '{int(delay)} seconds' "
                                "where id=:i"), {"i": token})

    def dead_letter(self, topic, sub, token):
        with self.eng.begin() as c:
            c.execute(self.text("update bus_messages set status='deadletter' where id=:i"), {"i": token})


class _Failover:
    """Event Grid first, the local PostgreSQL bus as backup (BUS_DATABASE_URL set alongside BUS_BACKEND=eventgrid).
    A publish that fails on Event Grid goes to the local bus and Event Grid is skipped for BUS_FAILOVER_COOLDOWN
    seconds (circuit breaker); consumers read both, so no event is lost while Azure is down. Lock tokens are
    tagged with the backend that delivered them, so ack/release/dead-letter go back to the right one."""

    def __init__(self, primary_factory, secondary):
        self._factory, self._primary = primary_factory, None
        self.secondary = secondary
        self.cooldown = int(os.environ.get("BUS_FAILOVER_COOLDOWN", "60"))
        self.down_until = 0.0

    def _up(self):
        if self.down_until > time.time():
            return None
        try:
            if self._primary is None:
                self._primary = self._factory()
            return self._primary
        except Exception as exc:
            self._trip("init", exc)
            return None

    def _trip(self, op, exc):
        self.down_until = time.time() + self.cooldown
        inc("sh.events.failover", op=op, service=settings().service_name)
        log("bus.failover", logging.WARNING, error_code="DEP_UNAVAILABLE", reason=type(exc).__name__, resource="eventgrid",
            status=f"local bus for {self.cooldown}s ({op})")

    def publish(self, topic, env):
        p = self._up()
        if p is not None:
            try:
                return p.publish(topic, env)
            except Exception as exc:
                self._trip("publish", exc)
        self.secondary.publish(topic, env)

    def receive(self, topic, sub, n=10, wait=10):
        out = []
        p = self._up()
        if p is not None:
            try:
                out = [(("eg", t), dc, raw, ty) for t, dc, raw, ty in p.receive(topic, sub, n, wait)]
            except Exception as exc:
                self._trip("receive", exc)
        return out + [(("pg", t), dc, raw, ty) for t, dc, raw, ty in self.secondary.receive(topic, sub, n, 0 if out else wait)]

    def _route(self, token):
        kind, tok = token
        return (self._primary if kind == "eg" else self.secondary), tok

    def ack(self, topic, sub, token):
        b, t = self._route(token)
        b.ack(topic, sub, t)

    def release(self, topic, sub, token, delay=10):
        b, t = self._route(token)
        b.release(topic, sub, t, delay)

    def dead_letter(self, topic, sub, token):
        b, t = self._route(token)
        b.dead_letter(topic, sub, t)


_bus = None
_bus_lock = threading.Lock()


def make_bus():
    s = settings()
    if s.bus_backend != "eventgrid":
        return _PgBus()
    if s.bus_database_url:  # local backup for Event Grid
        return _Failover(_EventGrid, _PgBus())
    return _EventGrid()


def bus():
    global _bus
    with _bus_lock:
        if _bus is None:
            _bus = make_bus()
        return _bus


def check_bus() -> None:
    bus()


# ------------------------------------------------------------------ outbox relay
def relay_once(limit: int = 50) -> int:
    from sqlalchemy import select

    sent = 0
    with session_scope() as s:
        rows = s.execute(select(Outbox).where(Outbox.status == "pending").order_by(Outbox.created_at)
                         .limit(limit).with_for_update(skip_locked=True)).scalars().all()
        for row in rows:
            env = row.payload
            ctx = TraceContextTextMapPropagator().extract({"traceparent": env.get("traceparent", "")})
            with tracer.start_as_current_span("event.publish", context=ctx, kind=trace.SpanKind.PRODUCER) as sp:
                sp.set_attribute("event_type", row.event_type)
                sp.set_attribute("event_id", row.event_id)
                sp.set_attribute("messaging.destination.name", row.topic)
                try:
                    bus().publish(row.topic, env)
                    row.status, row.sent_at = "sent", datetime.now(timezone.utc)
                    inc("sh.events.published", event_type=row.event_type, service=settings().service_name)
                    sent += 1
                except Exception as exc:
                    row.attempts += 1
                    sp.record_exception(exc)
                    log("event.publish_failed", logging.ERROR, error_code="EVENT_PUBLISH_FAILED",
                        event_type=row.event_type, event_id=row.event_id, reason=type(exc).__name__)
                    if row.attempts >= 10:
                        row.status = "failed"
    return sent


def start_relay(interval: float = 1.0) -> None:
    def loop():
        while True:
            try:
                n = relay_once()
            except Exception as exc:
                log("outbox.relay_error", logging.ERROR, error_code="EVENT_PUBLISH_FAILED", reason=type(exc).__name__)
                n = 0
                time.sleep(5)
            if not n:
                time.sleep(interval)

    threading.Thread(target=loop, daemon=True, name="outbox-relay").start()


def outbox_backlog() -> int:
    from sqlalchemy import func, select

    with session_scope() as s:
        return s.execute(select(func.count()).select_from(Outbox).where(Outbox.status == "pending")).scalar_one()


# ------------------------------------------------------------------ idempotent consumer
class PoisonMessage(Exception):
    """Raise from a handler for a message that can never succeed: it is dead-lettered at once."""


def validate_envelope(env) -> dict:
    if isinstance(env, (str, bytes)):
        env = json.loads(env)
    if not isinstance(env, dict) or any(k not in env for k in REQUIRED) or not isinstance(env["data"], dict):
        raise PoisonMessage("Malformed event envelope")
    return env


def _process(topic, sub, handlers, token, delivery_count, raw, ce_type):
    b = bus()
    svc = settings().service_name
    try:
        env = validate_envelope(raw)
    except Exception:
        b.dead_letter(topic, sub, token)
        inc("sh.events.dead_lettered", event_type=ce_type or "unknown", service=svc)
        log("event.dead_lettered", logging.ERROR, error_code="EVENT_DEAD_LETTER", event_type=ce_type or "unknown",
            subscription=sub, reason="malformed_envelope", delivery_count=delivery_count)
        with session_scope() as s:
            s.add(FailedWork(kind="dead_letter", ref=f"{topic}/{sub}", error_code="EVENT_DEAD_LETTER",
                             payload={"event_type": ce_type, "reason": "malformed_envelope"}))
        return
    etype = env["event_type"]
    ctx = TraceContextTextMapPropagator().extract({"traceparent": env.get("traceparent") or ""})
    token_ctx = otel_context.attach(ctx)
    set_context(cid=env["correlation_id"], role="service")
    try:
        with tracer.start_as_current_span("event.consume", kind=trace.SpanKind.CONSUMER) as sp:
            sp.set_attribute("event_type", etype)
            sp.set_attribute("event_id", env["event_id"])
            sp.set_attribute("delivery_count", delivery_count)
            sp.set_attribute("messaging.destination.name", topic)
            try:
                occurred = datetime.fromisoformat(env["occurred_at"])
                observe("sh.events.latency_ms", (datetime.now(timezone.utc) - occurred).total_seconds() * 1000,
                        event_type=etype)
            except Exception:
                pass
            with session_scope() as s:
                if s.get(ProcessedEvent, env["event_id"]):
                    b.ack(topic, sub, token)  # duplicate delivery - already done
                    log("event.duplicate_ignored", event_type=etype, event_id=env["event_id"], subscription=sub)
                    return
            handler = handlers.get(etype)
            try:
                if handler:
                    handler(env)
                with session_scope() as s:
                    if not s.get(ProcessedEvent, env["event_id"]):
                        s.add(ProcessedEvent(event_id=env["event_id"], event_type=etype))
                b.ack(topic, sub, token)
                inc("sh.events.consumed", event_type=etype, service=svc)
                log("event.consumed", event_type=etype, event_id=env["event_id"], subscription=sub,
                    patient_ref=env.get("patient_ref") or None, delivery_count=delivery_count)
            except PoisonMessage as exc:
                sp.record_exception(exc)
                b.dead_letter(topic, sub, token)
                inc("sh.events.dead_lettered", event_type=etype, service=svc)
                log("event.dead_lettered", logging.ERROR, error_code="EVENT_DEAD_LETTER", event_type=etype,
                    event_id=env["event_id"], subscription=sub, reason="poison")
                with session_scope() as s:
                    s.add(FailedWork(kind="dead_letter", ref=env["event_id"], error_code="EVENT_DEAD_LETTER",
                                     payload={"event_type": etype, "topic": topic, "subscription": sub}))
            except Exception as exc:
                sp.record_exception(exc)
                if delivery_count >= 5:
                    b.dead_letter(topic, sub, token)
                    inc("sh.events.dead_lettered", event_type=etype, service=svc)
                    log("event.dead_lettered", logging.ERROR, error_code="EVENT_DEAD_LETTER", event_type=etype,
                        event_id=env["event_id"], subscription=sub, reason=type(exc).__name__)
                    with session_scope() as s:
                        s.add(FailedWork(kind="dead_letter", ref=env["event_id"], error_code="EVENT_DEAD_LETTER",
                                         payload={"event_type": etype, "topic": topic, "subscription": sub,
                                                  "envelope": env}))
                else:
                    b.release(topic, sub, token, delay=min(60, 2 ** delivery_count))  # backoff
                    log("event.retry", logging.WARNING, event_type=etype, event_id=env["event_id"],
                        subscription=sub, delivery_count=delivery_count, reason=type(exc).__name__)
    finally:
        otel_context.detach(token_ctx)


def start_consumers(handlers: dict) -> None:
    """handlers: {event_type: fn(envelope)}. Subscribes this service (SUBSCRIPTION_NAME) to every topic in
    the catalogue that routes those event types to it."""
    sub = settings().subscription_name
    topics = sorted({s["topic"] for s in CATALOG["subscriptions"] if s["name"] == sub})
    if os.environ.get("DISABLE_CONSUMERS") == "1":
        return

    def loop(topic):
        while True:
            try:
                for token, dc, raw, ce_type in bus().receive(topic, sub):
                    _process(topic, sub, handlers, token, dc, raw, ce_type)
            except Exception as exc:
                log("consumer.error", logging.ERROR, error_code="DEP_UNAVAILABLE", subscription=sub,
                    reason=type(exc).__name__)
                time.sleep(5)

    for t in topics:
        threading.Thread(target=loop, args=(t,), daemon=True, name=f"consumer-{t}").start()
