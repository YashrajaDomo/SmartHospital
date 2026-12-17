# Patient Service

`patient-service` · compose service `patient` · database `patient` · source `app/main.py`

## Responsibility and bounded context
Owns the patient's identity in the hospital: registration (with a duplicate check and consent capture), demographics, contact details, insurance identifiers and communication preferences. Other services refer to patients only by `patient_id` (`P-NNNN`). They never copy names or contact details. Notification and billing read contact data from this service when they need it.

## Owned data
| Table | Purpose |
|---|---|
| `patients` | id, name, date of birth, gender, phone, email, address, insurer, `insurance_id`, `consent` (JSON: treatment, data_processing, reminders, ai_assistance), `preferred_channel` (sms/email), timestamps |
| shared platform tables | `outbox`, `processed_events`, `audit_log`, `failed_work`, `schema_migrations` |

On first start the service seeds 40 synthetic patients, `P-1001` to `P-1040` (`shcommon.synthetic.patients()`).

## REST API (via gateway `/api/v1`)
| Method | Path | Roles | Notes |
|---|---|---|---|
| POST | `/patients` | receptionist, administrator | Register. Returns 409 `DUPLICATE_PATIENT` if first name, last name, date of birth and phone all match an existing record. |
| GET | `/patients?q=&limit=&offset=` | staff (receptionist, doctor, nurse, lab_technician, pharmacist, billing_officer, administrator) | Search by name, id or phone. Lab, pharmacy and billing roles get a minimal view (initial of last name, no contact details). |
| GET | `/patients/{patient_id}` | patient (own record only), staff, service | Full view for receptionist, doctor, nurse, administrator and patient; minimal view for the other roles. Audited. |
| PUT | `/patients/{patient_id}` | patient (own record only), receptionist, administrator | Update contact details, insurance, channel and consent. Audited. |
| GET | `/patients/{patient_id}/contact` | service, receptionist, billing_officer | Unmasked contact details, reminder consent and insurer, for notification delivery and claim pre-check. Audited. |

## MCP tools (`/mcp`)
| Tool | Roles | Returns |
|---|---|---|
| `get_patient_contact(patient_id)` | patient (own record only), receptionist, doctor, nurse, administrator | **Masked** phone and email, and the preferred channel |

## Events
- **Publishes** `PatientRegistered` `{patient_id}` on topic `patient-events` ([schema](../../events/schemas/PatientRegistered.schema.json)).
- **Consumes** nothing.

## Business rules and concurrency
- Patient ids are sequential (`P-{1001+n}`). The service skips forward if an id is already taken. Registration and the outbox row commit in one transaction.
- Patient-scope rule: a `patient` token can read and update only its own `patient_id` (403 otherwise, logged as `access.denied`).
- Minimum-necessary views are chosen by role, and every read of personal data writes an `audit_log` row.

## Configuration (environment variable names)
These variables are shared by every service: `SERVICE_NAME`, `DATABASE_URL`, `BUS_BACKEND`, `BUS_DATABASE_URL` / `EVENTGRID_ENDPOINT`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `PATIENT_REF_HMAC_KEY`, `SERVICE_ACCOUNT_PASSWORD`, `IDENTITY_URL`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, `ENVIRONMENT` and `DB_POOL_SIZE`. This service needs no others.

## Metrics
`sh.events.published` (outbox relay), `sh.auth.failures`, `sh.tool.calls`, `sh.tool.duration_ms` (MCP).

## Run and test locally
```bash
docker compose up -d --build patient gateway identity
TOKEN=$(curl -s localhost:8088/api/v1/auth/login -H 'content-type: application/json' \
  -d "{\"username\":\"reception1\",\"password\":\"$DEMO_USER_PASSWORD\"}" | jq -r .access_token)
curl -s "localhost:8088/api/v1/patients?q=P-1001" -H "authorization: Bearer $TOKEN"
pytest tests/contract tests/security -q      # contract + RBAC/patient-scope checks (security needs the live stack)
```
Health probes (inside the network): `GET /health` and `GET /ready` (checks the database and the bus).

## OpenAPI
[`docs/openapi/patient.json`](../../docs/openapi/patient.json) (also served live at `/openapi.json` on the service).
