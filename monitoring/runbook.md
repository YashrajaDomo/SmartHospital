# Runbook - CityCare Smart Hospital Platform

On-call: SRE. Alerts arrive by email and in the **Alerts** page of the SRE console (webhook into the notification service).
Every alert description names the section below. Every request has a `correlation_id` (response header `x-correlation-id`).
Follow one flow with `monitoring/queries/q_follow_correlation.kql`.

**First 5 minutes, for every alert**
1. Open the SRE console → Observability → the dashboard named in the alert (or the Azure Workbook with the same name).
2. Run `q_what_failed_last_hour.kql`: it lists failing service, operation and error code in one table.
3. Check replica health: `az containerapp replica list -g Sample -n sh-<service> -o table`.
4. Note the start time and correlation ids in the incident channel. Change nothing until you know which component fails.

| Code | Alert | Severity | SLO / threshold |
|---|---|---|---|
| RB-1 | api-availability-slo, gateway-availability | Sev1 | 99.5% of requests succeed (5xx ratio > 1% for 15 min; probe fails from 2+ locations) |
| RB-2 | api-latency-p95 | Sev2 | p95 < 1500 ms for business APIs |
| RB-3 | events-dead-lettered | Sev2 | 0 dead-lettered events |
| RB-4 | critical-lab-ack-late | Sev1 | Critical value alerted in < 1 min and acknowledged in < 5 min |
| RB-5 | llm-errors | Sev2 | < 5 model errors per 15 min |
| RB-6 | auth-failure-spike | Sev2 | < 20 auth failures per 5 min |
| RB-7 | approval-expired | Sev3 | Every AI draft decided within 120 min |
| RB-8 | notification-dead-letter | Sev3 | Notifications delivered within 5 attempts |

## RB-1 Service unavailable / error rate
- **Symptoms:** 5xx from the gateway, `DEP_UNAVAILABLE` error codes (message `circuit open` when the breaker trips), failing availability test.
- **Diagnose:** in Dashboard 1, find the service with the highest failure rate; then `az containerapp logs show -g Sample -n sh-<svc> --tail 50`. Check `/ready` (database check). If PostgreSQL is the cause, every service fails at once: `az postgres flexible-server show -g Sample -n pg-smarthosp-<suffix> --query state`.
- **Mitigate:** restart the revision with `az containerapp revision restart -g Sample -n sh-<svc> --revision <rev>`. For a bad deploy, roll back to the previous image tag: `infra/scripts/deploy-apps.sh <previous-tag>`. Other services keep working: the circuit breakers open and callers get `503 DEP_UNAVAILABLE` immediately instead of hanging.
- **Note:** a Container App with no active revision is answered by the platform ingress (404, no `x-correlation-id`). The gateway converts that to `503 DEP_UNAVAILABLE` and counts `sh.gateway.upstream_missing`, so an outage always shows up as 5xx. Before this fix, drill D1 went undetected (see the post-incident review).
- **Verify:** the failure rate returns to baseline in Dashboard 1 and the probe is green.

## RB-2 Slow APIs
- **Diagnose:** Dashboard 2 → `d2_slow_operations`, then `d2_dependency_failures` and `d2_db_duration`. Is the time spent in the database, in a downstream service, or in an LLM call (`agent.run` spans)?
- **Mitigate:** scale out (`az containerapp update -n sh-<svc> --min-replicas 2`). If the database is slow, check connections (pool size 3 per replica) and the B1ms CPU in the portal. For agent slowness, see RB-5.

## RB-3 Dead-lettered events
- **Meaning:** a consumer failed an event 5 times (exponential backoff), so it was parked in the dead-letter blob container and in `failed_work`. The business flow behind it is incomplete, for example a missing charge or notification.
- **Diagnose:** Dashboard 4 → `d4_dead_lettered` shows the event type and consumer. Find the reason in `d4_consumer_retries` and in the consumer's logs by `event_id`.
- **Fix and redrive:** fix the cause (bad data, or a dependency that was down), then republish. Event Grid: download the blob from container `deadletter` and publish it again with the same `event_id`. Consumers are idempotent (`processed_events`), so a redrive never double-charges or double-notifies.
- **Verify:** the downstream effect exists, for example the charge appears under `GET /api/v1/charges?patient_id=...`.

