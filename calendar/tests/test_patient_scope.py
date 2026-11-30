"""Portal-session patient scoping.

The legacy header-only demo role stays permissive for local development. Once
the gateway marks a request as a trusted portal session, a patient with no
linked profile must not be able to browse other people's appointments.
"""

from __future__ import annotations

from tests.conftest import headers

RANGE = {"from": "2026-11-18", "to": "2026-11-18"}


def _seed_event(client):
    payload = client.get(
        "/api/calendar", params=RANGE, headers=headers("receptionist")
    ).json()
    return payload["days"][0]["events"][0]


def test_trusted_patient_without_link_sees_no_appointments(client):
    response = client.get(
        "/api/calendar", params=RANGE, headers=headers("patient", trusted_session=True)
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["days"][0]["counts"]["total"] == 0
    assert payload["days"][0]["events"] == []


def test_trusted_patient_lookup_requires_own_profile(client):
    event = _seed_event(client)
    response = client.get(
        "/api/patients/lookup",
        params={"phone": event["patient_phone"]},
        headers=headers("patient", trusted_session=True),
    )
    assert response.status_code == 404


def test_trusted_patient_without_link_cannot_book(client, open_day):
    response = client.post(
        "/api/appointments",
        json={
            "doctor_id": "dr-rajesh-sharma",
            "date": open_day.isoformat(),
            "time": "09:00",
            "patient_name": "Test Patient",
            "patient_phone": "9000000099",
            "reason": "Fever",
        },
        headers=headers("patient", trusted_session=True),
    )
    assert response.status_code == 403


def test_linked_patient_sees_only_own_appointments(client):
    event = _seed_event(client)
    phone = event["patient_phone"]
    response = client.get(
        "/api/calendar",
        params=RANGE,
        headers=headers("patient", patient_phone=phone, trusted_session=True),
    )
    assert response.status_code == 200
    events = response.json()["days"][0]["events"]
    staff_events = client.get(
        "/api/calendar", params=RANGE, headers=headers("receptionist")
    ).json()["days"][0]["events"]
    own_count = sum(
        1
        for item in staff_events
        if "".join(char for char in str(item["patient_phone"]) if char.isdigit())
        == "".join(char for char in str(phone) if char.isdigit())
    )

    assert own_count > 0
    assert len(events) == own_count
    assert all("patient_phone" not in item for item in events)

    unseen = client.get(
        f"/api/appointments/{event['id']}",
        headers=headers("patient", patient_phone="9000000099", trusted_session=True),
    )
    assert unseen.status_code == 403


def test_linked_patient_cannot_cancel_someone_elses_appointment(client):
    event = _seed_event(client)
    response = client.post(
        f"/api/appointments/{event['id']}/cancel",
        headers=headers("patient", patient_phone="9000000099", trusted_session=True),
    )
    assert response.status_code == 403
