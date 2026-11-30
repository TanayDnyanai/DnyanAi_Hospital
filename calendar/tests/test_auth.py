"""MediNexa JWT verification and role mapping tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import HTTPException

from backend import auth, config


SECRET = "test-jwt-secret-that-is-long-enough-for-hs384-checks"


def make_token(
    *,
    secret: str = SECRET,
    algorithm: str = "HS384",
    role: str = "DOCTOR",
    user_id: str = "42",
    expires_in: int = 300,
    **extra,
) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": "dr.raj",
        "role": role,
        "userId": user_id,
        "fullName": "Dr. Rajesh Sharma",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=expires_in)).timestamp()),
    }
    payload.update(extra)
    return jwt.encode(payload, secret, algorithm=algorithm)


class FakeSource:
    def __init__(self) -> None:
        self.doctor_id = "7"
        self.patient_phone = "9876543210"

    def get_doctor_id_by_medinexa_user_id(self, user_id: str) -> str | None:
        return self.doctor_id if user_id == "42" else None

    def get_patient_phone_by_medinexa_user_id(self, user_id: str) -> str | None:
        return self.patient_phone if user_id == "42" else None


@pytest.fixture()
def jwt_settings(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "jwt")
    monkeypatch.setattr(config, "JWT_SECRET", SECRET)
    monkeypatch.setattr(config, "JWT_ISSUER", None)
    monkeypatch.setattr(config, "JWT_AUDIENCE", None)
    monkeypatch.setattr(auth, "get_data_source", lambda: FakeSource())
    yield


def test_decode_accepts_hs384(jwt_settings):
    payload = auth.decode_token(make_token())
    assert payload["role"] == "DOCTOR"
    assert payload["userId"] == "42"


def test_decode_rejects_wrong_algorithm(jwt_settings):
    token = make_token(algorithm="HS256")
    with pytest.raises(HTTPException) as exc:
        auth.decode_token(token)
    assert exc.value.status_code == 401


def test_decode_rejects_expired_token(jwt_settings):
    token = make_token(expires_in=-60)
    with pytest.raises(HTTPException) as exc:
        auth.decode_token(token)
    assert exc.value.status_code == 401


def test_actor_maps_doctor(jwt_settings):
    payload = auth.decode_token(make_token())
    actor = auth.actor_from_payload(payload)
    assert actor.role == "doctor"
    assert actor.doctor_id == "7"
    assert actor.medinexa_user_id == "42"


def test_actor_maps_patient(jwt_settings):
    payload = auth.decode_token(make_token(role="PATIENT"))
    actor = auth.actor_from_payload(payload)
    assert actor.role == "patient"
    assert actor.patient_phone == "9876543210"


def test_actor_rejects_unsupported_role(jwt_settings):
    payload = auth.decode_token(make_token(role="NURSE"))
    with pytest.raises(HTTPException) as exc:
        auth.actor_from_payload(payload)
    assert exc.value.status_code == 403


def test_actor_rejects_unmapped_doctor(jwt_settings, monkeypatch):
    unmapped = FakeSource()
    unmapped.doctor_id = None
    monkeypatch.setattr(auth, "get_data_source", lambda: unmapped)
    payload = auth.decode_token(make_token())
    with pytest.raises(HTTPException) as exc:
        auth.actor_from_payload(payload)
    assert exc.value.status_code == 403


def test_me_requires_token(client, jwt_settings):
    response = client.get("/api/me")
    assert response.status_code == 401


def test_me_returns_verified_role(client, jwt_settings):
    response = client.get(
        "/api/me",
        headers={"Authorization": f"Bearer {make_token()}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "doctor"
    assert body["doctorId"] == "7"
    assert body["authMode"] == "jwt"
