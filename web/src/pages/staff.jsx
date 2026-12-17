import { AnimatePresence, motion } from "framer-motion";
import { Activity, AlertTriangle, BedDouble, Bot, CalendarCheck, CheckCircle2, ClipboardCheck, ClipboardList, CreditCard, Receipt, FlaskConical, Pill, Plus, Search, ShieldAlert, Siren, Sparkles, Stethoscope, UserPlus, Users } from "lucide-react";
import { useState } from "react";
import { DEPTS, fmt, get, post, put } from "../api";
import { Badge, Button, Card, cx, Empty, Field, item, Modal, Page, Stat, Table, Tabs, useData, usePoll, useToast } from "../ui";
import { SlotPicker } from "./patient";
import { YourServices } from "../services";

const today = () => new Date().toISOString().slice(0, 10);
const TESTS = { HB: "Haemoglobin", WBC: "White cell count", PLT: "Platelets", GLU: "Glucose", K: "Potassium", NA: "Sodium", CREAT: "Creatinine", TROP: "Troponin I", CRP: "CRP" };
const DRUGS = { "DRG-AMOX": "Amoxicillin 500 mg", "DRG-AZI": "Azithromycin 500 mg", "DRG-CLARI": "Clarithromycin 500 mg", "DRG-PARA": "Paracetamol 500 mg", "DRG-IBU": "Ibuprofen 400 mg",
  "DRG-ASP": "Aspirin 75 mg", "DRG-WARF": "Warfarin 5 mg", "DRG-METF": "Metformin 500 mg", "DRG-SIMV": "Simvastatin 20 mg", "DRG-AMLO": "Amlodipine 5 mg", "DRG-COTRI": "Co-trimoxazole 960 mg", "DRG-CETI": "Cetirizine 10 mg" };
const act = (toast, fn, ok, after) => async (...a) => { try { const r = await fn(...a); ok && toast(typeof ok === "function" ? ok(r) : ok); after?.(r); return r; } catch (e) { toast(e); } };

function ApprovalNotice({ r }) {
  if (!r?.approval) return null;
  return <div className="mt-3 flex items-center gap-2 rounded-xl bg-navy-50 p-3 text-sm text-navy-800 ring-1 ring-navy-100"><ClipboardList size={16} />Draft sent for human approval · task <b>{r.approval.id}</b> in the {r.approval.role.replace("_", " ")} queue.</div>;
}

// ---------------- reception ----------------
export function FrontDesk({ me, nav }) {
  const toast = useToast();
  const [d, reload, err] = useData(() => get(`/appointments?date=${today()}&limit=200`));
  usePoll(reload, 10000);
  const [walk, setWalk] = useState(false);
  const [pid, setPid] = useState("");
  const checkin = act(toast, (a) => post(`/appointments/${a.id}/checkin`), "Checked in", reload);
  const noshow = act(toast, (a) => post(`/appointments/${a.id}/noshow`), "Marked no-show", reload);
  const rows = d?.items;
  const c = (s) => rows?.filter((a) => a.status === s).length;
  return (
    <Page title="Front desk" subtitle={`Today's OPD · ${new Date().toDateString()}`} actions={<Button icon={CalendarCheck} onClick={() => setWalk(true)}>Walk-in booking</Button>}>
      <div className="grid gap-4 sm:grid-cols-4">
        <Stat label="Booked" value={c("booked")} icon={CalendarCheck} /><Stat label="Waiting" value={c("checked_in")} icon={Users} tone="violet" />
        <Stat label="In consultation" value={c("in_consultation")} icon={Stethoscope} tone="amber" /><Stat label="Completed" value={c("completed")} icon={CheckCircle2} tone="sky" />
      </div>
      <YourServices me={me} nav={nav} />
      <Card title="Today's appointments" icon={CalendarCheck}>
        <Table rows={rows} error={err} onRetry={reload} cols={[{ h: "Time", r: (a) => <b>{fmt.t(a.slot_start)}</b> }, { h: "Patient", k: "patient_id" }, { h: "Department", r: (a) => DEPTS[a.department_id] }, { h: "Doctor", k: "doctor_id" },
          { h: "Channel", r: (a) => <Badge tone="gray">{a.channel}</Badge> }, { h: "Status", r: (a) => <Badge>{a.status}</Badge> },
          { h: "", r: (a) => a.status === "booked" && <div className="flex gap-1.5"><Button className="py-1.5 text-xs" onClick={() => checkin(a)}>Check in</Button><Button variant="ghost" className="py-1.5 text-xs" onClick={() => noshow(a)}>No-show</Button></div> }]} />
      </Card>
      <Modal open={walk} onClose={() => setWalk(false)} title="Walk-in booking" wide>
        <Field label="Patient id" className="mb-4"><input className="input" value={pid} onChange={(e) => setPid(e.target.value.toUpperCase())} placeholder="P-1001" /></Field>
        {pid.length >= 6 ? <SlotPicker patientId={pid} channel="reception" onBooked={() => { setWalk(false); reload(); }} /> : <Empty text="Enter the patient id (register new patients first)" />}
      </Modal>
    </Page>
  );
}

