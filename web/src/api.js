// Thin client for the gateway (/api/v1/*). Token lives in sessionStorage only (cleared when the tab closes).
const KEY = "sh.session";
export const session = {
  get: () => JSON.parse(sessionStorage.getItem(KEY) || "null"),
  set: (s) => sessionStorage.setItem(KEY, JSON.stringify(s)),
  clear: () => sessionStorage.removeItem(KEY),
};
export class ApiError extends Error {
  constructor(status, body) { super(body?.error?.message || body?.detail || `HTTP ${status}`); this.status = status; this.body = body; this.code = body?.error?.code; }
}
export async function api(path, { method = "GET", body, headers = {} } = {}) {
  const s = session.get();
  const res = await fetch(`/api/v1${path}`, {
    method, body: body ? JSON.stringify(body) : undefined,
    headers: { "content-type": "application/json", ...(s ? { authorization: `Bearer ${s.token}` } : {}), "x-channel": "portal", ...headers },
  });
  const text = await res.text();
  const data = text ? (() => { try { return JSON.parse(text); } catch { return { raw: text }; } })() : {};
  if (res.status === 401 && s) { session.clear(); window.location.href = "/"; }
  if (!res.ok) throw new ApiError(res.status, data);
  return { ...data, __cid: res.headers.get("x-correlation-id") };
}
export const get = (p) => api(p);
export const post = (p, body, headers) => api(p, { method: "POST", body: body || {}, headers });
export const put = (p, body) => api(p, { method: "PUT", body });
export async function login(username, password) {
  const t = await post("/auth/login", { username, password });
  session.set({ token: t.access_token });
  const me = await get("/auth/me");
  const s = { token: t.access_token, ...me };
  session.set(s);
  return s;
}
export const DEPTS = { "DEP-GM": "General Medicine", "DEP-DERM": "Dermatology", "DEP-CARD": "Cardiology", "DEP-ORTH": "Orthopaedics", "DEP-PAED": "Paediatrics", "DEP-ENT": "ENT", "DEP-NEURO": "Neurology", "DEP-ER": "Emergency" };
export const fmt = {
  dt: (s) => s ? new Date(s).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "—",
  t: (s) => s ? new Date(s).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" }) : "—",
  inr: (n) => `₹${Number(n || 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`,
};
