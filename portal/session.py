"""Signed, HttpOnly portal sessions.

JWT/MediNexa identity stays parked. This module gives the combined portal a
server-verified session so browser-supplied role headers can never grant access.
The cookie is signed with a server-side secret and is opaque to JavaScript.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any, Iterable

COOKIE_NAME = "dnyanai_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
_ROLE_DISPLAY = {
    "doctor": "Doctor",
    "patient": "Patient",
    "receptionist": "Receptionist",
    "admin": "Admin",
}

# A missing secret means sessions are invalidated by a restart. Deployments must
# set DNYANAI_SESSION_SECRET explicitly; only local development/test runs may
# fall back to an ephemeral key.
_DEV_ENVIRONMENTS = {"dev", "development", "local", "test", "testing"}
_CONFIGURED_SECRET = os.getenv("DNYANAI_SESSION_SECRET", "").strip()
_PORTAL_ENV = os.getenv("PORTAL_ENV", "").strip().lower()

if _CONFIGURED_SECRET:
    _SECRET = _CONFIGURED_SECRET
elif _PORTAL_ENV in _DEV_ENVIRONMENTS:
    _SECRET = secrets.token_urlsafe(48)
else:
    raise RuntimeError(
        "DNYANAI_SESSION_SECRET is required. Set it to a stable random value; "
        "otherwise sessions are invalidated on every restart. "
        "For local development, set PORTAL_ENV=dev."
    )


@dataclass(frozen=True, slots=True)
class Session:
    id: str
    username: str
    role: str
    name: str
    doctor_id: str | None = None
    patient_phone: str | None = None

    def public_user(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "fullName": self.name,
            "username": self.username,
            "email": "",
            "role": _ROLE_DISPLAY.get(self.role, self.role.title()),
            "doctorId": self.doctor_id,
            "patientPhone": self.patient_phone,
        }

    def trusted_headers(self) -> dict[str, str]:
        """Headers injected by the gateway; browser values are discarded."""
        headers = {
            "x-role": self.role,
            "x-actor-name": self.name,
            "x-user-id": self.id,
            "x-portal-session": "1",
        }
        if self.role == "doctor" and self.doctor_id:
            headers["x-doctor-id"] = str(self.doctor_id)
        if self.role == "patient" and self.patient_phone:
            headers["x-patient-phone"] = str(self.patient_phone)
        return headers


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def encode_session(session: Session) -> str:
    payload = {
        "v": 1,
        "id": session.id,
        "username": session.username,
        "role": session.role,
        "name": session.name,
        "doctor_id": session.doctor_id,
        "patient_phone": session.patient_phone,
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    body = _b64encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    signature = _b64encode(
        hmac.new(_SECRET.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    )
    return f"{body}.{signature}"


def decode_session(token: str | None) -> Session | None:
    if not token or "." not in token:
        return None
    body, signature = token.rsplit(".", 1)
    expected = _b64encode(
        hmac.new(_SECRET.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = json.loads(_b64decode(body).decode("utf-8"))
        if payload.get("v") != 1 or int(payload.get("exp", 0)) <= int(time.time()):
            return None
        role = str(payload.get("role", "")).lower()
        if role not in _ROLE_DISPLAY:
            return None
        return Session(
            id=str(payload.get("id") or ""),
            username=str(payload.get("username") or ""),
            role=role,
            name=str(payload.get("name") or "User"),
            doctor_id=payload.get("doctor_id") or None,
            patient_phone=payload.get("patient_phone") or None,
        )
    except (ValueError, TypeError, KeyError):
        return None


def _iter_cookie_headers(headers: Iterable[tuple[bytes, bytes]]) -> Iterable[str]:
    for key, value in headers:
        if key.lower() == b"cookie":
            yield value.decode("latin-1")


def session_from_scope(scope: dict[str, Any]) -> Session | None:
    """Read and verify the session cookie from an ASGI scope."""
    raw = "; ".join(_iter_cookie_headers(scope.get("headers", [])))
    if not raw:
        return None
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:
        return None
    morsel = jar.get(COOKIE_NAME)
    return decode_session(morsel.value) if morsel else None


def _cookie_samesite(secure: bool) -> str:
    """Use SameSite=None on HTTPS so the cookie survives a third-party iframe.

    Hugging Face (and other hosts) can embed the Space in an iframe on a
    different site. A SameSite=Lax cookie is not sent from that cross-site
    iframe, which makes login/signup look broken even though the session was
    created. SameSite=None requires Secure, so plain-HTTP dev keeps Lax.
    """
    return "none" if secure else "lax"


def attach_session(response: Any, session: Session, *, secure: bool) -> Any:
    response.set_cookie(
        COOKIE_NAME,
        encode_session(session),
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=secure,
        samesite=_cookie_samesite(secure),
        path="/",
    )
    return response


def clear_session(response: Any, *, secure: bool) -> Any:
    response.delete_cookie(
        COOKIE_NAME,
        path="/",
        httponly=True,
        secure=secure,
        samesite=_cookie_samesite(secure),
    )
    return response


def request_is_secure(request: Any) -> bool:
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if forwarded:
        return forwarded == "https"
    return request.url.scheme == "https"