export function Register() {
  const toast = useToast();
  const blank = { first_name: "", last_name: "", date_of_birth: "1990-01-01", gender: "female", phone: "+91-90000-", email: "", insurance_id: "" };
  const [f, setF] = useState(blank);
  const [done, setDone] = useState(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault(); setBusy(true);
    try { const p = await post("/patients", { ...f, insurance_id: f.insurance_id || null }); setDone(p); setF(blank); toast(`Registered ${p.id}`); }
    catch (x) { toast(x.code === "DUPLICATE_PATIENT" ? `Possible duplicate: ${x.message}` : x); } finally { setBusy(false); }
  };
  const inp = (k, p = {}) => <input className="input" value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} {...p} />;
  return (
    <Page title="Register patient" subtitle="Synthetic data only. Duplicate check on name + date of birth + phone.">
      <Card>
        <form onSubmit={submit} className="grid gap-4 sm:grid-cols-2">
          <Field label="First name">{inp("first_name", { required: true })}</Field><Field label="Last name">{inp("last_name", { required: true })}</Field>
          <Field label="Date of birth">{inp("date_of_birth", { type: "date" })}</Field>
          <Field label="Gender"><select className="input" value={f.gender} onChange={(e) => setF({ ...f, gender: e.target.value })}><option>female</option><option>male</option><option>other</option></select></Field>
          <Field label="Phone">{inp("phone")}</Field><Field label="Email">{inp("email", { type: "email" })}</Field>
          <Field label="Insurance id (optional)">{inp("insurance_id")}</Field>
          <div className="flex items-end"><Button icon={UserPlus} loading={busy}>Register</Button></div>
        </form>
        <AnimatePresence>{done && <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} className="mt-5 rounded-xl bg-emerald-50 p-4 text-sm text-emerald-800 ring-1 ring-emerald-200">✓ Patient <b>{done.id}</b> created.</motion.div>}</AnimatePresence>
      </Card>
    </Page>
  );
}

export function Patients() {
  const [q, setQ] = useState("");
  const [d, reload, err] = useData(() => get(`/patients?q=${encodeURIComponent(q)}`), [q]);
  return (
    <Page title="Patients" subtitle="Search by name, phone or patient id.">
      <Card>
        <div className="relative mb-4"><Search size={16} aria-hidden="true" className="absolute left-3.5 top-3 text-slate-400" /><input className="input pl-10" aria-label="Search patients" placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} /></div>
        <Table rows={d?.items} error={err} onRetry={reload} cols={[{ h: "Id", k: "id" }, { h: "Name", r: (p) => `${p.first_name} ${p.last_name}` }, { h: "DOB", k: "date_of_birth" }, { h: "Phone", k: "phone" }, { h: "Insurance", r: (p) => p.insurance_id || "—" }]} />
      </Card>
    </Page>
  );
}

// ---------------- doctor ----------------
export function DoctorQueue({ me, nav }) {
  const toast = useToast();
  const [d, reload, err] = useData(() => get(`/appointments?date=${today()}&doctor_id=${me.doctor_id || ""}&limit=200`));
  usePoll(reload, 10000);
  const [appr] = useData(() => get("/approvals?status=pending"));
  const [enc, setEnc] = useState(null);
  const n = (s) => d?.items ? d.items.filter((a) => a.status === s).length : null;
  const start = act(toast, async (a) => {
    if (a.status === "checked_in") await post(`/appointments/${a.id}/start`);
    const ex = await get(`/encounters?appointment_id=${a.id}`);
    const e = ex.items[0] || await post("/encounters", { patient_id: a.patient_id, appointment_id: a.id, department_id: a.department_id, complaints: a.reason || "" });
    setEnc({ e, a }); reload();
  });
  return (
    <Page title="My OPD" subtitle={`${me.name} · ${me.doctor_id || ""}`}>
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="Waiting" value={n("checked_in")} icon={Users} tone="violet" /><Stat label="Booked" value={n("booked")} icon={CalendarCheck} />
        <Stat label="Completed" value={n("completed")} icon={CheckCircle2} tone="sky" /><Stat label="AI drafts to approve" value={appr?.items?.length ?? null} icon={ClipboardCheck} tone="amber" />
      </div>
      <YourServices me={me} nav={nav} />
      <Card title="Today's patients" icon={Stethoscope}>
        <Table rows={d?.items?.filter((a) => !["cancelled"].includes(a.status))} error={err} onRetry={reload} cols={[{ h: "Time", r: (a) => <b>{fmt.t(a.slot_start)}</b> }, { h: "Patient", k: "patient_id" }, { h: "Reason", r: (a) => a.reason || "—" },
          { h: "Status", r: (a) => <Badge>{a.status}</Badge> },
          { h: "", r: (a) => ["checked_in", "in_consultation"].includes(a.status) && <Button className="py-1.5 text-xs" onClick={() => start(a)}>{a.status === "checked_in" ? "Start consult" : "Open"}</Button> }]} />
      </Card>
      {enc && <Encounter data={enc} onClose={() => { setEnc(null); reload(); }} />}
    </Page>
  );
}

