# Incident drill report

**Environment:** Azure, resource group `Sample`, gateway `sh-gateway` (eastus2). **Date:** 2026-12-17 (UTC). **On-call:** SRE persona `sre1`.

**How detection works:** Azure Monitor log alerts ([monitoring/alerts/alert-rules.json](../monitoring/alerts/alert-rules.json)) → action group `ag-smarthosp-oncall` (email + webhook) → notification service → SRE console **Alerts** page.

**Automation:** [scripts/drills.py](../scripts/drills.py) injects each fault, polls the alert inbox and records the timeline. Raw evidence is in [docs/evidence/drills/](evidence/drills/) (`drills-d2-d4.json`, `drills-d1-d3-d5.json`, `drills-d1-d5-rerun.json`, `drills-d5-final.json`) and in the console logs `docs/evidence/drills-*.log`.

All times below are real and taken from those files. Nothing is estimated.

## Summary
| # | Scenario | Fault injected | Alert (runbook) | Time to detect | Time to recover | Result |
|---|---|---|---|---|---|---|
| D1 | Pharmacy service outage | `sh-pharmacy` revision deactivated | api-availability-slo, Sev1 (RB-1) | **4.2 min** (run 2) | 5.3 min | ✅ after fix. Run 1 **not detected**, see PIR |
| D2 | Poison event | malformed `EncounterClosed` (no `patient_id`) published | events-dead-lettered, Sev2 (RB-3) | **3.3 min** | 3.5 min | ✅ |
| D3 | Model endpoint failure | concierge `AOAI_ENDPOINT` set to an invalid host | llm-errors, Sev2 (RB-5) | **5.2 min** | 6.7 min | ✅ |
| D4 | Critical lab value not acknowledged | K = 7.1 mmol/L, doctor does not acknowledge | critical-lab-ack-late, Sev1 (RB-4) | **10.7 min** (5-min SLO + 5-min alert window) | 10.9 min | ✅ |
| D5 | Notification provider failure | mock SMS/email provider fails 100% | notification-dead-letter, Sev3 (RB-8) | **7.5 min** (run 3) | 10.9 min | ✅ run 3 (runs 1-2 invalid, see PIR) |

**Blast radius:**
- **D1:** while `/stock` failed (40 of 40 requests), `/appointments` kept answering 10 of 10 with 200.
- **D3:** all 8 chat requests still got useful answers from the rule-based fallback, so patients could still book.
- **D2:** the poison event was retried with backoff and then parked. Other `EncounterClosed` consumers were not blocked.

## Timelines (UTC)
**D1 Pharmacy outage, run 2 (gateway v4):**
- 12:16:11 inject (revision deactivated)
- 12:16:54 impact: `/stock` returns 503 ×40, `/appointments` returns 200 ×10
- 12:20:23 alert fired
- 12:20:41 on-call acknowledged, then RB-1: `az containerapp revision activate`
- 12:21:31 `/stock` returns 200 ×5

**D2 Poison event:**
- 11:08:48 published (accepted by Event Grid, HTTP 200)
- Consumers rejected it on schema validation. It was retried 5× with exponential backoff, then dead-lettered (blob + `failed_work`).
- 11:12:06 alert fired
- 11:12:19 inspected. It was not redriven because the data itself was invalid.

**D3 Model endpoint failure:**
- 11:33:49 inject
- 11:35:09 impact: 8 of 8 replies from the rule-based fallback, so booking still worked
- 11:38:37 llm-errors fired
- 11:40:32 endpoint restored; chat returns 200 with model answers

**D4 Critical value not acknowledged:**
- 11:08:56 critical result entered
- The doctor was paged within seconds by the lab-results agent. The lab watchdog marked the alert *late* after 5 min.
- 11:19:29 critical-lab-ack-late (Sev1) fired
- 11:19:45 on-call phoned the doctor; alert acknowledged

