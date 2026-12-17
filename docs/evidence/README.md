# Evidence index

Real, timestamped output of every check (2026-12-17 UTC). Nothing here is hand-edited. Reports that interpret it: [test report](../test-report.md) and [incident drill report](../incident-drill-report.md).

| Area | File(s) | What it shows |
|---|---|---|
| **Unit + contract** | `junit-unit-contract.xml` | 253 / 253 (101 unit, 152 contract) |
| **E2E on Azure** | `e2e-results-azure.json`, `deploy/deploy-v8.log` | 15 / 15 on the deployed v8 platform, agents included |
| **E2E local** | `e2e-results-local.json`; `e2e-results.json` (earlier run without agents) | 15 / 15 on docker compose |
| **Security** | `security-results.json`, `local-v4-suites.log` | 45 / 45 authN/Z, scope, injection, limits |
| **Supply chain** | `security/pip-audit-*.json`, `security/npm-audit.json`, `security/trivy-*.json` (before) and `security/trivy-after-*.json` (after the fix) | 0 vulnerable dependencies; fixable HIGH/CRITICAL OS CVEs went from 11 to 0 per image |
| **UI** | `ui/ui-test-results.json`, `ui/{desktop,tablet,mobile}/*.png` | 237 / 237 Playwright checks; responsive screenshots (Services Hub, floating assistant, dashboards) |
| **Load** | `load/report.html`, `load/report-50u.html`, `load/run*_stats.csv` | 20 and 50 concurrent users vs the 1500 ms p95 SLO |
| **Agent evaluation** | `evals/results.json`, `evals/summary.md`, `evals/run-azure.log`; `evals/*-local-2026-12-17.*` (earlier local run) | 11 sets / 450 cases on Azure |
| **Observability** | `observability/observability-*.json` | Live Log Analytics: privacy scan (0 hits), an 8-service distributed trace (108 spans), application map, custom metrics, SLO figures, every dashboard query's row count |
| **Incident drills** | `drills/drills-d2-d4.json`, `drills/drills-d1-d3-d5.json` (run 1), `drills/drills-d1-d5-rerun.json` (run 2), `drills/drills-d5-final.json` (run 3); console logs `drills-a..d.log` | Timelines, time to detect and time to recover per scenario |
| **Deployment / rollback** | `deploy/deploy-v4.log` … `deploy-v8.log`, `deploy/rollback.json` | Rolling deploys of 19 apps (81-84 s each); timed rollback v4 → v2 → v4 (86 s / 75 s, API 200 at each step) |
| **Screenshots** | [`../screenshots/`](../screenshots/), `screenshots.log` | Every step of the five scenarios, from the live Azure deployment |
