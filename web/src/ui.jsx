import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, CheckCircle2, Inbox, Info, Loader2, Lock, Moon, RefreshCw, Sun, WifiOff, X } from "lucide-react";
import { Component, createContext, useCallback, useContext, useEffect, useId, useRef, useState } from "react";
import clsx from "clsx";

export const cx = clsx;
const spring = { type: "spring", stiffness: 380, damping: 32 };

export function Page({ title, subtitle, actions, children }) {
  return (
    <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -8 }} transition={{ duration: 0.28, ease: [0.22, 1, 0.36, 1] }} className="mx-auto max-w-7xl px-4 pb-28 pt-6 sm:px-6 sm:pt-8">
      <div className="mb-7 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-[1.6rem] font-semibold leading-tight tracking-tight text-ink">{title}</h1>
          {subtitle && <p className="mt-1 text-sm text-slate-500">{subtitle}</p>}
        </div>
        <div className="flex flex-wrap gap-2">{actions}</div>
      </div>
      <motion.div variants={{ show: { transition: { staggerChildren: 0.05 } } }} initial="hidden" animate="show" className="space-y-6">{children}</motion.div>
    </motion.div>
  );
}
export const item = { hidden: { opacity: 0, y: 10 }, show: { opacity: 1, y: 0, transition: { duration: 0.35, ease: [0.22, 1, 0.36, 1] } } };

export function Card({ title, icon: Icon, action, className, children, pad = true }) {
  return (
    <motion.section variants={item} className={cx("card", className)}>
      {title && (
        <header className="flex items-center justify-between gap-3 border-b border-slate-100 px-5 py-3.5">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-ink">{Icon && <span className="grid h-7 w-7 place-items-center rounded-lg bg-mint text-brand-700"><Icon size={15} aria-hidden="true" /></span>}{title}</h2>
          {action}
        </header>
      )}
      <div className={cx(pad && "p-5")}>{children}</div>
    </motion.section>
  );
}

export function Button({ children, variant = "primary", loading, icon: Icon, className, ...p }) {
  const v = {
    primary: "bg-brand-600 text-white hover:bg-brand-700 shadow-sm shadow-brand-900/10",
    dark: "bg-navy-900 text-white hover:bg-navy-800",
    ghost: "bg-white text-navy-800 border border-slate-300/80 hover:border-slate-400 hover:bg-slate-50",
    danger: "bg-rose-600 text-white hover:bg-rose-500",
    soft: "bg-mint text-brand-800 hover:bg-brand-100",
  }[variant];
  return (
    <motion.button whileTap={{ scale: 0.97 }} whileHover={{ y: -1 }} transition={spring} disabled={loading || p.disabled} {...p}
      className={cx("focus-ring inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50", v, className)}>
      {loading ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : Icon && <Icon size={16} aria-hidden="true" />}{children}
    </motion.button>
  );
}

const TONES = {
  green: "bg-emerald-50 text-emerald-700 ring-emerald-600/15", red: "bg-rose-50 text-rose-700 ring-rose-600/15",
  amber: "bg-amber-50 text-amber-800 ring-amber-600/20", blue: "bg-sky-50 text-sky-700 ring-sky-600/15",
  gray: "bg-slate-100 text-slate-600 ring-slate-500/10", violet: "bg-violet-50 text-violet-700 ring-violet-600/15",
};
const STATUS_TONE = {
  booked: "blue", confirmed: "blue", checked_in: "violet", in_consultation: "amber", completed: "green", cancelled: "gray", no_show: "red",
  pending: "amber", approved: "green", rejected: "red", expired: "gray", overridden: "amber", dispensed: "green", received: "blue", reviewed: "violet",
  issued: "blue", paid: "green", partially_paid: "amber", sent: "green", failed: "red", queued: "amber", dead_lettered: "red",
  open: "blue", closed: "gray", draft: "amber", ordered: "blue", collected: "violet", resulted: "green", released: "green",
  admitted: "violet", discharged: "green", available: "green", occupied: "red", cleaning: "amber", H: "amber", L: "amber", HH: "red", LL: "red", N: "green",
  acknowledged: "green", late: "red", ready: "green", blocked: "red", submitted: "blue", accepted: "green", firing: "red", resolved: "green",
};
export function Badge({ children, tone, className }) {
  const t = tone || STATUS_TONE[children] || "gray";
  return <span className={cx("inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ring-inset", TONES[t], className)}>{String(children ?? "").replaceAll("_", " ")}</span>;
}

