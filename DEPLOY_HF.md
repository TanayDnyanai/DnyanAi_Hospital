# Deploy DnyanAI to a Hugging Face Space

The root `portal/app.py` is the single front door. It mounts the calendar at
`/calendar/` and the chatbot at `/chat/`. Both use the same Neon database.

Canonical Space: **`DnyanAIhelpme/dnyanai-scheduling-appointment`** (Docker, public).
This matches `.github/workflows/sync-to-hub.yml`.

## 1. Space settings

- Owner: `DnyanAIhelpme`
- Name: `dnyanai-scheduling-appointment`
- SDK: **Docker**
- Visibility: **Public**
- Hardware: **cpu-basic**, 1 replica (avoid extra cost)

The GitHub workflow `sync-to-hub.yml` syncs `main` to this Space. Only files
committed to GitHub are deployed.

## 2. Set Space secrets

In **Settings → Variables and secrets → Add new secret**, add these names only.
Never paste values into a file in the repo.

| Name | Notes |
|---|---|
| `DATA_SOURCE` | `neon` |
| `DATABASE_URL` | pooled Neon URL (app traffic) |
| `DATABASE_URL_UNPOOLED` | direct Neon URL (startup DDL) |
| `MEMORY_BACKEND` | `neon` |
| `LANGGRAPH_AES_KEY` | checkpoint encryption key |
| `GROQ_API_KEY` | chatbot model key |
| `GROQ_MODEL` | e.g. `openai/gpt-oss-120b` |
| `WHATSAPP_MODE` | `link` avoids sending real messages |
| `TIMEZONE` | `Asia/Kolkata` |
| `PORTAL_BASE_URL` | `https://dnyanaihelpme-dnyanai-scheduling-appointment.hf.space` |
| `AUTH_MODE` | `demo` — JWT/MediNexa is parked |
| `DNYANAI_SESSION_SECRET` | random strong value; keeps sessions valid across restarts |
| `TWILIO_AUTH_TOKEN` | required only if Twilio webhooks are enabled |
| `META_APP_SECRET` | required only if Meta webhooks are enabled |
| `CORS_ORIGINS` | optional explicit comma-separated allowlist; same-origin needs none |

JWT variables (`JWT_SECRET`, `MEDINEXA_ORIGIN`, `JWT_ISSUER`, `JWT_AUDIENCE`)
are intentionally not used until the JWT bridge is enabled.

## 3. Commit and deploy

Deployment reads committed Git content. Untracked or modified files are not
included. After local checks pass:

```bash
git add -A
git commit -m "Portal session hardening and deployment fixes"
git push origin main
```

The workflow then syncs to `DnyanAIhelpme/dnyanai-scheduling-appointment`.
For a one-off manual deploy only:

```bash
git remote add hf https://huggingface.co/spaces/DnyanAIhelpme/dnyanai-scheduling-appointment
git push hf main:main
```

Hugging Face builds the Docker image from the root `Dockerfile`. The portal
listens on `PORT` (7860 on Spaces).

## 4. Verify

- Wait until the build shows **Running**
- `/health` → `{"status":"ok","apps":["calendar","chatbot"]}`
- `/login/` → login screen; wrong credentials show a retry message
- `/api/auth/me` → `401` when logged out, user JSON when logged in
- Doctor login opens the locked Calendar view
- Patient shortcut opens the locked Calendar + Chatbot views
- `X-Role: admin` without a session cookie cannot read `/calendar/api/meta`

## Before launch

- Provision at least one `admin` and the needed `receptionist`/`doctor` accounts
  in Neon. Public signup only creates patients.
- Link each patient login to `patient_profiles.user_id` / `patient_profiles.patient_phone`;
  an unlinked patient session sees no appointments.
- Keep `DNYANAI_SESSION_SECRET` stable across restarts.
- Confirm the Space is private and uses **cpu-basic**, 1 replica.

## Security model (JWT parked)

The portal issues a **signed, HttpOnly session cookie** after login/signup.
The gateway strips browser-supplied `X-Role`, `X-Doctor-Id`, and `X-Actor-Name`
headers from protected API calls and replaces them from that verified session.
Public signup can only create `Patient` accounts; staff accounts are provisioned
in Neon. Patient calendar/chat reads are scoped and redacted, and WhatsApp
webhooks require a provider signature.

Keep the Space private. Do not add real secrets to GitHub or the frontend.