## RB-4 Critical lab value not acknowledged
- **Patient-safety alert. Act immediately.**
- Open the doctor's **Lab results** page or `GET /api/v1/lab/critical-alerts?status=late`. Phone the ordering doctor; if there is no answer in 2 minutes, phone the clinical lead (KB-LAB-004).
- If alerts were never *sent* (`sent_at` empty), the lab-results agent or the notification service is failing: check the dead letters (RB-3) and that the `sh-lab-results` replica is running. The lab service's watchdog still marks alerts `late`, so a broken agent can't hide a critical value.

## RB-5 LLM errors / rate limiting
- **Diagnose:** Dashboard 5 → `d5_llm_errors` by code (429 means rate limit; 401/403 means an identity or role problem; timeout). The Foundry account `foundry-yashraj-codeguard` serves deployments `chat` (gpt-5-nano, 10K TPM) and `embed`.
- **Behaviour while degraded:** agents fall back safely. The concierge uses rule-based intent detection, billing explanations use a template that matches the invoice, the triage red-flag rules never depend on the model, and the pharmacy deterministic checks still run. Nothing clinical is lost.
- **Agent-to-agent 503s:** A2A calls retry 502/503/504 and connection errors for about 30 s (`a2a.retry` warnings), then return `503 DEP_UNAVAILABLE`. Repeated `a2a.retry` for one agent means that agent's replica is not ready: check `az containerapp replica list -g Sample -n sh-<agent>`. All agents keep `minReplicas: 1`.
- **Mitigate:** lower `MAX_TOKENS_PER_REQUEST` or `DAILY_TOKEN_BUDGET`, or ask for more TPM quota. For 401/403, check the role assignment *Cognitive Services OpenAI User* for `id-smarthosp-<agent>`.

## RB-6 Authentication failure spike
- **Diagnose:** Dashboard 6 → `d6_auth_failures` and `d6_forbidden_by_role`. A spike from one IP (the `resource` field on `access.denied`) is likely a brute-force attempt.
- **Mitigate:** login is already limited to 20/min per IP. Disable the target account (`POST /api/v1/users` is admin-only; or set `active=false` in the identity DB) and, if needed, rotate `jwt-private-key` in Key Vault and restart sh-identity; tokens live for 30 min at most.
- **Privacy check:** run `q_privacy_scan.kql`; the expected result is 0 hits.

## RB-7 Approval expired
- An AI draft (discharge summary, lab explanation, claim) was not decided in time. Nothing was applied, because drafts never take effect without approval.
- Tell the owning role's lead. The draft can be regenerated from the Approvals page (approval queue) or the agent page. The expired item is in `failed_work` (`APPROVAL_EXPIRED`).

## RB-8 Notification failed
- **Early warning:** each failed attempt logs `notification.retry` (attempt, next try in seconds; backoff 10 s → 80 s). A burst of retries means the provider is degrading before anything is dead-lettered.
- **Diagnose:** SRE console → Notifications → *failed*. `last_error` shows the provider error. The mock provider fails `MOCK_FAILURE_RATE` of sends on purpose.
- **Fix:** click **Redrive** (`POST /api/v1/notifications/{id}/redrive`). It is idempotent per (source event, template, recipient).

## Change and drill safety
- Background workers (outbox relay, event consumers, notification sender) work off the database, not off HTTP traffic. During a rollout, a draining old replica keeps processing with the **old** configuration for up to the termination grace period. When you change configuration to fix (or inject) a fault, confirm the effect, for example a probe notification failing or succeeding, instead of assuming the new revision is the only one running.

## Routine operations
- **Deploy:** push to `main` → GitHub Actions `deploy.yml` (build → push to ACR → `apps.bicep` → smoke e2e). Manually: `scripts/push-images.sh <tag> && infra/scripts/deploy-apps.sh <tag> <foundryAgentId>`.
- **Rollback:** `infra/scripts/deploy-apps.sh <previous-tag>`; database migrations are additive only.
- **Rotate a secret:** `az keyvault secret set --vault-name kv-smarthosp-<suffix> -n <name> --file <file>`, then restart the apps that use it. Apps read Key Vault references through their managed identity.
- **Cost stop:** `infra/scripts/teardown.sh --yes`. The budget alert emails at 80% of USD 60 per month.
