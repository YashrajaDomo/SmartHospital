# Event Catalogue

Asynchronous integration between CityCare Smart Hospital services (synthetic case study). The single source of truth for topics and routing is [`events/subscriptions.json`](../events/subscriptions.json). It is read at runtime by `common/shcommon/events.py` (local `pgbus` broker), by `infra/bicep/foundation.bicep` (Azure Event Grid namespace topics and subscriptions) and by `tests/contract/test_events_contract.py`. Each event type has a JSON Schema (draft 2020-12) in [`events/schemas/`](../events/schemas/).

## 1. Catalogue

All event types are at `event_version` **1**.

| Topic | Event type | Producer | Consumers (subscription name → effect) | Schema |
|---|---|---|---|---|
| `patient-events` | `PatientRegistered` | patient-service | `notification` → welcome message; `billing`, `emr` → acknowledged (no-op, for future use) | [PatientRegistered](../events/schemas/PatientRegistered.schema.json) |
| `appointment-events` | `AppointmentBooked` | appointment-service | `notification` → confirmation + 24 h / 2 h reminders; `doctor-staff` → slot `booked`; `operations` → signal (no-op) | [AppointmentBooked](../events/schemas/AppointmentBooked.schema.json) |
| `appointment-events` | `AppointmentRescheduled` | appointment-service | `notification` → cancel pending reminders, notify, re-schedule reminders; `doctor-staff` → old slot `free`, new slot `booked`; `operations` | [AppointmentRescheduled](../events/schemas/AppointmentRescheduled.schema.json) |
| `appointment-events` | `AppointmentCancelled` | appointment-service | `notification` → cancel reminders, notify, waiting-list offer; `doctor-staff` → slot `free`; `operations` | [AppointmentCancelled](../events/schemas/AppointmentCancelled.schema.json) |
| `appointment-events` | `PatientCheckedIn` | appointment-service | `emr` → opens an OPD encounter (once per appointment); `operations` | [PatientCheckedIn](../events/schemas/PatientCheckedIn.schema.json) |
| `emr-events` | `LabOrdered` | emr-service | `lab` → creates the lab order | [LabOrdered](../events/schemas/LabOrdered.schema.json) |
| `emr-events` | `PrescriptionIssued` | emr-service | `pharmacy` → verification queue item; `pharmacy-safety` (agent) → safety review attached to the queue item | [PrescriptionIssued](../events/schemas/PrescriptionIssued.schema.json) |
| `emr-events` | `EncounterClosed` | emr-service | `billing` → consultation (OPD) or IPD-round charge | [EncounterClosed](../events/schemas/EncounterClosed.schema.json) |
| `lab-events` | `LabResultReady` | lab-service | `emr` → order mirror `resulted`; `billing` → lab charge; `notification` → doctor notice; `lab-results` (agent) → draft explanation for abnormal, non-critical results | [LabResultReady](../events/schemas/LabResultReady.schema.json) |
| `lab-events` | `CriticalLabValueDetected` | lab-service | `notification` → doctor page; `lab-results` (agent) → pages the ordering doctor, marks alert `sent`, drafts explanation for approval | [CriticalLabValueDetected](../events/schemas/CriticalLabValueDetected.schema.json) |
| `pharmacy-events` | `MedicationDispensed` | pharmacy-service | `billing` → one charge per drug line; `emr` → prescription `dispensed` | [MedicationDispensed](../events/schemas/MedicationDispensed.schema.json) |
| `pharmacy-events` | `StockBelowReorderLevel` | pharmacy-service | `notification` → pharmacy staff alert; `operations` (agent) → stock signal log | [StockBelowReorderLevel](../events/schemas/StockBelowReorderLevel.schema.json) |
| `billing-events` | `InvoiceGenerated` | billing-service | `notification` → invoice-ready message | [InvoiceGenerated](../events/schemas/InvoiceGenerated.schema.json) |
| `billing-events` | `PaymentReceived` | billing-service | `notification` → payment receipt | [PaymentReceived](../events/schemas/PaymentReceived.schema.json) |
| `bed-events` | `PatientAdmitted` | bed-ward-service | `billing` → stores the stay and its daily rate; `emr` → admission mirror + IPD encounter; `notification` → admission message; `operations` | [PatientAdmitted](../events/schemas/PatientAdmitted.schema.json) |
| `bed-events` | `PatientDischarged` | bed-ward-service | `billing` → bed-stay charge (skipped when `cancelled`); `emr` → admission mirror discharged; `notification` → discharge message (skipped when `cancelled`); `operations` | [PatientDischarged](../events/schemas/PatientDischarged.schema.json) |