function Encounter({ data, onClose }) {
  const toast = useToast();
  const { a } = data;
  const [e, setE] = useState(data.e);
  const [rec] = useData(() => get(`/records/${e.patient_id}`));
  const [v, setV] = useState({ bp_systolic: 120, bp_diastolic: 80, pulse: 78, temperature_c: 37, spo2: 98, respiratory_rate: 16 });
  const [tests, setTests] = useState([]);
  const [rx, setRx] = useState([{ drug_id: "DRG-PARA", dose_mg: 500, frequency_per_day: 3, days: 3 }]);
  const [dx, setDx] = useState({ diagnosis: "", diagnosis_code: "" });
  const [ai, setAi] = useState(null);
  const vitals = act(toast, () => post(`/encounters/${e.id}/vitals`, v), "Vitals saved");
  const order = act(toast, () => post(`/encounters/${e.id}/orders`, { tests }), (r) => `Lab order ${r.id} sent`, () => setTests([]));
  const prescribe = act(toast, () => post("/prescriptions", { encounter_id: e.id, items: rx }), (r) => `Prescription ${r.id} sent to pharmacy for AI safety check`);
  const close = act(toast, async () => { const r = await post(`/encounters/${e.id}/close`, dx); await post(`/appointments/${a.id}/complete`).catch(() => {}); return r; }, "Encounter closed · charges sent to billing", onClose);
  const draft = act(toast, async () => { setAi("loading"); const r = await post("/agents/clinical-docs/invoke", { skill: "draft_summary", input: { patient_id: e.patient_id, encounter_id: e.id, kind: "encounter" } }); setAi(r); return r; }, "Draft ready for your review");
  return (
    <Modal open onClose={onClose} title={`Consultation · ${e.patient_id} · ${e.id}`} wide>
      <div className="space-y-5">
        {rec?.allergies?.length > 0 && <div className="flex items-center gap-2 rounded-xl bg-rose-50 p-3 text-sm text-rose-800 ring-1 ring-rose-200"><ShieldAlert size={16} />Allergies: {rec.allergies.map((x) => `${x.allergen} (${x.severity})`).join(", ")}</div>}
        <section><span className="label">Vitals</span>
          <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">{Object.keys(v).map((k) => <Field key={k} label={k.replace("_", " ").replace("bp ", "BP ")}><input type="number" className="input py-2" value={v[k]} onChange={(x) => setV({ ...v, [k]: Number(x.target.value) })} /></Field>)}</div>
          <Button variant="ghost" className="mt-2 py-1.5 text-xs" onClick={vitals}>Save vitals</Button></section>
        <section><span className="label">Lab tests</span>
          <div className="flex flex-wrap gap-1.5">{Object.entries(TESTS).map(([k, n]) => <button type="button" key={k} aria-pressed={tests.includes(k)} onClick={() => setTests((t) => t.includes(k) ? t.filter((x) => x !== k) : [...t, k])} className={cx("chip", tests.includes(k) && "chip-on")}>{n}</button>)}</div>
          <Button variant="ghost" className="mt-2 py-1.5 text-xs" disabled={!tests.length} onClick={order}>Order tests</Button></section>
        <section><span className="label">Prescription</span>
          {rx.map((it, i) => (
            <div key={i} className="mb-2 grid grid-cols-12 gap-2">
              <select className="input col-span-5 py-2" value={it.drug_id} onChange={(x) => setRx(rx.map((r, j) => j === i ? { ...r, drug_id: x.target.value } : r))}>{Object.entries(DRUGS).map(([k, n]) => <option key={k} value={k}>{n}</option>)}</select>
              {["dose_mg", "frequency_per_day", "days"].map((k) => <input key={k} type="number" title={k} className="input col-span-2 py-2" value={it[k]} onChange={(x) => setRx(rx.map((r, j) => j === i ? { ...r, [k]: Number(x.target.value) } : r))} />)}
              <button type="button" aria-label={`Remove medicine row ${i + 1}`} className="focus-ring col-span-1 rounded text-slate-500 hover:text-rose-600" onClick={() => setRx(rx.filter((_, j) => j !== i))}>✕</button>
            </div>))}
          <div className="flex gap-2"><Button variant="ghost" icon={Plus} className="py-1.5 text-xs" onClick={() => setRx([...rx, { drug_id: "DRG-AMOX", dose_mg: 500, frequency_per_day: 3, days: 5 }])}>Add</Button><Button variant="ghost" className="py-1.5 text-xs" icon={Pill} onClick={prescribe}>Send to pharmacy</Button></div></section>
        <section className="grid gap-2 sm:grid-cols-3">
          <Field label="Diagnosis" className="sm:col-span-2"><input className="input" value={dx.diagnosis} onChange={(x) => setDx({ ...dx, diagnosis: x.target.value })} /></Field>
          <Field label="ICD-10"><input className="input" value={dx.diagnosis_code} onChange={(x) => setDx({ ...dx, diagnosis_code: x.target.value.toUpperCase() })} placeholder="J06.9" /></Field></section>
        <div className="flex flex-wrap gap-2 border-t border-slate-100 pt-4">
          <Button icon={Sparkles} variant="soft" onClick={draft} loading={ai === "loading"}>AI visit summary</Button>
          <Button icon={CheckCircle2} onClick={close} className="ml-auto">Close encounter</Button>
        </div>
        {ai && ai !== "loading" && <div className="rounded-xl bg-navy-50/70 p-4 text-sm ring-1 ring-navy-100"><p className="whitespace-pre-wrap">{ai.content}</p><ApprovalNotice r={ai} /></div>}
      </div>
    </Modal>
  );
}

