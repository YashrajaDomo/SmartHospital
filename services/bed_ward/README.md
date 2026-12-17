# Bed and Ward Service

`bed-ward-service` · compose service `bed-ward` · database `bed_ward` · source `app/main.py`

## Responsibility and bounded context
Owns in-patient capacity:
- wards with their daily rates, and beds with their status
- admission, transfer, discharge and **cancel admission** (saga compensation)
- live occupancy

It starts the admission → discharge → invoice saga by publishing `PatientAdmitted` and `PatientDischarged`.

## Owned data
| Table | Purpose |
|---|---|
| `wards` | `W-GEN-A`, `W-GEN-B` (10 beds each, INR 2,500/day), `W-ICU` (4 beds, INR 9,000/day), `W-PAED` (6 beds, INR 3,000/day) |
| `beds` | id `<ward>-NN`, ward, status (available / occupied / cleaning / maintenance), `patient_id` |
| `admissions` | id `ADM-…`, patient, bed, ward, department, status (admitted / discharged / cancelled), reason, `admitted_at`, `discharged_at`, `transfers` |
| shared platform tables | `outbox`, `processed_events`, `audit_log`, `failed_work`, `schema_migrations` |

## REST API (via gateway `/api/v1`)
| Method | Path | Roles | Notes |
|---|---|---|---|
| GET | `/wards` | nurse, doctor, administrator, receptionist, service | |
| GET | `/beds?ward_id=&status=` | nurse, doctor, administrator, receptionist | |
| PUT | `/beds/{bed_id}` | nurse, administrator | `{status: available\|cleaning\|maintenance}`. Returns 422 if the bed is occupied. |
| GET | `/occupancy` | nurse, doctor, administrator, receptionist, service, sre | Aggregates by ward, plus `source` |
| POST | `/admissions` | nurse, doctor | `{patient_id, bed_id, department_id, reason}`. Returns 409 `BED_UNAVAILABLE` or `DB_CONFLICT`. |
| GET | `/admissions?status=admitted&patient_id=` | nurse, doctor, administrator, receptionist, billing_officer | |
| POST | `/admissions/{id}/transfer` | nurse, doctor | `{bed_id}`. The old bed goes to `cleaning`. |
| POST | `/admissions/{id}/discharge` | nurse, doctor | days = ceil(stay / 24 h), minimum 1 |
| POST | `/admissions/{id}/cancel` | nurse, doctor | Compensation: the bed is released, `days=0` and `cancelled=true` |

## MCP tools
None. Operations reads `/v1/occupancy` over REST.

## Events
- **Publishes** on `bed-events`:
  - [`PatientAdmitted`](../../events/schemas/PatientAdmitted.schema.json): includes `daily_rate`
  - [`PatientDischarged`](../../events/schemas/PatientDischarged.schema.json): `days`, `daily_rate` and `cancelled`
- **Consumes** nothing.

## Business rules and concurrency
- **One patient per bed, one active admission per patient.** Both are enforced in two layers:
  - The bed row is locked (`SELECT … FOR UPDATE`) and its status checked.
  - Partial unique indexes `uq_bed_active (bed_id)` and `uq_patient_active (patient_id)` apply `WHERE status='admitted'`. The insert runs in a savepoint, and an `IntegrityError` returns 409 `DB_CONFLICT`.
- Transfer locks the admission and both beds.
- **Saga compensation:** `cancel` marks the admission `cancelled` and publishes `PatientDischarged` with `cancelled: true`. As a result, Billing raises no bed charge and Notification sends no discharge message. See `docs/event-catalogue.md` §8.

## Configuration (environment variable names)
Shared: `SERVICE_NAME`, `DATABASE_URL`, `BUS_BACKEND`, `BUS_DATABASE_URL` / `EVENTGRID_ENDPOINT`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `PATIENT_REF_HMAC_KEY`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, `ENVIRONMENT`, `DB_POOL_SIZE`. This service needs no others.

## Metrics
`sh.beds.occupancy_ratio` (gauge per ward), `sh.events.published`, `sh.auth.failures`.

## Run and test locally
```bash
docker compose up -d --build bed-ward billing emr notification identity gateway
curl -s localhost:8088/api/v1/occupancy -H "authorization: Bearer $NURSE_TOKEN" | jq '{total_beds,occupied,occupancy_ratio}'
pytest tests/contract -q
```

## OpenAPI
[`docs/openapi/bed-ward.json`](../../docs/openapi/bed-ward.json)
