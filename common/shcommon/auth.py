"""JWT validation and role-based authorisation (defence in depth: the gateway validates
tokens, and every service validates again and enforces role + patient scope).
Deny by default; 401/403 are logged as access.denied audit events and counted in sh.auth.failures."""
import threading
import time
from dataclasses import dataclass
from typing import Optional

import httpx
import jwt
from fastapi import Request

from .config import settings
from .context import set_context
from .errors import AuthInvalid, Forbidden
from .logging import log
from .telemetry import inc

ROLES = ("patient", "receptionist", "doctor", "nurse", "lab_technician", "pharmacist",
         "billing_officer", "administrator", "sre", "service")
STAFF = ("receptionist", "doctor", "nurse", "lab_technician", "pharmacist", "billing_officer", "administrator")


@dataclass
class Caller:
    sub: str
    role: str
    patient_id: Optional[str] = None
    token: str = ""

    def can_access_patient(self, patient_id: str) -> bool:
        return self.role != "patient" or self.patient_id == patient_id


class _Jwks:
    def __init__(self):
        self.keys: dict = {}
        self.fetched = 0.0
        self.lock = threading.Lock()

    def key(self, kid: str):
        with self.lock:
            if kid not in self.keys or time.time() - self.fetched > 3600:
                r = httpx.get(settings().jwt_public_key_url, timeout=5)
                r.raise_for_status()
                self.keys = {k["kid"]: jwt.algorithms.RSAAlgorithm.from_jwk(k) for k in r.json()["keys"]}
                self.fetched = time.time()
            if kid not in self.keys:
                raise AuthInvalid("Unknown signing key")
            return self.keys[kid]


_jwks = _Jwks()


def decode_token(token: str) -> dict:
    s = settings()
    try:
        kid = jwt.get_unverified_header(token).get("kid", "")
        return jwt.decode(token, _jwks.key(kid), algorithms=["RS256"], audience=s.jwt_audience, issuer=s.jwt_issuer,
                          options={"require": ["exp", "sub", "role"]})
    except AuthInvalid:
        raise
    except jwt.ExpiredSignatureError:
        raise AuthInvalid("Token expired")
    except Exception:
        raise AuthInvalid("Invalid token")


def _deny(request: Request, status: int, reason: str, role: str = "") -> None:
    inc("sh.auth.failures", reason=reason, service=settings().service_name)
    log("access.denied", 30, audit=True, user_role=role or "anonymous", operation=f"{request.method} {request.url.path}",
        status=status, reason=reason)


def authenticate(request: Request) -> Caller:
    hdr = request.headers.get("authorization", "")
    if not hdr.lower().startswith("bearer "):
        _deny(request, 401, "missing_token")
        raise AuthInvalid("Missing bearer token")
    token = hdr[7:]
    try:
        claims = decode_token(token)
    except AuthInvalid as e:
        _deny(request, 401, "invalid_token" if "expired" not in e.message.lower() else "expired_token")
        raise
    caller = Caller(sub=claims["sub"], role=claims["role"], patient_id=claims.get("patient_id"), token=token)
    set_context(role=caller.role, token=token)
    return caller


def require_role(*roles: str):
    """FastAPI dependency: authenticated caller whose role is in `roles` (service accounts always allowed
    when 'service' is listed)."""

    def dep(request: Request) -> Caller:
        caller = authenticate(request)
        if caller.role not in roles:
            _deny(request, 403, "role_not_allowed", caller.role)
            raise Forbidden(f"Role '{caller.role}' may not perform this operation")
        return caller

    return dep


def require_patient_scope(request: Request, caller: Caller, patient_id: str) -> None:
    if not caller.can_access_patient(patient_id):
        _deny(request, 403, "patient_scope", caller.role)
        raise Forbidden("Patients may only access their own records")


# ---------- service account token for background work (event consumers) ----------
_svc = {"token": "", "exp": 0.0}
_svc_lock = threading.Lock()


def service_token() -> str:
    """Short-lived token for this service's own account (svc-<service>), used when there is no user
    request to forward (for example inside an event consumer)."""
    with _svc_lock:
        if _svc["token"] and _svc["exp"] - time.time() > 60:
            return _svc["token"]
        s = settings()
        r = httpx.post(f"{s.identity_url}/v1/auth/login",
                       json={"username": f"svc-{s.service_name.removesuffix('-service').removesuffix('-agent')}",
                             "password": s.service_account_password}, timeout=10)
        r.raise_for_status()
        body = r.json()
        _svc["token"], _svc["exp"] = body["access_token"], time.time() + body["expires_in"]
        return _svc["token"]
