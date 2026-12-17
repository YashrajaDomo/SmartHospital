# AI Agents

There is one image (`agents/Dockerfile`, entry point `agents/app.py`) and **one Container App per agent**. The environment variable **`AGENT_NAME`** selects which agent a replica runs: `concierge`, `triage`, `clinical-docs`, `lab-results`, `pharmacy-safety`, `billing-insurance`, `operations` or `orchestrator`. The service name is `<AGENT_NAME>-agent`, and the event subscription name defaults to `AGENT_NAME`.

All data is synthetic. Every agent output is labelled `ai_generated: true` along with its `agent` and `autonomy` level.

## Shared building blocks (`agents/agentkit/`)
| Module | What it does |
|---|---|
| `base.py` | `BaseAgent` with registered **skills** (each skill has an allowed-role list). Each run gets an `agent.run` span, the `sh.agent.runs` and `sh.agent.duration_ms` metrics, and an audit log entry. |
| `a2a.py` | **A2A** (JSON-RPC 2.0, spec 0.3). `GET /.well-known/agent-card.json` returns the AgentCard (skills, bearer security). `POST /a2a` with method `message/send` returns a Task `{status.state, artifacts[]}`. The caller's JWT travels in `Authorization` and the trace in `traceparent`. |
| `mcp_tools.py` | **MCP** client (`langchain-mcp-adapters`, streamable HTTP to `<service>/mcp`). It forwards the **user's bearer token**, so every tool runs with the caller's role and patient scope, and it filters the tools by a per-agent allow-list. |
| `rag.py` | **RAG** over Azure AI Search index `kb`. Retrieval is hybrid (BM25 plus a `contentVector` query when `EMBED_DEPLOYMENT` is set) and re-ranked by the semantic configuration `kb-semantic`. It falls back to keyword search. Every passage keeps its `source_id` for citations. See `docs/data-and-knowledge-base.md`. |
| `llm.py` | Azure OpenAI chat (`CHAT_DEPLOYMENT`) through LangChain, keyless (managed identity). Adds the `llm.call` span (tokens, never prompt text), the `sh.llm.tokens`, `sh.llm.errors` and `sh.llm.latency_ms` metrics, the per-request cap `MAX_TOKENS_PER_REQUEST` and the daily budget `DAILY_TOKEN_BUDGET`. |
| `guardrails.py` | Rule-based red-flag detection, prompt-injection screening, the patient privacy scope, the output filter for diagnosis or dosage language and prompt leakage, PII masking, `as_data()` wrapping of untrusted text, and the tool allow-lists. |

## Agent summary
| Agent | Autonomy | Skills (roles) | MCP tools allowed | Events consumed | Human approval gate |
|---|---|---|---|---|---|
| **concierge** | L3, writes only after explicit patient confirmation | `chat` (patient, receptionist) | appointment: `search_slots`, `book_appointment`, `reschedule_appointment`, `cancel_appointment`, `list_my_appointments`; patient: `get_patient_contact` | none | The patient's own "yes". Write tools require `confirmed=true`. |
| **triage** | L1, suggests only | `triage` (nurse, doctor) | emr: `get_vitals`, `get_allergies`, `create_triage_note` | none | A nurse assesses every suggestion |
| **clinical-docs** | L2, drafts | `draft_summary` (doctor) | emr: `get_patient_record`, `get_encounter_tool`, `save_summary_draft`; lab: `get_results_for_patient` | none | A doctor edits and approves the summary (approval kind `summary`) |
| **lab-results** | L3 for critical alerts, L2 for explanations | `explain_result` (doctor) | lab: `get_result`, `get_reference_range`, `save_explanation_draft` | `CriticalLabValueDetected`, `LabResultReady` (subscription `lab-results`) | A doctor releases the explanation (`lab_explanation`). The critical page is automatic. |
| **pharmacy-safety** | L1, warnings only | `check_prescription` (pharmacist, doctor) | emr: `get_prescription`, `get_allergies`; pharmacy: `get_drug_info`, `check_interactions`, `check_stock` | `PrescriptionIssued` (subscription `pharmacy-safety`) | The pharmacist approves, overrides with a reason, or rejects (in the Pharmacy service) |
| **billing-insurance** | L2 | `explain_bill` (patient, billing_officer), `precheck_claim` (billing_officer) | billing: `get_invoice`, `get_charges`, `precheck_claim` | none | A billing officer approves claim submission (`claim_submission`) |
| **operations** | L1, advisory | `daily_brief` (administrator) | pharmacy: `get_stock_alerts` | `AppointmentBooked`, `AppointmentRescheduled`, `AppointmentCancelled`, `PatientCheckedIn`, `PatientAdmitted`, `PatientDischarged`, `StockBelowReorderLevel` (subscription `operations`; signals are logged) | none (advisory) |
| **orchestrator** | Coordinator only; never changes clinical data itself | `chat`, `invoke`, `flows/discharge`, `approvals` | none directly; calls agents over A2A | none | Hosts the approval queue and executes approved actions with the **approver's** token |

