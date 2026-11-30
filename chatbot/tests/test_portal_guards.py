"""Chatbot guards when it is mounted behind the portal gateway."""

from __future__ import annotations

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

import main as chatbot_main
from main import app as chatbot_app


def _client() -> TestClient:
    # No context manager: lifespan would open the real database/scheduler.
    return TestClient(chatbot_app)


def test_patient_chat_ignores_browser_supplied_user_id(monkeypatch) -> None:
    seen: dict[str, str] = {}

    class FakeGraph:
        def invoke(self, state, config):
            seen.update(config["configurable"])
            return {"messages": [AIMessage(content="ok")]}

    monkeypatch.setattr(chatbot_main, "graph", FakeGraph())
    response = _client().post(
        "/chat",
        headers={"X-Role": "patient", "X-User-Id": "42"},
        json={
            "session_id": "session-1",
            "user_id": "someone-else",
            "message": "hello",
        },
    )

    assert response.status_code == 200
    assert seen["user_id"] == "42"


def test_patient_memory_ignores_path_user_id(monkeypatch) -> None:
    monkeypatch.setattr(
        chatbot_main,
        "get_patient_memory",
        lambda store, user_id: {"owner": user_id},
    )
    response = _client().get(
        "/api/patient-memory/someone-else",
        headers={"X-Role": "patient", "X-User-Id": "42"},
    )

    assert response.status_code == 200
    assert response.json() == {"user_id": "42", "memory": {"owner": "42"}}


def test_chat_rejects_untrusted_role(monkeypatch) -> None:
    def fail(*args, **kwargs):
        raise AssertionError("graph should not be called")

    monkeypatch.setattr(chatbot_main.graph, "invoke", fail)
    response = _client().post(
        "/chat",
        json={"session_id": "s", "user_id": "u", "message": "hello"},
    )
    assert response.status_code == 403


def test_staff_appointment_mutations_require_staff(monkeypatch) -> None:
    called = []
    monkeypatch.setattr(
        chatbot_main.database,
        "mark_no_show",
        lambda appointment_id, reason=None: called.append(appointment_id)
        or {"success": True},
    )
    client = _client()

    denied = client.post(
        "/appointments/7/no-show", headers={"X-Role": "patient"}
    )
    allowed = client.post("/appointments/7/no-show", headers={"X-Role": "admin"})

    assert denied.status_code == 403
    assert allowed.status_code == 200
    assert called == [7]


def test_notifications_due_is_staff_only(monkeypatch) -> None:
    schedule = {"date": "2026-11-30", "doctors": []}
    monkeypatch.setattr(chatbot_main.database, "get_daily_schedule", lambda date: schedule)
    client = _client()

    assert client.get("/api/notifications/due", headers={"X-Role": "patient"}).status_code == 403
    response = client.get("/api/notifications/due", headers={"X-Role": "receptionist"})
    assert response.status_code == 200


def test_patient_schedule_is_redacted(monkeypatch) -> None:
    schedule = {
        "date": "2026-11-30",
        "doctors": [
            {
                "slots": [
                    {
                        "status": "Confirmed",
                        "patient_name": "Private Patient",
                        "patient_phone": "9000000001",
                        "notification_status": "pending",
                    },
                    {"status": "AVAILABLE"},
                ]
            }
        ],
    }
    monkeypatch.setattr(chatbot_main.database, "get_daily_schedule", lambda date: schedule)
    response = _client().get("/api/schedule", headers={"X-Role": "patient"})

    assert response.status_code == 200
    booked = response.json()["doctors"][0]["slots"][0]
    assert booked["patient_name"] == "Appointment"
    assert booked["patient_phone"] == ""
    assert booked["notification_status"] is None


def test_webhook_rejects_missing_signature() -> None:
    response = _client().post(
        "/webhooks/whatsapp",
        json={"text": "yes", "appointment_id": 1},
    )
    assert response.status_code == 401


def test_webhook_accepts_valid_meta_signature(monkeypatch) -> None:
    import hashlib
    import hmac
    import json

    monkeypatch.setenv("META_APP_SECRET", "webhook-test-secret")
    monkeypatch.setattr(chatbot_main.database, "update_notification_status", lambda *a, **k: None)
    monkeypatch.setattr(chatbot_main.notifications, "send_whatsapp_message", lambda *a, **k: {"ok": True})

    body = json.dumps(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {"from": "9000000001", "text": {"body": "yes"}}
                                ]
                            }
                        }
                    ]
                }
            ],
            "appointment_id": 7,
        }
    ).encode()
    signature = "sha256=" + hmac.new(
        b"webhook-test-secret", body, hashlib.sha256
    ).hexdigest()

    response = _client().post(
        "/webhooks/whatsapp",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": signature,
        },
    )
    assert response.status_code == 200
    assert response.json()["action"] == "confirmed_coming"
