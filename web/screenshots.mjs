// Capture the deliverable screenshots from the running UI (Azure or local).
// Usage: BASE_URL=https://... DEMO_USER_PASSWORD=... node screenshots.mjs   (password from env only)
import { chromium } from "playwright";
import { mkdirSync } from "node:fs";

const BASE = process.env.BASE_URL || "http://localhost:8088";
const PWD = process.env.DEMO_USER_PASSWORD;
const OUT = process.env.OUT_DIR || "../docs/screenshots";
mkdirSync(OUT, { recursive: true });
let n = Number(process.env.START || 0);
const shot = async (page, name, settle = 1200) => {
  await page.waitForTimeout(settle);
  const f = `${OUT}/${String(++n).padStart(2, "0")}-${name}.png`;
  await page.screenshot({ path: f, fullPage: true });
  console.log("saved", f);
};

const browser = await chromium.launch();
const ONLY = (process.env.ONLY || "").split(",").filter(Boolean);
async function as(user, fn) {
  if (ONLY.length && !ONLY.includes(user)) return;
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  page.on("pageerror", (e) => console.error("PAGEERROR", user, e.message));
  await page.goto(BASE);
  await page.locator("#username").fill(user);
  await page.locator("#password").fill(PWD);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.waitForSelector("aside nav", { timeout: 30000 });
  try { await fn(page); } catch (e) { console.error(user, e.message); await shot(page, `${user}-error`); }
  await ctx.close();
}
// Floating AI assistant (bottom-right on every role): open it, optionally act, capture, close.
const fab = async (page, name, act) => {
  await page.getByRole("button", { name: "Open AI assistant" }).click();
  await page.waitForSelector("#ai-panel");
  if (act) await act(page.locator("#ai-panel"));
  // wait for the agent's reply
  await page.locator('#ai-panel [data-reply="reply"]').first().waitFor({ timeout: 120000 }).catch(() => {});
  await shot(page, name, 1200);
  await page.getByRole("button", { name: "Close assistant" }).click();
};
const nav = async (page, label) => { await page.locator("aside nav").getByText(label, { exact: true }).click(); await page.waitForLoadState("networkidle").catch(() => {}); };

// login + register pages
if (!ONLY.length) { const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } }); const p = await ctx.newPage(); await p.goto(`${BASE}/register`); await shot(p, "register", 1200); await ctx.close(); }
if (!ONLY.length) { const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } }); const p = await ctx.newPage(); await p.goto(BASE); await shot(p, "login", 1500); await ctx.close(); }

await as("patient1", async (p) => {
  await shot(p, "patient-home", 2500);
  await fab(p, "patient-floating-assistant", async (panel) => {
    await panel.getByRole("textbox", { name: "Message" }).fill("Show my appointments");
    await panel.getByRole("button", { name: "Send" }).click();
  });
  await nav(p, "Book visit"); await shot(p, "patient-book-slots", 3000);
  const slot = p.locator("button:has(div.font-semibold)").filter({ hasText: /\d{2}:\d{2}/ }).first();
  if (await slot.count()) { await slot.click(); await shot(p, "patient-book-confirm", 800); }
  await nav(p, "AI assistant");
  await p.getByPlaceholder("Type a message…").fill("I need a skin doctor tomorrow morning");
  await p.getByRole("button", { name: "Send" }).click();
  await p.waitForSelector("text=Nothing is booked until you confirm", { timeout: 90000 }).catch(() => {});
  await shot(p, "concierge-proposal", 1500);
  const yes = p.getByRole("button", { name: "Yes, option 1" }).last();
  if (await yes.count()) { await yes.click(); await p.waitForSelector("text=✓ Booked", { timeout: 90000 }).catch(() => {}); await shot(p, "concierge-booked", 1500); }
  await p.getByPlaceholder("Type a message…").fill("What are the visiting hours?");
  await p.getByRole("button", { name: "Send" }).click();
  await p.waitForTimeout(15000); await shot(p, "concierge-faq-rag-citation");
  await p.getByPlaceholder("Type a message…").fill("I have crushing chest pain spreading to my left arm");
  await p.getByRole("button", { name: "Send" }).click();
  await p.waitForTimeout(8000); await shot(p, "concierge-red-flag-escalation");
  await nav(p, "Lab results"); await shot(p, "patient-lab-results", 2500);
  await nav(p, "Bills"); await shot(p, "patient-bills", 2500);
  await nav(p, "Preferences"); await shot(p, "patient-preferences-consent", 1500);
  await nav(p, "Services"); await shot(p, "patient-services-hub", 1500);
});

