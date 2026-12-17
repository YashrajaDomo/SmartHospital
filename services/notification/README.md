# Notification Service

`notification-service` · compose service `notification` · database `notification` · subscription `notification` · source `app/main.py`

## Responsibility and bounded context
Owns all outbound messages to patients and staff:
- templates, and appointment reminders 24 h and 2 h before the visit
- delivery through **mock** SMS, email and pager providers, with retries, backoff and delivery status
- idempotent sending
- the **Azure Monitor action-group webhook** receiver, whose alert inbox is shown in the SRE console

Recipient contact details are read from the Patient service at send time and stored only in masked form.

## Owned data
| Table | Purpose |
|---|---|
| `notifications` | id `N-…`, `source_event_id`, template, recipient type and id, channel, `masked_address`, params, status (scheduled / sent / failed / cancelled), attempts, `scheduled_for`, `sent_at`, `last_error`, `ref` (for example an appointment id). Unique on `(source_event_id, template, recipient_id)`. |
| `alert_inbox` | Azure Monitor alerts: rule, severity, condition (Fired / Resolved), `fired_at`, essentials payload |
| shared platform tables | `failed_work` (notifications that fail permanently), `processed_events`, `audit_log`, `outbox`, `schema_migrations` |

Templates: `welcome`, `appointment_confirmed`, `reminder_24h`, `reminder_2h`, `appointment_rescheduled`, `appointment_cancelled`, `waitlist_offer`, `lab_result_ready`, `critical_lab_value`, `stock_low`, `admitted`, `discharged`, `invoice_generated`, `payment_received`, `discharge_instructions`, `bill_explanation`, `custom`.

## REST API (via gateway `/api/v1`)
| Method | Path | Roles | Notes |
|---|---|---|---|
| POST | `/notifications` | doctor, nurse, billing_officer, receptionist, service | Patient message `{patient_id, template: custom\|discharge_instructions\|bill_explanation, message, ref}`. Audited. |
| POST | `/notifications/staff` | service, doctor, nurse | Page a doctor or staff queue. Idempotent per `source_event_id` + template + recipient. |
| GET | `/notifications?recipient_id=&status=&limit=` | patient (forced to own), staff, sre | SRE sees metadata only (no text or recipient) |
| GET | `/notifications/{id}` | patient (own), staff | |
| POST | `/notifications/{id}/redrive` | administrator, sre | Reschedules a failed notification |
| POST | `/alerts/webhook?token=` | public, protected by a shared token (`ALERT_WEBHOOK_TOKEN`, from Key Vault) | Azure Monitor common alert schema |
| GET | `/alerts` | sre, administrator | Alert inbox |

## MCP tools
None.

## Events
- **Publishes** nothing.
- **Consumes** (subscription `notification`):

| Event | Effect |
|---|---|
| `PatientRegistered` | `welcome` |
| `AppointmentBooked` | `appointment_confirmed`, plus reminders at slot − 24 h and slot − 2 h (only those still in the future) |
| `AppointmentRescheduled` | Cancels pending reminders for the appointment, sends `appointment_rescheduled`, schedules new reminders |
| `AppointmentCancelled` | Cancels pending reminders, sends `appointment_cancelled`, plus `waitlist_offer` to `offered_to_patient_id` |
| `LabResultReady` | `lab_result_ready` to the ordering doctor |
| `CriticalLabValueDetected` | `critical_lab_value` page to the ordering doctor |
| `StockBelowReorderLevel` | `stock_low` to the pharmacy staff queue |
| `PatientAdmitted` | `admitted` |
| `PatientDischarged` | `discharged` (skipped when `cancelled`) |
| `InvoiceGenerated` | `invoice_generated` |
| `PaymentReceived` | `payment_received` |

## Business rules and concurrency
- **Exactly one notification per event + template + recipient.** This is enforced by the unique constraint `uq_notification_once`. The insert runs in a savepoint, and a duplicate is logged as `notification.duplicate_ignored`.
- Sender loop (every 3 s): it picks up to 20 due rows with `FOR UPDATE SKIP LOCKED`, so several replicas can run without sending the same message twice.
  - On a failure it retries after `5·2^attempts` seconds.
  - After `MAX_ATTEMPTS = 5` the row becomes `failed`, a `failed_work` row is written and `DEP_UNAVAILABLE` is logged.
- The mock provider fails at random at `MOCK_FAILURE_RATE` (default 0.1) to exercise the retry path.
- Consent: a reminder is cancelled with `NO_CONSENT` if the patient has withdrawn reminder consent. The channel follows the patient's `preferred_channel`.

## Configuration (environment variable names)
Shared: `SERVICE_NAME`, `DATABASE_URL`, `BUS_BACKEND`, `BUS_DATABASE_URL` / `EVENTGRID_ENDPOINT`, `SUBSCRIPTION_NAME`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `PATIENT_REF_HMAC_KEY`, `SERVICE_ACCOUNT_PASSWORD`, `IDENTITY_URL`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, `ENVIRONMENT`, `DB_POOL_SIZE`.
Service-specific: `PATIENT_URL`, `ALERT_WEBHOOK_TOKEN`, `MOCK_FAILURE_RATE`.

## Metrics
`sh.notifications.sent` (by channel and template), `sh.notifications.retried`, `sh.notifications.failed`, `sh.events.consumed`, `sh.events.latency_ms`, `sh.events.dead_lettered`, `sh.circuit_breaker.opened`.

## Run and test locally
```bash
docker compose up -d --build notification patient appointment doctor-staff identity gateway
curl -s "localhost:8088/api/v1/notifications?limit=5" -H "authorization: Bearer $PATIENT_TOKEN" | jq '.items[] | {template,status,channel}'
pytest tests/contract -q
```

## OpenAPI
[`docs/openapi/notification.json`](../../docs/openapi/notification.json)
