# Lab Service

`lab-service` · compose service `lab` · database `lab` · subscription `lab` · source `app/main.py`

## Responsibility and bounded context
Owns laboratory work:
- reference ranges and critical limits
- lab orders (created from `LabOrdered`), sample collection and result entry, with flagging against the ranges
- **critical value** alerts and how quickly they are acknowledged
- patient-friendly explanations that the Lab Results agent drafts and a doctor must release

## Owned data
| Table | Purpose |
|---|---|
| `reference_ranges` | code (HB, WBC, PLT, GLU, K, NA, CREAT, TROP, CRP), name, group, unit, low, high, critical_low, critical_high, price |
| `orders` | id (from EMR), encounter, patient, doctor, tests, status (ordered / collected / resulted), timestamps |
| `results` | order, code, value, unit, flag (normal / low / high / critical_low / critical_high), entered_by |
| `critical_alerts` | order, patient, doctor, test, status (raised / sent / acknowledged / late), `raised_at`, `sent_at`, `acknowledged_at`, `late_flagged` |
| `explanations` | order, content, status (draft / released / rejected), `ai_generated`, `released_by` |
| shared platform tables | `outbox`, `processed_events`, `audit_log`, `failed_work`, `schema_migrations` |

## REST API (via gateway `/api/v1`)
| Method | Path | Roles | Notes |
|---|---|---|---|
| GET | `/lab/reference-ranges` | lab_technician, doctor, nurse, service, pharmacist | |
| GET | `/lab/orders?status=&patient_id=` | lab_technician, doctor, nurse, service | |
| GET | `/lab/orders/{order_id}` | lab_technician, doctor, nurse, service | Audited |
| POST | `/lab/orders/{order_id}/collect` | lab_technician, nurse | |
| POST | `/lab/orders/{order_id}/results` | lab_technician | `{results:[{code,value}]}` (row lock; one entry per order). Publishes `LabResultReady` and one `CriticalLabValueDetected` per critical test. |
| GET | `/lab/critical-alerts?status=` | doctor, lab_technician, nurse, administrator, service | Includes `ack_seconds` |
| POST | `/lab/critical-alerts/{id}/sent` | service | Called by the Lab Results agent after it pages the doctor |
| POST | `/lab/critical-alerts/{id}/ack` | doctor | Logs whether the alert was acknowledged within the target or late |
| POST | `/lab/orders/{order_id}/explanation` | service, doctor | Saves a draft explanation |
| POST | `/lab/orders/{order_id}/explanation/decision` | doctor | `{content, release}` |
| GET | `/lab/patients/{patient_id}/results` | patient (own), doctor, nurse | Patients see values only after a doctor releases the explanation; until then the status is `pending-doctor-review` |

## MCP tools (`/mcp`)
| Tool | Roles |
|---|---|
| `get_result(order_id)` | doctor, nurse, service |
| `get_results_for_patient(patient_id)` | doctor, nurse |
| `get_reference_range(code)` | any authenticated caller |
| `save_explanation_draft(order_id, content)` | service, doctor |

## Events
- **Publishes** on `lab-events`:
  - [`LabResultReady`](../../events/schemas/LabResultReady.schema.json). It carries `result_ref`, the flags, the test codes and the charge `amount`, but **no values**.
  - [`CriticalLabValueDetected`](../../events/schemas/CriticalLabValueDetected.schema.json)
- **Consumes** `LabOrdered` (subscription `lab`) and creates the order if it does not already exist.

## Business rules and concurrency
- Classification, in order: `≤ critical_low` (only when the limit is ≥ 0), then `≥ critical_high`, then `< low`, `> high`, and otherwise `normal`.
- Result entry takes a row lock and rejects a second entry with 422. Every result code must belong to the order.
- **Critical-alert watchdog** (a 30 s thread):
  - Alerts still `raised` or `sent` after `CRITICAL_ACK_TARGET_MIN` (default 5) minutes become `late`.
  - It logs `CRITICAL_ACK_LATE` and increments `sh.lab.critical_alerts{status=late}`, which feeds the "Critical lab alert late" alert rule.
- Explanations are always stored as AI-generated drafts and need a doctor's release (an L2 human-approval gate).

## Configuration (environment variable names)
Shared: `SERVICE_NAME`, `DATABASE_URL`, `BUS_BACKEND`, `BUS_DATABASE_URL` / `EVENTGRID_ENDPOINT`, `SUBSCRIPTION_NAME`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `PATIENT_REF_HMAC_KEY`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, `ENVIRONMENT`, `DB_POOL_SIZE`.
Service-specific: `CRITICAL_ACK_TARGET_MIN`.

## Metrics
`sh.lab.turnaround_ms` (by test group), `sh.lab.critical_alerts` (status sent / acknowledged / late), `sh.lab.critical_delivery_ms`, `sh.lab.critical_ack_ms`, `sh.events.published`, `sh.events.consumed`, `sh.tool.calls`, `sh.tool.duration_ms`.

## Run and test locally
```bash
docker compose up -d --build lab emr notification lab-results orchestrator identity gateway
curl -s "localhost:8088/api/v1/lab/orders?status=ordered" -H "authorization: Bearer $LABTECH_TOKEN"
pytest tests/contract -q             # event contract (LabOrdered / LabResultReady / CriticalLabValueDetected)
```

## OpenAPI
[`docs/openapi/lab.json`](../../docs/openapi/lab.json)
