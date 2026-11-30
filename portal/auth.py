"""Neon-backed username/password auth for the combined portal.

This is deliberately separate from MediNexa JWT identity. It gives the local
portal real accounts, real password verification, and readable failure messages
while the JWT bridge stays parked.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from typing import Any

import psycopg
from fastapi import HTTPException
from psycopg import InterfaceError, OperationalError, rows
from psycopg.errors import UniqueViolation
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import BaseModel, Field, field_validator

from backend import config
from portal.session import Session

ALLOWED_ROLES = {"doctor", "patient", "receptionist", "admin"}
PUBLIC_SIGNUP_ROLE = "patient"
RESERVED_USERNAMES = {"patient_demo", "admin", "doctor", "receptionist"}
ROLE_DISPLAY = {
    "doctor": "Doctor",
    "patient": "Patient",
    "receptionist": "Receptionist",
    "admin": "Admin",
}
DEMO_PATIENT_USERNAME = "patient_demo"
PBKDF2_ITERATIONS = 150_000

_RETRY_ERRORS = (OperationalError, InterfaceError, PoolTimeout)

AUTH_SCHEMA = """
ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT;

-- Recreate as plain expression indexes so ON CONFLICT (lower(username)) is
-- inferable. Postgres still allows multiple NULLs in a unique index.
DROP INDEX IF EXISTS uq_users_username_lower;
CREATE UNIQUE INDEX uq_users_username_lower ON users (lower(username));