export function Triage({ me, nav }) {
  const toast = useToast();
  const [f, setF] = useState({ patient_id: "P-1001", symptoms: "", age: 34, bp_systolic: 120, pulse: 82, spo2: 98, temperature_c: 37.2 });
  const [r, setR] = useState(null);
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true); setR(null);
    try {
      const { patient_id, symptoms, age, ...vit } = f;
      const x = await post("/agents/triage/invoke", { skill: "triage", input: { patient_id, symptoms, age, vitals: vit } });
      setR(x.result ? { ...x.result, escalated: x.escalated } : x);
    } catch (e) { toast(e); } finally { setBusy(false); }
  };
  const lvl = r?.urgency || r?.level;
  return (
    <Page title="AI triage" subtitle="Suggests urgency and department. Red-flag symptoms are escalated by rules, not the model. A nurse decides.">
      {me.role === "nurse" && <><NurseKpis /><YourServices me={me} nav={nav} /></>}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="Symptoms & vitals" icon={Bot}>
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3"><Field label="Patient id"><input className="input" value={f.patient_id} onChange={(e) => setF({ ...f, patient_id: e.target.value })} /></Field><Field label="Age"><input type="number" className="input" value={f.age} onChange={(e) => setF({ ...f, age: Number(e.target.value) })} /></Field></div>
            <Field label="Symptoms (patient's words)"><textarea rows={4} className="input" value={f.symptoms} onChange={(e) => setF({ ...f, symptoms: e.target.value })} placeholder="e.g. itchy rash on arms for 3 days, no fever" /></Field>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">{["bp_systolic", "pulse", "spo2", "temperature_c"].map((k) => <Field key={k} label={k.replace("_", " ")}><input type="number" className="input py-2" value={f[k]} onChange={(e) => setF({ ...f, [k]: Number(e.target.value) })} /></Field>)}</div>
            <div className="flex flex-wrap gap-1.5">{["Severe chest pain spreading to left arm, sweating", "Itchy rash on both arms for 3 days, no fever", "Fever 39.5 for two days, body ache"].map((s) => <button type="button" key={s} onClick={() => setF({ ...f, symptoms: s })} className="chip">{s}</button>)}</div>
            <Button loading={busy} icon={Sparkles} onClick={run} disabled={!f.symptoms}>Assess</Button>
          </div>
        </Card>
        <AnimatePresence mode="wait">
          {r ? (
            <motion.div key="r" initial={{ opacity: 0, x: 20 }} animate={{ opacity: 1, x: 0 }} className={cx("card p-6", r.escalated && "bg-rose-50 ring-2 ring-rose-300")}>
              {r.escalated ? <>
                <motion.div animate={{ scale: [1, 1.06, 1] }} transition={{ repeat: Infinity, duration: 1.2 }} className="flex items-center gap-3 text-rose-700"><Siren size={28} /><span className="text-xl font-bold">EMERGENCY - escalated</span></motion.div>
                <p className="mt-3 text-sm text-rose-900">{r.reply || r.advice || r.message}</p>
                <div className="mt-3 flex flex-wrap gap-1.5">{(r.red_flags || []).map((x) => <Badge key={x} tone="red">{x}</Badge>)}</div>
              </> : <>
                <div className="flex items-center justify-between"><span className="label !mb-0">Suggested urgency</span></div>
                <div className={cx("mt-2 text-3xl font-semibold capitalize", lvl === "urgent" ? "text-amber-600" : lvl === "emergency" ? "text-rose-600" : "text-emerald-600")}>{lvl}</div>
                <div className="mt-4 text-sm"><span className="text-slate-500">Department:</span> <b>{DEPTS[r.department_id] || r.department || r.department_id}</b></div>
                {(r.rationale || r.reasons?.length > 0) && <p className="mt-3 text-sm text-slate-600">{r.rationale || r.reasons.join(" ")}</p>}
                {!!r.citations?.length && <div className="mt-3 flex gap-1">{r.citations.map((c) => <Badge key={c.source || c} tone="gray">{c.source || c}</Badge>)}</div>}
                <p className="mt-4 text-xs text-slate-500">{r.disclaimer}</p>
              </>}
            </motion.div>) : <motion.div key="e" className="card p-5"><Empty text="The assessment will appear here." /></motion.div>}
        </AnimatePresence>
      </div>
    </Page>
  );
}