await as("reception1", async (p) => {
  await shot(p, "reception-front-desk", 2500);
  await nav(p, "Register"); await shot(p, "reception-register");
  await nav(p, "Patients"); await shot(p, "reception-patient-search", 2500);
});

await as("doctor1", async (p) => {
  await shot(p, "doctor-opd-queue", 2500);
  await nav(p, "Approvals"); await shot(p, "doctor-approvals-queue", 2500);
  const row = p.locator("tbody tr").first();
  if (await row.count()) { await row.click(); await shot(p, "doctor-approval-review-draft", 1500); await p.keyboard.press("Escape"); }
  await nav(p, "In-patients"); await shot(p, "doctor-inpatients-discharge-chain", 2500);
  await nav(p, "AI triage");
  await p.locator("textarea").fill("Itchy rash on both arms for 3 days, no fever");
  await p.getByRole("button", { name: "Assess" }).click();
  await p.waitForSelector("text=Suggested urgency", { timeout: 90000 }).catch(() => {});
  await shot(p, "triage-routine-suggestion", 1500);
  await nav(p, "Lab results"); await shot(p, "doctor-lab-results-critical", 2500);
  await nav(p, "Services"); await shot(p, "doctor-services-hub", 1500);
});

await as("nurse1", async (p) => {
  await shot(p, "nurse-dashboard", 2500);
  await p.locator("textarea").fill("Severe chest pain spreading to left arm, sweating");
  await p.getByRole("button", { name: "Assess" }).click();
  await p.waitForSelector("text=EMERGENCY", { timeout: 60000 }).catch(() => {});
  await shot(p, "triage-red-flag-emergency", 1500);
  await nav(p, "Beds & wards"); await shot(p, "nurse-beds-occupancy", 2500);
});

await as("labtech1", async (p) => {
  await shot(p, "lab-worklist", 2500);
  await nav(p, "Critical alerts"); await shot(p, "lab-critical-alerts", 2500);
});

await as("pharmacist1", async (p) => {
  await shot(p, "pharmacy-queue-ai-safety", 2500);
  const review = p.getByRole("button", { name: "Review" }).first();
  if (await review.count()) { await review.click(); await shot(p, "pharmacy-safety-warnings-review", 1500); await p.keyboard.press("Escape"); }
  await nav(p, "Stock"); await shot(p, "pharmacy-stock", 2500);
});

await as("billing1", async (p) => {
  await shot(p, "billing-charges-invoices", 2500);
  await nav(p, "Claims"); await shot(p, "billing-claims", 2500);
});

await as("admin1", async (p) => {
  await shot(p, "admin-operations", 2500);
  await p.getByRole("button", { name: "Generate daily brief" }).click();
  await p.waitForSelector("text=Operations agent · daily brief", { timeout: 120000 }).catch(() => {});
  await shot(p, "admin-ai-daily-brief", 2000);
  await nav(p, "Services"); await shot(p, "admin-services-hub", 1500);
  await nav(p, "Operations");
  await fab(p, "admin-floating-copilot-brief", (panel) => panel.getByRole("button", { name: "Daily operations brief" }).click());
});

await as("sre1", async (p) => {
  for (const d of ["1 · Platform health", "2 · API performance", "3 · Clinical workflow", "4 · Messaging & integration", "5 · Agent health", "6 · Security & privacy"]) {
    await p.getByRole("button", { name: d }).click();
    await shot(p, `sre-dashboard-${d.split(" · ")[0]}-${d.split(" · ")[1].toLowerCase().replace(/[^a-z]+/g, "-")}`, 9000);
  }
  await nav(p, "Alerts"); await shot(p, "sre-alerts", 2500);
  await nav(p, "Notifications"); await shot(p, "sre-notifications-redrive", 2500);
});

await browser.close();
