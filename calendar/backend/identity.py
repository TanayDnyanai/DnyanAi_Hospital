"""Authenticated actor shared by the calendar API and JWT integration."""

from __future__ import annotations

from dataclasses import dataclass

from . import config


@dataclass(slots=True)
class Actor:
    """Request-scoped identity.

    In demo mode the role comes from the ``X-Role`` header. In integrated mode
    it is derived from a verified MediNexa JWT; browser-supplied role headers
    are then ignored completely.
    """

    role: str
    doctor_id: str | None = None
    name: str = ""
    username: str | None = None
    medinexa_user_id: str | None = None
    patient_phone: str | None = None
    trusted_session: bool = False

    @property
    def is_staff(self) -> bool:
        return self.role in config.STAFF_ROLES

    @property
    def is_booking_manager(self) -> bool:
        """Only staff can manage arbitrary appointments."""
        return self.role in config.STAFF_ROLES

    @property
    def can_manage_own_appointment(self) -> bool:
        return self.role == "patient" and bool(self.patient_phone)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def label(self) -> str:
        return self.name or self.username or self.role.capitalize()
