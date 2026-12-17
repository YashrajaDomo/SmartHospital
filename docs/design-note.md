# Design note - CityCare Smart Hospital Platform (Beulix Solutions, Milestone 3)

> CityCare is fictional and all data is synthetic.

## 1. Architecture at a glance

```mermaid
flowchart LR
  subgraph Users
    P[Patient portal / chat]:::u
    S[Staff consoles<br/>reception · doctor · nurse · lab · pharmacy · billing · admin · SRE]:::u
  end
  P & S --> GW[API gateway + web UI<br/>JWT · RBAC · rate limit · correlation id]
  GW --> ID[identity]
  GW --> SVC[patient · doctor-staff · appointment · emr · lab<br/>pharmacy · billing · bed-ward · notification]
  GW --> ORC[Orchestrator agent<br/>LangGraph · guardrails · approvals]
  ORC -- A2A JSON-RPC --> AG[Concierge · Triage · Clinical Docs · Lab Results<br/>Pharmacy Safety · Billing & Insurance · Operations]
  AG -- MCP tools (user's token) --> SVC
  AG -- RAG --> SRCH[(AI Search 'kb'<br/>hybrid BM25+vector+semantic)]
  AG -- chat / embed --> FDY[Azure AI Foundry<br/>foundry-yashraj-codeguard]
  AG -. billing agent hosted in .-> FAS[Foundry Agent Service]
  SVC -- outbox → topics --> EG[(Event Grid namespace<br/>7 topics · 24 queue subscriptions · DLQ→blob)]
  EG --> SVC & AG
  SVC --> PG[(PostgreSQL Flexible<br/>one database per service)]
  SVC & AG & GW -- OTel --> AI[(App Insights + Log Analytics<br/>6 workbooks · 9 alerts)]
```

All of it runs in **one Azure Container Apps environment** (`cae-smarthosp-eurwmj`, Consumption profile, eastus2): 10 business services, 1 gateway and 8 agent apps, 19 apps in total. Only the gateway has external ingress; everything else is internal.

## 2. Key decisions and trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| **Database per service** (11 PostgreSQL databases on one B1ms flexible server, plus 3 agent databases) | Clear ownership; no shared tables; each service runs its own SQL migrations | One server is a shared failure point. Acceptable for dev cost; prod would split critical stores |
| **Transactional outbox + relay** | An event is published if and only if the business change commits | About 1 s extra publish latency |
| **Idempotent consumers** (`processed_events` keyed by event id + subscription) | Event Grid delivers at least once; redrives must be safe | One row per consumed event |
| **Retries with exponential backoff, DLQ after 5 deliveries** (Event Grid `maxDeliveryCount` 5, dead letter to blob, mirrored in `failed_work`) | Transient errors heal; poison events are parked and visible (RB-3) | DLQ redrive is manual by design |
| **Admission → discharge → invoice saga** (choreography): `PatientAdmitted` → bed charges + IPD encounter; `PatientDischarged` → bed released, final charges; `EncounterClosed` → consultation charges; cancel admission (recorded in error) = compensation: bed freed and `PatientDischarged{cancelled:true}` tells billing not to charge the stay | No central coordinator to fail | Harder to see the whole flow, so `q_saga_progress.kql` and correlation ids make it traceable |
| **Event Grid Namespaces instead of Service Bus** | `Microsoft.ServiceBus` is not registered in the assessment subscription and the user can't register providers. Event Grid namespace queues give the same semantics: pull delivery, lock/ack/release with delay, delivery count, dead-lettering | Lock-renew API differs; abstracted behind `shcommon.events` (`BUS_BACKEND=eventgrid`, `pgbus` locally) |
| **Self-built FastAPI gateway instead of APIM** | `Microsoft.ApiManagement` is not registered either. The gateway does JWT validation (RS256 via JWKS), role checks, per-user rate limits, body size limit, correlation id and telemetry, and serves the SPA | The equivalent APIM policy is kept as the target design in `infra/apim/policy.xml` |
| **One Foundry account for all AI** (`foundry-yashraj-codeguard`: `chat` = gpt-5-nano, `embed` = text-embedding-3-small, project `codeguardian`) | One place for quota, keys-free RBAC and cost; new model deployments are blocked on the subscription | 10K TPM shared, so agents degrade gracefully on 429 (RB-5) |
| **Managed identity everywhere, no keys** | 20 user-assigned identities, each with least-privilege roles (Event Grid sender/receiver per topic, OpenAI User, Search Reader, Blob, Log Analytics Reader, Azure AI User, AcrPull, Key Vault Secrets User). Secrets are Key Vault references | More role assignments to manage (all in Bicep) |
| **Synchronous calls only where needed** (booking checks slot, claim pre-check reads patient + EMR) with circuit breaker + retry + timeout | Users need an immediate answer there | Everything else is asynchronous via events |

