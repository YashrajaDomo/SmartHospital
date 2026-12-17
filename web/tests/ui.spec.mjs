// UI smoke + accessibility + responsive checks (plain Node + Playwright, no test runner needed).
// Usage: BASE_URL=http://localhost:5174 node tests/ui.spec.mjs     (npm run test:ui)
// The demo password is read from DEMO_USER_PASSWORD or the repo-root .env - it is never printed.
import { chromium } from "playwright";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const OUT = resolve(ROOT, "docs/evidence/ui");
const BASE = (process.env.BASE_URL || "http://localhost:5174").replace(/\/$/, "");
const PWD = process.env.DEMO_USER_PASSWORD || (() => {
  const f = resolve(ROOT, ".env");
  if (!existsSync(f)) return "";
  const m = readFileSync(f, "utf8").match(/^\s*DEMO_USER_PASSWORD\s*=\s*"?([^"\r\n]*)"?/m);
  return m ? m[1] : "";
})();
for (const v of ["desktop", "tablet", "mobile"]) mkdirSync(`${OUT}/${v}`, { recursive: true });
if (!PWD) { console.error("DEMO_USER_PASSWORD not set (env or repo-root .env)"); process.exit(2); }

const VIEWPORTS = { desktop: { width: 1440, height: 900 }, tablet: { width: 834, height: 1112 }, mobile: { width: 390, height: 844 } };
// Must mirror NAV in src/App.jsx (role -> pages). A forbidden path per persona checks the redirect.
const PERSONAS = {
  patient1: { pages: [["/", "Home"], ["/book", "Book visit"], ["/assistant", "AI assistant"], ["/results", "Lab results"], ["/bills", "Bills"], ["/settings", "Preferences"]], forbidden: "/beds" },
  reception1: { pages: [["/", "Front desk"], ["/register", "Register"], ["/patients", "Patients"], ["/assistant", "AI assistant"]], forbidden: "/approvals" },
  doctor1: { pages: [["/", "My OPD"], ["/approvals", "Approvals"], ["/inpatients", "In-patients"], ["/triage", "AI triage"], ["/labs", "Lab results"]], forbidden: "/stock" },
  nurse1: { pages: [["/", "Triage"], ["/beds", "Beds & wards"], ["/inpatients", "In-patients"]], forbidden: "/approvals" },
  labtech1: { pages: [["/", "Lab worklist"], ["/critical", "Critical alerts"]], forbidden: "/bills" },
  pharmacist1: { pages: [["/", "Rx queue"], ["/stock", "Stock"]], forbidden: "/observability" },
  billing1: { pages: [["/", "Billing"], ["/claims", "Claims"], ["/approvals", "Approvals"]], forbidden: "/beds" },
  admin1: { pages: [["/", "Operations"], ["/approvals", "Approvals"], ["/beds", "Beds & wards"], ["/observability", "Observability"]], forbidden: "/dead-letters" },
  sre1: { pages: [["/", "Observability"], ["/alerts", "Alerts"], ["/dead-letters", "Notifications"]], forbidden: "/bills" },
};
for (const p of Object.values(PERSONAS)) p.pages.push(["/services", "Services"]); // hub is in every role's nav
const SHOTS = [["patient1", "/services", "services-hub-patient"], ["doctor1", "/", "doctor-dashboard"], ["nurse1", "/", "nurse-dashboard"], ["admin1", "/", "admin-dashboard"],
  ["admin1", "/services", "services-hub-admin"], ["patient1", "/", "patient-home"], ["patient1", "/assistant", "patient-chat"], ["doctor1", "/approvals", "doctor-approvals"],
  ["pharmacist1", "/", "pharmacy-queue"], ["sre1", "/", "sre-observability"]];

const checks = [];
const rec = (name, ok, detail = "") => { checks.push({ name, status: ok === null ? "skipped" : ok ? "pass" : "fail", detail }); console.log(`${ok === null ? "SKIP" : ok ? "PASS" : "FAIL"}  ${name}${detail ? `  (${detail})` : ""}`); };
const settle = async (page, ms = 900) => { await page.waitForLoadState("networkidle", { timeout: 8000 }).catch(() => {}); await page.waitForTimeout(ms); };
const crashed = (page) => page.getByRole("heading", { name: "Something went wrong" }).isVisible();
const path = (page) => new URL(page.url()).pathname;