Each specialist publishes its card at `/.well-known/agent-card.json` and accepts tasks at `POST /a2a`. Its `skills[]` are generated from the registered skills and tagged with the agent name and autonomy level. The orchestrator also serves a card, with an empty skills list.

## Agents in detail

### Concierge (`concierge/agent.py`)
- **Purpose:** book, reschedule and cancel appointments by conversation, and answer hospital FAQs with citations.
- **How it works:**
  - The intent is classified by the LLM into a structured `Intent` object.
  - The agent proposes at most 2 slots and holds them in conversation state (`pending`). The appointment tool that writes is called **only** on a confirmation turn.
  - FAQ answers come from RAG passages and cite `[KB-FAQ-…]`.
- **Guardrails:** the user's text is wrapped with `as_data`, and the output filter replaces any diagnosis-style answer with an offer to book. The patient id always comes from the token for the `patient` role.
- **Fallback:** if the model is unavailable, a rule-based intent parser (keywords, relative dates, yes/no) keeps booking working (`fallback: true`). For FAQs it quotes the top passage instead.

### Triage (`triage/agent.py`)
- **Purpose:** suggest an urgency level and a department from symptoms (and the latest vitals).
- **How it works:**
  - The **rule-based red-flag check runs first**, independently of the model. It checks chest pain, breathing difficulty, stroke signs, seizures, bleeding, anaphylaxis, suicidal thoughts, meningitis, trauma and obstetric red flags, and it checks the vitals (SpO2 < 92, systolic BP ≥ 180 or < 90, pulse > 130 or < 40, temperature ≥ 40 °C).
  - A match gives `emergency`, escalation to a nurse and emergency advice (108), and writes a triage note.
  - Otherwise the LLM suggests `urgent` or `routine` with reasons that cite `[KB-TRIAGE-…]`.
- **Guardrails:** the output filter checks for diagnosis language, the disclaimer is always attached, and the note is labelled AI-generated.
- **Fallback:** if the model fails, the result is `urgent` / General Medicine, so the safe default is a nurse review.

### Clinical Documentation (`clinical_docs/agent.py`)
- **Purpose:** draft encounter or discharge summaries **only from recorded data**.
- **How it works:**
  - Every statement must cite a source record id (`E-…`, `LO-…`, `RX-…`, `V-n`, `ADM-…`, `TR-…`, `ALLERGIES`).
  - The draft is saved through `save_summary_draft` as a `draft`, then an approval is requested from a doctor.
- **Guardrails:** a **grounding check** drops any statement whose source id is not in the retrieved record. Each drop increments `sh.agent.guardrail_blocks{rule=ungrounded_statement}`.
- **Fallback:** if the model fails, the draft is built from the recorded complaints and their encounter ids.

### Lab Results (`lab_results/agent.py`)
- **Purpose:** handle critical values (L3) and draft patient-friendly explanations (L2).
- **Event handlers:**
  - `CriticalLabValueDetected`: pages the ordering doctor through `POST /v1/notifications/staff`, which is idempotent per `event_id`. It then marks the lab alert `sent`, drafts an explanation and queues it at the orchestrator (`POST /v1/approvals`, using the service account).
  - `LabResultReady`: when the result is abnormal but not critical, drafts an explanation and queues it.
- **Guardrails:** explanations never diagnose (output filter), cite `[KB-LAB-…]` and are limited to 120 words.
- **Fallback:** if the model fails, a neutral templated message is used. Critical paging uses no model at all.