Every event type has exactly one producer and at least one subscriber. Every subscription has a matching handler in the subscribing service or agent (`consumers=` in `create_app(...)` or `CONSUMERS` in an agent module). `tests/contract/test_events_contract.py` checks all of this.

## 2. Envelope

`envelope()` in `common/shcommon/events.py` builds every message. The broker carries the envelope as the CloudEvent `data` (in Azure the CloudEvent `type` is the event type, `id` is the `event_id` and `source` is `/smarthospital/<producer>`).

| Field | Type | Notes |
|---|---|---|
| `event_id` | string (32 hex) | `uuid4().hex`. Consumers use it as the idempotency key. |
| `event_type` | string | One of the 16 types above |
| `event_version` | integer | Major version, currently `1` |
| `occurred_at` | string (date-time) | UTC, ISO 8601 |
| `producer` | string | `SERVICE_NAME` of the producer, e.g. `lab-service` |
| `correlation_id` | string | `x-correlation-id` of the originating request (`c-<12 hex>`) |
| `traceparent` | string | W3C trace context of the producing span (empty when no span is active). Consumers continue the trace from it. |
| `patient_ref` | string | `p_<10 hex>`: an HMAC-SHA256 pseudonym of the patient id (key `PATIENT_REF_HMAC_KEY`), used in logs and telemetry. Empty when the event is not about a patient. |
| `data` | object | Event-specific payload (see the schemas) |

**Payload rule:** `data` holds identifiers, codes, flags and amounts only. It never holds names, contact details, clinical free text or result values. Consumers that need more call the owning service's API (for example, the notification service reads `/v1/patients/{id}/contact`). `LabResultReady.result_ref` and `CriticalLabValueDetected.value_ref` point to the lab service and do not contain the values. The contract test rejects payload keys such as `name`, `phone`, `diagnosis` or `content`. The `name` field on `MedicationDispensed` items is the drug name, which is reference data.

`validate_envelope()` treats a message as malformed if any of `event_id, event_type, event_version, occurred_at, producer, correlation_id, data` is missing or `data` is not an object. A malformed message is dead-lettered at once (`reason=malformed_envelope`).

## 3. Reliable publishing (transactional outbox)

1. `add_event(session, type, data, patient_id)` writes the envelope to the service's own `outbox` table **in the same database transaction** as the business change. If the change rolls back, so does the event.
2. A relay thread (`start_relay`, once a second) selects `pending` rows with `FOR UPDATE SKIP LOCKED`, publishes them under an `event.publish` PRODUCER span, and marks them `sent`. This emits `sh.events.published`.
3. If publishing fails, `attempts` is incremented and a log entry with `EVENT_PUBLISH_FAILED` is written. After 10 attempts the row is marked `failed`, so a poison row cannot block the relay. The backlog of pending rows is reported by `outbox_backlog()`.

Delivery is therefore **at least once**. A crash after publishing but before the `sent` commit can produce a duplicate, and consumers absorb it (§4).

## 4. Idempotent consumers

`start_consumers(handlers)` subscribes the service under `SUBSCRIPTION_NAME` to every topic that routes its types to it. For each delivery:

- the `traceparent` is extracted and an `event.consume` CONSUMER span starts, carrying `event_type`, `event_id` and `delivery_count`
- `sh.events.latency_ms` records the time from `occurred_at` to consumption
- **Duplicate check:** if the `processed_events` table already has the `event_id`, the message is acknowledged and logged as `event.duplicate_ignored`. Each service and agent has its own database, so the key is effectively *event_id + subscription*.
- the handler runs, then the `event_id` is inserted into `processed_events`, the message is acknowledged and `sh.events.consumed` is incremented

Handlers are also written to be naturally idempotent, so a retry after a partial failure is safe:

| Consumer | Protection |
|---|---|
| billing | `charge()` skips an existing `(source, ref)` pair. Refs are the encounter id, lab order id, `<prescription_id>:<drug_id>` and admission id. |
| notification | unique constraint `uq_notification_once (source_event_id, template, recipient_id)` |
| emr | one encounter per `appointment_id`; admission mirror keyed by `admission_id` |
| lab / pharmacy | order / queue item keyed by `order_id` / `prescription_id` |
| doctor-staff | sets the slot status (repeating it gives the same result); `blocked` slots are never overwritten |

## 5. Retries and dead-lettering

| Outcome | Action |
|---|---|
| Handler raises an exception, `delivery_count < 5` | The message is released with exponential backoff `min(60, 2^delivery_count)` s (Event Grid release delay of 10 s or 60 s). Logged as `event.retry`. |
| Handler raises an exception, `delivery_count ≥ 5` | Dead-lettered. `sh.events.dead_lettered` is incremented and an `EVENT_DEAD_LETTER` log entry is written. A row is added to `failed_work` with the full envelope for redrive. |
| Handler raises `PoisonMessage` | Dead-lettered at once, without retries |
| Malformed envelope | Dead-lettered at once (§2) |