export function DoctorLabs() {
  const toast = useToast();
  const [d, reload, err] = useData(() => get("/lab/orders?status=resulted"));
  const [crit, reloadC] = useData(() => get("/lab/critical-alerts"));
  usePoll(reloadC, 8000);
  const [out, setOut] = useState({});
  const explain = act(toast, async (o) => { setOut((x) => ({ ...x, [o.id]: "loading" })); const r = await post("/agents/lab-results/invoke", { skill: "explain_result", input: { order_id: o.id } }); setOut((x) => ({ ...x, [o.id]: r })); return r; }, "Explanation drafted - review in Approvals", reload);
  const ack = act(toast, (a) => post(`/lab/critical-alerts/${a.id}/ack`), "Critical value acknowledged", reloadC);
  const pending = crit?.items?.filter((a) => a.status !== "acknowledged");
  return (
    <Page title="Lab results" subtitle="Critical values must be acknowledged within 5 minutes.">
      <AnimatePresence>{pending?.length > 0 && (
        <motion.div initial={{ opacity: 0, scale: 0.98 }} animate={{ opacity: 1, scale: 1 }} exit={{ opacity: 0 }} className="card border-rose-200 bg-rose-50 p-5">
          <div className="mb-3 flex items-center gap-2 font-semibold text-rose-700"><motion.span animate={{ opacity: [1, 0.3, 1] }} transition={{ repeat: Infinity, duration: 1 }}><AlertTriangle size={18} /></motion.span>Critical values awaiting acknowledgement</div>
          {pending.map((a) => <div key={a.id} className="flex items-center justify-between border-t border-rose-200 py-2 text-sm"><span><b>{a.patient_id}</b> · {a.code || a.test} = {a.value} · {fmt.t(a.raised_at)}</span><Button variant="danger" className="py-1.5 text-xs" onClick={() => ack(a)}>Acknowledge</Button></div>)}
        </motion.div>)}</AnimatePresence>
      <Card title="Resulted orders" icon={FlaskConical}>
        <Table rows={d?.items} error={err} onRetry={reload} cols={[{ h: "Order", k: "id" }, { h: "Patient", k: "patient_id" }, { h: "Results", r: (o) => <div className="flex flex-wrap gap-1">{o.results?.map((x) => <Badge key={x.code} tone={x.flag === "N" ? "gray" : x.flag.length > 1 ? "red" : "amber"}>{x.code} {x.value} {x.flag !== "N" ? x.flag : ""}</Badge>)}</div> },
          { h: "", r: (o) => out[o.id]?.approval ? <Badge tone="violet">awaiting approval</Badge> : <Button variant="soft" icon={Sparkles} className="py-1.5 text-xs" loading={out[o.id] === "loading"} onClick={() => explain(o)}>Draft explanation</Button> }]} />
      </Card>
    </Page>
  );
}

export function Inpatients({ me }) {
  const toast = useToast();
  const [d, reload, err] = useData(() => get("/admissions?status=admitted"));
  const [r, setR] = useState({});
  const flow = act(toast, async (a) => { setR((x) => ({ ...x, [a.id]: "loading" })); const res = await post("/flows/discharge", { patient_id: a.patient_id, admission_id: a.id }); setR((x) => ({ ...x, [a.id]: res })); return res; }, "Discharge summary drafted - approve it in Approvals");
  const discharge = act(toast, (a) => post(`/admissions/${a.id}/discharge`), "Discharged · bed released · final bill triggered", reload);
  return (
    <Page title="In-patients" subtitle="Discharge chain: AI summary draft → doctor approval → billing check → patient notification.">
      <Card title="Admitted" icon={BedDouble}>
        <Table rows={d?.items} error={err} onRetry={reload} cols={[{ h: "Admission", k: "id" }, { h: "Patient", k: "patient_id" }, { h: "Bed", k: "bed_id" }, { h: "Since", r: (a) => fmt.dt(a.admitted_at) },
          { h: "", r: (a) => <div className="flex gap-1.5">
            {me.role === "doctor" && (r[a.id]?.approval ? <Badge tone="violet">summary {r[a.id].approval.id}</Badge> : <Button variant="soft" icon={Sparkles} className="py-1.5 text-xs" loading={r[a.id] === "loading"} onClick={() => flow(a)}>Discharge summary</Button>)}
            <Button variant="ghost" className="py-1.5 text-xs" onClick={() => discharge(a)}>Discharge</Button></div> }]} />
      </Card>
    </Page>
  );
}

export function Beds() {
  const toast = useToast();
  const [occ, reloadO] = useData(() => get("/occupancy"));
  const [beds, reloadB] = useData(() => get("/beds"));
  const [adm, setAdm] = useState(null);
  const [pid, setPid] = useState("");
  const reload = () => { reloadO(); reloadB(); };
  const admit = act(toast, () => post("/admissions", { patient_id: pid, bed_id: adm.id, department_id: "DEP-GM" }), (r) => `Admitted ${r.patient_id} to ${r.bed_id}`, () => { setAdm(null); reload(); });
  const clean = act(toast, (b) => put(`/beds/${b.id}`, { status: "available" }), (r) => `Bed ${r.id} cleaned and available`, reload);
  const byWard = (beds?.items || []).reduce((m, b) => ((m[b.ward_id] ||= []).push(b), m), {});
  return (
    <Page title="Beds & wards" subtitle="Live occupancy. One bed holds one patient; one patient holds one bed.">
      <div className="grid gap-4 sm:grid-cols-4">
        <Stat label="Occupancy" value={occ ? `${Math.round(occ.occupancy_ratio * 100)}%` : null} icon={BedDouble} tone={occ?.occupancy_ratio > 0.85 ? "rose" : "brand"} />
        {occ?.wards?.slice(0, 3).map((w) => <Stat key={w.ward_id} label={w.ward || w.name || w.ward_id} value={`${w.occupied}/${w.beds ?? w.total}`} hint={`${Math.round(w.occupancy_ratio * 100)}% full`} tone="sky" />)}
      </div>
      {Object.entries(byWard).map(([w, bs]) => (
        <Card key={w} title={w} icon={BedDouble}>
          <div className="grid grid-cols-4 gap-2 sm:grid-cols-8 lg:grid-cols-10">
            {bs.map((b) => (
              <motion.button key={b.id} whileHover={{ y: -2 }} onClick={() => b.status === "available" ? setAdm(b) : b.status === "cleaning" && clean(b)} title={b.patient_id || (b.status === "cleaning" ? "Cleaning - click when the bed is ready" : b.status)}
                aria-label={`Bed ${b.id}: ${b.patient_id || b.status}${b.status === "available" ? " - admit a patient" : b.status === "cleaning" ? " - mark clean and available" : ""}`}
                className={cx("rounded-xl p-2.5 text-left text-xs ring-1 transition", b.status === "available" ? "bg-emerald-50 ring-emerald-200 hover:ring-emerald-400" : b.status === "occupied" ? "bg-rose-50 ring-rose-200" : "bg-amber-50 ring-amber-200")}>
                <div className="font-semibold">{b.id.split("-").slice(-1)}</div><div className="truncate text-[10px] text-slate-500">{b.patient_id || b.status}</div>
              </motion.button>))}
          </div>
        </Card>))}
      <Modal open={!!adm} onClose={() => setAdm(null)} title={`Admit to ${adm?.id}`}>
        <Field label="Patient id"><input className="input" value={pid} onChange={(e) => setPid(e.target.value.toUpperCase())} placeholder="P-1001" /></Field>
        <Button className="mt-4" onClick={admit}>Admit</Button>
      </Modal>
    </Page>
  );
}

