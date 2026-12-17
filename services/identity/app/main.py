"""Identity and Access service: sign-in, RS256 JWT issue (short lifetime), JWKS, roles, sign-in audit."""
import base64
import os
import time
import uuid
from pathlib import Path

import re
from datetime import date

import bcrypt
import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Boolean, String, select
from sqlalchemy.orm import Mapped, mapped_column

from shcommon.app import create_app
from shcommon.audit import audit
from shcommon.auth import ROLES, Caller, require_role
from shcommon.config import settings
from shcommon.db import Base, get_session, session_scope
from shcommon.context import get_correlation_id
from shcommon.errors import AuthInvalid, ConfigError, Conflict, DependencyUnavailable, ValidationFailed
from shcommon.logging import log
from shcommon.synthetic import SERVICE_ACCOUNTS, USERS
from shcommon.telemetry import inc

TOKEN_TTL = int(os.environ.get("TOKEN_TTL_SECONDS", "1800"))


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(32))
    display_name: Mapped[str] = mapped_column(String(100))
    patient_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    doctor_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


def _key():
    pem = os.environ.get("JWT_PRIVATE_KEY", "")
    if not pem:
        raise ConfigError("JWT_PRIVATE_KEY not configured")
    if "BEGIN" not in pem:
        pem = base64.b64decode(pem).decode()
    return serialization.load_pem_private_key(pem.encode(), password=None)


KID = "sh-key-1"


def _hash(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=10)).decode()


def seed() -> None:
    demo_pw = os.environ.get("DEMO_USER_PASSWORD", "")
    svc_pw = settings().service_account_password
    with session_scope() as s:
        existing = {u.username for u in s.execute(select(User)).scalars()}
        if demo_pw:
            h = _hash(demo_pw)
            for uname, (role, disp, pid, did) in USERS.items():
                if uname not in existing:
                    s.add(User(id=f"U-{uuid.uuid4().hex[:8]}", username=uname, password_hash=h, role=role,
                               display_name=disp, patient_id=pid, doctor_id=did))
        if svc_pw:
            h = _hash(svc_pw)
            for name in SERVICE_ACCOUNTS:
                if f"svc-{name}" not in existing:
                    s.add(User(id=f"S-{name}", username=f"svc-{name}", password_hash=h, role="service",
                               display_name=f"service account {name}"))


router = APIRouter(prefix="/v1", tags=["auth"])
wk = APIRouter(tags=["jwks"])


class LoginIn(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=1, max_length=128)


@router.post("/auth/login")
def login(body: LoginIn, request: Request, s=Depends(get_session, scope="function")):
    u = s.execute(select(User).where(User.username == body.username)).scalar_one_or_none()
    if not u or not u.active or not bcrypt.checkpw(body.password.encode(), u.password_hash.encode()):
        inc("sh.auth.failures", reason="bad_credentials", service="identity-service")
        log("auth.login_failed", 30, audit=True, reason="bad_credentials", status=401)
        s.add(_audit_row(None, "login_failed", request))
        raise AuthInvalid("Invalid username or password")
    now = int(time.time())
    claims = {"sub": u.id, "role": u.role, "name": u.display_name, "iss": settings().jwt_issuer,
              "aud": settings().jwt_audience, "iat": now, "exp": now + TOKEN_TTL, "jti": uuid.uuid4().hex}
    if u.patient_id:
        claims["patient_id"] = u.patient_id
    if u.doctor_id:
        claims["doctor_id"] = u.doctor_id
    token = jwt.encode(claims, _key(), algorithm="RS256", headers={"kid": KID})
    if u.role != "service":
        audit(s, Caller(sub=u.id, role=u.role), "login", "session", u.id, purpose="sign-in", request=request)
        log("auth.login_succeeded", user_role=u.role, status=200)
    return {"access_token": token, "token_type": "Bearer", "expires_in": TOKEN_TTL,
            "user": {"id": u.id, "role": u.role, "name": u.display_name, "patient_id": u.patient_id,
                     "doctor_id": u.doctor_id}}


class RegisterIn(BaseModel):
    """Public self-registration. Always creates a PATIENT account: any 'role' field is rejected (extra='forbid')."""
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9._-]+$")
    password: str = Field(min_length=10, max_length=128)
    first_name: str = Field(min_length=1, max_length=60)
    last_name: str = Field(min_length=1, max_length=60)
    date_of_birth: date
    gender: str = Field(pattern="^(female|male|other)$")
    phone: str = Field(pattern=r"^\+?[0-9\- ]{7,20}$")
    email: str = Field(default="", max_length=120, pattern=r"^$|^[^@\s]+@[^@\s]+\.[^@\s]+$")

    @field_validator("password")
    @classmethod
    def strong(cls, v: str) -> str:
        if not (re.search(r"[A-Za-z]", v) and re.search(r"\d", v)):
            raise ValueError("password must contain letters and digits")
        return v

    @field_validator("date_of_birth")
    @classmethod
    def past(cls, v: date) -> date:
        if v >= date.today() or v.year < 1900:
            raise ValueError("date_of_birth must be a past date")
        return v