const box = (l) => l.boundingBox();
const overlaps = (a, b) => !!a && !!b && a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
const FAB_OPEN = { name: "Open AI assistant" };
const panel = (page) => page.locator("#ai-panel");
// A real assistant reply (AI-generated, or a rule-based fallback shown without the AI badge).
const aiReplies = (page) => panel(page).locator('[data-reply="reply"]');

// Floating assistant: visible, opens, focus moves in, Esc closes, state survives navigation.
async function fabChecks(page, user, pages) {
  const fab = page.getByRole("button", FAB_OPEN);
  rec(`${user}: AI FAB visible with aria-label + tooltip`, (await fab.isVisible()) && !!(await fab.getAttribute("aria-describedby")));
  await fab.click(); await page.waitForTimeout(500);
  rec(`${user}: FAB opens assistant panel`, await panel(page).isVisible());
  rec(`${user}: focus moves into panel`, await page.evaluate(() => !!document.activeElement?.closest("#ai-panel")));
  await page.keyboard.press("Escape"); await page.waitForTimeout(500);
  rec(`${user}: Esc closes panel`, !(await panel(page).isVisible()));
  await fab.click(); await page.waitForTimeout(400);
  const before = await panel(page).locator('[role="log"] > div').count();
  const next = pages.find(([to]) => to !== "/" && to !== "/assistant") || pages[0];
  await page.locator("aside nav").getByRole("link", { name: next[1], exact: true }).click(); await settle(page, 600);
  const after = await panel(page).locator('[role="log"] > div').count();
  rec(`${user}: panel stays open with its messages after navigating to ${next[0]}`, (await panel(page).isVisible()) && after === before && before > 0, `msgs ${before}->${after}`);
  await page.getByRole("button", { name: "Close assistant" }).click(); await page.waitForTimeout(300);
}

// Services hub: 8 tiles; links only to pages in this role's nav; unavailable tiles have no link; a link works.
async function hubChecks(page, user, pages) {
  await page.locator("aside nav").getByRole("link", { name: "Services", exact: true }).click(); await settle(page, 600);
  const tiles = page.locator("main [data-service]");
  const n = await tiles.count();
  const allowed = new Set(pages.map(([to]) => to));
  let bad = [], open = [], locked = 0;
  for (let i = 0; i < n; i++) {
    const t = tiles.nth(i);
    const links = await t.locator("a").evaluateAll((as) => as.map((a) => new URL(a.href).pathname));
    if ((await t.getAttribute("data-available")) === "true") { if (links.length !== 1 || !allowed.has(links[0])) bad.push(`${await t.getAttribute("data-service")}->${links}`); else open.push(links[0]); }
    else { locked++; if (links.length) bad.push(`${await t.getAttribute("data-service")} locked but linked`); }
  }
  rec(`${user}: /services shows 8 service tiles`, n === 8, `tiles=${n}`);
  rec(`${user}: hub links only to the role's own pages; unavailable tiles have no link`, bad.length === 0 && open.length > 0, bad.length ? bad.join(", ") : `${open.length} open, ${locked} locked`);
  const first = page.locator('main [data-available="true"] a').first();
  const href = new URL(await first.evaluate((a) => a.href)).pathname;
  await first.click(); await settle(page, 600);
  rec(`${user}: hub tile link opens ${href}`, path(page) === href && !(await crashed(page)) && (await page.locator("main#main h1").first().isVisible()), `at ${path(page)}`);
}

const browser = await chromium.launch();
async function session(user, viewport = VIEWPORTS.desktop, opts = {}) {
  const ctx = await browser.newContext({ viewport, ...opts });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(BASE);
  await signIn(page, user, PWD, true);
  return { ctx, page, errors };
}
// The gateway rate-limits sign-ins per client IP (20/min, shared with anything else on this host):
// on "Too many attempts" (429) wait for the window to roll over and retry, as a real user would.
async function signIn(page, user, pwd, expectOk = false) {
  for (let attempt = 0; attempt < 4; attempt++) {
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(pwd);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    if (!expectOk) return;
    const r = await Promise.race([
      page.waitForSelector("main#main h1", { timeout: 30000 }).then(() => "ok"),
      page.getByText("Too many attempts").waitFor({ timeout: 30000 }).then(() => "429"),
    ]).catch(() => "timeout");
    if (r === "ok") return;
    const shown = (await page.getByRole("alert").allInnerTexts().catch(() => [])).join(" | ");
    console.log(`  (sign-in as ${user}: ${r}${shown ? ` - "${shown}"` : ""}; waiting 35s and retrying)`);
    await page.waitForTimeout(35000);
    if (!(await page.locator("#username").count())) { await page.goto(BASE); await page.waitForSelector("#username"); }
  }
  throw new Error(`sign-in as ${user} still rate-limited`);
}