**D5 Notification provider failure:** see [D5](#d5-notification-provider-failure) below.

## D5 Notification provider failure
Run 3 (final, platform v8). Time to detect is measured from injection (14:08:38), the conservative choice. Before the clock mattered, the drill confirmed the fault by its **effect**: the drill message seen failing.

| UTC | Event |
|---|---|
| 14:09:55 | inject: SMS/email provider failing 100% (MOCK_FAILURE_RATE=1.0); faulty revision serving |
| 14:10:17 | fault confirmed: N-AC8CF892 failing (attempt 2, ConnectionError) |
| 14:16:14 | detected: alert Smart Hospital - notification-dead-letter (5 attempts with exponential backoff exhausted) |
| 14:19:34 | recovered: provider restored; 1 failed notification(s) redriven; drill message status=sent |

**Per-message flow:** 5 attempts with exponential backoff (`notification.retry` warnings as early signal), then `notification.failed` plus a `failed_work` row, then the alert. After the provider was restored, on-call clicked **Redrive** (RB-8). The message was delivered exactly once: redrive is idempotent per (source event, template, recipient).

Runs 1 and 2 did not measure anything. The configuration change rolled out, but a draining replica of the previous revision, still on the old configuration, delivered the drill message. That is why the drill now verifies the fault by its effect. See *Other findings* in the PIR.

---

## Post-incident review: D1 outage not detected (run 1)
**Severity:** Sev1 (missed detection). **Status:** resolved, verified by re-running the drill.

**What happened:**
- At 11:33:27 the pharmacy service was taken down (revision deactivated).
- For 27 minutes, 100% of `/api/v1/stock` calls failed, and no alert fired.
- The drill timed out at 11:59:30, and the service was restored manually at 12:00:24.

**Impact:** pharmacists could not see stock for 27 min. Prescriptions were still issued and queued, because the outage was contained to pharmacy, but on-call was not told.

**Root cause:**
- When a Container App has no active revision, the **platform ingress** answers `404 Not Found`, not 5xx.
- The gateway passed that 404 through unchanged.
- The availability SLO alert counts only `ResultCode >= 500`, so a dead service looked like "resource not found" and stayed below the alert.
- The external availability probe watches only the gateway's `/health`, which was still green.

**Why the tests did not catch it:** the unit and contract tests mock the upstream services. Every service-generated 404 carries our `x-correlation-id` header, but no test covered a 404 that *lacked* it.

**Fix (gateway v4):**
1. An upstream response of 404/502/503 **without** `x-correlation-id` came from the platform, not from our code. The gateway returns `503 DEP_UNAVAILABLE`, logs `gateway.upstream_unavailable` and counts `sh.gateway.upstream_missing` ([gateway/app/main.py](../gateway/app/main.py)).
2. Regression tests in [tests/unit/test_gateway.py](../tests/unit/test_gateway.py): a platform 404 becomes 503, while a service 404 passes through.
3. Runbook RB-1 explains the behaviour.

**Verification:** run 2 at 12:16 showed `/stock` returning **503** ×40. The alert fired after **4.2 min**, and recovery took 5.3 min in total.

**Timeline:**
| UTC | |
|---|---|
| 11:33:27 | Fault injected |
| 11:34:11 | Drill observed 404 ×40 on `/stock` |
| 11:59:30 | Drill detection window (25 min) expired: **no alert** |
| 12:00:24 | Service restored manually |
| during the drill | Root cause found from the drill's own impact line (`404` instead of `5xx`); fix and regression tests written |
| 12:03:46 | Platform v4 (with the gateway fix) deployed: 84 s rolling deploy, all 19 apps healthy ([deploy-v4.log](evidence/deploy/deploy-v4.log)) |
| 12:20:23 | Re-run detected in 4.2 min ✅ |

**Other findings from this drill day (all fixed):**
| Finding | Found by | Fix |
|---|---|---|
| D5 drill injected the fault but measured nothing: a draining old replica, still on the old configuration, delivered the message | D5 run 1 and run 2 | The drill now confirms the fault by its *effect* (a probe message is seen failing) before starting the clock. The runbook gained a *Change and drill safety* section. |
| No warning before a notification is dead-lettered | D5 review | Each failed attempt logs `notification.retry` (attempt, next try) |
| Agents scaled to zero answered 503 during a cold start, and the orchestrator returned **500** | Azure e2e AG-2/AG-3 | A2A calls retry 502/503/504 for about 30 s and then return `503 DEP_UNAVAILABLE`, never 500. Agents keep `minReplicas: 1` (about USD 2 per month each). 3 regression tests. |
| After agents were warmed, PostgreSQL B1ms ran out of connections during a rolling deploy (`remaining connection slots are reserved`) | Azure e2e after the v6 deploy | `max_connections` raised from 50 to 120 (in Bicep), per-replica pool 3+2 reduced to 2+2, orchestrator checkpointer pool 4 reduced to 3 |
| 3 dashboard queries had KQL syntax errors (`kind`, `queries` are reserved words; `Type` used for `DependencyType`) | Live query evidence run | Queries fixed and workbooks regenerated and redeployed |

**What went well:**
- Blast radius was contained every time: circuit breakers and per-service ownership kept unrelated APIs at 100%.
- The AI fallbacks kept patient booking working through a full model outage.
- Correlation ids and one-click KQL made every root cause visible within minutes.

**Actions still open:**
- Add an Azure Monitor alert on `sh.gateway.upstream_missing > 0` for a faster (1-min) signal than the 15-min SLO window.
- Wire a real SMS/email provider with its own health check, so provider outages page before notifications are dead-lettered.
