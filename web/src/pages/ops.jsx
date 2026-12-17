import { AnimatePresence, motion } from "framer-motion";
import { Activity, AlertTriangle, BedDouble, Bot, CalendarCheck, CheckCircle2, ClipboardCheck, MessageCircle, Pill, RefreshCw, Sparkles, XCircle } from "lucide-react";
import { useState } from "react";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { fmt, get, post } from "../api";
import { fmtFigure } from "../assistant";
import { YourServices } from "../services";
import { Badge, Button, Card, cx, Empty, ErrorState, Field, Modal, Page, Stat, Table, Tabs, useData, usePoll, useToast } from "../ui";

export function Approvals({ me }) {
  const toast = useToast();
  const [tab, setTab] = useState("Pending");
  const [d, reload, err] = useData(() => get(`/approvals?status=${tab === "Pending" ? "pending" : "approved,rejected,expired"}`), [tab]);
  usePoll(reload, 6000);
  const [a, setA] = useState(null);
  const [content, setContent] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const open = (x) => { setA(x); setContent(x.payload?.content || ""); setReason(""); };
  const decide = async (approve) => {
    setBusy(true);
    try { const r = await post(`/approvals/${a.id}/decision`, { approve, content, reason }); toast(approve ? `Approved · ${Object.entries(r.result || {}).filter(([k]) => k !== "kind").map(([k, v]) => `${k}: ${typeof v === "string" ? v : "done"}`).join(" · ")}` : "Rejected - nothing was changed"); setA(null); reload(); }
    catch (e) { toast(e); } finally { setBusy(false); }
  };
  return (
    <Page title="Approvals" subtitle="AI drafts never take effect until a person approves them. Edit before approving if needed." actions={<Tabs tabs={["Pending", "Decided"]} value={tab} onChange={setTab} />}>
      <Card title={`${tab} tasks`} icon={ClipboardCheck}>
        <Table rows={d?.items} error={err} onRetry={reload} onRow={tab === "Pending" ? open : undefined} empty="Inbox zero ✨" cols={[
          { h: "Task", k: "id" }, { h: "Kind", r: (x) => <Badge tone="violet">{x.kind.replace("_", " ")}</Badge> }, { h: "Agent", k: "agent" }, { h: "Patient", r: (x) => x.patient_id || "—" },
          { h: "Ref", k: "ref" }, { h: tab === "Pending" ? "Expires" : "Decided", r: (x) => fmt.dt(tab === "Pending" ? x.expires_at : x.decided_at) }, { h: "Status", r: (x) => <Badge>{x.status}</Badge> }]} />
      </Card>
      <Modal open={!!a} onClose={() => setA(null)} title={`${a?.kind?.replace("_", " ")} · ${a?.id}`} wide>
        {a && <div className="space-y-4">
          <div className="flex flex-wrap gap-2">{a.status === "pending" && <Badge tone="amber">Needs your approval</Badge>}<Badge tone="gray">{a.agent}</Badge>{a.patient_id && <Badge tone="blue">{a.patient_id}</Badge>}</div>
          {a.payload?.content !== undefined && <Field label="Draft (editable)"><textarea rows={10} className="input font-mono text-[13px]" value={content} onChange={(e) => setContent(e.target.value)} /></Field>}
          {a.payload?.sources?.length > 0 && <div><span className="label">Grounding sources</span><div className="flex flex-wrap gap-1">{a.payload.sources.map((s, i) => <Badge key={i} tone="gray">{typeof s === "string" ? s : s.ref || s.source || JSON.stringify(s)}</Badge>)}</div></div>}
          {a.payload?.dropped_ungrounded > 0 && <p className="text-xs text-amber-700">{a.payload.dropped_ungrounded} ungrounded statement(s) were removed automatically.</p>}
          {a.payload?.findings && <div className="space-y-1">{a.payload.findings.map((f) => <div key={f.code} className="text-sm"><Badge tone={f.blocking ? "red" : "amber"}>{f.code}</Badge> {f.message}</div>)}</div>}
          <Field label="Reason (required to reject)"><input className="input" value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
          <div className="flex gap-2"><Button icon={CheckCircle2} loading={busy} onClick={() => decide(true)}>Approve & apply</Button><Button icon={XCircle} variant="danger" loading={busy} onClick={() => decide(false)}>Reject</Button></div>
        </div>}
      </Modal>
    </Page>
  );
}

