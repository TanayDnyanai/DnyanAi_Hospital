"""Portal auth and session-boundary tests.

Database access is mocked here so the suite never writes to Neon.
"""

from contextlib import nullcontext

from fastapi import HTTPException
from fastapi.testclient import TestClient

import portal.app as portal_app

import main as chatbot_main
from portal import auth
from portal.session import COOKIE_NAME, Session, encode_session


def make_client() -> TestClient:
    return TestClient(portal_app.app)


def test_password_hash_is_salted_and_verified() -> None:
    first = auth.hash_password("clinic-pass-123")
    second = auth.hash_password("clinic-pass-123")

    assert first != second
    assert "clinic-pass-123" not in first
    assert auth.verify_password("clinic-pass-123", first)
    assert not auth.verify_password("wrong-pass", first)


def test_login_rejects_invalid_user(monkeypatch) -> None:
    def fake_login(payload):
        raise HTTPException(401, "Invalid username or password. Please try again.")

    monkeypatch.setattr(portal_app, "login_user", fake_login)
    response = make_client().post(
        "/api/auth/login", json={"username": "nobody", "password": "wrong"}
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid username or password. Please try again."


def test_public_signup_cannot_create_staff() -> None:
    response = make_client().post(
        "/api/auth/signup",
        json={
            "fullName": "Fake Admin",
            "username": "fakeadmin",
            "email": "fakeadmin@test.com",
            "password": "secret123",
            "role": "Admin",
        },
    )

    assert response.status_code == 403
    assert "provisioned by the hospital" in response.json()["detail"]


def test_signup_creates_private_patient_profile(monkeypatch) -> None:
    statements: list[tuple[str, tuple]] = []

    class Result:
        def __init__(self, value):
            self.value = value

        def fetchone(self):
            return self.value

    class FakeConn:
        def execute(self, sql, params=()):
            statements.append((sql, tuple(params)))
            normalized = " ".join(sql.split())
            if "FROM users" in normalized and "lower(username)" in normalized:
                return Result(None)
            if "INSERT INTO users" in normalized:
                return Result(
                    {
                        "id": 77,
                        "name": "Signed Up Patient",
                        "username": "signedup",
                        "email": "signedup@test.com",
                        "role": "patient",
                    }
                )
            if "patient_phone FROM patient_profiles" in normalized:
                return Result({"patient_phone": f"PATIENT-{params[0]}"})
            return Result(None)

    class FakePool:
        def connection(self):
            return nullcontext(FakeConn())

    monkeypatch.setattr(auth, "_pool", lambda: FakePool())
    result = auth.signup_user(
        auth.SignupRequest(
            fullName="Signed Up Patient",
            username="signedup",
            email="signedup@test.com",
            password="secret123",
            role="Patient",
        )
    )

    assert result["user"]["patientPhone"] == "PATIENT-77"
    assert any("INSERT INTO patient_profiles" in sql for sql, _ in statements)
    assert any("UPDATE users SET phone" in sql for sql, _ in statements)


def test_signup_returns_created_user(monkeypatch) -> None:
    def fake_signup(payload):
        user = {
            "id": "9",
            "fullName": payload.fullName,
            "username": payload.username,
            "email": payload.email,
            "role": "Patient",
        }
        return {
            "user": user,
            "session": Session(
                id="9",
                username=payload.username,
                role="patient",
                name=payload.fullName,
            ),
        }

    monkeypatch.setattr(portal_app, "signup_user", fake_signup)
    response = make_client().post(
        "/api/auth/signup",
        json={
            "fullName": "Test Patient",
            "username": "patient99",
            "email": "patient99@test.com",
            "password": "secret123",
            "role": "Patient",
        },
    )

    assert response.status_code == 200
    assert response.json()["user"]["role"] == "Patient"
    assert COOKIE_NAME in response.cookies


def test_patient_shortcut_uses_backend(monkeypatch) -> None:
    def fake_patient():
        return {
            "user": {
                "id": "10",
                "fullName": "Patient Demo",
                "username": "patient_demo",
                "email": "",
                "role": "Patient",
            },
            "session": Session(
                id="10",
                username="patient_demo",
                role="patient",
                name="Patient Demo",
            ),
        }

    monkeypatch.setattr(portal_app, "patient_user", fake_patient)
    response = make_client().post("/api/auth/patient")

    assert response.status_code == 200
    assert response.json()["user"]["role"] == "Patient"
    assert COOKIE_NAME in response.cookies


def test_me_requires_session() -> None:
    assert make_client().get("/api/auth/me").status_code == 401


def test_calendar_api_requires_session() -> None:
    client = make_client()
    assert client.get("/calendar/api/meta").status_code == 401


def test_browser_role_header_cannot_escalate() -> None:
    client = make_client()
    session = Session(
        id="10",
        username="patient_demo",
        role="patient",
        name="Patient Demo",
        patient_phone="9876543210",
    )
    client.cookies.set(COOKIE_NAME, encode_session(session))

    # The injected patient role replaces the forged doctor/admin header.
    assert client.get("/calendar/api/meta", headers={"X-Role": "doctor"}).status_code == 200
    assert (
        client.get(
            "/calendar/api/admin/doctors", headers={"X-Role": "admin"}
        ).status_code
        == 403
    )


def test_browser_cannot_forge_chat_user_id(monkeypatch) -> None:
    monkeypatch.setattr(
        chatbot_main,
        "get_patient_memory",
        lambda store, user_id: {"owner": user_id},
    )
    client = make_client()
    session = Session(id="42", username="patient", role="patient", name="Patient")
    client.cookies.set(COOKIE_NAME, encode_session(session))

    response = client.get(
        "/chat/api/patient-memory/someone-else",
        headers={"X-User-Id": "999", "X-Role": "admin"},
    )

    assert response.status_code == 200
    assert response.json()["user_id"] == "42"


def test_logout_clears_session() -> None:
    client = make_client()
    session = Session(id="1", username="user", role="patient", name="User")
    client.cookies.set(COOKIE_NAME, encode_session(session))

    response = client.post("/api/auth/logout")
    assert response.status_code == 200
    assert "Max-Age=0" in response.headers.get("set-cookie", "")
    client.cookies.clear()
    assert client.get("/api/auth/me").status_code == 401
