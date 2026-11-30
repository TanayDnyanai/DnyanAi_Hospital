"""MediNexa JWT verification and role mapping.

MediNexa remains the only authentication provider. The calendar never trusts a
role or doctor id sent by the browser; both are derived from a verified JWT and
the calendar's own mapping tables.
"""

from __future__ import annotations

from typing import Any

import jwt
from fastapi import HTTPException, status

from . import config
from .datasource.factory import get_data_source
from .identity import Actor

# MediNexa role names are upper-case; calendar role names are lower-case.
MEDINEXA_ROLE_MAP = {
    "ADMIN": "admin",
    "DOCTOR": "doctor",
    "RECEPTIONIST": "receptionist",
    "PATIENT": "patient",
}


def bearer_token(authorization: str | None) -> str:
    """Extract a Bearer token, rejecting malformed authorization headers."""

    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization token required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Expected an Authorization: Bearer <token> header.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1].strip()


def decode_token(token: str) -> dict[str, Any]:
    """Verify signature, algorithm, expiry and optional issuer/audience."""

    secret = (config.JWT_SECRET or "").strip()
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="JWT_SECRET is not configured on the calendar.",
        )

    options: dict[str, Any] = {
        "require": ["exp", "role", "userId"],
        "verify_signature": True,
        "verify_exp": True,
        "verify_aud": bool(config.JWT_AUDIENCE),
        "verify_iss": bool(config.JWT_ISSUER),
    }

    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=["HS384"],
            audience=config.JWT_AUDIENCE or None,
            issuer=config.JWT_ISSUER or None,
            options=options,
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    return payload


def actor_from_payload(payload: dict[str, Any]) -> Actor:
    """Build an Actor from verified claims plus calendar-local mappings."""

    raw_role = str(payload.get("role") or "").strip().upper()
    role = MEDINEXA_ROLE_MAP.get(raw_role)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"MediNexa role '{raw_role or 'missing'}' has no calendar access.",
        )

    medinexa_user_id = str(payload.get("userId") or "").strip() or None
    if not medinexa_user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token is missing the userId claim.",
        )

    source = get_data_source()
    doctor_id: str | None = None
    patient_phone: str | None = None

    if role == "doctor":
        doctor_id = source.get_doctor_id_by_medinexa_user_id(medinexa_user_id)
        if not doctor_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This MediNexa user is not mapped to a calendar doctor profile.",
            )
    elif role == "patient":
        patient_phone = source.get_patient_phone_by_medinexa_user_id(medinexa_user_id)
        if not patient_phone:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This MediNexa user is not mapped to a calendar patient record.",
            )

    username = payload.get("sub")
    full_name = payload.get("fullName")

    return Actor(
        role=role,
        doctor_id=doctor_id,
        name=str(full_name) if full_name else "",
        username=str(username) if username else None,
        medinexa_user_id=medinexa_user_id,
        patient_phone=patient_phone,
    )


def actor_from_token(token: str) -> Actor:
    return actor_from_payload(decode_token(token))