Configuration:

- **Azure:** Event Grid namespace subscriptions in queue (pull) mode, with `maxDeliveryCount: 5`, `receiveLockDurationInSeconds: 60` and `eventTimeToLive: P1D`. Dead letters go to the blob container **`deadletter`** in the platform storage account, using the namespace's managed identity (`infra/bicep/foundation.bicep`).
- **Local:** `_PgBus` (database `bus`) behaves the same way: 60 s locks, delivery counts, `MAX_DELIVERY = 5` and `status='deadletter'`.

Redrive and triage steps are in `monitoring/runbook.md`. The error codes are described in `monitoring/error_catalogue.md`.

## 6. Ordering assumptions

- There is **no global or per-key ordering guarantee**. Events on one topic are usually delivered in publish order, but retries and parallel consumers can reorder them.
- Handlers do not depend on order:
  - Slot updates set an absolute status.
  - `AppointmentRescheduled` carries both `old_slot_id` and `slot_id`.
  - Billing creates the stay record on `PatientAdmitted`. If `PatientDischarged` arrives first, billing uses `daily_rate` from the event itself.
  - EMR ignores a `LabResultReady` for an order it does not hold.
- A consumer that depends on state created by another consumer of the same event raises an exception, so the normal retry path covers it. For example, the pharmacy-safety agent waits for the pharmacy queue item and the review is retried with backoff.
- Reminder notifications are scheduled from `slot`, not from arrival time. A reschedule cancels pending reminders by appointment `ref`.

## 7. Versioning rule

- **Additive changes** keep `event_version` (adding an optional field to `data`, or adding a new event type). Consumers must ignore unknown fields, which is why every schema sets `data.additionalProperties: true`.
- **Breaking changes** need a new `event_version`. Breaking changes include removing or renaming a field, changing a type or meaning, and making a field required. The producer publishes the old and new versions **in parallel** until every subscription has a consumer for the new version. Only then is the old version retired. Consumers branch on `event_version`.
- Topic routing changes are made in `events/subscriptions.json` only. The Bicep subscription list mirrors it and the contract tests check both.

## 8. Saga: admission → discharge → invoice

The in-patient journey is a **choreographed saga**: there is no central coordinator, and each service reacts to events.

```
nurse/doctor                bed-ward-service              billing-service             emr-service        notification
POST /v1/admissions ──► Admission + bed occupied
                        PatientAdmitted ─────────────► store stay (daily_rate)   ► admission mirror   ► "admitted"
                                                                                   + IPD encounter
doctor closes IPD encounter (emr) ── EncounterClosed(kind=ipd) ──► IPD-round charge
pharmacy dispenses ── MedicationDispensed ──► medicine charges;  lab results ── LabResultReady ──► lab charges
POST .../{id}/discharge ─► bed → cleaning
                        PatientDischarged(days=N) ───► bed-stay charge = rate × N ► discharged_at   ► "discharged"
billing officer POST /v1/invoices {type: ipd} ─► InvoiceGenerated ─► notification "invoice ready"
POST /v1/payments ─► PaymentReceived ─► notification receipt
```

**Compensation (cancel admission).** `POST /v1/admissions/{id}/cancel` handles an admission recorded in error:

1. The admission is set to `cancelled` and the bed is released (`cleaning`).
2. `PatientDischarged` is published with **`cancelled: true`** and **`days: 0`** (`_release()` in `services/bed_ward/app/main.py`).
3. The billing handler `on_discharged` returns early when `data.cancelled` is true, so **no bed-stay charge is raised** (`services/billing/app/main.py`).
4. The notification service sends no discharge message. The EMR admission mirror records the end time.

Other charges that already exist (for example a dispensed medicine) are real services delivered, and they stay billable.

The surrounding clinical chain (discharge summary drafted → doctor approval → billing check → patient notification) is a separate, orchestrated flow (`POST /v1/flows/discharge` in the orchestrator agent). See [`agents/README.md`](../agents/README.md).

## 9. Local inspection

```bash
# messages waiting or dead-lettered in the local broker
docker compose exec postgres psql -U postgres -d bus -c \
  "select topic, subscription, event_type, status, delivery_count from bus_messages order by id desc limit 20;"
# outbox and failed work of one service
docker compose exec postgres psql -U postgres -d billing -c "select status, count(*) from outbox group by 1;"
docker compose exec postgres psql -U postgres -d billing -c "select kind, ref, error_code, created_at from failed_work order by created_at desc limit 10;"
```
