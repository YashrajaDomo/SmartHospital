// Shared AI assistant: one conversation per signed-in session, used by the patient/reception Assistant page
// and by the floating bottom-right panel on every role. Only existing endpoints are called:
//   POST /chat                         (patient, receptionist - Concierge)
//   POST /agents/{agent}/invoke        (role-allowed agents, same payloads as the pages)
import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, ArrowUpRight, BotMessageSquare, Eraser, RotateCcw, Gauge, Pill, Receipt, Send, Sparkles, Stethoscope, User, X } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { DEPTS, fmt, post } from "./api";
import { Badge, Button, cx } from "./ui";

const CONCIERGE_ROLES = ["patient", "receptionist"];
const CHIPS = ["I need a skin doctor tomorrow morning", "What are the visiting hours?", "Show my appointments", "Cancel my appointment"];

// Copilot quick actions: agent + skill + input exactly as the staff/ops pages send them.
const ACTIONS = {
  triage: { label: "Triage check", icon: Stethoscope, agent: "triage", skill: "triage", placeholder: "Describe the symptoms…", input: (v) => ({ symptoms: v }),
    samples: ["Itchy rash on both arms for 3 days, no fever", "Severe chest pain spreading to left arm, sweating"] },
  safety: { label: "Prescription safety check", icon: Pill, agent: "pharmacy-safety", skill: "check_prescription", placeholder: "Prescription id, e.g. RX-C7AE7D", input: (v) => ({ prescription_id: v.trim().toUpperCase() }) },
  bill: { label: "Explain a bill", icon: Receipt, agent: "billing-insurance", skill: "explain_bill", placeholder: "Invoice id, e.g. INV-…", input: (v) => ({ invoice_id: v.trim().toUpperCase() }) },
  brief: { label: "Daily operations brief", icon: Gauge, agent: "operations", skill: "daily_brief", input: () => ({}), instant: true },
};
const ROLE_ACTIONS = { doctor: ["triage", "safety"], nurse: ["triage"], pharmacist: ["safety"], billing_officer: ["bill"], administrator: ["brief"] };
const ROLE_NOTE = {
  doctor: "I can run a triage check on symptoms or a safety check on a prescription. You stay in charge of every decision.",
  nurse: "Describe the symptoms and I'll suggest urgency and department. Red flags are escalated by rules, not the model.",
  pharmacist: "Give me a prescription id and I'll check allergies, interactions, doses and stock, with sources.",
  billing_officer: "Give me an invoice id and I'll explain it in plain language - amounts always match the invoice.",
  administrator: "I can generate today's operations brief from live figures, with sources.",
  lab_technician: "No AI agent acts on lab work - results are entered by you and flagged by rules. Quick links:",
  sre: "Platform health lives in the dashboards. Quick links to what you need most:",
};

const Ctx = createContext(null);
export const useAssistant = () => useContext(Ctx);

