"""One front door for the calendar and the receptionist chatbot.

Both existing apps stay intact. They are mounted under ``/calendar`` and
``/chat``, and ``portal/index.html`` lets users switch between them without
changing URLs or logging in twice.

The login/signup screens use the shared Neon ``users`` table for real account
creation and password verification. MediNexa JWT identity stays parked for now.
"""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

REPO_ROOT = Path(__file__).resolve().parent.parent
CALENDAR_DIR = REPO_ROOT / "calendar"
CHATBOT_DIR = REPO_ROOT / "chatbot"
PORTAL_DIR = Path(__file__).resolve().parent

# The calendar exposes its code as the `backend` package; the chatbot exposes
# `main`, `database`, etc. Both directories must be importable here.
for _entry in (str(CALENDAR_DIR), str(CHATBOT_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from backend.app import app as calendar_app  # noqa: E402
from main import app as chatbot_app  # noqa: E402
from portal.auth import (  # noqa: E402
    LoginRequest,
    SignupRequest,
    close_auth_pool,
    init_auth_schema,
    login_user,
    patient_user,
    signup_user,
)
from portal.session import (  # noqa: E402
    attach_session,
    clear_session,
    request_is_secure,
    session_from_scope,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Starlette does not run lifespan hooks of mounted sub-apps automatically.
    async with calendar_app.router.lifespan_context(calendar_app):
        try:
            init_auth_schema()
        except Exception as exc:  # never block boot on an optional schema change
            print(f"[portal] auth schema check skipped: {exc}")
        try:
            async with chatbot_app.router.lifespan_context(chatbot_app):
                yield
        finally:
            close_auth_pool()


app = FastAPI(title="DnyanAI Hospital", lifespan=lifespan)

app.mount("/calendar", calendar_app)
app.mount("/chat", chatbot_app)
app.mount("/portal-static", StaticFiles(directory=PORTAL_DIR / "static"), name="portal-static")


# Browser role headers are demo-only. The gateway replaces them with identity
# derived from the signed HttpOnly session, so they cannot be spoofed.
_SPOOFABLE_HEADERS = {
    b"x-role",
    b"x-doctor-id",
    b"x-actor-name",
    b"x-user-id",
    b"x-patient-phone",
    b"x-portal-session",
}
_PROTECTED_PREFIXES = (
    "/calendar/api/",
    "/chat/api/",
    "/chat/chat",
    "/chat/appointments/",
)


def _needs_session(path: str) -> bool:
    return any(path.startswith(prefix) for prefix in _PROTECTED_PREFIXES)


@app.middleware("http")
async def enforce_portal_session(request: Request, call_next):
    if not _needs_session(request.url.path):
        return await call_next(request)

    session = session_from_scope(request.scope)
    if session is None:
        return JSONResponse(status_code=401, content={"detail": "Please log in again."})

    headers = [
        (key, value)
        for key, value in request.scope.get("headers", [])
        if key.lower() not in _SPOOFABLE_HEADERS
    ]
    for key, value in session.trusted_headers().items():
        headers.append((key.encode("latin-1"), value.encode("latin-1")))
    request.scope["headers"] = headers
    request.scope["portal.session"] = session
    return await call_next(request)


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(PORTAL_DIR / "index.html")


@app.get("/login/", include_in_schema=False)
def login_page() -> FileResponse:
    return FileResponse(PORTAL_DIR / "static" / "login.html")


@app.get("/signup/", include_in_schema=False)
def signup_page() -> FileResponse:
    return FileResponse(PORTAL_DIR / "static" / "signup.html")


def _auth_response(payload: dict, request: Request) -> JSONResponse:
    response = JSONResponse({"user": payload["user"]})
    return attach_session(response, payload["session"], secure=request_is_secure(request))


@app.post("/api/auth/signup", tags=["auth"])
def api_signup(payload: SignupRequest, request: Request) -> JSONResponse:
    return _auth_response(signup_user(payload), request)


@app.post("/api/auth/login", tags=["auth"])
def api_login(payload: LoginRequest, request: Request) -> JSONResponse:
    return _auth_response(login_user(payload), request)


@app.post("/api/auth/patient", tags=["auth"])
def api_patient_login(request: Request) -> JSONResponse:
    return _auth_response(patient_user(), request)


@app.get("/api/auth/me", tags=["auth"])
def api_me(request: Request) -> JSONResponse:
    session = session_from_scope(request.scope)
    if session is None:
        return JSONResponse(status_code=401, content={"detail": "Please log in again."})
    return JSONResponse({"user": session.public_user()})


@app.post("/api/auth/logout", tags=["auth"])
def api_logout(request: Request) -> JSONResponse:
    return clear_session(
        JSONResponse({"ok": True}), secure=request_is_secure(request)
    )


@app.get("/health", tags=["system"])
def health() -> dict:
    return {"status": "ok", "apps": ["calendar", "chatbot"]}
