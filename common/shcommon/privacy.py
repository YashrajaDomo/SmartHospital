"""Pseudonymisation helpers (section 7.12): keyed hash patient references and masking."""
import hashlib
import hmac

from .config import settings


def patient_ref(patient_id: str | None) -> str:
    if not patient_id:
        return ""
    key = settings().patient_ref_key.encode() or b"local-dev-only"
    return "p_" + hmac.new(key, patient_id.encode(), hashlib.sha256).hexdigest()[:10]


def mask_phone(phone: str | None) -> str:
    if not phone:
        return ""
    return "*" * max(0, len(phone) - 3) + phone[-3:]


def mask_email(email: str | None) -> str:
    if not email or "@" not in email:
        return ""
    name, dom = email.split("@", 1)
    return name[:1] + "***@" + dom