export function AdminHome({ me, nav }) {
  const toast = useToast();
  const [stats] = useData(() => get("/appointments/stats"));
  const [occ] = useData(() => get("/occupancy"));
  const [brief, setBrief] = useState(null);
  const [busy, setBusy] = useState(false);
  const run = async () => { setBusy(true); try { setBrief(await post("/agents/operations/invoke", { skill: "daily_brief", input: {} })); } catch (e) { toast(e); } finally { setBusy(false); } };
  const dep = Object.entries(stats?.by_department || {}).map(([k, v]) => ({ dep: k.replace("DEP-", ""), booked: (v.booked || 0) + (v.checked_in || 0) + (v.in_consultation || 0) + (v.completed || 0), no_show: v.no_show || 0 }));
  const total = dep.reduce((s, x) => s + x.booked, 0);
  return (
    <Page title="Operations" subtitle="Today across CityCare" actions={<Button icon={Sparkles} loading={busy} onClick={run}>Generate daily brief</Button>}>
      <div className="grid gap-4 sm:grid-cols-4">
        <Stat label="Appointments today" value={stats ? total : null} icon={CalendarCheck} />
        <Stat label="Waiting now" value={stats ? Object.values(stats.waiting_now || {}).reduce((a, b) => a + b, 0) : null} icon={Activity} tone="violet" />
        <Stat label="Bed occupancy" value={occ ? `${Math.round(occ.occupancy_ratio * 100)}%` : null} icon={BedDouble} tone={occ?.occupancy_ratio > 0.85 ? "rose" : "amber"} />
        <Stat label="Max avg wait" value={stats ? `${Math.max(0, ...Object.values(stats.avg_wait_minutes || { x: 0 }))} min` : null} icon={Pill} tone="sky" />
      </div>
      <YourServices me={me} nav={nav} />
      <AnimatePresence>{brief && (
        <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} className="card overflow-hidden">
          <div className="bg-navy-900 px-5 py-3 text-sm font-semibold text-white"><Bot size={16} className="mr-2 inline" />Operations agent · daily brief</div>
          <div className="space-y-4 p-5">
            {brief.surge_warnings?.map((w) => <div key={w} className="flex gap-2 rounded-xl bg-amber-50 p-3 text-sm text-amber-900 ring-1 ring-amber-200"><AlertTriangle size={16} className="mt-0.5" />{w}</div>)}
            <p className="whitespace-pre-wrap text-sm leading-relaxed">{brief.brief}</p>
            <div className="grid gap-2 sm:grid-cols-3">{brief.figures?.map((f) => <div key={f.name} className="rounded-xl bg-slate-50 p-3"><div className="text-xs text-slate-500">{f.name.replaceAll("_", " ")}</div><div className="text-lg font-semibold">{fmtFigure(f)}</div><div className="truncate text-[11px] text-slate-500" title={f.source}>source: {f.source}</div></div>)}</div>
          </div>
        </motion.div>)}</AnimatePresence>
      <Card title="Appointments by department">
        {dep.length ? <ResponsiveContainer width="100%" height={260}><BarChart data={dep}><CartesianGrid vertical={false} stroke="#f1f5f9" /><XAxis dataKey="dep" tickLine={false} axisLine={false} fontSize={12} /><YAxis allowDecimals={false} tickLine={false} axisLine={false} fontSize={12} /><Tooltip cursor={{ fill: "#f8fafc" }} /><Bar dataKey="booked" fill="#14a896" radius={[6, 6, 0, 0]} /><Bar dataKey="no_show" fill="#f59e0b" radius={[6, 6, 0, 0]} /></BarChart></ResponsiveContainer> : <Empty text="No appointments yet today" />}
      </Card>
    </Page>
  );
}

const DASH = { platform: "1 · Platform health", api: "2 · API performance", clinical: "3 · Clinical workflow", messaging: "4 · Messaging & integration", agents: "5 · Agent health", security: "6 · Security & privacy" };

