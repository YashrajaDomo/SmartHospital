// Public pages: sign in and patient self-registration. No demo personas or credentials in the UI.
import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, Eye, EyeOff, UserPlus } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { login, post } from "./api";
import { Button, cx, ThemeToggle } from "./ui";

const authError = (e) => e?.status === 401 ? "Incorrect username or password"
  : e?.status === 429 ? "Too many attempts, try again in a minute"
  : !e?.status || e.status >= 500 ? "Can't reach the server. Check your connection and try again."
  : e.message;

function AuthLayout({ children }) {
  return (
    <div className="relative grid min-h-full place-items-center bg-canvas p-3 sm:p-6">
      <ThemeToggle className="absolute right-4 top-4 border border-slate-300/80 bg-white text-slate-600 hover:text-ink" />
      <div className="grid w-full max-w-5xl overflow-hidden rounded-3xl border border-slate-200/80 bg-white shadow-xl shadow-navy-900/10 lg:grid-cols-2">
        <div className="relative hidden overflow-hidden bg-navy-900 p-10 text-white lg:block">
          <motion.div className="absolute -right-24 -top-24 h-80 w-80 rounded-full bg-brand-500/15" animate={{ scale: [1, 1.08, 1] }} transition={{ duration: 8, repeat: Infinity }} />
          <motion.div className="absolute -bottom-32 -left-16 h-96 w-96 rounded-full bg-white/5" animate={{ scale: [1.05, 1, 1.05] }} transition={{ duration: 10, repeat: Infinity }} />
          <div className="relative flex h-full flex-col">
            <div className="flex items-center gap-3 text-lg font-semibold"><span aria-hidden="true" className="grid h-10 w-10 place-items-center rounded-xl bg-brand-500 text-2xl">✚</span>CityCare</div>
            <div className="mt-auto">
              <h1 className="text-4xl font-semibold leading-tight">Care that moves<br />at the speed of need.</h1>
              <p className="mt-4 max-w-sm text-navy-100">One platform for appointments, records, labs, pharmacy, beds and billing, with AI assistants that always keep a clinician in charge.</p>
              <div className="mt-8 grid grid-cols-3 gap-3 text-sm">{[["10", "microservices"], ["7", "AI agents"], ["100%", "human-approved"]].map(([n, l]) => <div key={l} className="rounded-xl bg-white/5 p-3 ring-1 ring-white/10"><div className="text-xl font-semibold text-brand-300">{n}</div><div className="text-xs text-navy-200">{l}</div></div>)}</div>
            </div>
          </div>
        </div>
        <div className="p-6 sm:p-10">
          <div className="mb-6 flex items-center gap-2.5 lg:hidden"><span aria-hidden="true" className="grid h-9 w-9 place-items-center rounded-xl bg-brand-600 text-lg font-bold text-white">✚</span><span className="font-semibold text-ink">CityCare</span></div>
          {children}
        </div>
      </div>
    </div>
  );
}

function Input({ label, error, hint, id, className, ...p }) {
  return (
    <label className={cx("block", className)} htmlFor={id}>
      <span className="label">{label}</span>
      <input id={id} className={cx("input", error && "border-rose-400 focus:border-rose-500 focus:ring-rose-100")} aria-invalid={!!error} aria-describedby={error ? `${id}-err` : undefined} {...p} />
      {error ? <span id={`${id}-err`} className="mt-1 block text-xs text-rose-600">{error}</span> : hint && <span className="mt-1 block text-xs text-slate-500">{hint}</span>}
    </label>
  );
}

function Password({ value, onChange, error, id, label = "Password", autoComplete }) {
  const [show, setShow] = useState(false);
  return (
    <label className="block" htmlFor={id}>
      <span className="label">{label}</span>
      <span className="relative block">
        <input id={id} name={id} type={show ? "text" : "password"} className={cx("input pr-11", error && "border-rose-400")} value={value} onChange={onChange} autoComplete={autoComplete}
          aria-invalid={!!error} aria-describedby={error ? `${id}-err` : undefined} />
        <button type="button" onClick={() => setShow(!show)} aria-label={show ? "Hide password" : "Show password"} aria-pressed={show}
          className="focus-ring absolute right-2 top-1/2 -translate-y-1/2 rounded-md p-1.5 text-slate-500 hover:text-ink">{show ? <EyeOff size={16} aria-hidden="true" /> : <Eye size={16} aria-hidden="true" />}</button>
      </span>
      {error && <span id={`${id}-err`} className="mt-1 block text-xs text-rose-600">{error}</span>}
    </label>
  );
}

