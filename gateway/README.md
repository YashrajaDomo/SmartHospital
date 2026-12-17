# API Gateway

`api-gateway` · compose service `gateway` (published on **http://localhost:8088**) · stateless · source `app/main.py`

## Responsibility and bounded context
The gateway is the **only externally reachable app**. It:
- validates JWTs (RS256, using the identity service's JWKS)
- applies per-caller rate limits and a request-size limit
- assigns or propagates `x-correlation-id`
- routes `/api/v1/*` to the internal services and agents
- emits `gateway.request` spans
- serves the built web UI (SPA) from `STATIC_DIR`

Azure API Management is the reference design. Its equivalent policy is in [`infra/apim/policy.xml`](../infra/apim/policy.xml). This subscription cannot register the APIM provider, so the gateway implements the same policies in code: validate-jwt, rate-limit-by-key, request size and the correlation header.

## Owned data
None (stateless). Rate-limit buckets live in process memory.

## Routing table (`/api/v1/<first segment>` → service)
| Segment(s) | Target |
|---|---|
| `auth`, `roles`, `users` | identity |
| `patients` | patient |
| `departments`, `doctors`, `slots` | doctor-staff |
| `appointments`, `waitlist` | appointment |
| `encounters`, `prescriptions`, `summaries`, `records` | emr |
| `lab` | lab |
| `pharmacy`, `stock`, `dispense` | pharmacy |
| `charges`, `invoices`, `payments`, `claims` | billing |
| `wards`, `beds`, `occupancy`, `admissions` | bed-ward |
| `notifications`, `alerts` | notification |
| `chat`, `approvals`, `agents`, `flows`, `preferences` | orchestrator (agent) |
| `ops` | operations (agent) |

The gateway forwards the path unchanged as `/v1/...`. It forwards only the `authorization`, `content-type`, `x-channel` and `accept` headers, and adds `x-correlation-id` and `x-forwarded-for`. Responses carry `x-correlation-id`.

## Endpoints
| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/health` | none | Liveness |
| GET | `/ready` | none | Ready when identity `/health` answers |
| ANY | `/api/v1/...` | Bearer JWT, except `POST /api/v1/auth/login` and `POST /api/v1/alerts/webhook` | Proxy |
| GET | `/{path}` | none | SPA static files (`index.html` fallback) |

## MCP tools and events
None. The gateway publishes and consumes no events.

## Business rules
- **Authentication:** a missing or invalid token returns 401 `AUTH_INVALID`. This increments `sh.auth.failures{reason=gateway_invalid_token}` and logs an `access.denied` audit entry. Services validate the token again (defence in depth) and enforce roles.
- **Rate limits:** sliding 60 s windows. `RATE_LIMIT_PER_MIN` (default 300) applies per token subject, and `LOGIN_RATE_LIMIT_PER_MIN` (default 20) applies per client IP on the public routes. Over the limit, the gateway returns 429 `RATE_LIMITED` and increments `sh.gateway.throttled`.
- **Size limit:** a body over 1,000,000 bytes returns 413.
- **Upstream errors:** a timeout returns 504 `DEP_TIMEOUT` and a transport error returns 503 `DEP_UNAVAILABLE`. The upstream timeout is 15 s, or 60 s for the slower orchestrator and operations agents.
- Unknown route: 404 `NOT_FOUND`.
- Error body format (shared by all services): `{"error": {"code", "message", "correlation_id"}}`.

## Configuration (environment variable names)
`SERVICE_NAME`, `JWT_PUBLIC_KEY_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `RATE_LIMIT_PER_MIN`, `LOGIN_RATE_LIMIT_PER_MIN`, `STATIC_DIR`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, plus one `<SERVICE>_URL` per target (`IDENTITY_URL`, `PATIENT_URL`, `DOCTOR_STAFF_URL`, `APPOINTMENT_URL`, `EMR_URL`, `LAB_URL`, `PHARMACY_URL`, `BILLING_URL`, `BED_WARD_URL`, `NOTIFICATION_URL`, `ORCHESTRATOR_URL`, `OPERATIONS_URL`).

## Metrics
`sh.gateway.throttled` (reason `rate` or `login`), `sh.auth.failures`. HTTP server spans and requests come from the Azure Monitor OpenTelemetry distro.

## Run and test locally
```bash
docker compose up -d --build          # whole stack; UI and API on http://localhost:8088
curl -s localhost:8088/ready
curl -s -o /dev/null -w '%{http_code}\n' localhost:8088/api/v1/patients     # 401 without a token
pytest tests/security -q              # no/forged tokens, role escalation, cross-patient, 413, rate limit, injection (live stack)
```

## OpenAPI
The gateway exposes the services' contracts unchanged. See the per-service documents in [`docs/openapi/`](../docs/openapi/) and the agent APIs in `docs/openapi/orchestrator.json` and `docs/openapi/operations.json`.
