"""Database per service: engine/session factory, shared platform tables (outbox, processed events,
audit log, failed work) and a scripted SQL migration runner (migrations/NNNN_*.sql)."""
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .config import settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON}


class Outbox(Base):
    __tablename__ = "outbox"
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    topic: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProcessedEvent(Base):
    __tablename__ = "processed_events"
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64))
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    """Append-only: who, role, what, when, why, from where. No clinical content."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(32))
    resource: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[str] = mapped_column(String(64))
    patient_ref: Mapped[str] = mapped_column(String(32), default="")
    purpose: Mapped[str] = mapped_column(String(64), default="")
    source: Mapped[str] = mapped_column(String(64), default="")
    outcome: Mapped[str] = mapped_column(String(16), default="allowed")
    correlation_id: Mapped[str] = mapped_column(String(32), default="")


class FailedWork(Base):
    """Work that needs follow-up (dead-lettered events, failed notifications, expired approvals)."""
    __tablename__ = "failed_work"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32))
    ref: Mapped[str] = mapped_column(String(64))
    error_code: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    redriven: Mapped[bool] = mapped_column(Boolean, default=False)


class SchemaMigration(Base):
    __tablename__ = "schema_migrations"
    version: Mapped[str] = mapped_column(String(64), primary_key=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    note: Mapped[str] = mapped_column(Text, default="")


_engine = None
_Session = None


def engine():
    global _engine, _Session
    if _engine is None:
        url = settings().database_url
        if not url:
            raise RuntimeError("DATABASE_URL is not configured")
        _engine = create_engine(url, pool_size=int(os.environ.get("DB_POOL_SIZE", "2")), max_overflow=int(os.environ.get("DB_MAX_OVERFLOW", "2")),
                                pool_pre_ping=True, pool_recycle=1800, connect_args={"connect_timeout": 5})
        try:
            from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

            SQLAlchemyInstrumentor().instrument(engine=_engine, enable_commenter=False)
        except Exception:
            pass
        _Session = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


@contextmanager
def session_scope():
    engine()
    s = _Session()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_session():
    """FastAPI dependency."""
    with session_scope() as s:
        yield s


def check_database() -> None:
    with engine().connect() as c:
        c.execute(text("select 1"))


def migrate(service_dir: str) -> list[str]:
    """Apply migrations/*.sql in order, once each, inside a transaction (advisory-locked so
    concurrent replicas do not race)."""
    applied = []
    mig_dir = Path(service_dir) / "migrations"
    files = sorted(mig_dir.glob("*.sql")) if mig_dir.exists() else []
    with engine().begin() as c:
        c.execute(text("select pg_advisory_xact_lock(424242)"))
        c.execute(text("create table if not exists schema_migrations (version varchar(64) primary key, "
                       "applied_at timestamptz default now(), note text default '')"))
        done = {r[0] for r in c.execute(text("select version from schema_migrations"))}
        for f in files:
            if f.stem in done:
                continue
            c.exec_driver_sql(f.read_text(encoding="utf-8"))
            c.execute(text("insert into schema_migrations(version, note) values (:v, :n)"),
                      {"v": f.stem, "n": f.name})
            applied.append(f.stem)
    if applied:
        logging.getLogger("sh").info("db.migrated", extra={"event": "db.migrated", "status": ",".join(applied)})
    return applied


def generate_initial_sql(metadata) -> str:
    """Used by scripts/gen_migrations.py to script the initial schema from the models."""
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex, CreateTable

    out = []
    for t in metadata.sorted_tables:
        if t.name == "schema_migrations":
            continue
        out.append(str(CreateTable(t, if_not_exists=True).compile(dialect=postgresql.dialect())).strip() + ";")
        for ix in t.indexes:
            out.append(str(CreateIndex(ix, if_not_exists=True).compile(dialect=postgresql.dialect())).strip() + ";")
    return "\n\n".join(out) + "\n"