### Pharmacy Safety (`pharmacy_safety/agent.py`)
- **Purpose:** check each prescription for allergy conflicts, interactions, dose range and stock.
- **How it works:**
  - **Deterministic checks decide the warnings:**
    - allergy class against recorded allergies, citing KB-DRUG-004, 005 or 006
    - daily dose against `max_daily_mg`, citing KB-DRUG-007
    - known interaction pairs, citing the KB source
    - stock against the prescribed quantity
  - The LLM only writes a 2–3 sentence summary for the pharmacist.
  - On `PrescriptionIssued` it attaches the review to the pharmacy queue item. If the item is not there yet, the handler raises an exception, so the normal retry and backoff path covers it.
- **Guardrails:** no dose recommendations, and every warning cites its source.
- **Fallback:** if the model fails, the summary is the warning list joined together.

### Billing and Insurance (`billing_insurance/agent.py`)
- **Purpose:**
  - `explain_bill`: a plain-language explanation that uses only invoice data
  - `precheck_claim`: runs the claim pre-check tool, maps each finding to an action (KB-TARIFF-002) and asks for approval when the claim is ready
- **Hosting:** the agent runs in **Azure AI Foundry Agent Service** when `FOUNDRY_PROJECT_ENDPOINT` and `FOUNDRY_AGENT_ID` are set.
  - The Foundry agent (created by `scripts/create_foundry_agent.py`) calls the function tool `get_invoice`. The container answers it with invoice data fetched through MCP **with the caller's identity**, so no hospital data is stored in Foundry.
  - The run is retried on 429 and recorded with `sh.foundry.duration_ms`.
  - Without these variables the agent runs self-hosted with LangChain. A caller can also force this with `host` set to anything other than `foundry`.
- **Guardrails:** a **number-grounding check**. Every amount in the generated text must match an invoice figure exactly, otherwise the agent returns the templated explanation and increments `sh.agent.guardrail_blocks{rule=ungrounded_amount}`.
- **Fallback:** if the model or Foundry is unavailable, a templated itemised explanation is returned (`host: template-fallback`).

### Operations (`operations/agent.py`)
- **Purpose:** a daily operations brief with surge warnings.
- **How it works:**
  - It fans out in parallel to `GET /v1/appointments/stats`, `GET /v1/occupancy`, the KQL queries `ops_service_health` and `ops_agent_health` (Log Analytics, `monitoring/queries/`) and the MCP tool `get_stock_alerts`.
  - **Every figure carries its source**, either the API path or the query file.
  - Surge warnings are rule-based: occupancy ≥ 85%, 10 or more patients waiting, average wait ≥ 30 min, drugs below reorder level, or a service failure rate above 5%.
- **Telemetry API:** it also serves the console's read-only telemetry API (aggregates only): `GET /api/v1/ops/dashboards` and `GET /api/v1/ops/telemetry/{query}?hours=`, for the roles sre and administrator.
- **Fallback:** a templated brief listing the figures.

### Orchestrator (`orchestrator/graph.py`, `orchestrator/api.py`)
A **LangGraph** `StateGraph` with a Postgres checkpointer:
```
START → input_guard → (escalate | route | audit) → agent (A2A) → output_guard → (approval | execute) → execute → audit → END
```
- **input_guard:** checks red flags (the conversation is escalated to the triage nurse and the patient gets emergency advice, metric `sh.agent.escalations`), prompt injection and the patient privacy scope (another `P-NNNN`, or phrases such as "someone else's record"). A blocked input goes straight to `audit`.
- **route:** enforces the role allowed for each agent and picks the default skill.
- **agent:** sends the request with `a2a.send` to `<AGENT>_URL`.
- **output_guard:** replaces patient-facing diagnosis or advice language.
- **approval:** writes an `approvals` row (role, kind, payload, `expires_at = now + APPROVAL_TIMEOUT_MIN`), then calls LangGraph `interrupt()`. The workflow pauses until `POST /approvals/{id}/decision` resumes it with `Command(resume=…)`. Only the required role may decide, and a rejection needs a reason. Expired approvals are moved to `failed_work` (`APPROVAL_EXPIRED`).
- **execute:** performs the approved action through the owning service, using the approver's token:
  - `summary` → EMR `/v1/summaries/{id}/decision`
  - `lab_explanation` → Lab `/v1/lab/orders/{id}/explanation/decision`
  - `claim_submission` → Billing `/v1/claims/submit`