def _service_token() -> str:
    """Short-lived service token signed by identity itself, used only to create the patient record."""
    now = int(time.time())
    claims = {"sub": "S-identity", "role": "service", "name": "svc-identity", "iss": settings().jwt_issuer,
              "aud": settings().jwt_audience, "iat": now, "exp": now + 60, "jti": uuid.uuid4().hex}
    return jwt.encode(claims, _key(), algorithm="RS256", headers={"kid": KID})


@router.post("/auth/register", status_code=201)
def register(body: RegisterIn, request: Request, s=Depends(get_session, scope="function")):
    uname = body.username.lower()
    if s.execute(select(User).where(User.username == uname)).scalar_one_or_none():
        raise Conflict("That username is already taken", "USERNAME_TAKEN")
    try:
        r = httpx.post(f"{settings().url('patient')}/v1/patients", timeout=15, headers={
            "authorization": f"Bearer {_service_token()}", "x-correlation-id": get_correlation_id()},
            json={**body.model_dump(include={"first_name", "last_name", "phone", "email", "gender"}),
                  "date_of_birth": body.date_of_birth.isoformat(), "preferred_channel": "email" if body.email else "sms"})
    except httpx.HTTPError:
        raise DependencyUnavailable("Registration is temporarily unavailable")
    if r.status_code == 409:
        raise Conflict("A patient record with these details already exists - please contact the front desk", "DUPLICATE_PATIENT")
    if r.status_code == 422:
        raise ValidationFailed("Some details are invalid")
    if r.status_code != 201:
        raise DependencyUnavailable("Registration is temporarily unavailable")
    pid = r.json()["id"]
    u = User(id=f"U-{uuid.uuid4().hex[:8]}", username=uname, password_hash=_hash(body.password), role="patient",
             display_name=f"{body.first_name} {body.last_name}", patient_id=pid)
    s.add(u)
    s.flush()
    audit(s, Caller(sub=u.id, role="patient", patient_id=pid), "create", "account", u.id, pid, purpose="self-registration", request=request)
    inc("sh.auth.registrations", role="patient")
    log("auth.registered", user_role="patient", status=201)
    return {"id": u.id, "username": u.username, "role": "patient", "patient_id": pid}


def _audit_row(caller, action, request):
    from shcommon.db import AuditLog

    return AuditLog(actor=caller.sub if caller else "unknown", role=caller.role if caller else "anonymous",
                    action=action, resource="session", resource_id="-", purpose="sign-in",
                    source=(request.client.host if request.client else ""), outcome="denied")


@router.get("/auth/me")
def me(caller: Caller = Depends(require_role(*ROLES)), s=Depends(get_session, scope="function")):
    u = s.get(User, caller.sub)
    return {"id": caller.sub, "role": caller.role, "name": u.display_name if u else "", "patient_id": caller.patient_id,
            "doctor_id": u.doctor_id if u else None}


@router.get("/roles")
def roles(caller: Caller = Depends(require_role(*ROLES))):
    return {"roles": [r for r in ROLES if r != "service"]}


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=128)
    role: str
    display_name: str = Field(max_length=100)
    patient_id: str | None = None


@router.post("/users", status_code=201)
def create_user(body: UserIn, request: Request, caller: Caller = Depends(require_role("administrator")),
                s=Depends(get_session, scope="function")):
    if body.role not in ROLES or body.role == "service":
        raise AuthInvalid("Unknown role")
    if s.execute(select(User).where(User.username == body.username)).scalar_one_or_none():
        raise Conflict("Username taken")
    u = User(id=f"U-{uuid.uuid4().hex[:8]}", username=body.username, password_hash=_hash(body.password),
             role=body.role, display_name=body.display_name, patient_id=body.patient_id)
    s.add(u)
    audit(s, caller, "create", "user", u.id, purpose="user-admin", request=request)
    return {"id": u.id, "username": u.username, "role": u.role}


@wk.get("/.well-known/jwks.json")
def jwks():
    pub = _key().public_key().public_numbers()

    def b64(n: int) -> str:
        return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()

    return {"keys": [{"kty": "RSA", "kid": KID, "use": "sig", "alg": "RS256", "n": b64(pub.n), "e": b64(pub.e)}]}


app = create_app("identity-service", str(Path(__file__).resolve().parents[1]), [router, wk], on_startup=seed,
                 description="Sign-in, JWT issue, roles and access audit")
