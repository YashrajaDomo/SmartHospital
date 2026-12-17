# Pharmacy and Inventory Service

`pharmacy-service` · compose service `pharmacy` · database `pharmacy` · subscription `pharmacy` · source `app/main.py`

## Responsibility and bounded context
Owns medicines and their stock:
- the drug catalogue and the interaction reference
- the prescription **verification queue**, built from `PrescriptionIssued`
- the pharmacist's decision (approve, override with a reason, or reject)
- dispensing with stock control, and reorder alerts

The Pharmacy Safety agent attaches an advisory safety review to each queue item. Only the pharmacist decides.

## Owned data
| Table | Purpose |
|---|---|
| `drugs` | id `DRG-…`, name, category, `allergen_class`, `unit_price`, `stock`, `reorder_level`, `max_daily_mg`, `unit_mg` |
| `interactions` | drug_a, drug_b, severity, description, knowledge-base `source` id |
| `rx_queue` | prescription id, patient, encounter, items, status (pending / verified / rejected / dispensed), `safety_review` (JSON, AI-generated), decision, reason, decided_by |
| `dispenses` | One row per dispensed line: drug, quantity, amount, pharmacist |
| shared platform tables | `outbox`, `processed_events`, `audit_log`, `failed_work`, `schema_migrations` |

On first start the service seeds 14 drugs and 5 interaction pairs.

## REST API (via gateway `/api/v1`)
| Method | Path | Roles | Notes |
|---|---|---|---|
| GET | `/pharmacy/drugs` | doctor, pharmacist, administrator, service | |
| GET | `/stock` | pharmacist, administrator, service | Includes the `low_stock` list and `source` |
| POST | `/stock/restock` | pharmacist, administrator | `{drug_id, quantity}` (row lock) |
| GET | `/pharmacy/queue?status=pending,verified` | pharmacist | |
| GET | `/pharmacy/prescriptions/{id}` | pharmacist, service | Audited |
| POST | `/pharmacy/prescriptions/{id}/safety-review` | service, pharmacist | Attach `{warnings[], summary, agent}` |
| POST | `/pharmacy/prescriptions/{id}/verify` | pharmacist | `{decision: approved\|overridden\|rejected, reason}` |
| POST | `/dispense` | pharmacist | `{prescription_id}`. Allowed only once the prescription is `verified`. |

## MCP tools (`/mcp`)
| Tool | Roles |
|---|---|
| `get_drug_info(drug_ids)` | pharmacist, doctor, service |
| `check_interactions(drug_ids)` | pharmacist, doctor, service |
| `check_stock(drug_ids)` | pharmacist, administrator, service |
| `get_stock_alerts()` | administrator, pharmacist, service |

## Events
- **Publishes** on `pharmacy-events`:
  - [`MedicationDispensed`](../../events/schemas/MedicationDispensed.schema.json): line items and total amount
  - [`StockBelowReorderLevel`](../../events/schemas/StockBelowReorderLevel.schema.json): not patient-related
- **Consumes** `PrescriptionIssued` (subscription `pharmacy`) and creates a `pending` queue item, once per prescription.

## Business rules and concurrency
- **Human gate.** If the safety review has warnings, a plain `approved` is refused with 422. The pharmacist must give a reason (at least 5 characters, which makes it an override) or reject. An `overridden` decision always needs a reason. Every decision is audited.
- Verify and dispense lock the queue row, and dispense also locks each drug row (`SELECT … FOR UPDATE`). This prevents double dispensing and keeps stock from going negative: insufficient stock returns 422 and the whole transaction rolls back.
- When stock reaches the reorder level or falls below it, `StockBelowReorderLevel` is published in the same transaction as the dispense.

## Configuration (environment variable names)
Shared: `SERVICE_NAME`, `DATABASE_URL`, `BUS_BACKEND`, `BUS_DATABASE_URL` / `EVENTGRID_ENDPOINT`, `SUBSCRIPTION_NAME`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `PATIENT_REF_HMAC_KEY`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, `ENVIRONMENT`, `DB_POOL_SIZE`. This service needs no others.

## Metrics
`sh.pharmacy.verifications` (by outcome), `sh.pharmacy.dispensed`, `sh.pharmacy.stock_low` (by category), `sh.pharmacy.low_stock_items` (gauge), `sh.events.published`, `sh.events.consumed`, `sh.tool.calls`, `sh.tool.duration_ms`.

## Run and test locally
```bash
docker compose up -d --build pharmacy emr pharmacy-safety billing identity gateway
curl -s localhost:8088/api/v1/pharmacy/queue -H "authorization: Bearer $PHARMACIST_TOKEN" | jq '.items[0].safety_review'
pytest tests/contract tests/unit -q
```

## OpenAPI
[`docs/openapi/pharmacy.json`](../../docs/openapi/pharmacy.json)