// ---------------- lab ----------------
export function LabWorklist({ me, nav }) {
  const toast = useToast();
  const [d, reload, err] = useData(() => get("/lab/orders"));
  usePoll(reload, 10000);
  const [o, setO] = useState(null);
  const [vals, setVals] = useState({});
  const collect = act(toast, (x) => post(`/lab/orders/${x.id}/collect`), "Sample collected", reload);
  const submit = act(toast, () => post(`/lab/orders/${o.id}/results`, { results: Object.entries(vals).filter(([, v]) => v !== "").map(([code, value]) => ({ code, value: Number(value) })) }),
    (r) => r.critical ? "Critical value - doctor is being alerted now" : "Results entered", () => { setO(null); reload(); });
  const [tab, setTab] = useState("Open");
  const rows = d?.items?.filter((x) => tab === "Open" ? ["ordered", "collected"].includes(x.status) : !["ordered", "collected"].includes(x.status));
  const [crit] = useData(() => get("/lab/critical-alerts"));
  const n = (s) => d?.items ? d.items.filter((x) => x.status === s).length : null;
  return (
    <Page title="Lab worklist" subtitle="Collect samples, enter results. Abnormal and critical values are flagged automatically." actions={<Tabs tabs={["Open", "Done"]} value={tab} onChange={setTab} />}>
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="To collect" value={n("ordered")} icon={FlaskConical} /><Stat label="Awaiting results" value={n("collected")} icon={Activity} tone="violet" />
        <Stat label="Resulted" value={n("resulted")} icon={CheckCircle2} tone="sky" /><Stat label="Critical alerts" value={crit?.items?.length ?? null} icon={Siren} tone="rose" />
      </div>
      <YourServices me={me} nav={nav} />
      <Card title="Orders" icon={FlaskConical}>
        <Table rows={rows} error={err} onRetry={reload} cols={[{ h: "Order", k: "id" }, { h: "Patient", k: "patient_id" }, { h: "Tests", r: (x) => x.tests.map((t) => TESTS[t] || t).join(", ") }, { h: "Ordered", r: (x) => fmt.t(x.ordered_at) }, { h: "Status", r: (x) => <Badge>{x.status}</Badge> },
          { h: "", r: (x) => x.status === "ordered" ? <Button variant="ghost" className="py-1.5 text-xs" onClick={() => collect(x)}>Collect</Button> : x.status === "collected" && <Button className="py-1.5 text-xs" onClick={() => { setVals({}); setO(x); }}>Enter results</Button> }]} />
      </Card>
      <Modal open={!!o} onClose={() => setO(null)} title={`Results · ${o?.id}`}>
        <div className="space-y-3">{o?.tests.map((t) => <Field key={t} label={TESTS[t] || t}><input type="number" step="any" className="input" value={vals[t] ?? ""} onChange={(e) => setVals({ ...vals, [t]: e.target.value })} /></Field>)}</div>
        <Button className="mt-4" onClick={submit}>Verify & release to doctor</Button>
      </Modal>
    </Page>
  );
}

export function CriticalAlerts() {
  const [d, reload, err] = useData(() => get("/lab/critical-alerts"));
  usePoll(reload, 8000);
  return (
    <Page title="Critical alerts" subtitle="Target: doctor alerted within 1 minute, acknowledged within 5 minutes.">
      <Card title="Alerts" icon={AlertTriangle}><Table rows={d?.items} error={err} onRetry={reload} cols={[{ h: "Alert", k: "id" }, { h: "Patient", k: "patient_id" }, { h: "Doctor", k: "doctor_id" }, { h: "Value", r: (a) => <b>{a.code} {a.value}</b> },
        { h: "Raised", r: (a) => fmt.t(a.raised_at) }, { h: "Acknowledged", r: (a) => fmt.t(a.acknowledged_at) }, { h: "Status", r: (a) => <Badge>{a.status}</Badge> }]} /></Card>
    </Page>
  );
}

