"""Request-scoped actor resolution.

Demo mode keeps the original ``X-Role`` switcher for local development.
Integrated mode derives the actor solely from a verified MediNexa JWT; browser
headers are ignored, so a user cannot grant themselves a role.
"""

from __future__ import annotations

from fastapi import Header, HTTPException

from . import auth, config
from .identity import Actor  # re-exported so existing routers keep working

__all__ = ["Actor", "get_actor", "require_admin", "require_staff"]


def get_actor(
    authorization: str | None = Header(default=None),
    x_role: str | None = Header(default=None),
    x_doctor_id: str | None = Header(default=None),
    x_actor_name: str | None = Header(default=None),
    x_patient_phone: str | None = Header(default=None),
    x_portal_session: str | None = Header(default=None),
) -> Actor:
    if config.AUTH_MODE == "jwt":
        return auth.actor_from_token(auth.bearer_token(authorization))

    role = (x_role or "patient").strip().lower()
    if role not in config.ROLES:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown role '{role}'. Expected one of {', '.join(config.ROLES)}.",
        )
    if role == "doctor" and not x_doctor_id:
        raise HTTPException(
            status_code=400,
            detail="The doctor role requires the X-Doctor-Id header.",
        )
    return Actor(
        role=role,
        doctor_id=x_doctor_id if role == "doctor" else None,
        name=(x_actor_name or "").strip(),
        patient_phone=(x_patient_phone or "").strip() or None,
        trusted_session=(x_portal_session or "").strip().lower() in {"1", "true", "yes"},
    )


def require_staff(actor: Actor) -> None:
    if not actor.is_staff:
        raise HTTPException(
            status_code=403,
            detail="Only receptionists and admins can perform this action.",
        )


def require_admin(actor: Actor) -> None:
    if not actor.is_admin:
        raise HTTPException(
            status_code=403,
            detail="Only admins can perform this action.",
        )