const FormError = ({ text }) => (
  <AnimatePresence>{text && <motion.p initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }} role="alert"
    className="flex items-start gap-2 rounded-xl bg-rose-50 px-3 py-2.5 text-sm text-rose-800 ring-1 ring-rose-200"><AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden="true" />{text}</motion.p>}</AnimatePresence>
);

export function Login({ onIn }) {
  const nav = useNavigate();
  const [u, setU] = useState("");
  const [p, setP] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [fe, setFe] = useState({});
  const submit = async (e) => {
    e.preventDefault(); setErr("");
    const f = { ...(!u.trim() && { username: "Enter your username" }), ...(!p && { password: "Enter your password" }) };
    setFe(f); if (Object.keys(f).length) return;
    setBusy(true);
    try { const me = await login(u.trim(), p); nav("/", { replace: true }); onIn(me); } catch (x) { setErr(authError(x)); } finally { setBusy(false); }
  };
  return (
    <AuthLayout>
      <form onSubmit={submit} noValidate>
        <h2 className="text-2xl font-semibold text-ink">Sign in</h2>
        <p className="mt-1 text-sm text-slate-500">Use the account issued by the hospital, or your patient account.</p>
        <div className="mt-8 space-y-4">
          <Input id="username" name="username" label="Username" value={u} onChange={(e) => setU(e.target.value)} autoComplete="username" error={fe.username} />
          <Password id="password" value={p} onChange={(e) => setP(e.target.value)} autoComplete="current-password" error={fe.password} />
          <FormError text={err} />
          <Button type="submit" loading={busy} className="w-full py-3">Sign in</Button>
        </div>
        <p className="mt-8 text-sm text-slate-600">New patient? <Link to="/register" className="focus-ring rounded font-medium text-brand-700 hover:underline">Create account</Link></p>
      </form>
    </AuthLayout>
  );
}

// ---- patient self-registration: POST /auth/register (public). Role is always patient server-side; never sent. ----
const TODAY = () => new Date().toISOString().slice(0, 10);
function validate(f) {
  const e = {};
  if (!f.first_name.trim()) e.first_name = "Required";
  if (!f.last_name.trim()) e.last_name = "Required";
  if (!f.date_of_birth) e.date_of_birth = "Required"; else if (f.date_of_birth >= TODAY()) e.date_of_birth = "Date of birth must be in the past";
  if (!["female", "male", "other"].includes(f.gender)) e.gender = "Choose one";
  if (!/^\+?[0-9\- ]{7,20}$/.test(f.phone.trim())) e.phone = "7-20 digits; spaces, dashes and a leading + allowed";
  if (f.email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(f.email.trim())) e.email = "Enter a valid email or leave it blank";
  if (!/^[a-zA-Z0-9._-]{3,32}$/.test(f.username)) e.username = "3-32 characters: letters, digits, . _ -";
  if (f.password.length < 10 || !/[a-zA-Z]/.test(f.password) || !/[0-9]/.test(f.password)) e.password = "At least 10 characters with letters and digits";
  if (f.confirm !== f.password) e.confirm = "Passwords do not match";
  return e;
}
const FIELD_ALIASES = { dob: "date_of_birth" };