function QueryPanel({ name, hours }) {
  const [d, reload, err] = useData(() => get(`/ops/telemetry/${name}?hours=${hours}`), [name, hours]);
  const cols = d?.columns || [];
  const time = cols.indexOf("TimeGenerated");
  const numIdx = cols.map((c, i) => [c, i]).filter(([, i]) => d?.rows?.some((r) => typeof r[i] === "number")).map(([, i]) => i);
  const chart = time >= 0 && numIdx.length > 0 && d.rows.length > 1;
  const series = chart ? Object.values(d.rows.reduce((m, r) => { const t = fmt.t(r[time]); m[t] ||= { t }; m[t][cols[numIdx[0]]] = (m[t][cols[numIdx[0]]] || 0) + r[numIdx[0]]; return m; }, {})) : [];
  return (
    <Card title={name} action={<button type="button" onClick={reload} aria-label={`Refresh ${name}`} className="focus-ring rounded text-slate-500 hover:text-brand-600"><RefreshCw size={14} aria-hidden="true" /></button>}>
      {err ? <ErrorState compact error={err} onRetry={reload} /> : !d ? <div className="shimmer h-32 rounded-xl" /> : d.error ? <p className="text-xs text-amber-700">Query unavailable ({d.error})</p> : !d.rows?.length ? <Empty text="No data in this window" /> : chart ? (
        <ResponsiveContainer width="100%" height={180}><AreaChart data={series}><defs><linearGradient id={`g${name}`} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#14a896" stopOpacity={0.35} /><stop offset="100%" stopColor="#14a896" stopOpacity={0} /></linearGradient></defs>
          <CartesianGrid vertical={false} stroke="#f1f5f9" /><XAxis dataKey="t" fontSize={11} tickLine={false} axisLine={false} /><YAxis fontSize={11} tickLine={false} axisLine={false} /><Tooltip />
          <Area type="monotone" dataKey={cols[numIdx[0]]} stroke="#0f877b" strokeWidth={2} fill={`url(#g${name})`} /></AreaChart></ResponsiveContainer>
      ) : (
        <div className="scroll-thin max-h-64 overflow-auto"><table className="w-full text-xs"><thead><tr className="text-left text-slate-500">{cols.map((c) => <th key={c} className="py-1.5 pr-3 font-semibold">{c}</th>)}</tr></thead>
          <tbody>{d.rows.slice(0, 50).map((r, i) => <tr key={i} className="border-t border-slate-50">{r.map((v, j) => <td key={j} className="py-1.5 pr-3">{typeof v === "number" ? Math.round(v * 1000) / 1000 : String(v ?? "—")}</td>)}</tr>)}</tbody></table></div>
      )}
    </Card>
  );
}

export function Observability({ me, nav }) {
  const [dash] = useData(() => get("/ops/dashboards"));
  const [k, setK] = useState("platform");
  const [hours, setHours] = useState(24);
  return (
    <Page title="Observability" subtitle="Live from Log Analytics / Application Insights (same KQL as the Azure Workbooks). Aggregates only - no patient content."
      actions={<select className="input w-32" value={hours} onChange={(e) => setHours(Number(e.target.value))}>{[1, 6, 24, 72, 168].map((h) => <option key={h} value={h}>Last {h}h</option>)}</select>}>
      {me?.role === "sre" && <><SreKpis /><AiProviders /><YourServices me={me} nav={nav} /></>}
      <div className="flex flex-wrap gap-2">{Object.entries(DASH).map(([key, l]) => <button type="button" key={key} aria-pressed={k === key} onClick={() => setK(key)} className={cx("focus-ring rounded-xl px-3.5 py-2 text-sm font-medium transition", k === key ? "bg-navy-900 dark:bg-brand-700 text-white shadow" : "bg-white text-slate-600 ring-1 ring-slate-200 hover:ring-slate-300")}>{l}</button>)}</div>
      <motion.div key={k} variants={{ show: { transition: { staggerChildren: 0.06 } } }} initial="hidden" animate="show" className="grid gap-6 lg:grid-cols-2">
        {(dash?.dashboards?.[k] || []).map((q) => <QueryPanel key={q} name={q} hours={hours} />)}
      </motion.div>
    </Page>
  );
}

function SreKpis() {
  const [al] = useData(() => get("/alerts"));
  const [dl] = useData(() => get("/notifications?status=failed"));
  const firing = al?.items ? al.items.filter((a) => a.condition === "firing" || a.condition === "Fired").length : null;
  return (
    <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
      <Stat label="Alerts firing" value={firing} icon={AlertTriangle} tone={firing ? "rose" : "brand"} />
      <Stat label="Alerts (history)" value={al?.items?.length ?? null} icon={Activity} tone="sky" />
      <Stat label="Failed notifications" value={dl?.items?.length ?? null} hint="dead-lettered, ready to redrive" icon={MessageCircle} tone="amber" />
      <Stat label="Dashboards" value={Object.keys(DASH).length} icon={CheckCircle2} tone="navy" />
    </div>
  );
}

