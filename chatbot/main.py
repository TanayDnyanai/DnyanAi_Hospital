
import base64
import hashlib
import hmac
import os

from env_config import load_app_env

# Injected deployment secrets must win over any stray local .env file.
load_app_env()
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from langchain_core.messages import HumanMessage

import database
import notifications
import scheduler
from graph import graph, store
from memory import close_memory
from patient_memory import get_patient_memory

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


def _request_role(request: Request) -> str:
    return request.headers.get("x-role", "").strip().lower()


def _is_staff(request: Request) -> bool:
    return _request_role(request) in ("receptionist", "admin")


def _require_staff(request: Request) -> None:
    if not _is_staff(request):
        raise HTTPException(status_code=403, detail="Only receptionists and admins can do that.")


def _effective_user_id(request: Request, requested: str) -> str:
    """Map a chatbot user id to the verified portal actor.

    Staff may inspect any patient. Patients can only ever use their own
    session id, no matter what id the browser sends in the URL or request body.
    """
    if _is_staff(request):
        return requested
    if _request_role(request) == "patient":
        actor_id = request.headers.get("x-user-id", "").strip()
        if not actor_id:
            raise HTTPException(status_code=403, detail="Patient session is not linked.")
        return actor_id
    raise HTTPException(status_code=403, detail="This role cannot use the chatbot.")


def _verify_webhook(request: Request, raw_body: bytes, form: dict[str, str] | None) -> bool:
    """Verify Twilio or Meta signatures before allowing inbound mutations."""
    if form is not None:
        token = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
        signature = request.headers.get("x-twilio-signature", "").strip()
        if not token or not signature:
            return False
        params = "".join(f"{key}{form[key]}" for key in sorted(form))
        expected = base64.b64encode(
            hmac.new(token.encode(), str(request.url).encode() + params.encode(), hashlib.sha1).digest()
        ).decode()
        return hmac.compare_digest(signature, expected)

    secret = (
        os.getenv("META_APP_SECRET", "").strip()
        or os.getenv("WHATSAPP_APP_SECRET", "").strip()
    )
    signature = request.headers.get("x-hub-signature-256", "").strip()
    if not secret or not signature or not signature.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature.removeprefix("sha256="), expected)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Explicit schema check at startup (idempotent); DDL uses the direct DSN.
    database.init_db()
    scheduler.start_scheduler()
    yield
    scheduler.stop_scheduler()
    close_memory()
    # SQLite's legacy backend has no pool to close; Neon does.
    close_pool = getattr(database, "close_pools", None)
    if close_pool:
        close_pool()


app = FastAPI(
    title="Medical Receptionist API",
    version="0.2.0",
    description="LangGraph-powered AI Medical Hospital Receptionist",
    lifespan=lifespan,
)


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=100)
    user_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=2000)
    # Voice and text must not replay each other's turns. Default keeps older
    # callers working; the dashboard always sends the explicit channel.
    channel: Literal["voice", "text"] = "text"


class ChatResponse(BaseModel):
    reply: str


def _thread_id(session_id: str, channel: str) -> str:
    """Keep channel histories separate while sharing one patient profile."""
    return f"{session_id}:{channel}"


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/chat", response_model=ChatResponse)
def chat(payload: ChatRequest, request: Request) -> ChatResponse:
    user_id = _effective_user_id(request, payload.user_id)

    config = {
        "configurable": {
            "thread_id": _thread_id(payload.session_id, payload.channel),
            "user_id": user_id,
            "channel": payload.channel,
        }
    }

    try:
        result = graph.invoke(
            {"messages": [HumanMessage(content=payload.message)]},
            config=config,
        )

        reply = result["messages"][-1].content
        if not isinstance(reply, str):
            # A model may return structured content blocks; flatten to text.
            reply = " ".join(
                str(block.get("text", ""))
                for block in reply
                if isinstance(block, dict)
            ).strip()
        return ChatResponse(reply=reply)

    except Exception:
        import traceback
        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail="The receptionist could not process that request. Please try again.",
        )


# ==========================================
# Staff / Administrative Endpoints
# ==========================================

class NoShowRequest(BaseModel):
    reason: str = Field(default="Patient No-Show (10 min grace elapsed)")


@app.post("/appointments/{appointment_id}/no-show")
def mark_appointment_no_show(
    appointment_id: int, request: Request, payload: NoShowRequest = NoShowRequest()
) -> dict:
    """Staff endpoint: Marks an appointment as No-Show after the 10-minute grace period, immediately freeing the slot."""
    _require_staff(request)
    result = database.mark_no_show(appointment_id, reason=payload.reason)
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["error"])
    return result


class CancelRequest(BaseModel):
    reason: str = Field(default="Cancelled by staff/admin")


@app.post("/appointments/{appointment_id}/cancel")
def staff_cancel_appointment(
    appointment_id: int, request: Request, payload: CancelRequest = CancelRequest()
) -> dict:
    """Staff endpoint: Cancels an appointment and immediately releases the slot for other patients."""
    _require_staff(request)
    result = database.cancel_appointment(appointment_id, reason=payload.reason)
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["error"])
    return result


# ==========================================
# Frontend & Schedule Inspection Endpoints
# ==========================================

@app.get("/")
def serve_ui():
    """Serves the Medical Receptionist web dashboard."""
    index_path = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"status": "ok", "message": "Dashboard UI not found in static folder."}


