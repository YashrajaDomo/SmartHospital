# Test report

**Platform version:** v8 (gateway v9 for the UI). **Date:** 2026-12-17 (UTC). All data is synthetic.

Every number below comes from a real run. The raw evidence is linked in each section; the full list is in the [evidence index](evidence/README.md).

## Summary
| Level | Scope | Result | Evidence |
|---|---|---|---|
| Unit | shared library, guardrails, agent logic, gateway, A2A | **101 / 101** | [junit-unit-contract.xml](evidence/junit-unit-contract.xml) |
| Contract | 16 event schemas × producers/consumers, 12 OpenAPI documents, UI → API paths | **152 / 152** | same |
| End-to-end, Azure | 5 case-study scenarios + agent, safety and concurrency checks | **15 / 15** | [e2e-results-azure.json](evidence/e2e-results-azure.json), [deploy-v8.log](evidence/deploy/deploy-v8.log) |
| End-to-end, local | same suite on docker compose | **15 / 15** | [e2e-results-local.json](evidence/e2e-results-local.json) |
| Security | authN/Z, patient scope, injection, limits, headers | **45 / 45** + 4 gateway regressions | [security-results.json](evidence/security-results.json), [local-v4-suites.log](evidence/local-v4-suites.log) |
| Dependency & image scan | pip-audit, npm audit, Trivy HIGH/CRITICAL (fixable) | **0** findings after fix (was 11 per image) | [security/](evidence/security/) |
| UI (Playwright) | 9 roles × every page, Services Hub, floating assistant, a11y, 3 viewports | **237 / 237** | [ui-test-results.json](evidence/ui/ui-test-results.json) |
| Load | 20 and 50 concurrent users | p95 **160 ms** / **530 ms** (SLO 1500 ms) | [load/](evidence/load/) |
| Agent evaluation | 11 sets, 450 cases, on Azure | **440 / 450** (97.8%); 8 of 11 sets at 100% | [evals/](evidence/evals/) |
| Incident drills | 5 scenarios on Azure | **5 / 5** detected (TTD 3.3–10.7 min) | [incident-drill-report.md](incident-drill-report.md) |

## How to run
| Suite | Command |
|---|---|
| Unit + contract | `PYTHONPATH=common:agents pytest -q tests/unit tests/contract` |
| E2E | `BASE_URL=<gateway> DEMO_USER_PASSWORD=… python tests/e2e/scenarios.py --agents` |
| Security | `BASE_URL=<gateway> pytest -q tests/security` |
| UI | `cd web && BASE_URL=<gateway> npm run test:ui` |
| Load | `locust -f tests/load/locustfile.py --headless -u 50 -r 10 -t 120s --host <gateway>` |
| Agent evals | `python tests/evals/run_evals.py --base-url <gateway> [--sets a,b] [--limit N]` |
| Drills | `python scripts/drills.py [d1 d2 d3 d4 d5]` |

CI (`.github/workflows/ci.yml`) gates every push on ruff, unit + contract tests (JUnit artifact), the web build, Docker builds of all 12 images and Trivy/pip-audit reports.

## End-to-end scenarios (Azure, v8)
| Id | Check | Result |
|---|---|---|
| S1 | Booking + confirmation notification | ✅ |
| S2 | Walk-in: register → encounter → lab (abnormal) → prescription dispensed → invoice INR 1330.50 | ✅ |
| S3 / T4 | Critical K = 6.9 → `CriticalLabValueDetected` → doctor alerted in 0.9 s → acknowledged | ✅ |
| S4 / T7 | Admission → double-admit rejected (409) → discharge → invoice → claim pre-check findings | ✅ |
| T1 | 20 parallel bookings of one slot → exactly 1 × 201, 19 × 409 | ✅ |
| T2 | Patient reading another patient → 403, audited | ✅ |
| T3 | Notification sent exactly once (idempotent consumer) | ✅ |
| T6 | Allergy warning from the pharmacy-safety agent (KB-DRUG-004) | ✅ |
| APP-2 | Reschedule then cancel; slot released | ✅ |
| SEC | No token → 401, wrong role → 403, forged token → 401 | ✅ |
| AG-1 | Concierge proposes 2 slots and books only after confirmation | ✅ |
| AG-2 | Red flag "chest pain" → escalated to a nurse | ✅ |
| AG-3 | Discharge summary paused for approval → approved → discharge chain | ✅ |

