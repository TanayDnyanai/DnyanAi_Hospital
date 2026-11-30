// Thin fetch wrapper that injects the demo role headers.
// When the calendar is mounted under the portal, API calls need the prefix.
const API_ROOT = location.pathname.startsWith("/calendar/") ? "/calendar" : "";

let auth = { role: "receptionist", doctorId: null };
let token = null;

export function setAuth(next) {
  auth = { ...auth, ...next };
}

export function currentAuth() {
  return { ...auth };
}

// Once a MediNexa JWT is available, demo role headers must never be sent:
// the backend derives the actor from the signature, not from the browser.
export function setToken(value) {
  token = value || null;
}

export function currentToken() {
  return token;
}

function qs(params) {
  const search = new URLSearchParams();
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") {
      search.set(key, value);
    }
  });
  const text = search.toString();
  return text ? `?${text}` : "";
}

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function request(path, { method = "GET", body } = {}) {
  const headers = {};
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  } else {
    headers["X-Role"] = auth.role;
    if (auth.doctorId) headers["X-Doctor-Id"] = auth.doctorId;
  }
  if (body !== undefined) headers["Content-Type"] = "application/json";

  // Reads are safe to retry; writes are not. Neon can briefly drop a pooled
  // connection during failover, so one short retry prevents a visible 500.
  const attempts = method === "GET" ? 3 : 1;

  for (let attempt = 0; attempt < attempts; attempt += 1) {
    try {
      const response = await fetch(`${API_ROOT}${path}`, {
        method,
        headers,
        body: body !== undefined ? JSON.stringify(body) : undefined,
      });

      const payload = await response.json().catch(() => ({}));
      if (response.ok) return payload;

      const error = new Error(payload.detail || `Request failed (${response.status})`);
      error.code = payload.code;
      error.status = response.status;
      error.payload = payload;

      const retryable = method === "GET" && [500, 502, 503, 504].includes(response.status);
      if (retryable && attempt < attempts - 1) {
        await wait(250 * (attempt + 1));
        continue;
      }
      throw error;
    } catch (error) {
      const networkFailure = error.status === undefined;
      if (method === "GET" && networkFailure && attempt < attempts - 1) {
        await wait(250 * (attempt + 1));
        continue;
      }
      throw error;
    }
  }
}

export const api = {
  meta: () => request("/api/meta"),

  me: () => request("/api/me"),

  calendar: (from, to, extra = {}) =>
    request(`/api/calendar${qs({ from, to, ...extra })}`),

  dayGrid: (date, doctorId) =>
    request(`/api/day-grid${qs({ date, doctor_id: doctorId })}`),

  stats: (from, to, doctorId) =>
    request(`/api/stats${qs({ from, to, doctor_id: doctorId })}`),

  createAppointment: (body) =>
    request("/api/appointments", { method: "POST", body }),

  reschedule: (id, body) =>
    request(`/api/appointments/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body,
    }),

  cancel: (id, reason) =>
    request(`/api/appointments/${encodeURIComponent(id)}/cancel`, {
      method: "POST",
      body: { reason: reason || "Cancelled from calendar" },
    }),

  noShow: (id) =>
    request(`/api/appointments/${encodeURIComponent(id)}/no-show`, {
      method: "POST",
    }),

  checkIn: (id) =>
    request(`/api/appointments/${encodeURIComponent(id)}/check-in`, {
      method: "POST",
    }),

  patientAppointments: (phone) =>
    request(`/api/patients/${encodeURIComponent(phone)}/appointments`),

  lookupPatient: async (phone) => {
    try {
      return await request(`/api/patients/lookup${qs({ phone })}`);
    } catch (error) {
      if (error.status === 404) return null;
      throw error;
    }
  },

  createHoliday: (body) => request("/api/holidays", { method: "POST", body }),

  holidays: (start, end) =>
    request(`/api/holidays${qs({ start, end })}`),

  leaveConflicts: (date) =>
    request(`/api/doctor/leave/conflicts${qs({ date })}`),

  createLeave: (body) =>
    request("/api/doctor/leave", { method: "POST", body }),

  deleteLeave: (id) =>
    request(`/api/doctor/leave/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),

  deleteHoliday: (id) =>
    request(`/api/holidays/${encodeURIComponent(id)}`, { method: "DELETE" }),

  createDoctor: (body) =>
    request("/api/admin/doctors", { method: "POST", body }),

  updateDoctor: (id, body) =>
    request(`/api/admin/doctors/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body,
    }),

  deleteDoctor: (id) =>
    request(`/api/admin/doctors/${encodeURIComponent(id)}`, { method: "DELETE" }),
};