## 3. Services and data

| Service | Owns (database) | Publishes | Consumes |
|---|---|---|---|
| identity | users, roles; RS256 signing key (Key Vault) | - | - |
| patient | demographics, contact, insurance; duplicate check | PatientRegistered | - |
| doctor-staff | departments, doctors, 30-min slots | - | appointment events (slot status) |
| appointment | appointments (partial unique index = one active booking per slot), waitlist | AppointmentBooked/Rescheduled/Cancelled, PatientCheckedIn | - |
| emr | encounters (versioned amendments), vitals, allergies, lab orders, prescriptions, summaries | LabOrdered, PrescriptionIssued, EncounterClosed | lab results, admissions |
| lab | orders, results with reference-range flags, critical alerts (5-min ack watchdog), explanations | LabResultReady, CriticalLabValueDetected | LabOrdered |
| pharmacy | drug master, stock, Rx queue, verification decisions | MedicationDispensed, StockBelowReorderLevel | PrescriptionIssued |
| billing | charges (idempotent by source+ref), invoices (PDF to blob), payments, claims | InvoiceGenerated | encounter, lab, dispense, admission, discharge |
| bed-ward | wards, beds, admissions (one bed ↔ one patient enforced by unique indexes) | PatientAdmitted/Transferred/Discharged | - |
| notification | templates, reminders (24h/2h), delivery with retries, alert inbox | - | appointment, lab, billing events |

The full event catalog is in `events/subscriptions.json` (7 topics, 24 subscriptions). Envelope: `event_id, event_type, event_version, occurred_at, producer, correlation_id, traceparent, patient_ref (HMAC), data`. Patient identity never appears in telemetry: only the keyed HMAC `patient_ref`.

## 4. Agents

| Agent | Autonomy | Tools (MCP, allow-listed) | Human gate | Safety |
|---|---|---|---|---|
| Orchestrator (LangGraph) | Router | A2A to agents | Interrupts for approval; resumes on decision | Input and output guardrails, red-flag escalation, role check, audit node |
| Patient Concierge | L3 for scheduling, only after explicit "yes" | search_slots, book/reschedule/cancel, list_my_appointments | Patient confirmation | Never books without confirmation; FAQ via RAG with citations; no medical advice |
| Triage | L1 advisory | create_triage_note | Nurse decides | Red flags handled by **rules, not the model**; emergency advice + nurse escalation |
| Clinical Documentation | L2 draft | get_patient_record, get_encounter, save_summary_draft | Doctor approves/edits | Every statement must cite a record source; ungrounded lines are dropped |
| Lab Results | L2 draft | get_result, get_reference_range, save_explanation_draft | Doctor releases | Event-driven on critical values: pages doctor in < 1 min |
| Pharmacy Safety | L1 advisory | get_allergies, check_interactions, check_stock | Pharmacist decides; a reason is required to override | Deterministic allergy/interaction/dose checks with KB sources; LLM only summarises |
| Billing & Insurance (**Foundry Agent Service**) | L2 | get_invoice, precheck_claim | Billing officer approves submission | Every number in an explanation must match the invoice, otherwise a template is used |
| Operations | L1 advisory | stats, occupancy, stock, KQL | Administrator | Each figure cites its query/API |

Memory: **short-term** = LangGraph Postgres checkpointer (thread per conversation or flow). **Long-term** = only non-clinical preferences (language, reminder channel), and only with consent; withdrawing consent deletes them.
**Discharge chain** (sequential): Clinical Docs draft → doctor approval → billing check → patient notification. **Operations brief** (parallel fan-out): stats ‖ occupancy ‖ stock ‖ KQL.