export function AssistantProvider({ me, nav, children }) {
  const concierge = CONCIERGE_ROLES.includes(me.role);
  const [open, setOpen] = useState(false);
  const [sid] = useState(() => Math.random().toString(36).slice(2, 10));
  const [pid, setPid] = useState(me.patient_id || "");
  const [busy, setBusy] = useState(false);
  const greeting = () => ({ who: "bot", greeting: true, text: concierge
    ? "Hi! I'm the CityCare assistant. I can find and book appointments, reschedule or cancel, and answer questions about the hospital. What do you need?"
    : `Hi ${me.name?.split(" ")[0] || ""}! ${ROLE_NOTE[me.role] || "How can I help?"}` });
  const [msgs, setMsgs] = useState(() => [greeting()]);
  const add = (m) => setMsgs((x) => [...x, m]);
  // 5xx / network failures get a Retry button; 4xx are shown as-is (retrying would not help).
  const failed = (e, retry) => add({ who: "bot", err: true, retry: !e.status || e.status >= 500 ? retry : null,
    text: !e.status || e.status >= 500 ? "Something went wrong - please try again." : e.message });

  const send = useCallback(async (t, again = false) => {
    if (!t?.trim()) return;
    if (!again) add({ who: "me", text: t });
    setBusy(true);
    try {
      const r = await post("/chat", { session_id: sid, message: t, patient_id: pid });
      add({ who: "bot", text: r.reply, ai: true, r });
    } catch (e) { failed(e, { chat: t }); } finally { setBusy(false); }
  }, [sid, pid]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = useCallback(async (key, value = "", again = false) => {
    const a = ACTIONS[key];
    if (!again) add({ who: "me", text: a.instant ? a.label : `${a.label}: ${value}` });
    setBusy(true);
    try {
      const r = await post(`/agents/${a.agent}/invoke`, { skill: a.skill, input: a.input(value) });
      add({ who: "bot", ai: !r.error, kind: key, r, text: r.error ? `Couldn't complete: ${r.error}` : "" });
    } catch (e) { failed(e, { key, value }); } finally { setBusy(false); }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const retry = (m) => { setMsgs((x) => x.filter((y) => y !== m)); if (m.retry.chat) send(m.retry.chat, true); else run(m.retry.key, m.retry.value, true); };
  const clear = () => { setMsgs([greeting()]); };

  const shortcuts = !ROLE_ACTIONS[me.role] && !concierge ? nav.map(([to, label]) => [to, label]) : [];
  return <Ctx.Provider value={{ me, concierge, open, setOpen, msgs, busy, pid, setPid, send, run, retry, clear, actions: ROLE_ACTIONS[me.role] || [], shortcuts }}>{children}</Ctx.Provider>;
}

export const fmtFigure = (f) => typeof f.value === "number" && /rate|occupancy|ratio/.test(f.name) ? `${Math.round(f.value * 100)}%` : String(f.value);

// ---- results rendered inside bot bubbles ----
function Result({ kind, r }) {
  if (kind === "triage") {
    const t = r.result || r;
    if (r.escalated) return <div className="space-y-1.5"><div className="flex items-center gap-1.5 font-semibold text-rose-700"><AlertTriangle size={15} aria-hidden="true" />EMERGENCY - escalated to a nurse</div>
      <p>{t.advice}</p><div className="flex flex-wrap gap-1">{(t.red_flags || []).map((f) => <Badge key={f} tone="red">{f}</Badge>)}</div></div>;
    return <div className="space-y-1.5"><div>Suggested urgency <Badge tone={t.urgency === "urgent" ? "amber" : "green"}>{t.urgency}</Badge> · <b>{DEPTS[t.department_id] || t.department}</b></div>
      {!!t.reasons?.length && <ul className="list-disc space-y-0.5 pl-4 text-slate-600">{t.reasons.map((x) => <li key={x}>{x}</li>)}</ul>}
      {t.disclaimer && <p className="text-xs text-slate-500">{t.disclaimer}</p>}</div>;
  }
  if (kind === "safety") return <div className="space-y-1.5"><div className="font-medium">{r.prescription_id}</div>
    {r.warnings?.length ? r.warnings.map((w, i) => <div key={i} className="flex gap-1.5"><AlertTriangle size={14} className="mt-0.5 shrink-0 text-amber-600" aria-hidden="true" /><span><b className="capitalize">{w.type}</b>: {w.detail} <Badge tone="gray">{w.source}</Badge></span></div>)
      : <Badge tone="green">no issues found</Badge>}
    {r.summary && <p className="text-slate-600">{r.summary}</p>}<p className="text-xs text-slate-500">Advisory - the pharmacist decides.</p></div>;
  if (kind === "bill") return <div className="space-y-1.5"><div className="flex flex-wrap gap-1"><Badge tone="green">amounts match invoice</Badge>{r.host && <Badge tone="gray">{r.host}</Badge>}</div><div className="whitespace-pre-wrap">{r.explanation}</div></div>;
  if (kind === "brief") return <div className="space-y-2">
    {r.surge_warnings?.map((w) => <div key={w} className="flex gap-1.5 rounded-lg bg-amber-50 p-2 text-amber-900 ring-1 ring-amber-200"><AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden="true" />{w}</div>)}
    <p className="whitespace-pre-wrap">{r.brief}</p>
    {!!r.figures?.length && <div className="grid grid-cols-2 gap-1.5">{r.figures.slice(0, 6).map((f) => <div key={f.name} className="rounded-lg bg-slate-50 p-2"><div className="truncate text-[11px] text-slate-500">{f.name.replaceAll("_", " ")}</div><div className="font-semibold">{fmtFigure(f)}</div></div>)}</div>}
  </div>;
  return null;
}

function Messages({ msgs, busy, onSend, onRetry }) {
  const end = useRef(null);
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [msgs, busy]);
  return (
    <div role="log" aria-live="polite" aria-label="Conversation" className="scroll-thin flex-1 space-y-4 overflow-y-auto bg-slate-50/60 p-3 sm:p-4">
      <AnimatePresence initial={false}>
        {msgs.map((m, i) => (
          <motion.div key={i} initial={{ opacity: 0, y: 10, scale: 0.98 }} animate={{ opacity: 1, y: 0, scale: 1 }} className={cx("flex gap-2.5", m.who === "me" && "flex-row-reverse")}
            data-reply={m.r && !m.err ? "reply" : m.err ? "error" : undefined}>
            <span aria-hidden="true" className={cx("grid h-8 w-8 shrink-0 place-items-center rounded-full", m.who === "me" ? "bg-slate-200 text-slate-600" : "bg-brand-600 text-white")}>{m.who === "me" ? <User size={15} /> : <Sparkles size={15} />}</span>
            <div className={cx("max-w-[85%] break-words rounded-2xl px-4 py-2.5 text-sm shadow-sm", m.who === "me" ? "rounded-tr-sm bg-brand-600 text-white"
              : m.r?.escalated ? "rounded-tl-sm bg-rose-50 text-rose-900 ring-1 ring-rose-200" : m.err ? "rounded-tl-sm bg-amber-50 text-amber-900 ring-1 ring-amber-200" : "rounded-tl-sm bg-white ring-1 ring-slate-100")}>
              {m.text && <div className="whitespace-pre-wrap">{m.text}</div>}
              {m.kind && m.r && !m.r.error && <Result kind={m.kind} r={m.r} />}
              {m.r?.booking && <div className="mt-2 rounded-xl bg-emerald-50 p-2.5 text-xs text-emerald-800 ring-1 ring-emerald-200">✓ Booked {m.r.booking.id} · {fmt.dt(m.r.booking.slot_start)}</div>}
              {m.r?.proposal && !m.r?.booking && onSend && <div className="mt-2 flex gap-2"><Button className="py-1.5 text-xs" onClick={() => onSend("yes, book option 1")}>Yes, option 1</Button><Button variant="ghost" className="py-1.5 text-xs" onClick={() => onSend("no")}>No</Button></div>}
              {!m.kind && !!m.r?.citations?.length && <div className="mt-2 flex flex-wrap gap-1">{m.r.citations.map((c) => <Badge key={c.source || c} tone="gray">{c.source || c}</Badge>)}</div>}
              {m.err && m.retry && onRetry && <Button variant="ghost" icon={RotateCcw} className="mt-2 py-1.5 text-xs" onClick={() => onRetry(m)}>Retry</Button>}
            </div>
          </motion.div>))}
      </AnimatePresence>
      {busy && (
        <div className="flex gap-2.5" role="status" aria-label="Assistant is typing" data-typing="true">
          <span aria-hidden="true" className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-brand-600 text-white"><Sparkles size={15} /></span>
          <div className="flex items-center gap-1.5 rounded-2xl rounded-tl-sm bg-white px-4 py-3 shadow-sm ring-1 ring-slate-100">
            {[0, 1, 2].map((i) => <motion.span key={i} className="typing-dot h-2 w-2 rounded-full bg-brand-500" animate={{ y: [0, -4, 0], opacity: [0.35, 1, 0.35] }} transition={{ repeat: Infinity, duration: 0.9, delay: i * 0.15 }} />)}
          </div>
        </div>)}
      <div ref={end} />
    </div>
  );
}

function Composer({ placeholder, onSubmit, busy, inputRef, chips, onChip }) {
  const [text, setText] = useState("");
  const submit = (e) => { e.preventDefault(); if (!text.trim() || busy) return; onSubmit(text); setText(""); };
  return (
    <div className="border-t border-slate-100 bg-white p-3">
      {!!chips?.length && <div className="no-scrollbar mb-2 flex gap-1.5 overflow-x-auto">{chips.map((c) => <button type="button" key={c} disabled={busy} onClick={() => onChip(c)} className="chip shrink-0">{c}</button>)}</div>}
      <form onSubmit={submit} className="flex gap-2">
        <input ref={inputRef} className="input" aria-label="Message" placeholder={placeholder} value={text} onChange={(e) => setText(e.target.value)} maxLength={1000} />
        <Button icon={Send} loading={busy} aria-label="Send">Send</Button>
      </form>
    </div>
  );
}

// Concierge conversation body (page + floating panel share it and its state)
export function ConciergeChat({ inputRef }) {
  const a = useAssistant();
  return <><Messages msgs={a.msgs} busy={a.busy} onSend={a.send} onRetry={a.retry} /><Composer placeholder="Type a message…" busy={a.busy} inputRef={inputRef} onSubmit={a.send} chips={CHIPS} onChip={a.send} /></>;
}

function Copilot({ inputRef }) {
  const a = useAssistant();
  const [mode, setMode] = useState(a.actions.find((k) => !ACTIONS[k].instant) || null);
  const cur = mode && ACTIONS[mode];
  return (
    <>
      <Messages msgs={a.msgs} busy={a.busy} onRetry={a.retry} />
      <div className={cx("border-t border-slate-100 bg-white px-3 pt-3", !cur && "pb-3")}>
        {a.actions.length > 0 && <div className="flex flex-wrap gap-1.5" role="group" aria-label="Quick actions">
          {a.actions.map((k) => { const A = ACTIONS[k]; return (
            <button type="button" key={k} disabled={a.busy} aria-pressed={!A.instant && mode === k} onClick={() => { if (A.instant) a.run(k); else { setMode(k); inputRef.current?.focus(); } }}
              className={cx("chip inline-flex items-center gap-1.5", !A.instant && mode === k && "chip-on")}><A.icon size={13} aria-hidden="true" />{A.label}</button>); })}
        </div>}
        {a.shortcuts.length > 0 && <div className="grid grid-cols-2 gap-2">{a.shortcuts.map(([to, label]) => (
          <NavLink key={to} to={to} end className="focus-ring flex items-center justify-between rounded-xl bg-slate-50 px-3 py-2.5 text-sm font-medium text-slate-700 ring-1 ring-slate-100 hover:bg-brand-50 hover:text-brand-700">{label}<ArrowUpRight size={14} aria-hidden="true" /></NavLink>))}</div>}
      </div>
      {cur && <Composer placeholder={cur.placeholder} busy={a.busy} inputRef={inputRef} onSubmit={(v) => a.run(mode, v)} chips={cur.samples} onChip={(v) => a.run(mode, v)} />}
    </>
  );
}

// Floating action button + panel (all roles)
export function AssistantDock() {
  const a = useAssistant();
  const loc = useLocation();
  const panel = useRef(null);
  const input = useRef(null);
  const onPage = a.concierge && loc.pathname === "/assistant"; // the page already is the assistant
  const shown = a.open && !onPage;
  const { setOpen } = a;
  useEffect(() => {
    document.body.classList.toggle("ai-open", shown);
    if (!shown) return undefined;
    const h = requestAnimationFrame(() => { (input.current || panel.current)?.focus(); });
    const esc = (e) => { if (e.key === "Escape" && !document.body.classList.contains("modal-open")) setOpen(false); };
    window.addEventListener("keydown", esc);
    return () => { cancelAnimationFrame(h); window.removeEventListener("keydown", esc); document.body.classList.remove("ai-open"); };
  }, [shown, setOpen]);
  if (onPage) return null;
  const title = a.concierge ? "CityCare Concierge" : "CityCare Copilot";
  return (
    <>
      <AnimatePresence>
        {shown && <motion.div key="scrim" aria-hidden="true" onClick={() => a.setOpen(false)} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="ai-panel fixed inset-0 z-[44] bg-navy-950/40 backdrop-blur-[2px] sm:hidden" />}
        {shown && (
          <motion.section key="panel" ref={panel} id="ai-panel" role="dialog" aria-label={title} tabIndex={-1}
            initial={{ opacity: 0, y: 24, scale: 0.98 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 24, scale: 0.98 }} transition={{ type: "spring", stiffness: 380, damping: 34 }}
            className="ai-panel fixed inset-x-0 bottom-0 z-[45] flex h-[92dvh] flex-col overflow-hidden rounded-t-3xl border border-slate-200/70 bg-white shadow-2xl shadow-navy-900/25 focus:outline-none sm:inset-x-auto sm:right-5 sm:h-[600px] sm:max-h-[calc(100dvh-8rem)] sm:w-[400px] sm:rounded-3xl">
            <header className="relative overflow-hidden bg-navy-900 px-4 py-3.5 text-white">
              <div className="flex items-center gap-3">
                <span aria-hidden="true" className="grid h-10 w-10 place-items-center rounded-2xl bg-brand-600"><BotMessageSquare size={20} /></span>
                <div className="min-w-0 flex-1"><div className="font-semibold leading-tight">{title}</div><div className="text-[11px] text-navy-200">{a.concierge ? "For scheduling and hospital information - not medical advice" : "Decision support only - you make the decision"}</div></div>
                <button type="button" onClick={a.clear} disabled={a.busy} aria-label="Clear conversation" title="Clear conversation" className="rounded-lg p-1.5 text-white/90 hover:bg-white/15 focus-visible:outline-2 focus-visible:outline-white disabled:opacity-50"><Eraser size={17} aria-hidden="true" /></button>
                <button type="button" onClick={() => a.setOpen(false)} aria-label="Close assistant" className="rounded-lg p-1.5 text-white/90 hover:bg-white/15 focus-visible:outline-2 focus-visible:outline-white"><X size={18} aria-hidden="true" /></button>
              </div>
              {a.me.role === "receptionist" && <input className="mt-2.5 w-full rounded-lg bg-white/15 px-3 py-1.5 text-sm text-white placeholder:text-white/70 outline-none ring-1 ring-white/25 focus:ring-white" aria-label="Patient id" placeholder="Patient id (on behalf of)" value={a.pid} onChange={(e) => a.setPid(e.target.value)} />}
            </header>
            {a.concierge ? <ConciergeChat inputRef={input} /> : <Copilot inputRef={input} />}
          </motion.section>)}
      </AnimatePresence>
      <div className={cx("ai-fab-wrap group fixed z-[46]", shown && "max-sm:hidden")}>
        <span role="tooltip" id="ai-fab-tip" className="pointer-events-none absolute bottom-1/2 right-full mr-3 translate-y-1/2 whitespace-nowrap rounded-lg bg-navy-900 dark:bg-brand-700 px-2.5 py-1.5 text-xs font-medium text-white opacity-0 shadow-lg transition group-hover:opacity-100 group-focus-within:opacity-100">
          {shown ? "Close assistant (Esc)" : a.concierge ? "Ask the AI assistant" : "Open AI copilot"}
        </span>
        <button type="button" onClick={() => a.setOpen(!a.open)} aria-label={shown ? "Close AI assistant" : "Open AI assistant"} aria-expanded={shown} aria-controls="ai-panel" aria-describedby="ai-fab-tip"
          className="ai-fab relative grid h-14 w-14 place-items-center rounded-full text-white shadow-xl shadow-navy-900/30 transition hover:scale-105 focus-visible:outline-offset-4 active:scale-95">
          <AnimatePresence mode="wait" initial={false}>
            <motion.span key={shown ? "x" : "ai"} initial={{ rotate: -60, opacity: 0 }} animate={{ rotate: 0, opacity: 1 }} exit={{ rotate: 60, opacity: 0 }} transition={{ duration: 0.18 }} className="relative grid place-items-center">
              {shown ? <X size={22} aria-hidden="true" /> : <><BotMessageSquare size={24} aria-hidden="true" /><Sparkles size={12} aria-hidden="true" className="absolute -right-2 -top-2 text-amber-200" /></>}
            </motion.span>
          </AnimatePresence>
        </button>
      </div>
    </>
  );
}
