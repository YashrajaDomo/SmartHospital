# Doctor and Staff Service

`doctor-staff-service` · compose service `doctor-staff` · database `doctor_staff` · subscription `doctor-staff` · source `app/main.py`

## Responsibility and bounded context
Owns the hospital's clinical directory and capacity: departments and consultation fees, doctors, weekly OPD schedules and availability **slots**. It does not own bookings. The Appointment service is the authority for "who booked which slot". This service keeps an **eventually consistent** slot status by consuming appointment events.

## Owned data
| Table | Purpose |
|---|---|
| `departments` | code (`DEP-GM`, `DEP-DERM`, …), name, `consultation_fee` (INR) |
| `doctors` | id (`D-101`…`D-116`), name, `department_id`, specialty, room |
| `slots` | id `S-<doctor>-<yyyymmddHHMM>`, doctor, department, `start` (local time `YYYY-MM-DDTHH:MM`), `minutes` (30), `status` (free / booked / blocked) |
| shared platform tables | `processed_events`, `audit_log`, `failed_work`, `outbox`, `schema_migrations` |

Seeding:
- 8 departments and 16 doctors on first start.
- On every start, slots for the next 14 days: 09:00–11:30 and 14:00–16:00, every 30 minutes, with no OPD on Sundays.

## REST API (via gateway `/api/v1`)
| Method | Path | Roles | Notes |
|---|---|---|---|
| GET | `/departments` | any authenticated role | With fees |
| GET | `/departments/{dep}` | any | `dep` can be a code, a name or a name prefix |
| GET | `/doctors?department=` | any | |
| GET | `/doctors/{doctor_id}` | any | Includes the consultation fee |
| GET | `/doctors/{doctor_id}/slots?date=` | any | All slots of the day |
| GET | `/slots?date=&department=&part=&doctor_id=&status=free&limit=` | any | `part` is `morning` or `afternoon` |
| GET | `/slots/{slot_id}` | any | Used by the Appointment service |
| POST | `/slots` | administrator, receptionist | Generate slots `{doctor_id, start, days≤31}`. Audited. |
| PUT | `/slots/{slot_id}/block` | administrator, receptionist | `{blocked}`. A booked slot cannot be blocked (422). |

## MCP tools
None. The Concierge agent reaches slots through the Appointment service's `search_slots` tool.

## Events
- **Publishes** nothing.
- **Consumes** (subscription `doctor-staff` on `appointment-events`):
  - `AppointmentBooked`: `slot_id` → `booked`
  - `AppointmentCancelled`: `slot_id` → `free`
  - `AppointmentRescheduled`: `old_slot_id` → `free`, `slot_id` → `booked`

## Business rules and concurrency
- Slot generation is idempotent because the slot id is deterministic.
- Event handlers set an absolute status and never overwrite a `blocked` slot, so duplicates or reordering cannot corrupt state.
- Double booking is prevented in the Appointment service (partial unique index), not here. This view can lag briefly behind it.

## Configuration (environment variable names)
Shared: `SERVICE_NAME`, `DATABASE_URL`, `BUS_BACKEND`, `BUS_DATABASE_URL` / `EVENTGRID_ENDPOINT`, `SUBSCRIPTION_NAME`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `PATIENT_REF_HMAC_KEY`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, `ENVIRONMENT`, `DB_POOL_SIZE`. This service needs no others.

## Metrics
`sh.events.consumed`, `sh.events.latency_ms`, `sh.events.dead_lettered`, `sh.auth.failures`.

## Run and test locally
```bash
docker compose up -d --build doctor-staff appointment identity gateway
curl -s "localhost:8088/api/v1/slots?department=Dermatology&date=$(date -d tomorrow +%F)" -H "authorization: Bearer $TOKEN"
pytest tests/contract -q
```

## OpenAPI
[`docs/openapi/doctor-staff.json`](../../docs/openapi/doctor-staff.json)