// Operator-only view of the AI provider chain (GET /agents/ai-status, administrator + sre). Never shown to patients.
function AiProviders() {
  const [probe, setProbe] = useState(false);
  const [d, reload, err] = useData(() => get(`/agents/ai-status${probe ? "?probe=true" : ""}`), [probe]);
  const providers = Object.entries(d?.providers || {});
  return (
    <Card title="AI providers" icon={Bot} action={<Button variant="ghost" className="py-1.5 text-xs" icon={RefreshCw} onClick={() => { if (probe) reload(); else setProbe(true); }}>Probe now</Button>}>
      {err ? <ErrorState compact error={err} onRetry={reload} /> : !d ? <div className="shimmer h-16 rounded-xl" /> : (
        <div className="space-y-3 text-sm">
          <div className="flex flex-wrap gap-2">{providers.map(([name, p]) => (
            <span key={name} className="inline-flex items-center gap-2 rounded-xl bg-slate-50 px-3 py-2 ring-1 ring-slate-200">
              <span aria-hidden="true" className={cx("h-2.5 w-2.5 rounded-full", p.available ? "bg-emerald-500" : "bg-rose-500")} />
              <b className="text-ink">{name}</b><Badge tone={p.available ? "green" : "red"}>{p.available ? "available" : "unavailable"}</Badge>
              {p.last_error && <span className="max-w-xs truncate text-xs text-slate-500" title={p.last_error}>{p.last_error}</span>}
            </span>))}</div>
          <div className="text-xs text-slate-500">Chain: {(d.chain || []).join(" → ") || "—"} · Retrieval: {d.retrieval?.primary} (fallback {d.retrieval?.fallback})</div>
          {d.fallback_policy && <p className="text-xs text-slate-500">{d.fallback_policy}</p>}
        </div>)}
    </Card>
  );
}

export function Alerts() {
  const [d, reload, err] = useData(() => get("/alerts"));
  usePoll(reload, 15000);
  return (
    <Page title="Alerts" subtitle="Azure Monitor alerts delivered to the on-call webhook. Each links to its runbook section.">
      <Card title="Alert history" icon={AlertTriangle}>
        <Table rows={d?.items} error={err} onRetry={reload} cols={[{ h: "Rule", k: "alert_rule" }, { h: "Severity", r: (a) => <Badge tone={["Sev0", "Sev1"].includes(a.severity) ? "red" : "amber"}>{a.severity}</Badge> }, { h: "Condition", r: (a) => <Badge>{a.condition}</Badge> },
          { h: "Fired", r: (a) => fmt.dt(a.fired_at || a.received_at) }, { h: "Runbook", r: (a) => <a className="text-brand-700 underline" href={`https://github.com/search?q=${encodeURIComponent(a.alert_rule)}`} target="_blank" rel="noreferrer">monitoring/runbook.md</a> }]} />
      </Card>
    </Page>
  );
}

export function DeadLetters() {
  const toast = useToast();
  const [tab, setTab] = useState("failed");
  const [d, reload, err] = useData(() => get(`/notifications?status=${tab}`), [tab]);
  const redrive = async (n) => { try { await post(`/notifications/${n.id}/redrive`); toast("Re-queued"); reload(); } catch (e) { toast(e); } };
  return (
    <Page title="Notifications" subtitle="Delivery status, retries and dead-letter redrive. Addresses are masked." actions={<Tabs tabs={["failed", "sent", "scheduled"]} value={tab} onChange={setTab} />}>
      <Card title="Messages" icon={MessageCircle}>
        <Table rows={d?.items} error={err} onRetry={reload} cols={[{ h: "Id", k: "id" }, { h: "Template", k: "template" }, { h: "To", k: "masked_address" }, { h: "Attempts", k: "attempts" }, { h: "Error", r: (n) => n.last_error || "—" }, { h: "Status", r: (n) => <Badge>{n.status}</Badge> },
          { h: "", r: (n) => n.status === "failed" && <Button variant="ghost" className="py-1.5 text-xs" onClick={() => redrive(n)}>Redrive</Button> }]} />
      </Card>
    </Page>
  );
}