DROP INDEX IF EXISTS uq_users_email_lower;
CREATE UNIQUE INDEX uq_users_email_lower ON users (lower(email));
"""

_POOL: ConnectionPool | None = None


class SignupRequest(BaseModel):
    fullName: str = Field(min_length=1, max_length=120)
    username: str = Field(min_length=3, max_length=50)
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=6, max_length=200)
    role: str

    @field_validator("fullName", "username", "email", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("role", mode="before")
    @classmethod
    def _normalize_role(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower().replace(" ", "_")
        return value

    @field_validator("email")
    @classmethod
    def _email_shape(cls, value: str) -> str:
        if "@" not in value or "." not in value.rsplit("@", 1)[-1]:
            raise ValueError("Enter a valid email address.")
        return value.lower()

    @field_validator("role")
    @classmethod
    def _role_allowed(cls, value: str) -> str:
        if value not in ALLOWED_ROLES:
            raise ValueError("Choose a valid role.")
        return value


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=200)

    @field_validator("username", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str | None) -> bool:
    if not encoded:
        return False
    try:
        algorithm, iterations, salt_hex, digest_hex = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iterations),
        )
        return hmac.compare_digest(candidate.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def _dsn() -> str:
    return (config.NEON_DATABASE_URL or config.NEON_DATABASE_URL_UNPOOLED).strip()


def _ddl_dsn() -> str:
    return (config.NEON_DATABASE_URL_UNPOOLED or config.NEON_DATABASE_URL).strip()


def init_auth_schema() -> None:
    """Add the portal-only columns to the existing Neon users table."""
    dsn = _ddl_dsn()
    if not dsn:
        return
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(AUTH_SCHEMA)


def _pool() -> ConnectionPool:
    global _POOL
    if _POOL is None:
        dsn = _dsn()
        if not dsn:
            raise HTTPException(
                status_code=503, detail="Database is not configured. Please try again later."
            )
        _POOL = ConnectionPool(
            conninfo=dsn,
            kwargs={"row_factory": rows.dict_row, "autocommit": True},
            min_size=1,
            max_size=4,
            timeout=15,
            open=True,
            check=ConnectionPool.check_connection,
        )
    return _POOL


def close_auth_pool() -> None:
    global _POOL
    if _POOL is not None:
        _POOL.close()
        _POOL = None


def _with_retry(operation: Any) -> Any:
    """Hide brief Neon/DNS hiccups behind one retry before failing cleanly."""
    for attempt in range(3):
        try:
            return operation()
        except _RETRY_ERRORS:
            if attempt == 2:
                raise HTTPException(
                    status_code=503,
                    detail="Database is temporarily unavailable. Please try again.",
                ) from None
            time.sleep(0.25 * (attempt + 1))


def _identity_links(conn: Any, user_id: Any, role: str) -> tuple[str | None, str | None]:
    """Resolve the calendar doctor id / patient phone from the shared tables."""
    doctor_id = None
    patient_phone = None
    if role == "doctor" and user_id is not None:
        row = conn.execute(
            "SELECT id FROM doctor_profiles WHERE user_id = %s LIMIT 1", (user_id,)
        ).fetchone()
        if row:
            doctor_id = str(row["id"])
    elif role == "patient" and user_id is not None:
        row = conn.execute(
            "SELECT patient_phone FROM patient_profiles WHERE user_id = %s LIMIT 1",
            (str(user_id),),
        ).fetchone()
        if row:
            patient_phone = str(row["patient_phone"] or "")
    return doctor_id, patient_phone or None


def _links_for_row(conn: Any, row: dict[str, Any]) -> tuple[str | None, str | None]:
    role = str(row.get("role") or "patient").lower()
    doctor_id, patient_phone = _identity_links(conn, row.get("id"), role)
    if role == "patient" and not patient_phone:
        patient_phone = str(row.get("phone") or "") or None
    return doctor_id, patient_phone


def _public_user(row: dict[str, Any], doctor_id: str | None = None, patient_phone: str | None = None) -> dict[str, Any]:
    role = str(row.get("role") or "patient").lower()
    return {
        "id": str(row.get("id") or ""),
        "fullName": row.get("name") or "User",
        "username": row.get("username") or row.get("email") or row.get("name") or "user",
        "email": row.get("email") or "",
        "role": ROLE_DISPLAY.get(role, role.title()),
        "doctorId": doctor_id,
        "patientPhone": patient_phone,
    }


def session_from_user(row: dict[str, Any], conn: Any) -> Session:
    role = str(row.get("role") or "patient").lower()
    doctor_id, patient_phone = _links_for_row(conn, row)
    return Session(
        id=str(row.get("id") or ""),
        username=str(row.get("username") or row.get("email") or row.get("name") or "user"),
        role=role,
        name=str(row.get("name") or "User"),
        doctor_id=doctor_id,
        patient_phone=patient_phone,
    )


def _fetch_by_identity(conn: Any, username: str, email: str = "") -> dict[str, Any] | None:
    return conn.execute(
        """
        SELECT id, name, username, email, role, password_hash, active
        FROM users
        WHERE lower(username) = %s
           OR (%s <> '' AND email IS NOT NULL AND lower(email) = %s)
        LIMIT 1
        """,
        (username.lower(), email.lower(), email.lower()),
    ).fetchone()


def signup_user(payload: SignupRequest) -> dict[str, Any]:
    if payload.role != PUBLIC_SIGNUP_ROLE:
        raise HTTPException(
            status_code=403,
            detail="Staff accounts are provisioned by the hospital. Please choose Patient.",
        )
    if payload.username.lower() in RESERVED_USERNAMES:
        raise HTTPException(
            status_code=409, detail="That username is reserved. Please choose another."
        )

    def operation() -> dict[str, Any]:
        with _pool().connection() as conn:
            if _fetch_by_identity(conn, payload.username, payload.email):
                raise HTTPException(
                    status_code=409, detail="That username or email is already registered."
                )

            try:
                row = conn.execute(
                    """
                    INSERT INTO users (name, username, email, role, password_hash, active)
                    VALUES (%s, %s, %s, %s, %s, TRUE)
                    RETURNING id, name, username, email, role
                    """,
                    (
                        payload.fullName,
                        payload.username.lower(),
                        payload.email.lower(),
                        PUBLIC_SIGNUP_ROLE,
                        hash_password(payload.password),
                    ),
                ).fetchone()

                # Public signups are patients. Give each one a private profile key so
                # calendar scoping and chatbot memory have a stable identity, without
                # exposing anyone else's appointments.
                patient_key = f"PATIENT-{row['id']}"
                conn.execute(
                    "UPDATE users SET phone = %s WHERE id = %s",
                    (patient_key, row["id"]),
                )
                conn.execute(
                    """
                    INSERT INTO patient_profiles (user_id, patient_name, patient_phone)
                    VALUES (%s, %s, %s)
                    ON CONFLICT DO NOTHING
                    """,
                    (str(row["id"]), payload.fullName, patient_key),
                )
            except UniqueViolation:
                raise HTTPException(
                    status_code=409, detail="That username or email is already registered."
                ) from None

            doctor_id, patient_phone = _links_for_row(conn, row)
            return {
                "user": _public_user(row, doctor_id, patient_phone),
                "session": session_from_user(row, conn),
            }

    return _with_retry(operation)


def login_user(payload: LoginRequest) -> dict[str, Any]:
    def operation() -> dict[str, Any]:
        with _pool().connection() as conn:
            row = _fetch_by_identity(conn, payload.username)
            if (
                not row
                or not row.get("active")
                or not verify_password(payload.password, row.get("password_hash"))
            ):
                raise HTTPException(
                    status_code=401,
                    detail="Invalid username or password. Please try again.",
                )
            doctor_id, patient_phone = _links_for_row(conn, row)
            return {
                "user": _public_user(row, doctor_id, patient_phone),
                "session": session_from_user(row, conn),
            }

    return _with_retry(operation)


def patient_user() -> dict[str, Any]:
    """Create-or-return the credential-free demo patient used by the shortcut."""

    def operation() -> dict[str, Any]:
        with _pool().connection() as conn:
            row = _fetch_by_identity(conn, DEMO_PATIENT_USERNAME)
            if row and str(row.get("role") or "").lower() != "patient":
                # Recover from any earlier account that reserved this username.
                conn.execute(
                    """
                    UPDATE users
                    SET name = 'Patient Demo', role = 'patient', password_hash = %s,
                        active = TRUE
                    WHERE id = %s
                    """,
                    (hash_password(os.urandom(16).hex()), row.get("id")),
                )
                row = _fetch_by_identity(conn, DEMO_PATIENT_USERNAME)

            if not row:
                try:
                    conn.execute(
                        """
                        INSERT INTO users (name, username, role, password_hash, active)
                        VALUES (%s, %s, 'patient', %s, TRUE)
                        ON CONFLICT (lower(username)) DO NOTHING
                        """,
                        (
                            "Patient Demo",
                            DEMO_PATIENT_USERNAME,
                            hash_password(os.urandom(16).hex()),
                        ),
                    )
                except UniqueViolation:
                    pass

                row = _fetch_by_identity(conn, DEMO_PATIENT_USERNAME)
                if not row:
                    raise HTTPException(
                        status_code=503,
                        detail="Could not start the patient session. Please try again.",
                    ) from None

            doctor_id, patient_phone = _links_for_row(conn, row)
            return {
                "user": _public_user(row, doctor_id, patient_phone),
                "session": session_from_user(row, conn),
            }

    return _with_retry(operation)
