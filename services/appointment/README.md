# Appointment Service

`appointment-service` · compose service `appointment` · database `appointment` · source `app/main.py`

## Responsibility and bounded context
Owns the OPD appointment lifecycle: free-slot search, booking, rescheduling, cancellation with a waiting-list offer, check-in, consultation start (OPD wait time), completion and no-show. It is the **single authority for slot bookings**. It reads slot reference data from Doctor and Staff over HTTP, through a circuit breaker.

Status flow: `booked → checked_in → in_consultation → completed`. From `booked`, an appointment can also go to `cancelled` or `no_show`.

## Owned data
| Table | Purpose |
|---|---|
| `appointments` | id `A-XXXXXX`, patient, doctor, department, `slot_id`, `slot_start`, status, channel (portal / agent / reception), reason, `version`, `checked_in_at`, `consult_started_at` |
| `waiting_list` | patient, department, preferred date, status (waiting / offered / closed), `offered_slot_id` |
| shared platform tables | `outbox`, `processed_events`, `audit_log`, `failed_work`, `schema_migrations` |

## REST API (via gateway `/api/v1`)
| Method | Path | Roles | Notes |
|---|---|---|---|
| GET | `/appointments/slots?department=&date=&part=` | patient, staff | Free slots, excluding taken and past ones |
| POST | `/appointments` | patient (self only), receptionist | `{patient_id, slot_id, reason}`. The channel comes from the role or the `x-channel` header. Returns 409 `DB_CONFLICT` on a race. |
| GET | `/appointments?patient_id=&doctor_id=&date=&status=` | patient (forced to own id), receptionist, doctor, nurse, administrator, service | |
| GET | `/appointments/stats?date=` | administrator, service, sre | Aggregates only (no patient data): counts by department and status, average wait, waiting now |
| GET | `/appointments/{id}` | patient (own only), receptionist, doctor, nurse, administrator, service | |
| PUT | `/appointments/{id}` | patient (own only), receptionist | Reschedule `{slot_id}` (only while `booked`) |
| POST | `/appointments/{id}/cancel` | patient (own only), receptionist | Only while `booked`. Offers the slot to the first waiting-list patient. |
| POST | `/appointments/{id}/checkin` | receptionist, nurse | |
| POST | `/appointments/{id}/start` | doctor | Requires `checked_in`. Records the OPD wait. |
| POST | `/appointments/{id}/complete` | doctor | |
| POST | `/appointments/{id}/noshow` | receptionist | Only while `booked` |
| POST | `/waitlist` | patient (self only), receptionist | `{patient_id, department_id, preferred_date}` |
| GET | `/waitlist` | receptionist, administrator, patient (own only) | |

## MCP tools (`/mcp`)
These are used by the Concierge agent. The write tools refuse to run unless `confirmed=true`.

| Tool | Roles |
|---|---|
| `search_slots(department, date, part_of_day)` (at most 8 results) | patient, staff |
| `book_appointment(slot_id, patient_id, confirmed, reason)` | patient (self only), receptionist |
| `reschedule_appointment(appointment_id, new_slot_id, confirmed)` | patient, receptionist |
| `cancel_appointment(appointment_id, confirmed)` | patient, receptionist |
| `list_my_appointments(patient_id)` | patient (own), receptionist |

## Events
- **Publishes** on `appointment-events`:
  - [`AppointmentBooked`](../../events/schemas/AppointmentBooked.schema.json)
  - [`AppointmentRescheduled`](../../events/schemas/AppointmentRescheduled.schema.json)
  - [`AppointmentCancelled`](../../events/schemas/AppointmentCancelled.schema.json)
  - [`PatientCheckedIn`](../../events/schemas/PatientCheckedIn.schema.json)
- **Consumes** nothing.

## Business rules and concurrency
- **No double booking.** The partial unique index `uq_active_slot` on `slot_id` covers rows `WHERE status IN ('booked','checked_in','in_consultation')`. The insert runs in a savepoint. An `IntegrityError` returns 409 `DB_CONFLICT` and increments `sh.appointments.conflicts`. The index also protects reschedules.
- Changes to an existing appointment take a row lock (`SELECT … FOR UPDATE`) and increment `version`.
- Slots that are blocked or in the past are rejected with 422. Patients can act only on their own appointments.
- Each state change and its event commit in one transaction (outbox).

## Configuration (environment variable names)
Shared: `SERVICE_NAME`, `DATABASE_URL`, `BUS_BACKEND`, `BUS_DATABASE_URL` / `EVENTGRID_ENDPOINT`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `PATIENT_REF_HMAC_KEY`, `SERVICE_ACCOUNT_PASSWORD`, `IDENTITY_URL`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, `ENVIRONMENT`, `DB_POOL_SIZE`.
Service-specific: `DOCTOR_STAFF_URL`.

## Metrics
`sh.appointments.booked`, `sh.appointments.conflicts`, `sh.appointments.noshow`, `sh.booking.duration_ms`, `sh.opd.wait_ms`, `sh.events.published`, `sh.tool.calls`, `sh.tool.duration_ms`, `sh.circuit_breaker.opened`, `sh.auth.failures`.

## Run and test locally
```bash
docker compose up -d --build appointment doctor-staff notification identity gateway
curl -s "localhost:8088/api/v1/appointments/slots?department=Dermatology&date=$(date -d tomorrow +%F)" -H "authorization: Bearer $TOKEN"
pytest tests/contract -q ; locust -f tests/load/locustfile.py --host http://localhost:8088   # booking load test
```

## OpenAPI
[`docs/openapi/appointment.json`](../../docs/openapi/appointment.json)