const STAT_TONE = { brand: "bg-mint text-brand-700", violet: "bg-violet-50 text-violet-700", amber: "bg-amber-50 text-amber-700", rose: "bg-rose-50 text-rose-700", sky: "bg-sky-50 text-sky-700", navy: "bg-navy-50 text-navy-700" };
export function Stat({ label, value, hint, icon: Icon, tone = "brand" }) {
  return (
    <motion.div variants={item} whileHover={{ y: -2 }} transition={spring} className="card p-5">
      <div className="flex items-center justify-between gap-3">
        <span className="text-xs font-semibold uppercase tracking-wide text-slate-500">{label}</span>
        {Icon && <span className={cx("grid h-9 w-9 shrink-0 place-items-center rounded-xl", STAT_TONE[tone])}><Icon size={17} aria-hidden="true" /></span>}
      </div>
      <div className="mt-3 text-3xl font-semibold tracking-tight text-ink tabular-nums">{value ?? <span className="shimmer inline-block h-8 w-16 rounded-lg" />}</div>
      {hint && <div className="mt-1 text-xs text-slate-500">{hint}</div>}
    </motion.div>
  );
}

// Friendly error panel for failed loads (403 / network / server)
export function ErrorState({ error, onRetry, compact }) {
  if (!error) return null;
  const s = error.status;
  const [Icon, title, text] = s === 403 ? [Lock, "You don't have access to this", "Your role is not permitted to view this information."]
    : s === 404 ? [Info, "Not found", "This record does not exist or is no longer available."]
    : !s || s >= 500 || s === 429 ? [WifiOff, "Can't reach the server", s ? `The service responded with an error (HTTP ${s}). Please try again.` : "Check your connection and try again."]
    : [AlertTriangle, "Something didn't load", error.message];
  return (
    <div role="alert" className={cx("flex flex-col items-center gap-2 rounded-xl border border-rose-100 bg-rose-50/60 text-center", compact ? "px-4 py-5" : "px-6 py-10")}>
      <Icon size={22} className="text-rose-500" aria-hidden="true" />
      <div className="text-sm font-semibold text-rose-900">{title}</div>
      <p className="max-w-sm text-xs text-rose-800/80">{text}</p>
      {onRetry && s !== 403 && <button type="button" onClick={onRetry} className="focus-ring mt-1 inline-flex items-center gap-1.5 rounded-lg bg-white px-3 py-1.5 text-xs font-medium text-rose-700 ring-1 ring-rose-200 hover:bg-rose-50"><RefreshCw size={13} aria-hidden="true" />Retry</button>}
    </div>
  );
}

export function Table({ rows, cols, empty = "Nothing here yet", onRow, rowKey = "id", error, onRetry }) {
  if (error && !rows?.length) return <ErrorState error={error} onRetry={onRetry} />;
  if (!rows) return <div className="space-y-2" aria-busy="true" aria-label="Loading">{[0, 1, 2].map((i) => <div key={i} className="shimmer h-10 rounded-lg" />)}</div>;
  if (!rows.length) return <Empty text={empty} />;
  return (
    <div className="scroll-thin -mx-5 max-w-[calc(100%+2.5rem)] overflow-x-auto">
      <table className="w-full min-w-max text-left text-sm sm:min-w-0">
        <thead><tr className="border-b border-slate-200/80 bg-slate-50/70 text-xs uppercase tracking-wide text-slate-500">{cols.map((c) => <th key={c.k || c.h} scope="col" className="whitespace-nowrap px-5 py-2.5 font-semibold">{c.h}</th>)}</tr></thead>
        <tbody>
          <AnimatePresence initial={false}>
            {rows.map((r, i) => (
              <motion.tr key={r[rowKey] ?? i} layout initial={{ opacity: 0, x: -6 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0 }} transition={{ delay: Math.min(i * 0.02, 0.3) }}
                onClick={onRow ? () => onRow(r) : undefined} tabIndex={onRow ? 0 : undefined} onKeyDown={onRow ? (e) => { if (e.key === "Enter") onRow(r); } : undefined}
                className={cx("border-b border-slate-100 last:border-0 hover:bg-slate-50/60", onRow && "cursor-pointer hover:bg-mint/70 focus:bg-mint focus:outline-none")}>
                {cols.map((c) => <td key={c.k || c.h} className="px-5 py-3 align-middle">{c.r ? c.r(r) : r[c.k] ?? "—"}</td>)}
              </motion.tr>
            ))}
          </AnimatePresence>
        </tbody>
      </table>
    </div>
  );
}
export function Empty({ text }) {
  return <div className="grid place-items-center gap-2 rounded-xl border border-dashed border-slate-300/80 bg-slate-50/50 py-10 text-center text-sm text-slate-500"><Inbox size={22} aria-hidden="true" className="text-slate-400" />{text}</div>;
}

