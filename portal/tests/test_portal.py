"""Smoke tests for the combined front door."""

from fastapi.testclient import TestClient

from portal.app import app

client = TestClient(app)


def test_portal_serves_toggle_page() -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "appSwitch" in response.text
    assert 'id="calendarFrame"' in response.text
    assert 'id="chatFrame"' in response.text
    assert "roleToCalendar" in response.text
    assert 'const lockRole = roleKey !== "admin"' in response.text
    assert 'if (lockRole) params.set("locked", "1")' in response.text


def test_both_apps_are_mounted() -> None:
    assert client.get("/health").json()["apps"] == ["calendar", "chatbot"]
    assert client.get("/calendar/health").status_code == 200
    assert client.get("/chat/health").status_code == 200


def test_calendar_assets_are_reachable_through_portal() -> None:
    response = client.get("/calendar/static/css/app.css")
    assert response.status_code == 200
    assert "Responsive" in response.text


def test_login_and_signup_pages_are_served() -> None:
    login = client.get("/login/")
    signup = client.get("/signup/")

    assert login.status_code == 200
    assert 'id="loginForm"' in login.text
    assert 'id="patientLoginBtn"' in login.text
    assert "Login as Patient" in login.text
    assert 'class="auth-divider"' in login.text
    assert "/api/auth/login" in login.text
    assert "/api/auth/patient" in login.text
    assert "dnyanai.users" not in login.text
    assert signup.status_code == 200
    assert 'id="signupForm"' in signup.text
    assert "/api/auth/signup" in signup.text
    assert 'value="Patient"' in signup.text
    assert 'value="Doctor"' not in signup.text
    assert 'value="Receptionist"' not in signup.text
    assert 'value="Admin"' not in signup.text
    assert "Nurse" not in signup.text
    assert "Lab Technician" not in signup.text
    assert "Pharmacist" not in signup.text
    assert "Accountant" not in signup.text


def test_portal_auth_assets_are_reachable() -> None:
    response = client.get("/portal-static/auth.css")
    assert response.status_code == 200
    assert ".auth-card" in response.text


def test_calendar_role_lock_is_served() -> None:
    response = client.get("/calendar/static/js/app.js")
    assert response.status_code == 200
    assert "state.roleLocked" in response.text
    assert 'params.get("locked")' in response.text
