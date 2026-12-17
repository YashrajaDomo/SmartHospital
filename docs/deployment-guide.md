# Deployment guide

Everything is scripted (Bicep + Azure CLI), idempotent and keyless. Secrets are generated straight into Key Vault and never printed or committed.

## 1. Prerequisites
- Azure CLI ≥ 2.60 with Bicep; Docker; Python 3.12+; Node 22.
- Rights: **Owner** (or Contributor + User Access Administrator) on the target resource group. In the assessment subscription that is `Sample`; the user can't create resource groups or register providers.
- An Azure AI Foundry account with deployments `chat` and `embed`. The project uses the existing `foundry-yashraj-codeguard` (`aiAccountName` / `aiProjectName` parameters of `foundation.bicep`).

## 2. First deployment (≈ 25 min)
| Step | Command | Creates |
|---|---|---|
| 1 | `RG=Sample infra/scripts/deploy-foundation.sh` | Log Analytics (30-day retention, 1 GB/day cap), App Insights, ACR, Container Apps environment, PostgreSQL B1ms + 14 databases, Event Grid namespace (7 topics, 24 queue subscriptions, DLQ → blob), Key Vault (RBAC), Storage, AI Search, 20 managed identities + least-privilege roles. Outputs go to `infra/.foundation-outputs.json` |
| 2 | `scripts/azure-secrets.sh` | Key Vault secrets `jwt-private-key`, `demo-user-password`, `service-account-password`, `patient-ref-hmac-key`, `alert-webhook-token` (created once, skipped if present) |
| 3 | `python data/kb/index_kb.py` | AI Search index `kb` (25 passages, vectors from `embed`) |
| 4 | `python scripts/create_foundry_agent.py` | Billing agent in Foundry Agent Service; prints its id |
| 5 | `docker compose build && scripts/push-images.sh <tag>` | 12 images in ACR |
| 6 | `infra/scripts/deploy-apps.sh <tag> <foundry-agent-id>` | 19 Container Apps; prints the gateway URL |
| 7 | `infra/scripts/deploy-monitoring.sh` | 6 workbooks, 8 log alerts + availability alert, action group (email + webhook), 3-region web test, USD 60 budget |
| 8 | `BASE_URL=<gateway> python tests/e2e/scenarios.py --agents` | Acceptance: 15 scenarios |

## 3. Container Apps configuration (infra/bicep/modules/app.bicep)
- **Identity:** one user-assigned identity per app (`id-smarthosp-<app>`). It pulls from ACR (AcrPull) and reads Key Vault references (Key Vault Secrets User). No registry passwords and no secrets in app settings.
- **Ingress:** only `sh-gateway` is external (HTTPS). The others are internal and reached as `http://sh-<app>` inside the environment.
- **Probes:** startup (`/health`, 150 s budget), liveness (`/health`), readiness (`/ready`, which checks the database).
- **Scale:** HTTP rule (30 concurrent requests per replica). Every app keeps 1 warm replica and scales to 2 (the gateway to 3). Stateless agents used to scale to zero, but a cold-start 503 broke A2A calls in the e2e run, so the A2A client now retries and the agents stay warm. Each replica has 0.25 vCPU / 0.5 GiB.
- **Revisions:** single-revision mode, so a deploy is a rolling replacement and a failed revision never takes traffic (its readiness probe fails).

## 4. CI/CD (GitHub Actions)
- `ci.yml` (every push and PR) must pass before merging:
  - ruff (syntax and undefined names)
  - unit + contract tests (JUnit artifact)
  - web build
  - Docker build of all 12 images
  - Trivy (HIGH/CRITICAL) and pip-audit reports, uploaded as artifacts
- `deploy.yml` (push to `main` / manual):
  1. OIDC `azure/login`
  2. Build and push the 12 images tagged with the commit SHA
  3. `deploy-apps.sh <sha>`, which reads the foundation outputs from Azure
  4. Wait for `/ready`, then run the e2e smoke
- **OIDC setup (once):**
  ```bash
  az ad app create --display-name gh-smarthospital-deploy
  az ad app federated-credential create --id <appId> --parameters '{"name":"main","issuer":"https://token.actions.githubusercontent.com","subject":"repo:<org>/<repo>:environment:azure","audiences":["api://AzureADTokenExchange"]}'
  az role assignment create --assignee <appId> --role Contributor --scope /subscriptions/<sub>/resourceGroups/Sample
  az role assignment create --assignee <appId> --role AcrPush --scope <acr-id>
  ```
  Repository secrets: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `DEMO_USER_PASSWORD` (smoke test). Repository variable: `FOUNDRY_AGENT_ID`.

## 5. Rollback
Images are immutable and tagged (v1…v4, or the commit SHA in CI). To roll back:
```bash
infra/scripts/deploy-apps.sh <previous-tag> <foundry-agent-id>      # whole platform
az containerapp update -g Sample -n sh-<app> --image <acr>/<image>:<previous-tag>   # one app
```
Database migrations are additive (new tables and columns only), so older images run against the newer schema. Rollback evidence (timed) is in `docs/evidence/deploy/rollback.json`.

## 6. Operate and stop
- Logs: `az containerapp logs show -g Sample -n sh-<app> --tail 50`. Dashboards: SRE console or Azure Workbooks *Smart Hospital 1-6*. On-call procedures: `monitoring/runbook.md`.
- Rotate a secret: `az keyvault secret set --vault-name kv-smarthosp-<suffix> -n <name> --file <f>`, then restart the app's revision.
- **Cost stop:** `infra/scripts/teardown.sh --yes` deletes every resource tagged `project=smart-hospital`. The shared Foundry account is kept.