@app.get("/api/schedule")
def get_schedule(request: Request, date: str = None) -> dict:
    """Returns real-time 14-slot schedule grid for all doctors for the specified date."""
    schedule = database.get_daily_schedule(date)
    if _request_role(request) == "patient":
        for doctor in schedule.get("doctors", []):
            for slot in doctor.get("slots", []):
                if slot.get("patient_name") or slot.get("patient_phone"):
                    slot["patient_name"] = "Appointment"
                    slot["patient_phone"] = ""
                    slot["notification_status"] = None
    return schedule


@app.get("/api/patient-memory/{user_id}")
def get_patient_memory_endpoint(user_id: str, request: Request) -> dict:
    """Inspects what long-term memories the agent currently holds for a patient."""
    user_id = _effective_user_id(request, user_id)
    mem = get_patient_memory(store, user_id)
    return {"user_id": user_id, "memory": mem or {}}


# ==========================================
# Notification / WhatsApp (scaffolding)
# ==========================================

@app.get("/api/notifications/due")
def get_due_notifications(request: Request, date: str | None = None) -> dict[str, Any]:
    """Return due reminder/check-in actions with wa.me links (no automated send in link mode).

    Computed from schedule data; durable sent/reply state to be stored in Neon later.
    """
    _require_staff(request)
    schedule = database.get_daily_schedule(date)
    actions = notifications.build_notification_actions(schedule)
    return {
        "date": schedule.get("date"),
        "timezone": notifications.TIMEZONE,
        "mode": notifications.WHATSAPP_MODE,
        "count": len(actions),
        "actions": actions,
    }


@app.get("/api/test-whatsapp")
def test_whatsapp(request: Request, phone: str = None) -> dict[str, Any]:
    """Test WhatsApp integration by sending a test message."""
    _require_staff(request)
    target_phone = phone or os.getenv("WHATSAPP_TEST_NUMBER", "")
    if not target_phone:
        return {"success": False, "error": "No phone number provided or set in WHATSAPP_TEST_NUMBER."}
    result = notifications.send_whatsapp_message(
        target_phone,
        "Hello from DnyanAI Hospital! This is a test notification via WhatsApp."
    )
    return {"target_phone": target_phone, "result": result}


@app.post("/webhooks/whatsapp")
async def whatsapp_webhook(request: Request) -> dict[str, Any]:
    """Inbound WhatsApp webhook supporting both Twilio (form-urlencoded) and Meta (JSON)."""
    content_type = request.headers.get("content-type", "")
    raw_body = await request.body()
    payload: dict[str, Any] = {}
    from_phone = ""
    reply_text = ""
    form_values: dict[str, str] | None = None

    if "application/x-www-form-urlencoded" in content_type:
        form = await request.form()
        form_values = {key: str(value) for key, value in form.items()}
        payload = dict(form_values)
        from_phone = payload.get("From", "").replace("whatsapp:", "").replace("+", "").strip()
        reply_text = payload.get("Body", "").strip()
    else:
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if isinstance(payload, dict):
            reply_text = str(payload.get("text") or payload.get("body") or "")

    if not _verify_webhook(request, raw_body, form_values):
        raise HTTPException(status_code=401, detail="Invalid webhook signature.")

    parsed = notifications.parse_inbound_webhook(payload if isinstance(payload, dict) else {})
    messages = parsed.get("messages") or []
    if messages:
        latest = messages[-1]
        from_phone = from_phone or str(latest.get("from") or "").strip()
        reply_text = reply_text or str(latest.get("text") or "").strip()
    reply = notifications.interpret_reply(reply_text)

    # Find appointment_id from payload, or resolve from phone number (e.g. Twilio)
    appt_id = None
    try:
        if isinstance(payload, dict) and payload.get("appointment_id"):
            appt_id = int(payload["appointment_id"])
    except (TypeError, ValueError):
        appt_id = None

    if not appt_id and from_phone:
        active = database.get_patient_appointments(from_phone)
        if active:
            appt_id = active[-1]["id"]

    if appt_id is not None and reply == "coming":
        database.update_notification_status(appt_id, "confirmed_coming")
        notifications.send_whatsapp_message(
            from_phone,
            "Thank you for confirming! We look forward to seeing you at DnyanAI Hospital."
        )
        return {"received": True, "appointment_id": appt_id, "reply": reply, "action": "confirmed_coming"}

    if appt_id is not None and reply == "not_coming":
        res = database.reschedule_appointment(appt_id)
        if res.get("success"):
            appt = notifications.AppointmentInfo(
                appointment_id=res["new_appointment_id"],
                patient_name=res["patient_name"],
                patient_phone=from_phone,
                doctor_name=res["doctor_name"],
                date=res["date"],
                time_slot=res["time_slot"],
                status="Confirmed",
            )
            msg_result = notifications.send_booking_confirmation(appt)
            return {
                "received": True,
                "parsed": parsed,
                "reply": reply,
                "action": "rescheduled",
                "result": res,
                "message": msg_result,
            }
        if res.get("no_slot"):
            link_msg = notifications.portal_reschedule_message(
                notifications.AppointmentInfo(
                    appointment_id=appt_id,
                    patient_name="",
                    patient_phone=from_phone,
                    doctor_name="",
                    date="",
                    time_slot="",
                    status="Confirmed",
                )
            )
            msg_result = notifications.send_whatsapp_message(from_phone, link_msg)
            return {
                "received": True,
                "parsed": parsed,
                "reply": reply,
                "action": "portal_link",
                "result": res,
                "message": msg_result,
            }

    return {"received": True, "parsed": parsed, "reply": reply}
