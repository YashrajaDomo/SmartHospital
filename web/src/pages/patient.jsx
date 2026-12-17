import { AnimatePresence, motion } from "framer-motion";
import { Bot, CalendarCheck, Eraser, CalendarClock, CreditCard, Download, FlaskConical, Sparkles, Sun, Sunset, X } from "lucide-react";
import { useEffect, useState } from "react";
import { DEPTS, fmt, get, post, put, session } from "../api";
import { ConciergeChat, useAssistant } from "../assistant";
import { YourServices } from "../services";
import { Badge, Button, Card, cx, Empty, Field, item, Modal, Page, Stat, Table, useData, useToast } from "../ui";

const today = () => new Date().toISOString().slice(0, 10);
const addDays = (n) => new Date(Date.now() + n * 864e5).toISOString().slice(0, 10);

export function PatientHome({ me, nav }) {
  const toast = useToast();
  const [appts, reload, apptsErr] = useData(() => get(`/appointments?patient_id=${me.patient_id}`));
  const [inv, reloadInv, invErr] = useData(() => get(`/invoices?patient_id=${me.patient_id}`));
  const [res] = useData(() => get(`/lab/patients/${me.patient_id}/results`));
  const upcoming = appts?.items?.filter((a) => ["booked", "checked_in"].includes(a.status)) || null;
  const balance = inv?.items?.reduce((s, i) => s + (i.balance || 0), 0);
  const cancel = async (a) => { try { await post(`/appointments/${a.id}/cancel`, { reason: "patient request" }); toast("Appointment cancelled"); reload(); } catch (e) { toast(e); } };
  return (
    <Page title={`Hello, ${me.name?.split(" ")[0] || "there"}`} subtitle={`Patient id ${me.patient_id} · your health at a glance`}>
      <div className="grid gap-4 sm:grid-cols-3">
        <Stat label="Upcoming visits" value={upcoming?.length} icon={CalendarCheck} />
        <Stat label="Lab reports" value={res?.items?.length} icon={FlaskConical} tone="violet" />
        <Stat label="Balance due" value={balance == null ? null : fmt.inr(balance)} icon={CreditCard} tone="amber" />
      </div>
      <YourServices me={me} nav={nav} />
      <Card title="Appointments" icon={CalendarClock}>
        <Table rows={appts?.items} error={apptsErr} onRetry={reload} empty="No appointments yet - book one in seconds." cols={[
          { h: "When", r: (a) => <span className="font-medium">{fmt.dt(a.slot_start)}</span> },
          { h: "Department", r: (a) => DEPTS[a.department_id] || a.department_id },
          { h: "Doctor", k: "doctor_id" }, { h: "Status", r: (a) => <Badge>{a.status}</Badge> },
          { h: "", r: (a) => a.status === "booked" && <Button variant="ghost" className="py-1.5 text-xs" onClick={() => cancel(a)}>Cancel</Button> },
        ]} />
      </Card>
    </Page>
  );
}

