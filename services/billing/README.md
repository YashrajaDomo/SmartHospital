# Billing and Insurance Service

`billing-service` · compose service `billing` · database `billing` · subscription `billing` · source `app/main.py`

## Responsibility and bounded context
Owns the money side of care:
- **charges**, collected from clinical events (consultation, IPD rounds, lab, medicines, bed stay)
- itemised **invoices**, with a PDF stored in the database and in Blob Storage
- payments
- insurance **claim pre-check** and submission to a mock insurer, MockCare

It never calls clinical services to create charges: it relies only on events. For the claim pre-check it reads patient contact data and the EMR record with its service account.

## Owned data
| Table | Purpose |
|---|---|
| `charges` | patient, source (consultation / ipd / lab / pharmacy / bed), `ref`, description, amount, `meta` (for example `diagnosis_code`), `invoice_id` (empty while unbilled) |
| `invoices` | id `INV-…`, type (opd/ipd), items, subtotal, tax, total, paid, status (issued / paid / claimed), `pdf` (bytes), `pdf_blob` |
| `payments` | id `PAY-…`, invoice, amount, method (card / cash / upi / insurance) |
| `claims` | id `CLM-…`, invoice, findings, status (prechecked / accepted / rejected), `insurer_ref` |
| `admission_stays` | admission id, ward, `daily_rate` (from `PatientAdmitted`) |
| shared platform tables | `outbox`, `processed_events`, `audit_log`, `failed_work`, `schema_migrations` |

## REST API (via gateway `/api/v1`)
| Method | Path | Roles | Notes |
|---|---|---|---|
| GET | `/charges?patient_id=` | billing_officer, administrator, patient (own) | |
| POST | `/invoices` | billing_officer | `{patient_id, type}`: bills every unbilled charge. Returns 422 if there are none. |
| GET | `/invoices?patient_id=` | billing_officer, administrator, patient (forced to own) | |
| GET | `/invoices/{id}` | billing_officer, administrator, patient (own), service | Audited |
| GET | `/invoices/{id}/pdf` | billing_officer, patient (own) | `application/pdf` |
| POST | `/payments` | billing_officer | `{invoice_id, amount, method}` (row lock). Returns 422 if the payment exceeds the balance. |
| POST | `/claims/precheck` | billing_officer, service | Returns findings, `ready` and the KB rules source |
| POST | `/claims/submit` | billing_officer | Mock insurer: rejected if any blocker remains, otherwise accepted (the invoice becomes `claimed`) |
| GET | `/claims` | billing_officer | |

## MCP tools (`/mcp`)
| Tool | Roles |
|---|---|
| `get_invoice(invoice_id)` | billing_officer, patient (own), administrator |
| `get_charges(patient_id)` | billing_officer, patient (own) |
| `precheck_claim(invoice_id)` | billing_officer |

## Events
- **Publishes** on `billing-events`:
  - [`InvoiceGenerated`](../../events/schemas/InvoiceGenerated.schema.json)
  - [`PaymentReceived`](../../events/schemas/PaymentReceived.schema.json)
- **Consumes** (subscription `billing`):
  - `EncounterClosed`: consultation fee for the department (OPD) or a flat IPD-round fee of INR 800
  - `LabResultReady`: lab charge equal to `amount`
  - `MedicationDispensed`: one charge per drug line
  - `PatientAdmitted`: stores the stay and its `daily_rate`
  - `PatientDischarged`: bed-stay charge of `daily_rate × days`. **Skipped when `cancelled: true`** (saga compensation, see `docs/event-catalogue.md` §8).
  - `PatientRegistered`: no-op

## Business rules and concurrency
- **Idempotent charges.** `charge()` checks for an existing `(source, ref)` pair before inserting, so redelivered events never double-bill.
- Invoice generation locks the unbilled charges (`FOR UPDATE`), so two concurrent invoice requests cannot bill the same charge twice. Totals reconcile: the sum of the items equals the subtotal (asserted).
- Tax: 5% GST on consultation, lab and IPD charges. Medicines and bed stay are untaxed.
- Pre-check rules (KB-TARIFF-002):
  - Blockers: `MISSING_INSURANCE_ID`, `MISSING_DIAGNOSIS_CODE`, `MISSING_DISCHARGE_SUMMARY` (IPD only)
  - Warnings: `MISSING_LAB_REPORT`, `MISSING_PRESCRIPTION`, `PREAUTH_REQUIRED` (total above INR 100,000)
- Claim submission is an L2 action. The Billing agent prepares it, and it runs only after a billing officer approves it in the orchestrator queue.

## Configuration (environment variable names)
Shared: `SERVICE_NAME`, `DATABASE_URL`, `BUS_BACKEND`, `BUS_DATABASE_URL` / `EVENTGRID_ENDPOINT`, `SUBSCRIPTION_NAME`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `PATIENT_REF_HMAC_KEY`, `SERVICE_ACCOUNT_PASSWORD`, `IDENTITY_URL`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, `ENVIRONMENT`, `DB_POOL_SIZE`.
Service-specific: `PATIENT_URL`, `EMR_URL`, `STORAGE_ACCOUNT` (invoice PDFs go to the blob container `invoices` using managed identity; this step is skipped when the variable is unset).

## Metrics
`sh.invoices.generated` (by type), `sh.events.published`, `sh.events.consumed`, `sh.events.dead_lettered`, `sh.tool.calls`, `sh.tool.duration_ms`, `sh.circuit_breaker.opened`.

## Run and test locally
```bash
docker compose up -d --build billing patient emr bed-ward identity gateway
curl -s -X POST localhost:8088/api/v1/invoices -H "authorization: Bearer $BILLING_TOKEN" \
  -H 'content-type: application/json' -d '{"patient_id":"P-1001","type":"opd"}' | jq '{id,total}'
pytest tests/contract -q
```

## OpenAPI
[`docs/openapi/billing.json`](../../docs/openapi/billing.json)