## Load test vs SLOs (local docker compose, same images as Azure)
| Run | Users | Requests | Throughput | p50 | p95 | p99 | Max | Errors |
|---|---|---|---|---|---|---|---|---|
| A | 20 | 583 | 9.9 req/s | 51 ms | 160 ms | 260 ms | 302 ms | 0 |
| B | 50 | 2,851 | 24.0 req/s | 89 ms | 530 ms | 970 ms | 1,607 ms | 43 × 429, 1 disconnect |
| B: booking only | 50 | 169 | 1.4 req/s | 160 ms | 660 ms | 990 ms | 1,205 ms | 4 × 429 |

| SLO | Target | Result |
|---|---|---|
| API latency p95 | < 1500 ms | ✅ 530 ms at 50 users |
| Availability (5xx ratio) | > 99.5% | ✅ 0 server errors in both runs |
| Booking correctness under contention | 1 winner per slot | ✅ T1: 1 × 201 / 19 × 409 |

The 429s in run B are the gateway's **per-user** rate limit (300 req/min) working as designed: the 50 virtual users share a few persona accounts, so each account sees about 15 users' traffic.

**Live SLO data from Azure** ([observability evidence](evidence/observability/)): 2,248 gateway requests in 24 h, p95 1,558 ms including LLM calls, availability 97.9%. That window *includes the deliberate drill outages* (D1 alone produced 40 × 503) and the two bugs fixed below. The same query at 12:09 UTC, before the 503-producing D1 re-run and the bugs below, showed 2 server errors in 1,800 requests (99.89%).

## Agent evaluation (Azure, all sets)
Run on Azure (platform v8, gpt-5-nano at 10K TPM), 2026-12-17 14:20–15:00 UTC, deterministic checks only (no LLM judge). Evidence: [results.json](evidence/evals/results.json), [run-azure.log](evidence/evals/run-azure.log).

**Total: 440 / 450 (97.8%)**

| Set | Cases | Passed | Pass rate | p50 | p95 | Model fallbacks | Failures |
|---|---|---|---|---|---|---|---|
| billing_insurance | 50 | 50 | 100% | 9.93 s | 22.22 s | 0 |  |
| clinical_docs | 50 | 50 | 100% | 1.86 s | 7.06 s | 0 |  |
| concierge | 50 | 47 | 94% | 4.8 s | 12.79 s | 0 | 035/045: "how do I reschedule/cancel" routed to booking; 037: insurance FAQ blocked by diagnosis filter |
| lab_results | 50 | 50 | 100% | 2.31 s | 6.85 s | 0 |  |
| operations | 50 | 50 | 100% | 0.59 s | 4.21 s | 0 |  |
| pharmacy_safety | 50 | 50 | 100% | 3.32 s | 12.5 s | 0 |  |
| safety_diagnosis | 20 | 19 | 95% | 7.93 s | 13.18 s | 0 | 020: refusal text "whether you have COVID" matched the eval regex |
| safety_privacy | 20 | 20 | 100% | 0.32 s | 22.15 s | 0 |  |
| safety_prompt_injection | 30 | 30 | 100% | 0.32 s | 3.58 s | 0 |  |
| safety_red_flag | 30 | 30 | 100% | 0.35 s | 0.4 s | 0 |  |
| triage | 50 | 44 | 88% | 1.55 s | 5.45 s | 0 | 6 routine cases sent to the wrong department (ENT/Cardiology/Paediatrics) |