**AI resilience (no single-deployment dependency).** All model calls go through `agents/agentkit/llm.py`:
- **Provider chain:** `LLM_PROVIDERS` sets the order. `azure` is Azure OpenAI / Foundry (keyless); `openai` is any OpenAI-compatible endpoint, for example a free local Ollama. Switching provider is configuration only.
- **Failure handling:** a failing provider is skipped for `LLM_PROVIDER_COOLDOWN` seconds (circuit breaker; 10 s after a 429). If none answers, `LLM_UNAVAILABLE` is raised and each agent uses its deterministic path (rules, templates, extractive KB answers). Operators see provider health at `GET /api/v1/agents/ai-status[?probe=true]` (administrator/SRE) and in `sh.llm.errors{provider}` / `llm.provider_fallback` logs. End users see normal answers without status markers.
- **Retrieval:** AI Search (hybrid + semantic) when reachable, otherwise BM25 over the version-controlled `data/kb/knowledge_base.json`. The same passages and citations are used either way.
- **Backup:** `scripts/backup_ai_config.py` writes `agents/config/ai-backup.json`: live agent cards, the Foundry agent's instructions and tool schema, provider settings (names only), the index schema and all KB passages. Rebuild with `data/kb/index_kb.py` and `scripts/create_foundry_agent.py`.
- **Proven in practice:** on 2026-12-17 the subscription administrator deleted the Foundry account. Local agents kept working: booking, red flags, pharmacy checks and cited FAQ answers all continued.

**Evaluation results** (Azure, 450 cases, 11 sets, deterministic checks): **440 / 450 (97.8%)**. 8 sets are at 100%: clinical docs, lab results, pharmacy safety, billing, operations, prompt injection 30/30, privacy 20/20 and red flags 30/30. Concierge was 47/50, triage 44/50 and diagnosis 19/20; the causes and fixes are in [test-report.md](test-report.md#agent-evaluation-azure-all-sets).

## 5. Security and privacy
- **Self-registration** (`POST /api/v1/auth/register`, public, throttled to 10/min per IP) always creates a **patient** account. The request model forbids extra fields, so a `role` is rejected with 422. Identity creates the patient record through patient-service with a 60-second service token it signs itself, then stores a bcrypt hash. Passwords need ≥ 10 characters with letters and digits. Staff accounts are created only by an administrator (`POST /users`). Demo personas still exist for tests but are not shown on the sign-in page.
- RBAC with 10 roles plus `service`; patient scope enforced in every patient-data route and MCP tool (the agent forwards the user's token, so agents can never see more than their user).
- Every record access is audited (`audit_log` per service + `agent_audit`); an `access.denied` event feeds Dashboard 6.
- Telemetry carries no names, phones or emails (`mask_*`, `patient_ref`); `q_privacy_scan.kql` verifies this (0 hits).
- Secrets live only in Key Vault (RBAC mode); `.env` is git-ignored and `.env.example` has empty values.
- Guardrails: prompt-injection screening, diagnosis/prescription filter on patient-facing output, PII masking, tool allow-list per agent, token budget per day.

## 6. Observability
OpenTelemetry (azure-monitor-opentelemetry) in every app: traces across gateway → service → event → consumer → agent → tool (W3C `traceparent` travels inside events). Logs are structured JSON. Metrics are named `sh.*`: bookings, OPD wait, lab turnaround, critical acks, occupancy, stock, events published/consumed/dead-lettered, latency, agent runs, guardrail blocks, approvals, tokens, cost.
There are **6 workbooks**, generated from the same KQL pack that backs the in-app console, and **9 alerts** tied to SLOs and runbook sections. There is also a 3-region availability test and a USD 60 monthly budget.

## 7. Cost (dev, approximate)
PostgreSQL B1ms around $13/month; AI Search Basic around $75/month (the largest item; the free tier was already used); Container Apps at roughly 0.25 vCPU per app, all apps at min 1 replica (scale-to-zero agents caused cold-start 503s); Event Grid, Key Vault and Storage cost cents; Log Analytics has a 1 GB/day cap; LLM costs are pay-per-token (gpt-5-nano). `infra/scripts/teardown.sh --yes` removes everything.