try {
  // 0. Sign-in and self-registration (real backend), theme persistence.
  {
    const ctx = await browser.newContext({ viewport: VIEWPORTS.desktop });
    const page = await ctx.newPage(); const errors = []; page.on("pageerror", (e) => errors.push(e.message));
    await page.goto(BASE); await page.waitForSelector("#username");
    const body = await page.locator("body").innerText();
    const leaks = ["persona", "demo", ...Object.keys(PERSONAS)].filter((w) => body.toLowerCase().includes(w));
    rec("login: no demo personas / credentials / quick-login on the page", leaks.length === 0, leaks.join(", "));
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    rec("login: empty submit shows inline validation", await page.getByText("Enter your username").isVisible());
    await signIn(page, "patient1", "definitely-wrong-1");
    rec("login: wrong password shows \"Incorrect username or password\"", await page.getByRole("alert").filter({ hasText: "Incorrect username or password" }).waitFor({ timeout: 10000 }).then(() => true, () => false));
    await page.getByRole("button", { name: "Show password" }).click();
    rec("login: show/hide password toggles the field type", (await page.locator("#password").getAttribute("type")) === "text");

    await page.getByRole("link", { name: "Create account" }).click(); await page.waitForSelector("#reg-username");
    rec("register: /register page reachable from sign-in", path(page) === "/register");
    rec("register: shows patient-only note", await page.getByText("Patient accounts only - staff accounts are created by the hospital administrator").isVisible());
    await page.screenshot({ path: `${OUT}/desktop/register.png`, fullPage: true });
    await page.getByRole("button", { name: "Create account", exact: true }).click();
    const inline = await page.locator('[aria-invalid="true"]').count();
    rec("register: client-side validation flags empty required fields", inline >= 7, `${inline} invalid fields`);
    const ts = Date.now(), letters = String(ts).split("").map((d) => "abcdefghij"[d]).join("");
    const uname = `ui${ts}`, upwd = `Ui${ts}x`;
    const fill = { "#reg-first_name": "Uitest", "#reg-last_name": `Auto${letters}`, "#reg-date_of_birth": "1991-04-12", "#reg-phone": `+91 9${String(ts).slice(-9)}`, "#reg-email": `${uname}@example.org`, "#reg-username": uname, "#reg-password": upwd, "#reg-confirm": upwd + "?" };
    for (const [sel, v] of Object.entries(fill)) await page.locator(sel).fill(v);
    await page.locator("#reg-gender").selectOption("other");
    await page.getByRole("button", { name: "Create account", exact: true }).click();
    rec("register: password confirmation mismatch is caught", await page.getByText("Passwords do not match").isVisible());
    await page.locator("#reg-confirm").fill(upwd);
    let regStatus = 0;
    page.on("response", (r) => { if (r.url().endsWith("/api/v1/auth/register")) regStatus = r.status(); });
    let landed = false;
    for (let attempt = 0; attempt < 3 && !landed; attempt++) {
      await page.getByRole("button", { name: "Create account", exact: true }).click();
      landed = await Promise.race([page.waitForSelector("main#main h1", { timeout: 30000 }).then(() => true), page.getByText("Too many attempts").waitFor({ timeout: 30000 }).then(() => false)]).catch(() => false);
      if (!landed && regStatus === 429) { console.log("  (register rate-limited; waiting 61s)"); await page.waitForTimeout(61000); }
      else break;
    }
    rec(`register: new user ${uname} created (201) and signed in automatically`, landed && regStatus === 201, `status=${regStatus}`);
    if (landed) {
      rec("register: new account lands on the patient home", path(page) === "/" && (await page.getByText("Patient workspace").isVisible()));
      await page.locator("aside").getByRole("button", { name: "Sign out" }).click();
      rec("logout: returns to sign-in and clears the session", (await page.waitForSelector("#username", { timeout: 10000 }).then(() => true, () => false)) && !(await page.evaluate(() => sessionStorage.getItem("sh.session"))));
      rec("register: new user can sign back in", await signIn(page, uname, upwd, true).then(() => true, () => false));
    }
    const res = await page.request.post(`${BASE}/api/v1/auth/register`, { data: { username: `ux${ts}`, password: upwd, first_name: "Role", last_name: `Probe${letters}`, date_of_birth: "1990-01-01", gender: "other", phone: "+91 98765 43210", role: "doctor" } });
    rec("register: public endpoint rejects a staff role (role: doctor -> 422)", res.status() === 422, `status=${res.status()}`);
    rec("auth flows: no page errors", errors.length === 0, errors.join(" | "));
    await ctx.close();
  }
  for (const vp of ["desktop", "mobile"]) {
    const { ctx, page, errors } = await session("patient1", VIEWPORTS[vp]);
    const dark = () => page.evaluate(() => document.documentElement.classList.contains("dark"));
    const toggle = page.getByRole("button", { name: "Switch to dark mode" }).filter({ visible: true }).first();
    await toggle.click();
    const on = await dark();
    await page.reload(); await page.waitForSelector("main#main h1");
    rec(`${vp}: dark mode toggles on and persists after reload`, on && (await dark()));
    await settle(page, 1200);
    await page.screenshot({ path: `${OUT}/${vp}/dark-patient-home.png`, fullPage: vp === "mobile" });
    await page.goto(BASE + "/services"); await settle(page, 1000);
    await page.screenshot({ path: `${OUT}/${vp}/dark-services-hub.png`, fullPage: vp === "mobile" });
    await page.goto(BASE + "/"); await settle(page, 800);
    await page.getByRole("button", FAB_OPEN).click(); await page.waitForTimeout(700);
    await page.screenshot({ path: `${OUT}/${vp}/dark-assistant-panel.png` });
    await page.getByRole("button", { name: "Close assistant" }).click(); await page.waitForTimeout(400);
    await page.getByRole("button", { name: "Switch to light mode" }).filter({ visible: true }).first().click();
    const off = !(await dark());
    await page.reload(); await page.waitForSelector("main#main h1");
    rec(`${vp}: light mode toggles back and persists after reload`, off && !(await dark()));
    rec(`${vp}: theme checks no page errors`, errors.length === 0, errors.join(" | "));
    await ctx.close();
  }
  for (const vp of ["desktop", "mobile"]) {
    for (const [user, to, name] of [["sre1", "/", "dark-sre-observability"], ["doctor1", "/", "dark-doctor-dashboard"]]) {
      const ctx = await browser.newContext({ viewport: VIEWPORTS[vp] });
      await ctx.addInitScript(() => { localStorage.setItem("sh.theme", "dark"); });
      const page = await ctx.newPage(); const errors = []; page.on("pageerror", (e) => errors.push(e.message));
      await page.goto(BASE);
      if (user === "sre1") { await page.waitForSelector("#username"); await page.screenshot({ path: `${OUT}/${vp}/dark-login.png` }); }
      await signIn(page, user, PWD, true);
      await page.goto(BASE + to); await settle(page, 2500);
      await page.screenshot({ path: `${OUT}/${vp}/${name}.png`, fullPage: vp === "mobile" });
      if (user === "sre1" && vp === "desktop") rec("sre: AI providers card (operator-only) is shown on Observability", await page.getByRole("heading", { name: "AI providers" }).isVisible());
      rec(`${vp}: ${name} renders in dark mode without errors`, (await page.evaluate(() => document.documentElement.classList.contains("dark"))) && errors.length === 0, errors.join(" | "));
      await ctx.close();
    }
  }
  { const ctx = await browser.newContext({ viewport: VIEWPORTS.mobile }); const p = await ctx.newPage(); await p.goto(BASE + "/register"); await p.waitForSelector("#reg-username"); await p.screenshot({ path: `${OUT}/mobile/register.png`, fullPage: true }); await ctx.close(); }

  // 1. Every persona: every nav page renders, no page errors, forbidden route redirects home.
  for (const [user, { pages, forbidden }] of Object.entries(PERSONAS)) {
    let s;
    try { s = await session(user); rec(`${user}: login`, true); } catch (e) { rec(`${user}: login`, false, e.message.split("\n")[0]); continue; }
    const { ctx, page, errors } = s;
    for (const [to, label] of pages) {
      try {
        await page.locator("aside nav").getByRole("link", { name: label, exact: true }).click();
        await settle(page);
        const ok = path(page) === to && !(await crashed(page)) && (await page.locator("main#main h1").first().isVisible());
        rec(`${user}: page ${to} (${label}) renders`, ok, ok ? "" : `at ${path(page)}`);
      } catch (e) { rec(`${user}: page ${to} (${label}) renders`, false, e.message.split("\n")[0]); }
    }
    try { await hubChecks(page, user, pages); } catch (e) { rec(`${user}: services hub checks`, false, e.message.split("\n")[0]); }
    await page.locator("aside nav").getByRole("link", { name: pages[0][1], exact: true }).click(); await settle(page, 400);
    try { await fabChecks(page, user, pages); } catch (e) { rec(`${user}: floating assistant checks`, false, e.message.split("\n")[0]); }
    await page.goto(BASE + forbidden); await settle(page, 600);
    rec(`${user}: forbidden ${forbidden} redirects to /`, path(page) === "/", `landed on ${path(page)}`);
    rec(`${user}: no uncaught page errors`, errors.length === 0, errors.slice(0, 3).join(" | "));
    await ctx.close();
  }

  // 2. Error states: simulated 500 and 403 responses show a friendly panel, not a blank/crashed page.
  {
    const { ctx, page, errors } = await session("sre1");
    await page.route("**/api/v1/alerts*", (r) => r.fulfill({ status: 500, contentType: "application/json", body: '{"error":{"code":"INTERNAL","message":"boom"}}' }));
    await page.locator("aside nav").getByRole("link", { name: "Alerts", exact: true }).click(); await settle(page);
    const e500 = await page.getByText("Can't reach the server").isVisible();
    const retry = await page.getByRole("button", { name: "Retry" }).isVisible();
    rec("error state: HTTP 500 shows \"Can't reach the server\" + Retry", e500 && retry);
    await page.unroute("**/api/v1/alerts*");
    if (retry) { await page.getByRole("button", { name: "Retry" }).click(); await settle(page); rec("error state: Retry reloads data after recovery", !(await page.getByText("Can't reach the server").isVisible())); }
    await page.route("**/api/v1/notifications*", (r) => r.fulfill({ status: 403, contentType: "application/json", body: '{"error":{"code":"FORBIDDEN","message":"no"}}' }));
    await page.locator("aside nav").getByRole("link", { name: "Notifications", exact: true }).click(); await settle(page);
    rec("error state: HTTP 403 shows \"You don't have access to this\"", await page.getByText("You don't have access to this").isVisible());
    rec("error state: no page errors / crash during failures", errors.length === 0 && !(await crashed(page)), errors.join(" | "));
    await page.screenshot({ path: `${OUT}/desktop/error-state-403.png` }).catch(() => {});
    await ctx.close();
  }

  // 3. Modal accessibility (approvals review dialog) - needs at least one pending approval.
  {
    const { ctx, page } = await session("doctor1");
    await page.goto(BASE + "/approvals"); await settle(page, 1500);
    const row = page.locator("tbody tr").first();
    if (await row.count()) {
      await row.click(); await page.waitForTimeout(600);
      const dlg = page.getByRole("dialog");
      const ok = (await dlg.isVisible()) && (await dlg.getAttribute("aria-modal")) === "true" && !!(await dlg.getAttribute("aria-labelledby"));
      const focusIn = await page.evaluate(() => !!document.activeElement?.closest('[role="dialog"]'));
      rec("modal: role=dialog, aria-modal, aria-labelledby", ok);
      rec("modal: focus moves into dialog on open", focusIn);
      rec("modal: close button has accessible name", await page.getByRole("button", { name: "Close dialog" }).isVisible());
      rec("approvals: draft shows the workflow cue and no AI badge", (await page.getByText("Needs your approval").isVisible()) && !(await dlg.getByText("AI-generated", { exact: true }).count()));
      rec("modal: AI FAB hidden while a modal is open", !(await page.getByRole("button", FAB_OPEN).isVisible()));
      await page.keyboard.press("Escape");
      rec("modal: Escape closes dialog", await dlg.waitFor({ state: "hidden", timeout: 3000 }).then(() => true, () => false));
    } else rec("modal: approvals dialog a11y", null, "no pending approvals to open");
    await ctx.close();
  }

  // 4. Reduced motion is honoured.
  {
    const ctx = await browser.newContext({ reducedMotion: "reduce" });
    const page = await ctx.newPage(); await page.goto(BASE);
    const anim = await page.evaluate(() => { const d = document.createElement("div"); d.className = "shimmer"; document.body.append(d); return getComputedStyle(d).animationName; });
    rec("a11y: prefers-reduced-motion disables shimmer animation", anim === "none", `animation-name=${anim}`);
    const lbl = await page.getByLabel("Password", { exact: true }).count();
    rec("a11y: login inputs have associated labels", lbl === 1);
    await ctx.close();
  }

  // 5. Responsive screenshots at 3 viewports + no horizontal overflow + usable mobile nav.
  for (const [vp, size] of Object.entries(VIEWPORTS)) {
    mkdirSync(`${OUT}/${vp}`, { recursive: true });
    { const ctx = await browser.newContext({ viewport: size }); const p = await ctx.newPage(); await p.goto(BASE); await p.waitForTimeout(1000);
      await p.screenshot({ path: `${OUT}/${vp}/login.png`, fullPage: true });
      rec(`${vp}: login has no horizontal overflow`, await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await ctx.close(); }
    const byUser = {};
    for (const [user, to, name] of SHOTS) (byUser[user] ||= []).push([to, name]);
    for (const [user, list] of Object.entries(byUser)) {
      const { ctx, page, errors } = await session(user, size);
      if (vp === "mobile") {
        const nav = page.locator('main nav[aria-label="Main"]');
        const active = await nav.locator('a[aria-current="page"]').count();
        rec(`mobile: ${user} top nav visible with current item highlighted`, (await nav.isVisible()) && active === 1);
        rec(`mobile: ${user} sign-out reachable`, await page.getByRole("button", { name: "Sign out" }).isVisible());
      }
      for (const [to, name] of list) {
        await page.goto(BASE + to); await settle(page, 1800);
        await page.screenshot({ path: `${OUT}/${vp}/${name}.png`, fullPage: true });
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
        rec(`${vp}: ${name} no horizontal page overflow`, overflow <= 1, `overflow=${overflow}px`);
      }
      rec(`${vp}: ${user} no page errors`, errors.length === 0, errors.slice(0, 2).join(" | "));
      await ctx.close();
    }
  }
  // 6. Live agent calls through the floating panel (real backend, no mocks) + panel screenshots.
  for (const vp of ["desktop", "mobile"]) {
    {
      const { ctx, page, errors } = await session("patient1", VIEWPORTS[vp]);
      await settle(page, 1200);
      await page.screenshot({ path: `${OUT}/${vp}/fab-closed-patient-home.png` });
      await page.getByRole("button", FAB_OPEN).click();
      await panel(page).getByRole("textbox", { name: "Message" }).fill("What are the visiting hours?");
      await panel(page).getByRole("button", { name: "Send" }).click();
      const ok = await aiReplies(page).first().waitFor({ timeout: 90000 }).then(() => true, () => false);
      const txt = ok ? (await panel(page).locator('[role="log"] > div').last().innerText()).replace(/\s+/g, " ").slice(0, 120) : "";
      rec(`${vp}: patient concierge answers "What are the visiting hours?"`, ok, txt);
      const leak = await page.locator("body").innerText();
      rec(`${vp}: no AI / fallback badges or "unavailable"/"rule-based" text shown to the patient`, !/unavailable|rule-based|fallback|AI-generated/i.test(leak));
      rec(`${vp}: panel header keeps the patient-safety disclaimer`, await panel(page).getByText("For scheduling and hospital information - not medical advice").isVisible());
      await panel(page).getByRole("button", { name: "Clear conversation" }).click();
      const logText = await panel(page).locator('[role="log"]').innerText();
      rec(`${vp}: Clear conversation resets the panel to the greeting`, !logText.includes("What are the visiting hours?") && logText.includes("Hi!") && (await panel(page).locator("[data-reply]").count()) === 0);
      await panel(page).getByRole("textbox", { name: "Message" }).fill("What are the visiting hours?");
      await panel(page).getByRole("button", { name: "Send" }).click();
      rec(`${vp}: typing indicator shows while a reply is pending`, await panel(page).locator('[data-typing="true"]').waitFor({ timeout: 5000 }).then(() => true, () => false));
      await aiReplies(page).first().waitFor({ timeout: 90000 }).catch(() => {});
      await page.waitForTimeout(800);
      await page.screenshot({ path: `${OUT}/${vp}/fab-open-patient-concierge.png` });
      rec(`${vp}: patient panel no page errors`, errors.length === 0, errors.join(" | "));
      await ctx.close();
    }
    {
      const { ctx, page, errors } = await session("admin1", VIEWPORTS[vp]);
      await page.getByRole("button", FAB_OPEN).click();
      await panel(page).getByRole("button", { name: "Daily operations brief" }).click();
      const ok = await aiReplies(page).first().waitFor({ timeout: 120000 }).then(() => true, () => false);
      rec(`${vp}: admin copilot "Daily operations brief" returns an agent result`, ok);
      rec(`${vp}: no AI / fallback badges in the admin copilot`, !/unavailable|rule-based|AI-generated/i.test(await panel(page).innerText()));
      await page.waitForTimeout(800);
      await page.screenshot({ path: `${OUT}/${vp}/fab-open-admin-copilot.png` });
      rec(`${vp}: admin copilot no page errors`, errors.length === 0, errors.join(" | "));
      await ctx.close();
    }
  }

  // 7. The FAB never covers the mobile nav, toasts, the primary action, or the last table row (bounding boxes).
  for (const [vp, size] of Object.entries(VIEWPORTS)) {
    const { ctx, page, errors } = await session("admin1", size);
    await page.route("**/api/v1/agents/operations/invoke", (r) => r.fulfill({ status: 503, contentType: "application/json", body: '{"error":{"code":"UNAVAILABLE","message":"Simulated outage for overlap test"}}' }));
    await settle(page, 800);
    const fab = page.locator(".ai-fab");
    const primary = page.getByRole("button", { name: "Generate daily brief" });
    rec(`${vp}: FAB does not overlap primary action`, !overlaps(await box(fab), await box(primary)));
    const mnav = page.locator('main nav[aria-label="Main"]');
    if (await mnav.isVisible()) rec(`${vp}: FAB does not overlap mobile nav`, !overlaps(await box(fab), await box(mnav)));
    await primary.click();
    const toast = page.locator(".toaster > div").first();
    await toast.waitFor({ timeout: 10000 }).catch(() => {});
    rec(`${vp}: toast visible and not under the FAB`, (await toast.isVisible()) && !overlaps(await box(fab), await box(toast)));
    if (vp !== "mobile") {
      await page.waitForFunction(() => !document.querySelector(".toaster")?.children.length, null, { timeout: 15000 }).catch(() => {});
      await page.getByRole("button", FAB_OPEN).click(); await page.waitForTimeout(500);
      await primary.click();
      await toast.waitFor({ timeout: 10000 }).catch(() => {}); await page.waitForTimeout(600);
      rec(`${vp}: with panel open, toast moves clear of the panel`, (await toast.isVisible()) && !overlaps(await box(panel(page)), await box(toast)));
      await page.keyboard.press("Escape");
    }
    rec(`${vp}: overlap checks no page errors`, errors.length === 0, errors.join(" | "));
    await ctx.close();
    const s2 = await session("pharmacist1", size);
    await settle(s2.page, 1500);
    await s2.page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await s2.page.waitForTimeout(500);
    const last = await box(s2.page.locator("tbody tr").last());
    const f = await box(s2.page.locator(".ai-fab"));
    if (last) rec(`${vp}: last table row clears the FAB when scrolled to bottom`, last.y + last.height <= f.y + 1, `row bottom ${Math.round(last.y + last.height)} / fab top ${Math.round(f.y)}`);
    else rec(`${vp}: last table row clears the FAB`, null, "pharmacy queue empty");
    await s2.ctx.close();
  }
} finally {
  await browser.close();
  const pass = checks.filter((c) => c.status === "pass").length, fail = checks.filter((c) => c.status === "fail").length, skipped = checks.filter((c) => c.status === "skipped").length;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(`${OUT}/ui-test-results.json`, JSON.stringify({ timestamp: new Date().toISOString(), base_url: BASE, summary: { total: checks.length, pass, fail, skipped }, checks }, null, 2));
  console.log(`\n${pass} passed, ${fail} failed, ${skipped} skipped -> ${OUT}/ui-test-results.json`);
  process.exitCode = fail ? 1 : 0;
}