export function Register({ onIn }) {
  const nav = useNavigate();
  const [f, setF] = useState({ first_name: "", last_name: "", date_of_birth: "", gender: "", phone: "", email: "", username: "", password: "", confirm: "" });
  const [fe, setFe] = useState({});
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const set = (k) => (e) => { setF({ ...f, [k]: e.target.value }); if (fe[k]) setFe({ ...fe, [k]: undefined }); };
  const submit = async (e) => {
    e.preventDefault(); setErr("");
    const v = validate(f); setFe(v);
    if (Object.keys(v).length) return;
    setBusy(true);
    const body = { username: f.username, password: f.password, first_name: f.first_name.trim(), last_name: f.last_name.trim(), date_of_birth: f.date_of_birth, gender: f.gender, phone: f.phone.trim(), ...(f.email.trim() && { email: f.email.trim() }) };
    try {
      await post("/auth/register", body);
    } catch (x) {
      setBusy(false);
      const code = x.code || x.body?.error?.code;
      if (x.status === 409 && code === "USERNAME_TAKEN") return setFe({ username: "This username is already taken" });
      if (x.status === 409) return setErr("A patient with these details is already registered. Please sign in, or contact the front desk.");
      if (x.status === 422) {
        const list = x.body?.error?.details || x.body?.detail;
        if (Array.isArray(list)) {
          const m = {};
          list.forEach((d) => { const k = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : d.field; if (k) m[FIELD_ALIASES[k] || k] = d.msg || d.message; });
          if (Object.keys(m).length) { setFe(m); return setErr("Please correct the highlighted fields."); }
        }
        const named = [...String(x.message || "").matchAll(/body\.(\w+)/g)].map((g) => FIELD_ALIASES[g[1]] || g[1]);
        if (named.length) { setFe(Object.fromEntries(named.map((k) => [k, "The hospital system rejected this value"]))); return setErr("Please correct the highlighted fields."); }
        return setErr(x.message || "Some details are not valid.");
      }
      return setErr(authError(x));
    }
    try { const me = await login(f.username, f.password); nav("/", { replace: true }); onIn(me); }
    catch (x) { setBusy(false); setErr(`Account created, but sign-in failed: ${authError(x)}. Please sign in.`); }
  };
  const field = (k, label, p = {}) => <Input id={`reg-${k}`} name={k} label={label} value={f[k]} onChange={set(k)} error={fe[k]} {...p} />;
  return (
    <AuthLayout>
      <form onSubmit={submit} noValidate>
        <div className="flex items-center gap-2"><UserPlus size={20} className="text-brand-700" aria-hidden="true" /><h2 className="text-2xl font-semibold text-ink">Create patient account</h2></div>
        <p className="mt-2 rounded-xl bg-mint px-3 py-2 text-xs text-brand-800 ring-1 ring-brand-100">Patient accounts only - staff accounts are created by the hospital administrator.</p>
        <div className="mt-6 grid gap-4 sm:grid-cols-2">
          {field("first_name", "First name", { autoComplete: "given-name" })}
          {field("last_name", "Last name", { autoComplete: "family-name" })}
          {field("date_of_birth", "Date of birth", { type: "date", max: TODAY(), autoComplete: "bday" })}
          <label className="block" htmlFor="reg-gender"><span className="label">Gender</span>
            <select id="reg-gender" name="gender" className={cx("input", fe.gender && "border-rose-400")} value={f.gender} onChange={set("gender")} aria-invalid={!!fe.gender}>
              <option value="">Select…</option><option value="female">Female</option><option value="male">Male</option><option value="other">Other</option>
            </select>{fe.gender && <span className="mt-1 block text-xs text-rose-600">{fe.gender}</span>}</label>
          {field("phone", "Phone", { type: "tel", autoComplete: "tel", placeholder: "+91 98765 43210" })}
          {field("email", "Email (optional)", { type: "email", autoComplete: "email" })}
          {field("username", "Username", { autoComplete: "username", className: "sm:col-span-2", hint: "3-32 characters: letters, digits, . _ -" })}
          <Password id="reg-password" value={f.password} onChange={set("password")} error={fe.password} autoComplete="new-password" />
          <Password id="reg-confirm" label="Confirm password" value={f.confirm} onChange={set("confirm")} error={fe.confirm} autoComplete="new-password" />
        </div>
        <div className="mt-5 space-y-4">
          <FormError text={err} />
          <Button type="submit" loading={busy} className="w-full py-3">Create account</Button>
        </div>
        <p className="mt-6 text-sm text-slate-600">Already registered? <Link to="/" className="focus-ring rounded font-medium text-brand-700 hover:underline">Sign in</Link></p>
      </form>
    </AuthLayout>
  );
}