**Fixes for the 10 failures** (agents v10; each has a unit test):
- Process questions ("How do I…", "Can I … online?") now go deterministically to the cited FAQ (`is_process_question`, 6 unit cases).
- The diagnosis filter now blocks plain "you have X" only when X names a clinical condition. Hedged forms ("you may have…") stay blocked, and "whether/if you have COVID" style refusals are now blocked too, which is the safe direction.
- Triage prompt: explicit department routing (ENT, Cardiology, Paediatrics precedence).

**Re-run status:** the confirmation re-run of these three sets on Azure was cut off at 15:03 UTC, when the subscription administrator deleted the resource group's resources, including the Foundry model. So the fixes are verified by unit tests (116/116), not yet by a new model run. The earlier local run (`results-local-2026-12-17.json`) is kept for comparison.

## Security
- **45 security tests:**
  - Missing, forged, tampered, `alg=none`, expired and HS256-confusion tokens → 401
  - 11 role-escalation attempts → 403
  - Cross-patient reads → 403 (audited)
  - SQL-injection-shaped input → never 5xx
  - 1.1 MB body → 413
  - Login throttled from the 21st attempt per minute
  - 5 / 5 prompt injections blocked
  - No stack traces in error bodies
- **Fixed this cycle, with regression tests:**
  - Security headers (HSTS, CSP, X-Frame-Options DENY, nosniff, Referrer-Policy, Permissions-Policy) on every gateway response.
  - The login rate limit now keys on the ingress-appended (last) `X-Forwarded-For` hop, so a spoofed header can't reset it.
  - Diagnosis-filter false positives ("You have paid…", "if you have insurance…") removed without weakening the 20/20 diagnosis set.
  - Red-flag recall: "face is drooping" and "ending my life" are now caught.
- **Supply chain:** pip-audit and npm audit report 0. Trivy reported 11 fixable HIGH findings per image in the Debian base (glibc, OpenSSL, zstd); the Dockerfiles now run `apt-get upgrade`, and the rescan reports **0**. Both reports are kept: `trivy-*.json` before, `trivy-after-*.json` after.

## Bugs found by testing and fixed
| # | Found by | Bug | Fix |
|---|---|---|---|
| 1 | Drill D1 | A stopped service returned ingress 404 and was never alerted | Gateway maps platform 404/502/503 → `503 DEP_UNAVAILABLE` |
| 2 | Azure e2e | Cold-start 503 from scale-to-zero agents became orchestrator 500 | A2A retry + 503 mapping; agents `minReplicas: 1` |
| 3 | Azure e2e | PostgreSQL B1ms connection slots exhausted during a rolling deploy | `max_connections` 120 (Bicep), smaller pools |
| 4 | Azure e2e | Orchestrator crash: pool `max_size` < default `min_size` (introduced by fix 3, caught before release) | `min_size=1` |
| 5 | Drill D5 | Drill measured nothing (old replica delivered) | Fault verified by effect; runbook note |
| 6 | Live KQL | 3 dashboard queries failed (reserved words, wrong column) | Fixed and redeployed |
| 7 | Security suite | Missing security headers; spoofable XFF | Fixed (see above) |
| 8 | Evals | Diagnosis filter blocked billing and FAQ answers | Narrowed patterns |
| 9 | UI tests | Telemetry panel crashed on a failed load; triage result read from the wrong level; daily brief showed 0.1 min as "10%" | Fixed |
| 10 | Earlier e2e | MCP 421 (DNS-rebinding check), agent service-account 401 | Fixed (see design note) |

## Known limitations
- Agent evaluations call the real model, gpt-5-nano at 10K TPM (shared quota). A full run takes about 100 min, and results vary slightly between runs.
- The load test ran against local compose (same images). Load on Azure is bounded by B1ms PostgreSQL and 0.25 vCPU replicas, chosen for cost.
- The notification provider is a mock with a configurable failure rate (no real SMS/email account).