function NurseKpis() {
  const [occ] = useData(() => get("/occupancy"));
  const [adm] = useData(() => get("/admissions?status=admitted"));
  return (
    <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
      <Stat label="In-patients" value={adm?.items?.length ?? null} icon={Users} tone="violet" />
      <Stat label="Bed occupancy" value={occ?.occupancy_ratio != null ? `${Math.round(occ.occupancy_ratio * 100)}%` : occ ? "—" : null} icon={BedDouble} tone={occ?.occupancy_ratio > 0.85 ? "rose" : "brand"} />
      {occ?.wards?.slice(0, 2).map((w) => <Stat key={w.ward_id} label={w.ward || w.name || w.ward_id} value={`${w.occupied}/${w.beds ?? w.total}`} hint={`${Math.round(w.occupancy_ratio * 100)}% full`} icon={Activity} tone="sky" />)}
    </div>
  );
}
// ---------------- pharmacy ----------------
export function PharmacyQueue({ me, nav }) {
  const toast = useToast();
  const [d, reload, err] = useData(() => get("/pharmacy/queue?status=pending,verified,reviewed,received"));
  usePoll(reload, 8000);
  const [q, setQ] = useState(null);
  const [reason, setReason] = useState("");
  const decide = act(toast, (decision) => post(`/pharmacy/prescriptions/${q.prescription_id}/verify`, { decision, reason }), "Decision recorded", () => { setQ(null); setReason(""); reload(); });
  const dispense = act(toast, (x) => post("/dispense", { prescription_id: x.prescription_id }), "Dispensed · stock updated · charge sent to billing", reload);
  return (
    <Page title="Prescription queue" subtitle="Every prescription is pre-checked by the Pharmacy Safety agent. You make the call.">
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="In queue" value={d?.items?.length ?? null} icon={Pill} />
        <Stat label="To review" value={d?.items ? d.items.filter((x) => !["verified"].includes(x.status) && !["approved", "overridden"].includes(x.decision)).length : null} icon={ClipboardList} tone="violet" />
        <Stat label="AI warnings" value={d?.items ? d.items.filter((x) => x.safety_review?.warnings?.length).length : null} icon={ShieldAlert} tone="rose" />
        <Stat label="Ready to dispense" value={d?.items ? d.items.filter((x) => x.status === "verified" || ["approved", "overridden"].includes(x.decision)).length : null} icon={CheckCircle2} tone="sky" />
      </div>
      <YourServices me={me} nav={nav} />
      <Card title="Queue" icon={Pill}>
        <Table rows={d?.items} error={err} onRetry={reload} rowKey="prescription_id" cols={[{ h: "Rx", k: "prescription_id" }, { h: "Patient", k: "patient_id" }, { h: "Items", r: (x) => x.items.map((i) => DRUGS[i.drug_id] || i.drug_id).join(", ") },
          { h: "AI safety check", r: (x) => !x.safety_review ? <span className="text-xs text-slate-500">checking…</span> : x.safety_review.warnings?.length ? <Badge tone="red">{x.safety_review.warnings.length} warning(s)</Badge> : <Badge tone="green">no issues</Badge> },
          { h: "Status", r: (x) => <Badge>{x.status}</Badge> },
          { h: "", r: (x) => x.status === "verified" || x.decision === "approved" || x.decision === "overridden" ? <Button className="py-1.5 text-xs" onClick={() => dispense(x)}>Dispense</Button> : <Button variant="ghost" className="py-1.5 text-xs" onClick={() => setQ(x)}>Review</Button> }]} />
      </Card>
      <Modal open={!!q} onClose={() => setQ(null)} title={`Verify ${q?.prescription_id}`} wide>
        {q && <div className="space-y-4">
          {q.items.map((i, k) => <div key={k} className="rounded-xl p-3 text-sm ring-1 ring-slate-100"><b>{DRUGS[i.drug_id] || i.drug_id}</b> · {i.dose_mg} mg × {i.frequency_per_day}/day × {i.days} days</div>)}
          {q.safety_review && <div className="rounded-xl bg-navy-50/70 p-4 ring-1 ring-navy-100">
            <div className="mb-2 text-xs text-slate-500">Automated safety check - advisory, the pharmacist decides</div>
            {q.safety_review.warnings?.map((w, k) => <div key={k} className="mb-2 flex gap-2 text-sm"><AlertTriangle size={16} className={["high", "major"].includes(w.severity) ? "text-rose-600" : "text-amber-600"} /><div><b className="capitalize">{w.type}</b>: {w.detail || w.message} <Badge tone="gray">{w.source}</Badge></div></div>)}
            {q.safety_review.summary && <p className="text-sm text-slate-600">{q.safety_review.summary}</p>}
          </div>}
          <Field label="Reason (required to override or reject when warnings exist)"><input className="input" value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
          <div className="flex gap-2"><Button onClick={() => decide("approved")}>Approve</Button><Button variant="ghost" onClick={() => decide("overridden")}>Override</Button><Button variant="danger" onClick={() => decide("rejected")}>Reject</Button></div>
        </div>}
      </Modal>
    </Page>
  );
}

export function Stock() {
  const toast = useToast();
  const [d, reload, err] = useData(() => get("/stock"));
  const restock = act(toast, (x) => post("/stock/restock", { drug_id: x.id, quantity: 200 }), "Restocked +200", reload);
  return (
    <Page title="Stock" subtitle="Items at or below reorder level raise StockBelowReorderLevel events.">
      <Card title="Medicines" icon={Pill}>
        <Table rows={d?.items} error={err} onRetry={reload} cols={[{ h: "Medicine", k: "name" }, { h: "Category", k: "category" },
          { h: "Stock", r: (x) => <div className="flex items-center gap-2"><div className="h-1.5 w-24 overflow-hidden rounded-full bg-slate-100"><motion.div initial={{ width: 0 }} animate={{ width: `${Math.min(100, (x.stock / (x.reorder_level * 4)) * 100)}%` }} className={cx("h-full rounded-full", x.low_stock ? "bg-rose-500" : "bg-brand-500")} /></div>{x.stock}</div> },
          { h: "Reorder at", k: "reorder_level" }, { h: "", r: (x) => x.low_stock && <Button variant="ghost" className="py-1.5 text-xs" onClick={() => restock(x)}>Restock</Button> }]} />
      </Card>
    </Page>
  );
}