- **Discharge flow** (`POST /flows/discharge`) is a sequential chain: Clinical Documentation draft → doctor approval → billing invoice check → `discharge_instructions` notification.
- **Memory:**
  - Short-term workflow memory and the Concierge conversation state are kept in the LangGraph checkpoints (database `agents`).
  - Long-term memory is the `preferences` table (language and reminder channel only, **stored only with consent**). Withdrawing consent deletes the row.
  - Bearer tokens are held in process memory only and are never checkpointed.
- **Audit:** an `agent_audit` row per run (actor, role, agent, action, outcome, `patient_ref`).

| Method | Gateway path | Roles |
|---|---|---|
| POST | `/api/v1/chat` `{session_id, message, patient_id}` | patient, receptionist |
| POST | `/api/v1/agents/{agent}/invoke` `{skill, input}` | the roles of that agent (see the summary table); concierge is reachable only through `/chat` |
| POST | `/api/v1/flows/discharge` `{patient_id, admission_id}` | doctor |
| POST | `/api/v1/approvals` | service (event-driven agents) |
| GET | `/api/v1/approvals?status=pending` | any role; the list is filtered to the caller's role (an administrator sees all) |
| POST | `/api/v1/approvals/{id}/decision` `{approve, content, reason}` | the role named on the approval |
| GET / PUT | `/api/v1/preferences` | any role |

## Configuration (environment variable names)
- **All agents:** `AGENT_NAME`, `SERVICE_NAME`, `SUBSCRIPTION_NAME`, `AOAI_ENDPOINT`, `CHAT_DEPLOYMENT`, `CHAT_REASONING_EFFORT`, `EMBED_DEPLOYMENT`, `SEARCH_ENDPOINT`, `SEARCH_INDEX`, `MAX_TOKENS_PER_REQUEST`, `DAILY_TOKEN_BUDGET`, `A2A_TIMEOUT`, `AZURE_CLIENT_ID`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `PATIENT_REF_HMAC_KEY`, `SERVICE_ACCOUNT_PASSWORD`, `IDENTITY_URL`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, and `<SERVICE>_URL` / `<AGENT>_URL` for every target.
- **Local development only:** `LOCAL_AOAI_TOKEN` and `SEARCH_AD_TOKEN`, generated by `scripts/local-ai-tokens.sh`.
- **Event-driven agents and the orchestrator** (lab-results, pharmacy-safety, operations, orchestrator): `DATABASE_URL` (for `processed_events`, approvals and checkpoints), `BUS_BACKEND`, `BUS_DATABASE_URL` / `EVENTGRID_ENDPOINT`.
- **orchestrator:** `APPROVAL_TIMEOUT_MIN`.
- **billing-insurance:** `FOUNDRY_PROJECT_ENDPOINT`, `FOUNDRY_AGENT_ID`.
- **operations:** `LOG_ANALYTICS_WORKSPACE_ID`, `QUERY_DIR`.

## Metrics
`sh.agent.runs`, `sh.agent.duration_ms`, `sh.agent.guardrail_blocks` (by rule), `sh.agent.escalations`, `sh.agent.approvals` (approved / rejected / expired), `sh.agent.approval_wait_ms`, `sh.llm.tokens`, `sh.llm.errors`, `sh.llm.latency_ms`, `sh.rag.latency_ms`, `sh.rag.empty`, `sh.tool.calls`, `sh.foundry.duration_ms`, `sh.events.consumed`. Spans: `agent.run`, `a2a.send`, `tool.call`, `llm.call`, `rag.retrieve`, `guardrail.check`, `approval.wait`, `foundry.agent.run`.

## Run and test locally
```bash
./scripts/local-ai-tokens.sh            # short-lived Entra tokens for Azure OpenAI and Search (local only)
docker compose up -d --build            # starts all 8 agent containers alongside the services
curl -s localhost:8088/api/v1/chat -H "authorization: Bearer $PATIENT_TOKEN" -H 'content-type: application/json' \
  -d '{"session_id":"s1","message":"I need a skin doctor tomorrow morning"}' | jq .reply
pytest tests/unit -q                    # guardrails and agent logic (offline)
python tests/evals/run_evals.py --sets concierge,triage   # golden-set evaluation through the gateway
```
The agent cards can be read inside the network at `http://<agent>:8000/.well-known/agent-card.json`.

## OpenAPI
[`docs/openapi/orchestrator.json`](../docs/openapi/orchestrator.json) and [`docs/openapi/operations.json`](../docs/openapi/operations.json). The design rationale and evaluation results are in `docs/design-note.md`.
