# Clinical Records (EMR) Service

`emr-service` · compose service `emr` · database `emr` · subscription `emr` · source `app/main.py`

## Responsibility and bounded context
Owns the clinical record:
- encounters (OPD and IPD) with amendment history
- vitals and allergies
- lab orders and prescriptions (as clinical orders)
- AI triage notes
- encounter and discharge **summaries**, which the Clinical Documentation agent drafts and a doctor must approve

It keeps read-only mirrors of admissions and of lab and dispensing status, built from events. Every read or write of restricted data is audited.

## Owned data
| Table | Purpose |
|---|---|
| `encounters` | id `E-XXXXXX`, patient, appointment or admission, doctor, department, kind (opd/ipd), status (open/closed), complaints, diagnosis, `diagnosis_code` (ICD-10), plan, `version`, author |
| `encounter_history` | Snapshot of the previous version for every amendment |
| `vitals` | Blood pressure, pulse, temperature, SpO2, respiratory rate |
| `allergies` | patient, allergen class, severity. Seeded for P-1001, P-1002, P-1004 and P-1007. |
| `lab_orders` | id `LO-…`, tests, status, `abnormal` / `critical` flags (updated from `LabResultReady`) |
| `prescriptions` | id `RX-…`, items (drug, dose, frequency, days, quantity), status issued/dispensed |
| `triage_notes` | urgency, department, reasons, red flags, `ai_generated` |
| `summaries` | kind (encounter/discharge), status (draft/approved/rejected), content, sources, approver |
| `admissions` | Mirror of bed-ward admissions |
| shared platform tables | `outbox`, `processed_events`, `audit_log`, `failed_work`, `schema_migrations` |

## REST API (via gateway `/api/v1`)
| Method | Path | Roles | Notes |
|---|---|---|---|
| POST | `/encounters` | doctor | Open an encounter |
| GET | `/encounters?patient_id=&status=&appointment_id=` | doctor, nurse | Audited |
| GET | `/encounters/{id}` | doctor, nurse, service | Includes vitals, orders, prescriptions, allergies and history |
| PUT | `/encounters/{id}` | doctor | Amend (row lock). Keeps a history snapshot and increments `version`. Returns 422 if the encounter is closed. |
| POST | `/encounters/{id}/vitals` | doctor, nurse | Range-validated |
| POST | `/encounters/{id}/orders` | doctor | `{tests:[codes]}`. Publishes `LabOrdered`. |
| POST | `/encounters/{id}/close` | doctor | Sets the diagnosis and code. Publishes `EncounterClosed`. |
| POST | `/prescriptions` | doctor | `{encounter_id, items[]}`. Publishes `PrescriptionIssued`. |
| GET | `/prescriptions/{id}` | doctor, pharmacist, nurse, service | |
| GET | `/records/{patient_id}` | doctor, nurse, service | Full clinical record |
| GET | `/records/{patient_id}/allergies` | patient (own), doctor, nurse, pharmacist, service | |
| POST | `/records/{patient_id}/allergies` | doctor, nurse | |
| GET | `/records/{patient_id}/summary` | patient (own), doctor, nurse | Patient view: approved summaries only |
| POST | `/summaries` | doctor, service | Save a draft |
| GET | `/summaries?patient_id=&status=` | doctor | |
| POST | `/summaries/{id}/decision` | doctor | `{content, approve}`. Allowed only while the summary is a `draft`. |

## MCP tools (`/mcp`)
| Tool | Roles |
|---|---|
| `get_patient_record(patient_id)` | doctor, nurse |
| `get_encounter_tool(encounter_id)` | doctor, nurse |
| `get_vitals(patient_id)` (latest 3) | doctor, nurse |
| `get_allergies(patient_id)` | doctor, nurse, pharmacist, service |
| `get_prescription(prescription_id)` | doctor, pharmacist, service |
| `create_triage_note(patient_id, urgency, department, reasons, red_flags, encounter_id)` | nurse, doctor |
| `save_summary_draft(patient_id, kind, content, sources, encounter_id, admission_id)` | doctor |

## Events
- **Publishes** on `emr-events`:
  - [`LabOrdered`](../../events/schemas/LabOrdered.schema.json)
  - [`PrescriptionIssued`](../../events/schemas/PrescriptionIssued.schema.json)
  - [`EncounterClosed`](../../events/schemas/EncounterClosed.schema.json)
- **Consumes** (subscription `emr`):
  - `PatientCheckedIn`: opens an OPD encounter, once per appointment
  - `LabResultReady`: sets the order to resulted and records the abnormal / critical flags
  - `MedicationDispensed`: sets the prescription to dispensed
  - `PatientAdmitted`: creates the admission mirror and an IPD encounter
  - `PatientDischarged`: sets `discharged_at` on the mirror
  - `PatientRegistered`: no-op

## Business rules and concurrency
- Amending or closing an encounter takes a row lock. Closed encounters are immutable, and every amendment keeps a versioned snapshot.
- AI output never enters the record directly:
  - Summaries are stored as `draft` with `ai_generated=true` and only become visible to patients after a doctor approves them.
  - Triage notes are labelled AI-generated.
- Unknown test codes or drug ids are rejected with 422. Prescription quantity is `frequency × days` for unit-dosed drugs.
- Event payloads carry ids only. Complaints and diagnosis text never leave the service in events.

## Configuration (environment variable names)
Shared: `SERVICE_NAME`, `DATABASE_URL`, `BUS_BACKEND`, `BUS_DATABASE_URL` / `EVENTGRID_ENDPOINT`, `SUBSCRIPTION_NAME`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `PATIENT_REF_HMAC_KEY`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, `ENVIRONMENT`, `DB_POOL_SIZE`. This service needs no others.

## Metrics
`sh.prescriptions.issued`, `sh.events.published`, `sh.events.consumed`, `sh.events.latency_ms`, `sh.events.dead_lettered`, `sh.tool.calls`, `sh.tool.duration_ms`, `sh.auth.failures`.

## Run and test locally
```bash
docker compose up -d --build emr lab pharmacy billing identity gateway
curl -s localhost:8088/api/v1/records/P-1001 -H "authorization: Bearer $DOCTOR_TOKEN" | jq .allergies
pytest tests/contract -q
```

## OpenAPI
[`docs/openapi/emr.json`](../../docs/openapi/emr.json)