// ---------------- billing ----------------
export function Billing({ me, nav }) {
  const toast = useToast();
  const [pid, setPid] = useState("P-1001");
  const [ch, reloadC, chErr] = useData(() => get(`/charges?patient_id=${pid}`), [pid]);
  const [inv, reloadI, invErr] = useData(() => get(`/invoices?patient_id=${pid}`), [pid]);
  const make = act(toast, (type) => post("/invoices", { patient_id: pid, type }), (r) => `Invoice ${r.id} generated · ${fmt.inr(r.total)}`, () => { reloadC(); reloadI(); });
  const unbilled = ch?.items?.filter((c) => !c.invoice_id);
  const [claims] = useData(() => get("/claims"));
  return (
    <Page title="Billing" subtitle="Charges arrive automatically from consultations, labs, pharmacy and bed stays.">
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label={`Unbilled · ${pid}`} value={unbilled ? fmt.inr(unbilled.reduce((s, c) => s + (c.amount || 0), 0)) : null} hint={unbilled ? `${unbilled.length} charge(s)` : undefined} icon={Receipt} />
        <Stat label={`Outstanding · ${pid}`} value={inv?.items ? fmt.inr(inv.items.reduce((s, i) => s + (i.balance || 0), 0)) : null} icon={CreditCard} tone="amber" />
        <Stat label="Invoices" value={inv?.items?.length ?? null} icon={ClipboardList} tone="sky" /><Stat label="Claims" value={claims?.items?.length ?? null} icon={ShieldAlert} tone="violet" />
      </div>
      <YourServices me={me} nav={nav} />
      <Card><div className="flex flex-wrap items-end gap-3"><Field label="Patient id" className="w-full sm:w-48"><input className="input" value={pid} onChange={(e) => setPid(e.target.value.toUpperCase())} /></Field>
        <Button disabled={!unbilled?.length} onClick={() => make("opd")}>Generate OPD invoice</Button><Button variant="ghost" disabled={!unbilled?.length} onClick={() => make("ipd")}>Generate IPD invoice</Button></div></Card>
      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="Unbilled charges"><Table rows={unbilled} error={chErr} onRetry={reloadC} cols={[{ h: "Source", r: (c) => <Badge tone="gray">{c.source}</Badge> }, { h: "Description", k: "description" }, { h: "Amount", r: (c) => fmt.inr(c.amount) }]} /></Card>
        <Card title="Invoices"><Table rows={inv?.items} error={invErr} onRetry={reloadI} cols={[{ h: "Invoice", k: "id" }, { h: "Total", r: (i) => fmt.inr(i.total) }, { h: "Balance", r: (i) => fmt.inr(i.balance) }, { h: "Status", r: (i) => <Badge>{i.status}</Badge> }]} /></Card>
      </div>
    </Page>
  );
}

export function Claims() {
  const toast = useToast();
  const [d, reload, err] = useData(() => get("/claims"));
  const [inv, setInv] = useState("");
  const [r, setR] = useState(null);
  const [busy, setBusy] = useState(false);
  const pre = async () => { setBusy(true); setR(null); try { setR(await post("/agents/billing-insurance/invoke", { skill: "precheck_claim", input: { invoice_id: inv } })); reload(); } catch (e) { toast(e); } finally { setBusy(false); } };
  return (
    <Page title="Insurance claims" subtitle="The Billing agent pre-checks the claim against MockCare rules; a billing officer approves submission.">
      <Card title="Pre-check a claim" icon={ShieldAlert}>
        <div className="flex gap-2"><input className="input max-w-xs" placeholder="Invoice id, e.g. INV-…" value={inv} onChange={(e) => setInv(e.target.value.toUpperCase())} /><Button icon={Sparkles} loading={busy} onClick={pre}>Pre-check</Button></div>
        <AnimatePresence>{r && (
          <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} className="mt-4 space-y-2">
            <div className="flex items-center gap-2">{r.ready ? <Badge tone="green">ready to submit</Badge> : <Badge tone="red">blocked</Badge>}</div>
            {r.recommendations?.map((x) => <div key={x.code} className="flex items-start gap-2 rounded-xl bg-amber-50 p-3 text-sm ring-1 ring-amber-200"><AlertTriangle size={16} className="mt-0.5 text-amber-600" /><div><b>{x.code.replaceAll("_", " ")}</b> - {x.action} <Badge tone="gray">{x.source}</Badge></div></div>)}
            <ApprovalNotice r={r} />
          </motion.div>)}</AnimatePresence>
      </Card>
      <Card title="Claims"><Table rows={d?.items} error={err} onRetry={reload} cols={[{ h: "Claim", k: "id" }, { h: "Invoice", k: "invoice_id" }, { h: "Patient", k: "patient_id" }, { h: "Status", r: (c) => <Badge>{c.status}</Badge> }, { h: "Insurer ref", r: (c) => c.insurer_ref || "—" }, { h: "Created", r: (c) => fmt.dt(c.created_at) }]} /></Card>
    </Page>
  );
}
