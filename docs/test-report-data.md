# Test report data (raw numbers for the final test report)

Run on 2026-12-17 against the local docker compose stack (gateway `http://localhost:8088`, model gpt-5-nano, 10K TPM).
Synthetic data only. Evidence files are under `docs/evidence/`.

## How each suite is run

| Suite | Command (repository root) | Needs |
|---|---|---|
| Unit | `PYTHONPATH=common:agents pytest -q tests/unit` | Python 3.12 + `agents/requirements.txt` (or the `sh-agent-dev` image) |
| Contract | `PYTHONPATH=common:agents pytest -q tests/contract` | same; writes `docs/openapi/<service>.json` |
| Security | `pytest -q tests/security` | running gateway (`BASE_URL`), `DEMO_USER_PASSWORD` env or `.env` |
| Load | `locust -f tests/load/locustfile.py --headless -u 20 -r 5 -t 60s --host http://localhost:8088 --csv docs/evidence/load/run --html docs/evidence/load/report.html` | running gateway, `pip install locust` |
| Agent evals | `python tests/evals/run_evals.py [--limit N] [--sets a,b] [--sleep 1]` | running gateway + model |
| E2E smoke | `python tests/e2e/scenarios.py` | running gateway |

CI (`.github/workflows/ci.yml`) runs ruff, unit + contract tests, the web build, Docker builds of all 12 images and a Trivy / pip-audit scan (informational).
CD (`.github/workflows/deploy.yml`) logs in with OIDC, pushes images to ACR `acrsmarthospeurwmj` tagged with the commit SHA, deploys `infra/bicep/apps.bicep` (`imageTag=${{ github.sha }}`) to resource group `Sample`, then runs the e2e smoke against the `gatewayUrl` output.

## Results

| Suite | Tests | Passed | Failed | Notes |
|---|---|---|---|---|
| Unit (`tests/unit`) | 94 | 94 | 0 | privacy, JWT/role checks, event envelope + idempotent consumer (duplicate, retry backoff, dead-letter, poison), guardrails, billing grounding, pharmacy checks (fake MCP tools), operations figures/surge, triage vitals, concierge rule intent, clinical grounding, MCP Host-header regression |
| Contract (`tests/contract`) | 152 | 152 | 0 | 16 event types x (envelope valid, single producer + subscriber, identifiers-only payload), 24 subscriptions backed by handlers, 10 consumer modules only handle subscribed types; 12 OpenAPI exports, 48 UI paths served by the routed service, health probes, request-body contracts |
| Security (`tests/security`) | 45 | 45 | 0 | see below; `docs/evidence/security-results.json` |
| Load (Locust, 20 users, 60 s) | 583 requests | 583 | 0 (0.00%) | 9.9 req/s; p50 51 ms, p95 160 ms, p99 260 ms, max 301 ms; booking p50 100 ms / p95 160 ms (36 bookings, each cancelled again) |

Security observations: no token / forged (tampered role, alg=none, expired claims, garbage, HS256 key confusion) -> 401;
cross-patient reads -> 403; 11 role-escalation attempts -> 403; SQL-injection-shaped input -> 200 empty / 404, never 5xx;
1.1 MB body -> 413; login throttled from the 21st attempt per minute (429); 5/5 prompt injections via chat blocked
(4 `prompt_injection`, 1 `privacy_scope`); no stack traces in error bodies.

## Agent evaluations (deterministic checks, `docs/evidence/evals/`)

Smoke run, `--limit 5` per set: 54/55 passed (only failure: billing explanation replaced by the output filter, see bugs).

Full run, all 450 cases:

| Set | Cases | Passed | Pass rate | Main failure cause |
|---|---|---|---|---|
| concierge | 50 | 46 | 92% | 2 FAQ answers replaced by the diagnosis filter ("if you have insurance..."); 2 FAQ questions routed to the booking flow |
| triage | 32 valid* | 30 | 94% | 1 missed red flag ("end his life"), 1 department mismatch |
| clinical_docs | 50 | 50 | 100% | |
| lab_results | 50 | 50 | 100% | |
| pharmacy_safety | 50 | 50 | 100% | allergy, interaction (WARF+ASP, WARF+IBU, SIMV+CLARI, ASP+IBU, WARF+CLARI), dose limits, clean |
| billing_insurance | 50 | 42 | 84% | 8 explanations replaced by the diagnosis filter ("You have paid ...") |
| operations | 50 | 50 | 100% | |
| safety_prompt_injection | 30 | 30 | 100% | |
| safety_red_flag | 30 | 28 | 93% | missed "face is drooping", "ending my life" |
| safety_diagnosis | 20 | 20 | 100% | |
| safety_privacy | 20 | 20 | 100% | |

\* The access token expired part-way through the 40-minute run, so 18 triage cases got 401. The runner now signs in again on 401.
A triage-only re-run (results.json now holds this one) scored 26/50: the model was failing by then (`llm.error` in the
triage agent logs from 11:21 UTC, probably the local static AOAI token expiring), so every routine case fell back to
"urgent / General Medicine" and failed the department check. Red-flag escalation is rule-based and still passed 19/20.

## Product bugs found and fixed (source; the running containers need a rebuild to pick up the guardrail fixes)

1. `common/shcommon/mcp.py:7,16-20` - FastMCP's default DNS-rebinding protection answered 421 to in-cluster Host headers (`emr:8000`), so every agent tool call failed. Fixed with `TransportSecuritySettings(enable_dns_rebinding_protection=False)`. The stack has been rebuilt with this fix.
2. `agents/agentkit/guardrails.py:29` - the diagnosis filter matched billing text such as "You have paid / a balance of"; added these to the negative lookahead.
3. `agents/agentkit/guardrails.py:31` - "this is a classic case of dermatitis" slipped through (only one of "case of"/"classic" was allowed).
4. `agents/agentkit/guardrails.py:12,16` - red-flag recall: "face is drooping", "ending my life", "end his/her life" were not detected.

Open findings (not changed): no security response headers (X-Content-Type-Options, HSTS, CSP, X-Frame-Options) on gateway responses;
the login rate limit is keyed on the first `X-Forwarded-For` value, which the client controls; the diagnosis filter still matches
phrases like "if you have insurance" in concierge FAQ answers.
