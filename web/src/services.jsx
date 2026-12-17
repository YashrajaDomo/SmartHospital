// Services Hub: what SmartHospital provides, one tile per domain microservice (+ the AI agent layer).
// Each tile links to the signed-in role's EXISTING page for that domain - only if that page is in the role's nav.
// No new permissions: links are derived from the role's nav list, never added to it.
import { motion } from "framer-motion";
import { ArrowRight, BedDouble, BellRing, Bot, CalendarCheck, CreditCard, FlaskConical, Lock, Pill, Users } from "lucide-react";
import { Link } from "react-router-dom";
import { cx, item, Page } from "./ui";

export const SERVICES = [
  { key: "patients", name: "Patient Management", icon: Users, svc: "patient-service", tone: "navy",
    desc: "Registration, demographics, insurance and consent for every patient.",
    routes: { receptionist: "/patients", patient: "/settings" } },
  { key: "appointments", name: "Appointments", icon: CalendarCheck, svc: "appointment-service", tone: "brand",
    desc: "OPD slots, booking, check-in, queues and reminders.",
    routes: { patient: "/book", receptionist: "/", doctor: "/", administrator: "/" } },
  { key: "lab", name: "Laboratory", icon: FlaskConical, svc: "lab-service", tone: "violet",
    desc: "Test orders, sample collection, results and critical-value alerts.",
    routes: { patient: "/results", doctor: "/labs", lab_technician: "/" } },
  { key: "pharmacy", name: "Pharmacy", icon: Pill, svc: "pharmacy-service", tone: "rose",
    desc: "Prescription verification, dispensing and stock levels.",
    routes: { pharmacist: "/" } },
  { key: "billing", name: "Billing", icon: CreditCard, svc: "billing-service", tone: "amber",
    desc: "Charges, invoices, payments and insurance claims.",
    routes: { patient: "/bills", billing_officer: "/" } },
  { key: "beds", name: "Bed & Ward", icon: BedDouble, svc: "bed-ward-service", tone: "sky",
    desc: "Bed occupancy, admissions, transfers and discharges.",
    routes: { nurse: "/beds", administrator: "/beds", doctor: "/inpatients" } },
  { key: "notifications", name: "Notifications", icon: BellRing, svc: "notification-service", tone: "navy",
    desc: "SMS and email reminders with retries, dead-letters and redrive.",
    routes: { patient: "/settings", sre: "/dead-letters" } },
  { key: "ai", name: "AI agents", icon: Bot, svc: "orchestrator + 7 agents", tone: "brand",
    desc: "Concierge, Triage, Clinical Docs, Lab Results, Pharmacy Safety, Billing & Insurance and Operations - a human approves.",
    routes: { patient: "/assistant", receptionist: "/assistant", doctor: "/approvals", nurse: "/", billing_officer: "/approvals", administrator: "/approvals", pharmacist: "/", sre: "/" } },
];
const TONE = { navy: "bg-navy-50 text-navy-700", brand: "bg-mint text-brand-700", violet: "bg-violet-50 text-violet-700", rose: "bg-rose-50 text-rose-700", amber: "bg-amber-50 text-amber-700", sky: "bg-sky-50 text-sky-700" };

// The role's page for a service, or null when the role has no such page.
export const serviceRoute = (s, role, nav) => { const to = s.routes[role]; return to && nav.some(([p]) => p === to) ? to : null; };

export function ServiceTile({ s, to, compact }) {
  const body = (
    <>
      <div className="flex items-start gap-3">
        <span className={cx("grid h-11 w-11 shrink-0 place-items-center rounded-xl", to ? TONE[s.tone] : "bg-slate-100 text-slate-400")}><s.icon size={20} aria-hidden="true" /></span>
        <div className="min-w-0 flex-1">
          <h3 className={cx("font-semibold leading-snug", to ? "text-ink" : "text-slate-500")}>{s.name}</h3>
          <div className="mt-0.5 font-mono text-[11px] text-slate-500">{s.svc}</div>
        </div>
      </div>
      {!compact && <p className={cx("mt-3 text-sm leading-relaxed", to ? "text-slate-600" : "text-slate-500")}>{s.desc}</p>}
      <div className={cx("mt-auto pt-4 text-sm font-medium", compact && "pt-3")}>
        {to ? <span className="inline-flex items-center gap-1.5 text-brand-700 group-hover:gap-2.5 transition-all">Open<ArrowRight size={15} aria-hidden="true" /></span>
          : <span className="inline-flex items-center gap-1.5 text-slate-500"><Lock size={13} aria-hidden="true" />Not available for your role</span>}
      </div>
    </>
  );
  const cls = "card flex h-full flex-col p-5";
  return (
    <motion.div variants={item} data-service={s.key} data-available={to ? "true" : "false"} className="h-full">
      {to ? <Link to={to} aria-label={`Open ${s.name}`} className={cx(cls, "group focus-ring transition hover:-translate-y-0.5 hover:border-brand-300 hover:shadow-md")}>{body}</Link>
        : <div className={cx(cls, "bg-slate-50/60 shadow-none")} aria-disabled="true">{body}</div>}
    </motion.div>
  );
}

// "Your services" row for role dashboards: only the services this role can open.
export function YourServices({ me, nav }) {
  const mine = SERVICES.map((s) => [s, serviceRoute(s, me.role, nav)]).filter(([, to]) => to);
  if (!mine.length) return null;
  return (
    <section aria-labelledby="your-services">
      <div className="mb-3 flex items-center justify-between">
        <h2 id="your-services" className="text-sm font-semibold text-ink">Your services</h2>
        <Link to="/services" className="focus-ring rounded text-xs font-medium text-brand-700 hover:underline">All services</Link>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">{mine.map(([s, to]) => <ServiceTile key={s.key} s={s} to={to} compact />)}</div>
    </section>
  );
}

export function ServicesHub({ me, nav }) {
  const tiles = SERVICES.map((s) => [s, serviceRoute(s, me.role, nav)]);
  const open = tiles.filter(([, to]) => to).length;
  return (
    <Page title="Services" subtitle="SmartHospital is ten microservices and seven AI agents behind one gateway. Open the services available to your role.">
      <motion.div variants={item} className="card flex flex-wrap items-center gap-x-8 gap-y-3 bg-navy-900 px-6 py-5 text-white">
        <div><div className="text-2xl font-semibold tabular-nums">{SERVICES.length - 1}</div><div className="text-xs text-navy-200">clinical &amp; business domains</div></div>
        <div><div className="text-2xl font-semibold tabular-nums">7</div><div className="text-xs text-navy-200">AI agents + orchestrator</div></div>
        <div><div className="text-2xl font-semibold tabular-nums">{open}</div><div className="text-xs text-navy-200">available to you</div></div>
        <p className="max-w-md text-sm text-navy-100 sm:ml-auto">Every service owns its own database and talks through events. AI agents only suggest - clinicians and staff approve.</p>
      </motion.div>
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">{tiles.map(([s, to]) => <ServiceTile key={s.key} s={s} to={to} />)}</div>
    </Page>
  );
}