export function Field({ label, children, className }) {
  return <label className={cx("block", className)}><span className="label">{label}</span>{children}</label>;
}

let openModals = 0;
export function Modal({ open, onClose, title, children, wide }) {
  const titleId = useId();
  const box = useRef(null);
  useEffect(() => { const f = (e) => { if (e.key === "Escape") onClose?.(); }; window.addEventListener("keydown", f); return () => window.removeEventListener("keydown", f); }, [onClose]);
  useEffect(() => {
    if (!open) return undefined;
    openModals += 1; document.body.classList.add("modal-open");
    const prev = document.activeElement;
    const h = requestAnimationFrame(() => { box.current?.focus(); });
    return () => { cancelAnimationFrame(h); openModals -= 1; if (!openModals) document.body.classList.remove("modal-open"); if (prev && typeof prev.focus === "function") prev.focus(); };
  }, [open]);
  return (
    <AnimatePresence>
      {open && (
        <motion.div className="fixed inset-0 z-50 grid place-items-end bg-navy-950/45 backdrop-blur-sm sm:place-items-center sm:p-4" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} onMouseDown={onClose}>
          <motion.div ref={box} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} onMouseDown={(e) => e.stopPropagation()} initial={{ opacity: 0, scale: 0.96, y: 16 }} animate={{ opacity: 1, scale: 1, y: 0 }} exit={{ opacity: 0, scale: 0.97, y: 8 }} transition={spring}
            className={cx("card max-h-[92vh] w-full overflow-hidden rounded-b-none focus:outline-none sm:max-h-[88vh] sm:rounded-b-2xl", wide ? "sm:max-w-3xl" : "sm:max-w-lg")}>
            <header className="flex items-center justify-between gap-3 border-b border-slate-100 px-5 py-4 sm:px-6">
              <h3 id={titleId} className="min-w-0 truncate font-semibold text-ink">{title}</h3>
              <button type="button" onClick={onClose} aria-label="Close dialog" className="focus-ring rounded-lg p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-700"><X size={18} aria-hidden="true" /></button>
            </header>
            <div className="scroll-thin max-h-[calc(92vh-64px)] overflow-y-auto p-5 sm:max-h-[calc(88vh-64px)] sm:p-6">{children}</div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

const ToastCtx = createContext(() => {});
export const useToast = () => useContext(ToastCtx);
export function Toaster({ children }) {
  const [items, setItems] = useState([]);
  const push = useCallback((msg, kind = "ok") => {
    const id = Math.random().toString(36).slice(2);
    setItems((x) => [...x, { id, msg: typeof msg === "string" ? msg : msg?.message || "Something went wrong", kind: msg instanceof Error ? "err" : kind }]);
    setTimeout(() => setItems((x) => x.filter((i) => i.id !== id)), 4200);
  }, []);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div role="status" aria-live="polite" className="toaster pointer-events-none fixed inset-x-3 z-[60] flex flex-col gap-2 sm:inset-x-auto sm:right-5 sm:w-96">
        <AnimatePresence>
          {items.map((t) => (
            <motion.div key={t.id} layout initial={{ opacity: 0, x: 40, scale: 0.95 }} animate={{ opacity: 1, x: 0, scale: 1 }} exit={{ opacity: 0, x: 40 }} transition={spring}
              className={cx("pointer-events-auto flex items-start gap-3 rounded-xl px-4 py-3 text-sm shadow-lg ring-1", t.kind === "err" ? "bg-rose-50 text-rose-800 ring-rose-200" : t.kind === "warn" ? "bg-amber-50 text-amber-900 ring-amber-200" : "bg-white text-ink ring-slate-200")}>
              {t.kind === "err" ? <AlertTriangle size={18} className="mt-0.5 shrink-0" /> : t.kind === "warn" ? <Info size={18} className="mt-0.5 shrink-0" /> : <CheckCircle2 size={18} className="mt-0.5 shrink-0 text-emerald-600" />}
              <span>{t.msg}</span>
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </ToastCtx.Provider>
  );
}

// data hook with reload
export function useData(fn, deps = []) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    fn().then((d) => live && (setData(d), setError(null))).catch((e) => live && (setError(e), setData((x) => x ?? { items: [] })));
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  return [data, () => setTick((t) => t + 1), error];
}
export function usePoll(reload, ms = 8000) { useEffect(() => { const h = setInterval(reload, ms); return () => clearInterval(h); }, [reload, ms]); }

export function Tabs({ tabs, value, onChange }) {
  return (
    <div role="tablist" className="scroll-thin inline-flex max-w-full overflow-x-auto rounded-xl bg-slate-200/60 p-1">
      {tabs.map((t) => (
        <button type="button" role="tab" aria-selected={value === t} key={t} onClick={() => onChange(t)} className={cx("focus-ring relative whitespace-nowrap rounded-lg px-3.5 py-1.5 text-sm font-medium transition", value === t ? "text-ink" : "text-slate-500 hover:text-slate-700")}>
          {value === t && <motion.span layoutId="tab" className="absolute inset-0 rounded-lg bg-white shadow-sm" transition={spring} />}
          <span className="relative">{t}</span>
        </button>
      ))}
    </div>
  );
}

// App-level error boundary: a render error never leaves a blank white page.
export class ErrorBoundary extends Component {
  state = { error: null };
  static getDerivedStateFromError(error) { return { error }; }
  componentDidCatch(error, info) { console.error("UI error boundary", error, info?.componentStack); }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="grid min-h-full place-items-center bg-canvas p-6">
        <div role="alert" className="card max-w-md p-8 text-center">
          <AlertTriangle size={32} className="mx-auto text-rose-500" aria-hidden="true" />
          <h1 className="mt-3 text-lg font-semibold text-ink">Something went wrong</h1>
          <p className="mt-1 text-sm text-slate-500">This screen hit an unexpected error. Your data is safe - reloading usually fixes it.</p>
          <div className="mt-5 flex justify-center gap-2">
            <button type="button" onClick={() => window.location.reload()} className="focus-ring inline-flex items-center gap-2 rounded-xl bg-brand-600 px-4 py-2.5 text-sm font-medium text-white hover:bg-brand-700"><RefreshCw size={15} aria-hidden="true" />Reload</button>
            <button type="button" onClick={() => { window.location.href = "/"; }} className="focus-ring rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-sm font-medium text-slate-700 hover:bg-slate-50">Go home</button>
          </div>
        </div>
      </div>
    );
  }
}

// Light/dark toggle. Choice persists in localStorage; main.jsx applies it before the first render.
export function ThemeToggle({ className }) {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  const toggle = () => {
    const root = document.documentElement;
    const animate = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (animate) root.classList.add("theme-anim");
    root.classList.toggle("dark", !dark);
    try { localStorage.setItem("sh.theme", dark ? "light" : "dark"); } catch { /* ignore */ }
    setDark(!dark);
    if (animate) setTimeout(() => { root.classList.remove("theme-anim"); }, 300);
  };
  return (
    <button type="button" onClick={toggle} aria-pressed={dark} aria-label={dark ? "Switch to light mode" : "Switch to dark mode"} title={dark ? "Light mode" : "Dark mode"}
      className={cx("focus-ring inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition", className)}>
      {dark ? <Sun size={14} aria-hidden="true" /> : <Moon size={14} aria-hidden="true" />}{dark ? "Light" : "Dark"}
    </button>
  );
}
