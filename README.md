# CityCare Smart Hospital Platform

**Beulix Solutions · Milestone 3 case study.** CityCare is a fictional hospital and **all data is synthetic**.

The platform has 10 microservices, an API gateway with a role-based web app, and 7 AI agents plus a LangGraph orchestrator. Services talk through events (outbox, idempotent consumers, dead-lettering, saga). Everything runs on Azure Container Apps, with full OpenTelemetry observability, 6 dashboards, SLO alerts, a runbook and an incident drill.

| | |
|---|---|
| **Run it** | Locally: **http://localhost:8088** (`docker compose up -d`). Create a patient account on the sign-in page, or use the internal test accounts in [Accounts](#accounts). The Azure deployment (gateway `sh-gateway…eastus2.azurecontainerapps.io`) ran until 2026-12-17 15:03 UTC, when the subscription administrator bulk-deleted resource group `Sample`, see [Azure status](#azure-status). |
| **Cloud** | Azure, resource group `Sample`: Container Apps (19 apps), ACR, PostgreSQL Flexible, Event Grid Namespaces, Key Vault, Storage, AI Search, App Insights + Log Analytics, Azure AI Foundry |
| **AI** | Provider chain (`LLM_PROVIDERS`): Azure AI Foundry first, any OpenAI-compatible endpoint as backup, deterministic fallbacks last; RAG falls back to the local KB. On Azure: one Foundry account, `foundry-yashraj-codeguard`: `chat` = gpt-5-nano, `embed` = text-embedding-3-small; project `codeguardian` hosts the Billing agent in **Foundry Agent Service** |
| **Results** | E2E **15/15** on Azure (v8) and locally · unit + contract **253/253** · security **45/45** · UI **237/237** · 5/5 drills detected · [test report](docs/test-report.md) · [evidence index](docs/evidence/README.md) |
| **UI** | Role-based workspace for 9 roles with a navy/teal theme, a **Services Hub** (`/services`) showing every microservice and what your role can open, role dashboards, and a floating **AI assistant** (Concierge for patients/reception, role Copilot for staff) |

