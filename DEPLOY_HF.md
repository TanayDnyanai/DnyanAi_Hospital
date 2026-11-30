# Deploy the chatbot to a Hugging Face Space (text chat first)

This deploys **both apps** as a private Docker Space. The root `portal/app.py`
mounts the calendar at `/calendar/` and the chatbot at `/chat/`, with a toggle
in the header. Both use the same Neon database.

## 1. Create the Space

- Go to https://huggingface.co/new-space
- Owner: `TanayDnyanai` (or your org)
- Space name: e.g. `dnyanai-receptionist`
- SDK: **Docker**
- Visibility: **Private** (recommended — see the security note below)
- Create it **empty** (no generated README), so the push below is clean.

## 2. Log in locally (do not paste tokens into chat)

```bash
pip install -U "huggingface_hub[cli]"
hf auth login
```

The token is stored in your local Hugging Face cache. Nothing is written to the repo.

## 3. Set Space secrets

In the Space page: **Settings → Variables and secrets → Add new secret**.
Add these with the exact values from your local `.env.local` / `medical-receptionist/.env`:

| Name | Notes |
|---|---|
| `DATA_SOURCE` | `neon` |
| `DATABASE_URL` | pooled Neon URL (app traffic) |
| `DATABASE_URL_UNPOOLED` | direct Neon URL (startup DDL) |
| `MEMORY_BACKEND` | `neon` |
| `LANGGRAPH_AES_KEY` | checkpoint encryption key — keep safe |
| `GROQ_API_KEY` | chatbot model key |
| `GROQ_MODEL` | e.g. `openai/gpt-oss-120b` |
| `WHATSAPP_MODE` | `link` — avoids sending real messages |
| `TIMEZONE` | `Asia/Kolkata` |
| `PORTAL_BASE_URL` | `https://<your-space-url>` after the first deploy |
| `AUTH_MODE` | `jwt` to require MediNexa tokens; `demo` keeps the role switcher |
| `JWT_SECRET` | same HS384 signing secret as MediNexa; rotate the exposed old key |
| `MEDINEXA_ORIGIN` | exact React origin allowed to post JWTs, e.g. `https://medinexa.example.com` |
| `JWT_ISSUER` | optional issuer claim validation |
| `JWT_AUDIENCE` | optional audience claim validation |

Never add these to a file in the repo. The root `.env.example` lists the names only.

### MediNexa identity mapping

The calendar keeps its own Neon database. JWT `role` is mapped as
`ADMIN → admin`, `DOCTOR → doctor`, `RECEPTIONIST → receptionist`,
`PATIENT → patient`; other roles are rejected.

Doctor JWTs resolve through `doctor_profiles.medinexa_user_id`. Patient JWTs
resolve through `patient_profiles.user_id` to `patient_phone`. Populate those
mappings before enabling `AUTH_MODE=jwt`, or those users will receive a 403.

The React parent sends the JWT with `postMessage` using the exact target origin;
the calendar validates `event.origin` and attaches `Authorization: Bearer` to
its own API calls. The token is never stored in localStorage.

MediNexa React should send the token only after the calendar asks for it:

```js
window.addEventListener("message", (event) => {
  if (event.origin !== CALENDAR_ORIGIN) return;
  if (event.data?.source !== "dnyanai-calendar") return;
  if (event.data.type !== "auth-ready") return;

  calendarFrame.contentWindow.postMessage(
    { source: "dnyanai-calendar-host", type: "auth", token },
    CALENDAR_ORIGIN
  );
});
```

`CALENDAR_ORIGIN` must be the exact Space URL, with no trailing slash.

## 4. Push this repo to the Space

From `C:\Users\ULHAS ASWAR\OneDrive\Desktop\Voice_Agent\main`:

```bash
git remote add hf https://huggingface.co/spaces/<OWNER>/<SPACE-NAME>
git push hf main:main
```

If the Space already has a generated initial commit, use `git push -f hf main:main`
(only on the Space remote — never force-push the GitHub remote).

Hugging Face builds the Docker image from the root `Dockerfile`. The portal listens
on `PORT` (7860 on Spaces); open the root URL and switch apps with the toggle.

## 5. Verify

- Wait for the build to show "Running"
- Open the **App** tab → portal loads with Calendar active
- Use the header toggle to switch to Chatbot
- `https://<space-url>/health` → `{"status":"ok","apps":["calendar","chatbot"]}`
- Send a normal text message. Voice works in browsers that support speech APIs,
  but voice quality work is intentionally deferred.

## Security note

With `AUTH_MODE=demo` the app still has **no real authentication**; anyone who can
reach it can select a role. Keep the Space private in that mode. With
`AUTH_MODE=jwt`, calendar API access requires a verified MediNexa JWT and
browser-supplied role headers are ignored. The chatbot is not yet behind that
JWT boundary, so keep the Space private until it is integrated too.
WhatsApp is set to `link` mode so the deployed scheduler will not send real messages.