export function SlotPicker({ patientId, onBooked, channel = "portal" }) {
  const toast = useToast();
  const [dep, setDep] = useState("DEP-GM");
  const [day, setDay] = useState(addDays(1));
  const [part, setPart] = useState("");
  const [slots, setSlots] = useState(null);
  const [pick, setPick] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setSlots(null); setPick(null); get(`/appointments/slots?department=${dep}&date=${day}&part=${part}`).then((r) => setSlots(r.items)).catch((e) => { setSlots([]); toast(e); }); }, [dep, day, part, toast]);
  const book = async () => {
    setBusy(true);
    try { const a = await post("/appointments", { patient_id: patientId, slot_id: pick.slot_id, reason: "" }, { "x-channel": channel }); toast(`Booked ${a.id} · confirmation on its way`); onBooked?.(a); setPick(null); setSlots((s) => s.filter((x) => x.slot_id !== pick.slot_id)); }
    catch (e) { toast(e.status === 409 ? "That slot was just taken - please pick another" : e); } finally { setBusy(false); }
  };
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap gap-2">
        {Object.entries(DEPTS).filter(([k]) => k !== "DEP-ER").map(([k, v]) => (
          <button type="button" key={k} aria-pressed={dep === k} onClick={() => setDep(k)} className={cx("focus-ring rounded-full px-3.5 py-1.5 text-sm font-medium transition", dep === k ? "bg-brand-600 text-white shadow-md shadow-brand-600/25" : "bg-white text-slate-600 ring-1 ring-slate-200 hover:ring-slate-300")}>{v}</button>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {[...Array(7)].map((_, i) => { const d = addDays(i); const dt = new Date(d); return (
          <button type="button" key={d} aria-pressed={day === d} onClick={() => setDay(d)} className={cx("focus-ring w-16 rounded-2xl py-2 text-center transition", day === d ? "bg-navy-900 dark:bg-brand-700 text-white" : "bg-white ring-1 ring-slate-200 hover:ring-slate-300")}>
            <div className="text-[11px] uppercase opacity-70">{dt.toLocaleDateString("en-IN", { weekday: "short" })}</div><div className="text-lg font-semibold">{dt.getDate()}</div>
          </button>); })}
        <div className="ml-auto flex gap-1">
          {[["", "Any"], ["morning", "Morning"], ["afternoon", "Afternoon"]].map(([k, l]) => (
            <button type="button" key={k} aria-pressed={part === k} onClick={() => setPart(k)} className={cx("focus-ring flex items-center gap-1 rounded-lg px-3 py-1.5 text-xs font-medium", part === k ? "bg-brand-50 text-brand-700" : "text-slate-500")}>
              {k === "morning" ? <Sun size={13} /> : k === "afternoon" ? <Sunset size={13} /> : null}{l}</button>))}
        </div>
      </div>
      {!slots ? <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">{[...Array(12)].map((_, i) => <div key={i} className="shimmer h-16 rounded-xl" />)}</div>
        : !slots.length ? <Empty text="No free slots - try another day, or join the waiting list from the front desk." />
          : <motion.div layout className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6">
            {slots.map((s, i) => (
              <motion.button key={s.slot_id} initial={{ opacity: 0, scale: 0.9 }} animate={{ opacity: 1, scale: 1 }} transition={{ delay: i * 0.015 }} whileHover={{ y: -2 }}
                onClick={() => setPick(s)} className={cx("rounded-xl p-3 text-left ring-1 transition", pick?.slot_id === s.slot_id ? "bg-brand-600 text-white ring-brand-600" : "bg-white ring-slate-200 hover:ring-brand-300")}>
                <div className="font-semibold">{fmt.t(s.start)}</div><div className={cx("truncate text-xs", pick?.slot_id === s.slot_id ? "text-brand-100" : "text-slate-500")}>{s.doctor_name || s.doctor_id}</div>
              </motion.button>))}
          </motion.div>}
      <AnimatePresence>{pick && (
        <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 12 }} className="flex items-center justify-between rounded-2xl bg-navy-900 dark:bg-brand-700 p-4 text-white">
          <div><div className="text-sm opacity-70">{DEPTS[dep]} · {pick.doctor_name || pick.doctor_id}</div><div className="font-semibold">{fmt.dt(pick.start)}</div></div>
          <Button loading={busy} onClick={book} className="bg-white !text-ink hover:bg-brand-50">Confirm booking</Button>
        </motion.div>)}</AnimatePresence>
    </div>
  );
}

export function Book({ me }) {
  return <Page title="Book a visit" subtitle="Pick a department, a day and a time. You'll get SMS / email reminders 24h and 2h before."><Card><SlotPicker patientId={me.patient_id} /></Card></Page>;
}

export function Assistant({ me }) {
  const a = useAssistant();
  return (
    <Page title="AI assistant" subtitle="Scheduling and hospital information only - never medical advice. Nothing is booked until you confirm.">
      <motion.div variants={item} className="card flex h-[68vh] min-h-[420px] flex-col overflow-hidden">
        <div className="flex items-center gap-3 border-b border-slate-100 px-5 py-3">
          <span aria-hidden="true" className="grid h-9 w-9 place-items-center rounded-xl bg-brand-600 text-white"><Bot size={18} /></span>
          <div className="flex-1"><div className="text-sm font-semibold">Patient Concierge</div><div className="text-xs text-slate-500">LangGraph orchestrator · A2A · MCP tools · same conversation as the floating assistant</div></div>
          {me.role === "receptionist" && <input className="input w-32 py-1.5 sm:w-40" aria-label="Patient id" placeholder="Patient id" value={a.pid} onChange={(e) => a.setPid(e.target.value)} />}
          <Button variant="ghost" icon={Eraser} className="py-1.5 text-xs" onClick={a.clear} disabled={a.busy}>Clear</Button>
        </div>
        <ConciergeChat />
      </motion.div>
    </Page>
  );
}

