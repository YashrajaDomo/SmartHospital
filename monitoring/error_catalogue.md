# Error catalogue

Every error response has the same shape. Every log line for that request carries the same `correlation_id`:
```json
{"error": {"code": "AUTH_FORBIDDEN", "message": "Role 'patient' may not ...", "correlation_id": "c-5c911807b005"}}
```

| Code | HTTP | Raised by | Meaning / user action | Runbook |
|---|---|---|---|---|
| AUTH_INVALID | 401 | gateway, all services | Token missing, expired, forged or signed with an unknown key. Sign in again | RB-6 |
| AUTH_FORBIDDEN | 403 | all services, MCP tools | Role not allowed, or a patient accessing another patient's data. Audited as `access.denied` | RB-6 |
| RATE_LIMITED | 429 | gateway | More than 300 req/min per user (20/min for login per IP) | RB-6 |
| VALIDATION_ERROR | 422 | all | Invalid input (pydantic), or a business rule (e.g. override without reason) | - |
| NOT_FOUND | 404 | all | Unknown id (or outside caller's scope) | - |
| DB_CONFLICT | 409 | appointment, bed-ward | Slot already booked / bed occupied / patient already admitted (unique-index protected, safe under concurrency) | - |
| DUPLICATE_PATIENT | 409 | patient | Same name + DOB + phone already registered | - |
| BED_UNAVAILABLE | 409 | bed-ward | Bed not available | - |
| DEP_UNAVAILABLE | 503 | ServiceClient | A downstream service failed after retries, or its circuit breaker is open (fails fast; message says `circuit open`) | RB-1 |
| DEP_TIMEOUT | 504 | ServiceClient | Downstream call exceeded its timeout | RB-2 |
| EVENT_PUBLISH_FAILED | - (log) | outbox relay | Publish failed; the row stays in the outbox and is retried | RB-3 |
| EVENT_DEAD_LETTER | - (log) | consumers | Event failed 5 deliveries; dead-lettered + `failed_work` | RB-3 |
| CRITICAL_ACK_LATE | - (log/alert) | lab watchdog | Critical value not acknowledged within 5 min | RB-4 |
| LLM_ERROR / LLM_TIMEOUT / LLM_PARSE_ERROR | 502 (agent) | agentkit.llm | Model call failed; the agent uses its rule/template fallback where it has one | RB-5 |
| LLM_RATE_LIMIT | 429 | agentkit.llm | 429 from Foundry or daily token budget reached | RB-5 |
| GUARDRAIL_BLOCKED | 422 | orchestrator/agents | Prompt injection, out-of-scope or unsafe content blocked | - |
| NO_CONSENT | - (status) | notification | Reminder cancelled: patient has not consented to that channel | - |
| APPROVAL_EXPIRED | - (log/alert) | orchestrator | Human approval not decided in 120 min; nothing applied | RB-7 |
| CONFIG_ERROR | 500 | startup | Missing configuration (e.g. endpoint not set) | RB-1 |
| INTERNAL_ERROR | 500 | all | Unhandled exception: the trace has the stack, the response doesn't | RB-1 |

Claim pre-check findings (`POST /api/v1/claims/precheck`, rules in KB-TARIFF-002): `MISSING_INSURANCE_ID`, `MISSING_DIAGNOSIS_CODE`, `MISSING_DISCHARGE_SUMMARY`, `MISSING_LAB_REPORT`, `MISSING_PRESCRIPTION`, `PREAUTH_REQUIRED`.