## Contents
- [Architecture](#architecture) · [Repository layout](#repository-layout) · [Ownership](#service-ownership)
- [Run locally](#run-locally) · [Deploy to Azure](#deploy-to-azure) · [Azure status](#azure-status) · [CI/CD](#cicd)
- [Demo script (10-15 min, five scenarios, screenshots)](docs/demo.md) · [Workflow diagrams](docs/workflows.md) · [Deployment guide](docs/deployment-guide.md)
- [Design note: architecture, events, agents, security](docs/design-note.md)
- [Event catalogue + JSON schemas](docs/event-catalogue.md) · [OpenAPI](docs/openapi/) · [Synthetic data and knowledge base](docs/data-and-knowledge-base.md)
- [Monitoring pack](#monitoring-pack) · [Runbook](monitoring/runbook.md) · [Error catalogue](monitoring/error_catalogue.md) · [Incident drill and post-incident review](docs/incident-drill-report.md)
- [Test report](docs/test-report.md)

## Architecture
```mermaid
flowchart LR
  U[Browser: patient & 8 staff roles] --> GW[sh-gateway<br/>JWT · RBAC · rate limit · SPA]
  GW --> S[10 services<br/>DB per service]
  GW --> O[orchestrator<br/>LangGraph + approvals]
  O -- A2A --> A[7 agents]
  A -- MCP --> S
  A --> F[Foundry chat/embed<br/>+ Agent Service]
  A --> R[(AI Search kb)]
  S -- outbox --> E[(Event Grid<br/>7 topics · DLQ)] --> S & A
  S & A & GW -. OTel .-> M[(App Insights / Log Analytics<br/>6 workbooks · 9 alerts)]
```
Full rationale and trade-offs are in [docs/design-note.md](docs/design-note.md). Two substitutions were forced by the subscription, where the providers are not registered and can't be: **Event Grid Namespaces replaces Service Bus** (same queue semantics: lock, release with delay, delivery count, DLQ), and a **self-built gateway replaces APIM**, with the equivalent policy kept in [infra/apim/policy.xml](infra/apim/policy.xml).

## Repository layout
Follows Appendix A:
```
README.md  docker-compose.yml  .env.example
infra/        bicep/ (foundation, apps, monitoring, modules/app) · scripts/ (deploy-*, teardown) · apim/ (reference policy) · local/
common/       shcommon: config, logging, telemetry, auth, db+outbox, events, http (retry + circuit breaker), audit, privacy, mcp, synthetic
services/     identity patient doctor_staff appointment emr lab pharmacy billing bed_ward notification
              (each: app/, tests/, migrations/, Dockerfile, README.md, openapi.json)
gateway/      API gateway + web app hosting
events/       subscriptions.json (topics, subscriptions) · schemas/ (JSON Schema per event)
agents/       orchestrator concierge triage clinical_docs lab_results pharmacy_safety billing_insurance operations
              agentkit/ (guardrails.py, mcp_tools.py = MCP client, rag.py, a2a.py, llm.py, base.py) · app.py · Dockerfile
monitoring/   queries/ (KQL pack) · workbooks/ (6) · alerts/ (alert rules) · runbook.md · error_catalogue.md
data/         kb/ (knowledge-base sources + indexer) · synthetic data in common/shcommon/synthetic.py
tests/        unit/ contract/ e2e/ security/ load/ evals/ (agent evaluation sets)
web/          React 19 + Tailwind 4 + framer-motion UI · screenshots.mjs
docs/         design note, event catalogue, openapi/, demo, drill report, test report, screenshots/, evidence/
.github/workflows/  ci.yml · deploy.yml
```
Appendix A lists `agents/guardrails`, `mcp_servers`, `rag` and `evaluation` as folders. Here they are modules in `agents/agentkit/` (guardrails, RAG, MCP client); the MCP *servers* live inside each owning service at `/mcp`, and the evaluation sets are in `tests/evals/`.

## Service ownership
| Service | Database | Owns | Key events | README |
|---|---|---|---|---|
| identity | identity | users, roles, JWT (RS256 + JWKS) | - | [link](services/identity/README.md) |
| patient | patient | demographics, insurance | PatientRegistered | [link](services/patient/README.md) |
| doctor-staff | doctor_staff | departments, doctors, slots | consumes appointment events | [link](services/doctor_staff/README.md) |
| appointment | appointment | bookings, waitlist | AppointmentBooked/Rescheduled/Cancelled, PatientCheckedIn | [link](services/appointment/README.md) |
| emr | emr | encounters, vitals, allergies, orders, prescriptions, summaries | LabOrdered, PrescriptionIssued, EncounterClosed | [link](services/emr/README.md) |
| lab | lab | orders, results, critical alerts, explanations | LabResultReady, CriticalLabValueDetected | [link](services/lab/README.md) |
| pharmacy | pharmacy | drugs, stock, Rx queue | MedicationDispensed, StockBelowReorderLevel | [link](services/pharmacy/README.md) |
| billing | billing | charges, invoices (PDF), payments, claims | InvoiceGenerated | [link](services/billing/README.md) |
| bed-ward | bed_ward | wards, beds, admissions | PatientAdmitted/Transferred/Discharged | [link](services/bed_ward/README.md) |
| notification | notification | templates, deliveries, reminders, alert inbox | consumes many | [link](services/notification/README.md) |
| agents | agents, agent_* | approvals, checkpoints, preferences, agent audit | consume lab/pharmacy/ops events | [link](agents/README.md) |

## Accounts
**Public sign-up** (`/register`) creates **patient** accounts only. Staff accounts are created by an administrator. The internal test accounts below are not shown on the sign-in page:

`patient1` (P-1001), `patient2`, `reception1`, `doctor1` (D-101), `doctor2`, `nurse1`, `labtech1`, `pharmacist1`, `billing1`, `admin1`, `sre1`. One shared demo password comes from `DEMO_USER_PASSWORD`: locally from `.env`, in Azure from Key Vault. It is never committed.

## Run locally
Prerequisites: Docker, Python 3.12+, Node 22, and the Azure CLI (only for the AI features).
```bash
./scripts/local-env.sh            # creates .env with random local secrets (git-ignored)
./scripts/local-ai-tokens.sh      # optional: AI endpoints + short-lived Entra tokens for the agents
docker compose up -d --build      # postgres, otel-collector, 10 services, 8 agents, gateway
open http://localhost:8088        # UI + API (/api/v1/...)
set -a; . ./.env; set +a; python tests/e2e/scenarios.py --agents   # 15 end-to-end scenarios
```
Locally the message bus is a PostgreSQL-backed queue (`BUS_BACKEND=pgbus`) with the same semantics as Event Grid (lock, retry with backoff, dead letter).

## Deploy to Azure
Everything is scripted and repeatable (Bicep + CLI). Secrets are generated into Key Vault and never printed.
```bash
RG=Sample infra/scripts/deploy-foundation.sh      # LAW, App Insights, ACR, CAE, PG + DBs, Event Grid, KV, Storage, Search, identities + roles
scripts/azure-secrets.sh                          # JWT key, demo/service passwords, HMAC key, webhook token -> Key Vault
python data/kb/index_kb.py                        # knowledge base -> AI Search (hybrid vectors)
python scripts/create_foundry_agent.py            # Billing agent in Foundry Agent Service (prints agent id)
docker compose build && scripts/push-images.sh v8 # images -> ACR
infra/scripts/deploy-apps.sh v8 <foundry-agent-id> # 19 Container Apps (managed identity, KV secret refs, probes, scale rules)
infra/scripts/deploy-monitoring.sh                # 6 workbooks, 8 log alerts + availability alert, action group, web test, budget
infra/scripts/teardown.sh --yes                   # remove everything (cost stop)
```
Scaling: every app keeps 1 warm replica (agents were scale-to-zero until a cold-start 503 broke A2A calls in the e2e) and scales on HTTP concurrency up to 2 (gateway 3). Each app has liveness, readiness (`/ready` checks the DB) and startup probes. Rollback = redeploy the previous image tag (timed evidence: `docs/evidence/deploy/rollback.json`). Details: [docs/deployment-guide.md](docs/deployment-guide.md).

## CI/CD
- `.github/workflows/ci.yml`: ruff, unit + contract tests (JUnit artifact), web build, Docker build of all 12 images, Trivy + pip-audit reports.
- `.github/workflows/deploy.yml`: OIDC login, build and push to ACR (tag = commit SHA), `infra/scripts/deploy-apps.sh` (same script as manual deploys), wait for `/ready`, then an e2e smoke test against the deployed gateway. No secrets are stored in the workflow.

## Monitoring pack
| Item | Where |
|---|---|
| Instrumentation | `common/shcommon/telemetry.py`: OTel traces (gateway → service → event → consumer → agent → tool; `traceparent` carried inside events), `sh.*` metrics, JSON logs with `correlation_id` |
| Query pack | [monitoring/queries](monitoring/queries) (38 KQL files) |
| Six dashboards | [monitoring/workbooks](monitoring/workbooks) → Azure Workbooks *Smart Hospital 1-6*, and the same queries live in the SRE console (live-data screenshots: [docs/screenshots/azure-live](docs/screenshots/azure-live)) |
| Alerts and SLOs | [monitoring/alerts/alert-rules.json](monitoring/alerts/alert-rules.json) + availability test, all mapped to runbook sections |
| Runbook / errors | [monitoring/runbook.md](monitoring/runbook.md) · [monitoring/error_catalogue.md](monitoring/error_catalogue.md) |
| Drill | [docs/incident-drill-report.md](docs/incident-drill-report.md): 5 scenarios on Azure, time to detect 3.3-10.7 min, post-incident review |
| Live evidence | `scripts/observability_evidence.py` → [docs/evidence/observability](docs/evidence/observability): privacy scan 0 hits, an 8-service trace, 33+ custom metrics, 30/31 dashboard queries with data |

## Azure status
Everything in `docs/evidence/` was produced on the live Azure deployment (platform v4…v10, 19 Container Apps) before **2026-12-17 15:03 UTC**: e2e 15/15, 450 agent evaluations, 5 incident drills, timed rollback and live Log Analytics queries. At 15:03 the subscription administrator bulk-deleted resource group `Sample`. That removed this project's ACR, PostgreSQL, Log Analytics and container apps, the shared Foundry account, and many other users' resources (see the Azure activity log). It was not caused by this project.

To redeploy, follow [docs/deployment-guide.md](docs/deployment-guide.md) (about 25 min, all scripted) and recreate the AI layer from `agents/config/ai-backup.json`. Until then the platform runs fully locally. AI features use the provider chain and the local knowledge base; set `OPENAI_BASE_URL` to any OpenAI-compatible model to restore generative answers.

**Local backup for every Azure part.** Each one fails over on its own, so the app keeps working if any Azure service stops:

| Azure part | Local backup | How it switches |
|---|---|---|
| Foundry / Azure OpenAI chat | `openai` provider (e.g. `docker compose --profile local-ai up -d ollama`), then deterministic rules (`fallback: true`) | provider chain + circuit breaker (`LLM_PROVIDER_COOLDOWN`) |
| Foundry Agent Service (billing) | self-hosted LangChain, then template | per request |
| Embeddings | keyword-only retrieval | circuit breaker |
| AI Search | BM25 over `data/kb/knowledge_base.json`, still cited | circuit breaker (`RAG_COOLDOWN`) |
| Event Grid | PostgreSQL bus (`pgbus`); consumers read both | automatic when `BUS_DATABASE_URL` is set (`BUS_FAILOVER_COOLDOWN`) |
| App Insights | OTLP to the compose `otel-collector`, JSON logs on stdout | when the connection string is empty or fails |
| Log Analytics (ops brief, SRE console) | live `/ready` probes for service/agent health | when the workspace is unset or fails |
| Blob storage (invoice PDFs) | PDF kept in the billing database | per upload |
| Key Vault | `.env` (`scripts/local-env.sh`) | compose |
| PostgreSQL Flexible backups | `scripts/backup-local.sh` (pg_dumpall to `backups/`, 14 kept) | run manually or from a scheduler |

AI and retrieval health: `GET /api/v1/agents/ai-status` (orchestrator, `?probe=true` for a live check).

## Security notes
- No secrets in the repo: `.env` is git-ignored, `.env.example` has names only, and Azure uses Key Vault references read through user-assigned managed identities.
- Keyless access to Azure OpenAI, Search, Event Grid, Storage and Log Analytics (Entra ID roles).
- Gateway sends HSTS, CSP, X-Frame-Options DENY, nosniff, Referrer-Policy and Permissions-Policy; the login throttle keys on the platform-appended client IP.
- RBAC for 10 roles plus patient scope; every record access is audited. Telemetry carries no patient names, phones or emails (HMAC `patient_ref`).
- AI guardrails: red-flag rules, injection screening, no diagnosis to patients, PII masking, tool allow-lists, human approval for all clinical and financial actions.
