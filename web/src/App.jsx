import { AnimatePresence, MotionConfig, motion } from "framer-motion";
import {
  Activity, BedDouble, Bot, CalendarCheck, ClipboardCheck, CreditCard, FlaskConical, Gauge, HeartPulse, LayoutDashboard,
  LayoutGrid, LogOut, MessageCircle, Pill, ShieldCheck, Stethoscope, UserPlus, Users,
} from "lucide-react";
import { useState } from "react";
import { BrowserRouter, Navigate, NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { session } from "./api";
import { Login, Register } from "./auth";
import { cx, ErrorBoundary, ThemeToggle, Toaster } from "./ui";
import { AssistantDock, AssistantProvider } from "./assistant";
import { ServicesHub } from "./services";
import * as P from "./pages/patient";
import * as S from "./pages/staff";
import * as O from "./pages/ops";

const NAV = {
  patient: [["/", "Home", LayoutDashboard, P.PatientHome], ["/book", "Book visit", CalendarCheck, P.Book], ["/assistant", "AI assistant", MessageCircle, P.Assistant],
    ["/results", "Lab results", FlaskConical, P.Results], ["/bills", "Bills", CreditCard, P.Bills], ["/settings", "Preferences", ShieldCheck, P.Preferences]],
  receptionist: [["/", "Front desk", LayoutDashboard, S.FrontDesk], ["/register", "Register", UserPlus, S.Register], ["/patients", "Patients", Users, S.Patients],
    ["/assistant", "AI assistant", MessageCircle, P.Assistant]],
  doctor: [["/", "My OPD", Stethoscope, S.DoctorQueue], ["/approvals", "Approvals", ClipboardCheck, O.Approvals], ["/inpatients", "In-patients", BedDouble, S.Inpatients],
    ["/triage", "AI triage", Bot, S.Triage], ["/labs", "Lab results", FlaskConical, S.DoctorLabs]],
  nurse: [["/", "Triage", Bot, S.Triage], ["/beds", "Beds & wards", BedDouble, S.Beds], ["/inpatients", "In-patients", HeartPulse, S.Inpatients]],
  lab_technician: [["/", "Lab worklist", FlaskConical, S.LabWorklist], ["/critical", "Critical alerts", Activity, S.CriticalAlerts]],
  pharmacist: [["/", "Rx queue", Pill, S.PharmacyQueue], ["/stock", "Stock", Gauge, S.Stock]],
  billing_officer: [["/", "Billing", CreditCard, S.Billing], ["/claims", "Claims", ShieldCheck, S.Claims], ["/approvals", "Approvals", ClipboardCheck, O.Approvals]],
  administrator: [["/", "Operations", LayoutDashboard, O.AdminHome], ["/approvals", "Approvals", ClipboardCheck, O.Approvals], ["/beds", "Beds & wards", BedDouble, S.Beds],
    ["/observability", "Observability", Activity, O.Observability]],
  sre: [["/", "Observability", Activity, O.Observability], ["/alerts", "Alerts", ShieldCheck, O.Alerts], ["/dead-letters", "Notifications", MessageCircle, O.DeadLetters]],
};
// Every role also gets the Services hub (read-only overview; links only to pages already in that role's nav).
for (const r of Object.keys(NAV)) NAV[r].push(["/services", "Services", LayoutGrid, ServicesHub]);
const ROLE_LABEL = { patient: "Patient", receptionist: "Reception", doctor: "Doctor", nurse: "Nurse", lab_technician: "Laboratory", pharmacist: "Pharmacy",
  billing_officer: "Billing", administrator: "Administrator", sre: "Site Reliability" };

function Shell({ me, onOut: signOut }) {
  const nav = NAV[me.role] || [];
  const loc = useLocation();
  const go = useNavigate();
  const onOut = () => { go("/", { replace: true }); signOut(); };
  return (
    <AssistantProvider me={me} nav={nav}>
    <div className="flex min-h-full">
      <a href="#main" className="skip-link">Skip to content</a>
      <aside className="sticky top-0 hidden h-screen w-64 shrink-0 flex-col bg-navy-900 text-navy-100 md:flex">
        <div className="flex items-center gap-2.5 px-6 py-6">
          <span aria-hidden="true" className="grid h-9 w-9 place-items-center rounded-xl bg-brand-500 text-lg font-bold text-white">✚</span>
          <div><div className="font-semibold text-white">CityCare</div><div className="text-xs text-navy-300">{ROLE_LABEL[me.role]} workspace</div></div>
        </div>
        <nav aria-label="Main" className="flex-1 space-y-1 px-3">
          {nav.map(([to, label, Icon]) => (
            <NavLink key={to} to={to} end className={({ isActive }) => cx("focus-ring relative flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition", isActive ? "text-white" : "text-navy-200 hover:bg-white/5 hover:text-white")}>
              {({ isActive }) => (<>
                {isActive && <motion.span layoutId="nav" className="absolute inset-0 rounded-xl bg-white/10 shadow-[inset_3px_0_0_var(--color-brand-400)]" transition={{ type: "spring", stiffness: 400, damping: 34 }} />}
                <Icon size={18} className="relative" aria-hidden="true" /><span className="relative">{label}</span>
              </>)}
            </NavLink>
          ))}
        </nav>
        <div className="m-3 rounded-2xl bg-white/5 p-4 ring-1 ring-white/10">
          <div className="text-sm font-medium text-white">{me.name || me.id}</div>
          <div className="text-xs text-navy-300">{me.patient_id || me.doctor_id || ROLE_LABEL[me.role]}</div>
          <div className="mt-3 flex items-center justify-between gap-2">
            <button type="button" onClick={onOut} className="focus-ring flex items-center gap-2 rounded text-xs font-medium text-navy-200 hover:text-white"><LogOut size={14} aria-hidden="true" />Sign out</button>
            <ThemeToggle className="bg-white/10 text-navy-100 hover:bg-white/15 hover:text-white" />
          </div>
        </div>
      </aside>
      <main id="main" className="mesh min-w-0 flex-1">
        <div className="sticky top-0 z-40 bg-navy-900 text-white md:hidden">
          <div className="flex items-center justify-between gap-3 px-4 pt-3">
            <div className="flex min-w-0 items-center gap-2">
              <span aria-hidden="true" className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-brand-500 font-bold text-white">✚</span>
              <div className="min-w-0"><div className="text-sm font-semibold leading-tight text-white">CityCare</div><div className="truncate text-[11px] text-navy-300">{me.name || me.id} · {ROLE_LABEL[me.role]}</div></div>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
            <ThemeToggle className="bg-white/10 text-navy-100 hover:bg-white/15 hover:text-white" />
            <button type="button" onClick={onOut} aria-label="Sign out" className="focus-ring flex shrink-0 items-center gap-1.5 rounded-lg border border-white/20 px-2.5 py-1.5 text-xs font-medium text-navy-100 hover:bg-white/10 hover:text-white"><LogOut size={14} aria-hidden="true" />Sign out</button>
            </div>
          </div>
          <nav aria-label="Main" className="no-scrollbar flex gap-1.5 overflow-x-auto px-4 py-2.5">
            {nav.map(([to, l, Icon]) => (
              <NavLink key={to} to={to} end className={({ isActive }) => cx("focus-ring flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3 py-1.5 text-xs font-medium transition", isActive ? "bg-brand-600 text-white" : "bg-white/10 text-navy-100 hover:bg-white/15")}>
                <Icon size={14} aria-hidden="true" />{l}
              </NavLink>
            ))}
          </nav>
        </div>
        <ErrorBoundary key={loc.pathname}>
          <AnimatePresence mode="wait">
            <Routes location={loc} key={loc.pathname}>
              {nav.map(([to, , , C]) => <Route key={to} path={to} element={<C me={me} nav={nav} />} />)}
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </AnimatePresence>
        </ErrorBoundary>
      </main>
      <AssistantDock />
    </div>
    </AssistantProvider>
  );
}

export default function App() {
  const [me, setMe] = useState(session.get());
  return (
    <MotionConfig reducedMotion="user">
      <ErrorBoundary>
        <Toaster>
          <BrowserRouter>
            {me?.role ? <Shell me={me} onOut={() => { session.clear(); setMe(null); }} />
              : <Routes><Route path="/register" element={<Register onIn={setMe} />} /><Route path="*" element={<Login onIn={setMe} />} /></Routes>}
          </BrowserRouter>
        </Toaster>
      </ErrorBoundary>
    </MotionConfig>
  );
}