export function Results({ me }) {
  const [r] = useData(() => get(`/lab/patients/${me.patient_id}/results`));
  return (
    <Page title="Lab results" subtitle="Results appear here after your doctor has reviewed them and released an explanation.">
      {!r ? <div className="shimmer h-40 rounded-2xl" /> : !r.items.length ? <Empty text="No lab results yet" /> : r.items.map((o) => (
        <Card key={o.id} title={`${o.id} · ${(o.tests || []).join(", ")}`} icon={FlaskConical} action={<Badge>{o.status}</Badge>}>
          {o.results ? <>
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {o.results.map((x) => (
                <div key={x.code} className={cx("rounded-xl p-3 ring-1", x.flag === "N" ? "ring-slate-100" : "bg-amber-50/60 ring-amber-200")}>
                  <div className="flex justify-between text-xs text-slate-500"><span>{x.name}</span><Badge>{x.flag}</Badge></div>
                  <div className="mt-1 text-xl font-semibold">{x.value} <span className="text-xs font-normal text-slate-500">{x.unit}</span></div>
                  <div className="text-xs text-slate-500">ref {x.low}–{x.high}</div>
                </div>))}
            </div>
            {o.explanation?.content && <div className="mt-4 rounded-xl bg-brand-50/60 p-4 text-sm text-slate-700 ring-1 ring-brand-100"><div className="mb-1 flex gap-2"><Badge tone="green">doctor approved</Badge></div>{o.explanation.content}</div>}
          </> : <p className="text-sm text-slate-500">Waiting for your doctor's review.</p>}
        </Card>))}
    </Page>
  );
}

export function Bills({ me }) {
  const toast = useToast();
  const [inv, reloadInv, invErr] = useData(() => get(`/invoices?patient_id=${me.patient_id}`));
  const [open, setOpen] = useState(null);
  const [exp, setExp] = useState(null);
  const view = async (i) => { setExp(null); try { setOpen(await get(`/invoices/${i.id}`)); } catch (e) { toast(e); } };
  const explain = async () => { setExp("loading"); try { setExp(await post("/agents/billing-insurance/invoke", { skill: "explain_bill", input: { invoice_id: open.id } })); } catch (e) { setExp(null); toast(e); } };
  const pdf = async () => {
    const r = await fetch(`/api/v1/invoices/${open.id}/pdf`, { headers: { authorization: `Bearer ${session.get().token}` } });
    const url = URL.createObjectURL(await r.blob()); window.open(url, "_blank");
  };
  const pay = async () => { try { await post("/payments", { invoice_id: open.id, amount: open.balance, method: "upi" }); toast("Payment received - thank you"); setOpen(await get(`/invoices/${open.id}`)); } catch (e) { toast(e); } };
  return (
    <Page title="Bills & payments" subtitle="Itemised invoices, PDF download, and a plain-language explanation from the billing assistant.">
      <Card title="Invoices" icon={CreditCard}>
        <Table rows={inv?.items} error={invErr} onRetry={reloadInv} onRow={view} empty="No invoices" cols={[
          { h: "Invoice", k: "id" }, { h: "Type", r: (i) => i.type.toUpperCase() }, { h: "Date", r: (i) => fmt.dt(i.created_at) },
          { h: "Total", r: (i) => <b>{fmt.inr(i.total)}</b> }, { h: "Balance", r: (i) => fmt.inr(i.balance) }, { h: "Status", r: (i) => <Badge>{i.status}</Badge> }]} />
      </Card>
      <Modal open={!!open} onClose={() => setOpen(null)} title={open?.id} wide>
        {open && <div className="space-y-4">
          <div className="divide-y divide-slate-100 rounded-xl ring-1 ring-slate-100">
            {open.items?.map((it, i) => <div key={i} className="flex justify-between px-4 py-2.5 text-sm"><span>{it.description}</span><span className="font-medium">{fmt.inr(it.amount)}</span></div>)}
            <div className="flex justify-between bg-slate-50 px-4 py-2.5 text-sm"><span>GST</span><span>{fmt.inr(open.tax)}</span></div>
            <div className="flex justify-between px-4 py-3 font-semibold"><span>Total</span><span>{fmt.inr(open.total)}</span></div>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button icon={Sparkles} variant="soft" onClick={explain} loading={exp === "loading"}>Explain my bill</Button>
            <Button icon={Download} variant="ghost" onClick={pdf}>PDF</Button>
            {open.balance > 0 && <Button onClick={pay}>Pay {fmt.inr(open.balance)}</Button>}
          </div>
          <AnimatePresence>{exp && exp !== "loading" && (
            <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} className="rounded-xl bg-mint p-4 text-sm ring-1 ring-brand-100">
              <div className="mb-2 flex flex-wrap gap-2"><Badge tone="green">amounts match invoice</Badge><Badge tone="gray">{exp.host}</Badge></div>
              <div className="whitespace-pre-wrap">{exp.explanation}</div>
            </motion.div>)}</AnimatePresence>
        </div>}
      </Modal>
    </Page>
  );
}

export function Preferences() {
  const toast = useToast();
  const [p, reload] = useData(() => get("/preferences"));
  const [f, setF] = useState(null);
  useEffect(() => { if (p) setF(p); }, [p]);
  const save = async () => { try { await put("/preferences", f); toast(f.consent ? "Preferences saved" : "Memory cleared - nothing is stored"); reload(); } catch (e) { toast(e); } };
  if (!f) return <Page title="Preferences"><div className="shimmer h-40 rounded-2xl" /></Page>;
  return (
    <Page title="Preferences & privacy" subtitle="The assistant remembers only these non-clinical preferences, and only with your consent.">
      <Card>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Language"><select className="input" value={f.language} onChange={(e) => setF({ ...f, language: e.target.value })}>{["en", "hi", "mr", "ta", "te", "bn"].map((x) => <option key={x}>{x}</option>)}</select></Field>
          <Field label="Reminder channel"><select className="input" value={f.reminder_channel} onChange={(e) => setF({ ...f, reminder_channel: e.target.value })}><option>sms</option><option>email</option></select></Field>
        </div>
        <label className="mt-5 flex items-center gap-3 text-sm"><input type="checkbox" className="h-4 w-4 accent-brand-600" checked={f.consent} onChange={(e) => setF({ ...f, consent: e.target.checked })} />I consent to the assistant remembering these preferences. Unticking deletes them.</label>
        <Button className="mt-5" onClick={save}>Save</Button>
      </Card>
    </Page>
  );
}
